"""Watch a folder (e.g. your OrcaSlicer projects directory) and file models into projects.

Layout conventions:

* ``inbox/Benchy/...``   -> everything under a top-level folder belongs to project "Benchy"
* ``inbox/benchy.3mf``   -> a loose file becomes a project named after the file
* files under a folder called ``originals``/``source``/``downloads`` are tagged *original*,
  under ``edited``/``modified``/``remix`` they're *edited*; otherwise ``.3mf`` = edited and
  meshes (STL/OBJ/STEP) = original.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..models import InboxEntry
from ..util import MODEL_EXTENSIONS, display_stem

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

ORIGINAL_DIRS = {"original", "originals", "orig", "source", "sources", "download", "downloads", "stl", "stls"}
EDITED_DIRS = {"edited", "edit", "edits", "modified", "remix", "remixed", "projects", "project"}
EDITED_HINTS = ("edited", "modified", "remix", "_mod", "-mod")
SETTLE_SECONDS = 3.0


def guess_role(parts: list[str], ext: str) -> str:
    for folder in parts[:-1]:
        lowered = folder.lower()
        if lowered in ORIGINAL_DIRS:
            return "original"
        if lowered in EDITED_DIRS:
            return "edited"
    stem = parts[-1].lower()
    if any(hint in stem for hint in EDITED_HINTS):
        return "edited"
    return "edited" if ext == ".3mf" else "original"


def split_inbox_path(rel: str) -> tuple[str, str]:
    """Return (project name, file name within project)."""
    parts = rel.split("/")
    if len(parts) > 1:
        return parts[0], "/".join(parts[1:])
    return display_stem(parts[0]), parts[0]


class InboxWatcher:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx
        self.last_scan: float | None = None
        self.last_error: str | None = None

    async def run(self) -> None:
        root = self.ctx.settings.inbox_dir
        log.info("watching inbox %s", root)
        while True:
            try:
                added = await asyncio.to_thread(self.scan)
                if added:
                    await asyncio.to_thread(self.ctx.projects.relink_recent)
                    self.ctx.bus.publish("projects_changed", {"added": added})
                self.last_error = None
            except Exception as exc:
                self.last_error = str(exc)
                log.exception("inbox scan failed")
            await asyncio.sleep(self.ctx.settings.inbox_scan_interval)

    def scan(self) -> int:
        root = self.ctx.settings.inbox_dir
        if root is None or not root.is_dir():
            return 0
        added = 0
        cutoff = time.time() - SETTLE_SECONDS
        for path in sorted(root.rglob("*")):
            rel_path = path.relative_to(root)
            if any(part.startswith(".") for part in rel_path.parts):
                continue
            if path.suffix.lower() not in MODEL_EXTENSIONS or path.name.startswith("~") or not path.is_file():
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_mtime > cutoff:
                continue  # still being written; pick it up next time
            rel = rel_path.as_posix()
            if self._ingest(path, rel, stat.st_size, stat.st_mtime):
                added += 1
        self.last_scan = time.time()
        return added

    def _ingest(self, path: Path, rel: str, size: int, mtime: float) -> bool:
        with self.ctx.db.session() as s:
            entry = s.get(InboxEntry, rel)
            if entry is not None and entry.size == size and entry.mtime == mtime:
                return False
            project_name, name = split_inbox_path(rel)
            project = self.ctx.projects.inbox_project(s, project_name)
            role = guess_role(rel.split("/"), path.suffix.lower())
            tmp = self.ctx.store.temp_path(path.suffix)
            try:
                # copy first so a file being rewritten mid-scan can't corrupt the hash/parse
                shutil.copyfile(path, tmp)
                mf = self.ctx.projects.add_model_file(s, project, tmp, name=name, role=role, source="inbox",
                                                      source_path=rel, source_mtime=mtime, move=True)
            finally:
                tmp.unlink(missing_ok=True)
            is_new = entry is None or entry.model_file_id != mf.id
            if entry is None:
                entry = InboxEntry(path=rel, size=size, mtime=mtime)
                s.add(entry)
            entry.size, entry.mtime, entry.file_id, entry.model_file_id = size, mtime, mf.file_id, mf.id
            s.commit()
            if is_new:
                log.info("inbox: %s -> project %r (%s v%d)", rel, project.name, mf.role, mf.version)
            return is_new
