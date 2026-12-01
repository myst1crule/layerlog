"""Content-addressed blob storage.

Blobs live at ``<data>/blobs/ab/cd/<sha256>`` (``.gz`` suffix when stored compressed).
The SHA-256 is always of the *uncompressed* content so identical files dedupe regardless
of how they were stored.
"""

from __future__ import annotations

import gzip
import hashlib
import mimetypes
import os
import shutil
import tempfile
from pathlib import Path
from typing import IO, Iterator

from sqlalchemy import select, union
from sqlalchemy.orm import Session

from .models import FILE_REFERENCES, StoredFile

COMPRESSIBLE_EXTENSIONS = {".gcode", ".gco", ".g"}

mimetypes.add_type("model/stl", ".stl")
mimetypes.add_type("model/3mf", ".3mf")
mimetypes.add_type("model/obj", ".obj")
mimetypes.add_type("model/step", ".step")
mimetypes.add_type("model/step", ".stp")
mimetypes.add_type("text/x-gcode", ".gcode")
mimetypes.add_type("video/mp4", ".mp4")


def guess_mime(name: str) -> str:
    mime, _ = mimetypes.guess_type(name)
    return mime or "application/octet-stream"


class BlobStore:
    def __init__(self, root: Path, tmp: Path) -> None:
        self.root = root
        self.tmp = tmp
        root.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(parents=True, exist_ok=True)

    def path(self, sha256: str, compressed: bool) -> Path:
        return self.root / sha256[:2] / sha256[2:4] / (sha256 + (".gz" if compressed else ""))

    def temp_path(self, suffix: str = "") -> Path:
        fd, name = tempfile.mkstemp(dir=self.tmp, suffix=suffix)
        os.close(fd)
        return Path(name)

    # -- writing -----------------------------------------------------------------

    def ingest_path(self, session: Session, src: Path, *, name: str, mime: str | None = None,
                    compress: bool | None = None, move: bool = False) -> StoredFile:
        """Store ``src`` (deduplicated) and return its ``StoredFile`` row (flushed, not committed)."""
        sha, size = _hash_file(src)
        existing = session.execute(select(StoredFile).where(StoredFile.sha256 == sha)).scalar_one_or_none()
        if existing is not None and self.path(existing.sha256, existing.compressed).exists():
            if move:
                src.unlink(missing_ok=True)
            return existing
        if compress is None:
            compress = Path(name).suffix.lower() in COMPRESSIBLE_EXTENSIONS
        dest = self.path(sha, compress)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp_dest = dest.with_name(dest.name + ".part")
        if compress:
            with open(src, "rb") as fin, gzip.open(tmp_dest, "wb", compresslevel=6) as fout:
                shutil.copyfileobj(fin, fout, 1024 * 1024)
            if move:
                src.unlink(missing_ok=True)
        elif move:
            shutil.move(str(src), tmp_dest)
        else:
            shutil.copyfile(src, tmp_dest)
        os.replace(tmp_dest, dest)
        stored_size = dest.stat().st_size
        if existing is not None:  # row existed but blob was missing on disk: repair
            existing.compressed = compress
            existing.stored_size = stored_size
            return existing
        row = StoredFile(sha256=sha, size=size, stored_size=stored_size, compressed=compress,
                         mime=mime or guess_mime(name))
        session.add(row)
        session.flush()
        return row

    def ingest_bytes(self, session: Session, data: bytes, *, name: str, mime: str | None = None,
                     compress: bool | None = None) -> StoredFile:
        tmp = self.temp_path()
        tmp.write_bytes(data)
        return self.ingest_path(session, tmp, name=name, mime=mime, compress=compress, move=True)

    # -- reading -----------------------------------------------------------------

    def open(self, blob: StoredFile) -> IO[bytes]:
        path = self.path(blob.sha256, blob.compressed)
        return gzip.open(path, "rb") if blob.compressed else open(path, "rb")

    def read_bytes(self, blob: StoredFile) -> bytes:
        with self.open(blob) as fh:
            return fh.read()

    def iter_chunks(self, blob: StoredFile, chunk_size: int = 256 * 1024) -> Iterator[bytes]:
        with self.open(blob) as fh:
            while chunk := fh.read(chunk_size):
                yield chunk

    def materialize(self, blob: StoredFile) -> tuple[Path, bool]:
        """Return a real on-disk path with raw content; ``True`` if it's a temp copy to delete."""
        if not blob.compressed:
            return self.path(blob.sha256, False), False
        tmp = self.temp_path()
        with self.open(blob) as fin, open(tmp, "wb") as fout:
            shutil.copyfileobj(fin, fout, 1024 * 1024)
        return tmp, True

    # -- garbage collection --------------------------------------------------------

    def collect_garbage(self, session: Session) -> int:
        """Delete blobs no longer referenced by any row. Returns the number removed."""
        referenced = union(*[select(getattr(model, column)) for model, column in FILE_REFERENCES]).subquery()
        orphans = session.execute(
            select(StoredFile).where(StoredFile.id.not_in(select(referenced.c[0]).where(referenced.c[0].is_not(None))))
        ).scalars().all()
        for blob in orphans:
            self.path(blob.sha256, blob.compressed).unlink(missing_ok=True)
            session.delete(blob)
        session.commit()
        return len(orphans)


def _hash_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size
