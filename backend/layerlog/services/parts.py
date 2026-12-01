"""Multi-part models: a checklist of parts per project, credited automatically by prints.

Each labelled object on a plate (``EXCLUDE_OBJECT_DEFINE``, one per copy) is matched to a
part by name, so a plate with four ``belt_clamp.stl`` copies credits *belt clamp* with 4.
Only successful prints count toward progress. Voron-style file names are understood:
``[a]_belt_clamp_x4.stl`` is an accent-colour part needed four times.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import Job, JobPart, ModelFile, Part
from ..util import model_stem, normalize_key, object_stem, pretty_name

if TYPE_CHECKING:
    from ..context import AppContext

_PREFIX = re.compile(r"^\[(?P<tag>[a-z])\]_", re.I)
_QUANTITY = re.compile(r"[_\- ]x(?P<n>\d{1,3})$", re.I)
_VERSION = re.compile(r"[_\- ](v\d+|rev\d+|r\d+|final|fixed)$", re.I)
_COLOR_TAGS = {"a": "Accent", "o": "Opaque", "c": "Clear", "p": "Primary"}
PART_EXTENSIONS = {".stl", ".obj", ".step", ".stp", ".3mf"}


def _clean_stem(name: str) -> str:
    stem = object_stem(posixpath.basename(name.replace("\\", "/")))
    stem = _PREFIX.sub("", stem)
    stem = _QUANTITY.sub("", stem)
    previous = None
    while previous != stem:
        previous, stem = stem, _VERSION.sub("", stem)
    return stem


def part_key(name: str) -> str:
    """Comparison key shared by part names, model file names and object labels."""
    return normalize_key(_clean_stem(name))


def part_name(name: str) -> str:
    return pretty_name(_clean_stem(name)) or name


def part_quantity(name: str) -> int:
    match = _QUANTITY.search(object_stem(posixpath.basename(name)))
    return max(1, int(match.group("n"))) if match else 1


def part_color(name: str) -> str | None:
    match = _PREFIX.match(posixpath.basename(name))
    return _COLOR_TAGS.get(match.group("tag").lower(), match.group("tag")) if match else None


def is_success(job: Job) -> bool:
    if job.outcome in ("success", "failed"):
        return job.outcome == "success"
    return job.status == "completed"


def object_counts(job: Job) -> Counter[str]:
    """Part key -> number of copies on the plate (falls back to the file name)."""
    counts = Counter(part_key(o) for o in job.objects or [] if part_key(o))
    if not counts:
        key = part_key(model_stem(job.filename))
        if key:
            counts[key] = 1
    return counts


class PartService:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx

    # -- matching prints to parts ------------------------------------------------------------

    @staticmethod
    def _key_map(parts: list[Part]) -> dict[str, Part]:
        mapping: dict[str, Part] = {}
        for part in parts:
            for key in (part.match_keys or []) + [part_key(part.name)] + ([part_key(part.file_name)] if part.file_name else []):
                if key:
                    mapping.setdefault(key, part)
        return mapping

    def assign(self, s: Session, job: Job, parts: list[Part] | None = None) -> None:
        """Recompute a print's automatically detected parts (manual assignments are kept)."""
        if job.parts_locked:
            return
        s.execute(delete(JobPart).where(JobPart.job_id == job.id, JobPart.source == "auto"))
        if job.project_id is None:
            return
        if parts is None:
            parts = list(s.execute(select(Part).where(Part.project_id == job.project_id)).scalars())
        if not parts:
            return
        mapping = self._key_map(parts)
        credited: Counter[int] = Counter()
        for key, count in object_counts(job).items():
            part = mapping.get(key)
            if part is not None:
                credited[part.id] += count
        for part_id, count in credited.items():
            s.add(JobPart(job_id=job.id, part_id=part_id, quantity=count, source="auto"))

    def assign_job(self, job_id: int) -> None:
        with self.ctx.db.session() as s:
            job = s.get(Job, job_id)
            if job is not None:
                self.assign(s, job)
                s.commit()

    def reassign_project(self, s: Session, project_id: int) -> None:
        parts = list(s.execute(select(Part).where(Part.project_id == project_id)).scalars())
        for job in s.execute(select(Job).where(Job.project_id == project_id)).scalars():
            self.assign(s, job, parts)

    # -- building a parts list -------------------------------------------------------------------

    def suggestions(self, s: Session, project_id: int) -> dict[str, list[dict[str, Any]]]:
        existing = {k for p in s.execute(select(Part).where(Part.project_id == project_id)).scalars()
                    for k in (p.match_keys or []) + [part_key(p.name)]}
        files = s.execute(select(ModelFile).where(ModelFile.project_id == project_id)
                          .order_by(ModelFile.name, ModelFile.version.desc())).scalars().all()
        latest: dict[str, ModelFile] = {}
        for mf in files:
            latest.setdefault(mf.name, mf)
        meshes = [mf for mf in latest.values() if Path(mf.name).suffix.lower() in PART_EXTENSIONS - {".3mf"}]
        candidates = meshes or [mf for mf in latest.values() if Path(mf.name).suffix.lower() in PART_EXTENSIONS]
        from_files = []
        for mf in sorted(candidates, key=lambda f: f.name.lower()):
            key = part_key(mf.name)
            if not key or key in existing:
                continue
            group = posixpath.dirname(mf.name)
            group = "/".join(seg for seg in group.split("/") if seg.lower() not in {"originals", "original", "stl", "stls"})
            from_files.append({"name": part_name(mf.name), "quantity": part_quantity(mf.name),
                               "color": part_color(mf.name), "file_name": mf.name, "group": group or None,
                               "key": key})
            existing.add(key)

        seen: dict[str, dict[str, Any]] = {}
        for job in s.execute(select(Job).where(Job.project_id == project_id)).scalars():
            for obj_key, count in object_counts(job).items():
                if obj_key in existing:
                    continue
                label = next((o for o in job.objects or [] if part_key(o) == obj_key), None)
                entry = seen.setdefault(obj_key, {"name": part_name(label) if label else part_name(model_stem(job.filename)),
                                                  "quantity": 1, "color": part_color(label or ""),
                                                  "file_name": None, "group": None, "key": obj_key})
                entry["quantity"] = max(entry["quantity"], count)
        from_objects = sorted(seen.values(), key=lambda e: e["name"].lower())
        return {"files": from_files, "objects": from_objects}

    def generate(self, s: Session, project_id: int, source: str) -> int:
        entries = self.suggestions(s, project_id).get(source, [])
        order = max((p.sort_order for p in s.execute(select(Part).where(Part.project_id == project_id)).scalars()),
                    default=0)
        for i, entry in enumerate(entries, start=1):
            s.add(Part(project_id=project_id, name=entry["name"], quantity=entry["quantity"], color=entry["color"],
                       file_name=entry["file_name"], group=entry["group"], match_keys=[entry["key"]],
                       sort_order=order + i))
        s.flush()
        self.reassign_project(s, project_id)
        return len(entries)

    # -- progress ----------------------------------------------------------------------------------

    def progress(self, s: Session, project_id: int) -> dict[str, Any]:
        parts = list(s.execute(select(Part).where(Part.project_id == project_id)
                               .order_by(Part.group, Part.sort_order, Part.name)).scalars())
        rows = s.execute(select(JobPart, Job).join(Job, Job.id == JobPart.job_id)
                         .where(JobPart.part_id.in_([p.id for p in parts]))
                         .order_by(Job.start_time.desc())).all()
        prints: dict[int, list[dict[str, Any]]] = defaultdict(list)
        printed: Counter[int] = Counter()
        printing: set[int] = set()
        for link, job in rows:
            ok = is_success(job)
            if ok:
                printed[link.part_id] += link.quantity
            if job.status == "in_progress":
                printing.add(link.part_id)
            prints[link.part_id].append({"job_id": job.id, "quantity": link.quantity, "source": link.source,
                                         "counted": ok, "status": job.status, "outcome": job.outcome,
                                         "start_time": job.start_time, "title": job.title or model_stem(job.filename)})
        files = {mf.name: mf for mf in s.execute(select(ModelFile).where(ModelFile.project_id == project_id)
                                                 .order_by(ModelFile.version.asc())).scalars()}
        out = []
        done_parts = units_needed = units_printed = 0
        for part in parts:
            count = printed[part.id] + part.extra_count
            complete = part.done or count >= part.quantity
            status = "done" if complete else "printing" if part.id in printing else "partial" if count else "todo"
            done_parts += complete
            units_needed += part.quantity
            units_printed += part.quantity if complete else min(count, part.quantity)
            mf = files.get(part.file_name or "")
            out.append({
                "id": part.id, "name": part.name, "quantity": part.quantity, "group": part.group,
                "color": part.color, "notes": part.notes, "extra_count": part.extra_count, "done": part.done,
                "printed": count, "status": status, "prints": prints[part.id],
                "file": {"id": mf.id, "name": mf.name, "version": mf.version, "url": f"/api/files/{mf.file_id}",
                         "ext": Path(mf.name).suffix.lower()} if mf else None,
                "file_name": part.file_name, "match_keys": part.match_keys or [],
            })
        return {
            "parts": out,
            "progress": {"parts_total": len(parts), "parts_done": done_parts,
                         "units_needed": units_needed, "units_printed": units_printed},
        }

    @staticmethod
    def summary(s: Session, project_ids: list[int]) -> dict[int, dict[str, int]]:
        """parts_total / parts_done per project, for lists and the dashboard."""
        if not project_ids:
            return {}
        parts = list(s.execute(select(Part).where(Part.project_id.in_(project_ids))).scalars())
        if not parts:
            return {}
        rows = s.execute(select(JobPart.part_id, JobPart.quantity, Job.status, Job.outcome)
                         .join(Job, Job.id == JobPart.job_id)
                         .where(JobPart.part_id.in_([p.id for p in parts]))).all()
        printed: Counter[int] = Counter()
        for part_id, qty, status, outcome in rows:
            if (outcome == "success") or (outcome is None and status == "completed"):
                printed[part_id] += qty
        out: dict[int, dict[str, int]] = {}
        for part in parts:
            entry = out.setdefault(part.project_id, {"parts_total": 0, "parts_done": 0})
            entry["parts_total"] += 1
            if part.done or printed[part.id] + part.extra_count >= part.quantity:
                entry["parts_done"] += 1
        return out
