"""Finding models you have twice, without any AI service.

Three signals, all computed on this server:

* **Mesh fingerprint**: the triangle count and bounding-box size of each STL/3MF, already
  recorded when the file was added. The same count and size is the same mesh.
* **Thumbnail fingerprint**: a 64-bit difference hash (dHash) of each model's thumbnail.
  Re-slicing or re-downloading the same model gives the same picture, even in another color.
* **Names**: the words in the model's and its files' names.

Identical meshes, or matching thumbnails with alike names, are reported as the same model;
identical thumbnails alone or nearly identical names as likely the same.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from ..models import ImageHash, Job, ModelFile, NotDuplicate, StoredFile
from .organize import load_profiles, tokenize

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

CACHE_SECONDS = 60
SAME_THUMB_DISTANCE = 4  # differing bits (of 64) for "the same picture", together with alike names
SAME_NAME_OVERLAP = 0.3
LIKELY_NAME_OVERLAP = 0.8
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp"}


def dhash(data: bytes) -> int | None:
    """64-bit difference hash, or None for an unreadable or featureless (e.g. single-color) image."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as im:
            im = im.convert("RGBA")
            white = Image.new("RGBA", im.size, (255, 255, 255, 255))
            gray = Image.alpha_composite(white, im).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            px = list(gray.tobytes())  # one byte per pixel in mode "L"
    except Exception:
        return None
    if max(px) - min(px) < 8:
        return None  # nothing to compare: every plain picture would "match"
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | int(px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def _signed(v: int) -> int:
    return v - (1 << 64) if v >= 1 << 63 else v


def _unsigned(v: int) -> int:
    return v + (1 << 64) if v < 0 else v


@dataclass
class Pair:
    a: int
    b: int
    kind: str  # same | likely
    reason: str


def _mesh_key(info: dict | None) -> tuple | None:
    mesh = (info or {}).get("mesh")
    if not isinstance(mesh, dict) or not mesh.get("triangles") or not mesh.get("size"):
        return None
    return int(mesh["triangles"]), tuple(sorted(round(float(v), 1) for v in mesh["size"]))


class DuplicateFinder:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx
        self._lock = threading.Lock()
        self._cache: tuple[float, list[Pair]] | None = None

    def invalidate(self) -> None:
        self._cache = None

    def _hashes(self, file_ids: set[int]) -> dict[int, int | None]:
        """Thumbnail hashes, computing (and storing) the ones not seen before."""
        with self.ctx.db.session() as s:
            known = {row.file_id: row.dhash for row in s.execute(
                select(ImageHash).where(ImageHash.file_id.in_(file_ids))).scalars()}
            for file_id in file_ids - set(known):
                blob = s.get(StoredFile, file_id)
                value = None
                if blob is not None and blob.mime in IMAGE_TYPES and blob.size < 5_000_000:
                    try:
                        value = dhash(self.ctx.store.read_bytes(blob))
                    except OSError:
                        value = None
                known[file_id] = _signed(value) if value is not None else None
                s.add(ImageHash(file_id=file_id, dhash=known[file_id]))
            s.commit()
        return {k: (_unsigned(v) if v is not None else None) for k, v in known.items()}

    def find(self) -> list[Pair]:
        with self._lock:
            if self._cache and time.monotonic() - self._cache[0] < CACHE_SECONDS:
                return self._cache[1]
            pairs = self._find()
            self._cache = (time.monotonic(), pairs)
            return pairs

    def _find(self) -> list[Pair]:
        with self.ctx.db.session() as s:
            profiles = load_profiles(s)
            meshes: dict[int, dict[tuple, Any]] = {}
            for project_id, info in s.execute(select(ModelFile.project_id, ModelFile.info)).all():
                key = _mesh_key(info)
                if key:
                    meshes.setdefault(project_id, {})[key] = info["mesh"]
            dismissed = {(row.a, row.b) for row in s.execute(select(NotDuplicate)).scalars()}
        hashes = self._hashes({p.thumbnail_file_id for p in profiles.values() if p.thumbnail_file_id})
        ids = sorted(profiles)
        words = {pid: set(tokenize(" ".join([profiles[pid].name, *profiles[pid].files]))) for pid in ids}
        pairs: list[Pair] = []
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if (a, b) in dismissed:
                    continue
                ma, mb = set(meshes.get(a, {})), set(meshes.get(b, {}))
                shared = ma & mb
                # most of the meshes must match: two kits that merely share one common part aren't copies
                if shared and len(shared) >= 0.5 * min(len(ma), len(mb)):
                    mesh = meshes[a][next(iter(shared))]
                    size = " × ".join(f"{v:g}" for v in mesh["size"])
                    pairs.append(Pair(a, b, "same", f"Identical mesh ({mesh['triangles']:,} triangles, {size} mm)."))
                    continue
                ha, hb = hashes.get(profiles[a].thumbnail_file_id), hashes.get(profiles[b].thumbnail_file_id)
                distance = (ha ^ hb).bit_count() if ha is not None and hb is not None else None
                wa, wb = words[a], words[b]
                overlap = len(wa & wb) / len(wa | wb) if wa and wb else 0.0
                if distance is not None and distance <= SAME_THUMB_DISTANCE and overlap >= SAME_NAME_OVERLAP:
                    pairs.append(Pair(a, b, "same", "The thumbnails match and the names are alike."))
                elif distance == 0:
                    pairs.append(Pair(a, b, "likely", "The thumbnails are identical."))
                elif overlap >= LIKELY_NAME_OVERLAP and min(len(wa), len(wb)) >= 2:
                    pairs.append(Pair(a, b, "likely", "The names are almost the same."))
        pairs.sort(key=lambda p: (p.kind != "same", p.a, p.b))
        return pairs

    def twins(self, project_id: int) -> list[int]:
        """Models that are the same as this one."""
        return [p.b if p.a == project_id else p.a for p in self.find()
                if p.kind == "same" and project_id in (p.a, p.b)]

    def dismiss(self, a: int, b: int) -> None:
        a, b = sorted((a, b))
        with self.ctx.db.session() as s:
            if s.get(NotDuplicate, (a, b)) is None:
                s.add(NotDuplicate(a=a, b=b))
                s.commit()
        self.invalidate()

    def to_json(self, pairs: list[Pair]) -> list[dict[str, Any]]:
        from ..api.library import Tree
        from ..api.serialize import file_url

        ids = {p.a for p in pairs} | {p.b for p in pairs}
        with self.ctx.db.session() as s:
            profiles = load_profiles(s, list(ids)) if ids else {}
            counts = dict(s.execute(select(Job.project_id, func.count(Job.id))
                                    .where(Job.project_id.in_(ids)).group_by(Job.project_id)).all()) if ids else {}
            tree = Tree(s)

        def side(pid: int) -> dict[str, Any]:
            p = profiles[pid]
            return {"id": pid, "name": p.name, "thumbnail_url": file_url(p.thumbnail_file_id),
                    "folder": tree.path(p.category_id), "prints": counts.get(pid, 0), "files": len(p.files)}

        return [{"a": side(p.a), "b": side(p.b), "kind": p.kind, "reason": p.reason}
                for p in pairs if p.a in profiles and p.b in profiles]
