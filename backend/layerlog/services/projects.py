"""Projects: original + edited model files, and linking prints to them."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..models import Job, ModelFile, Project, StoredFile
from ..parsers.mesh import MeshError, threemf_to_stl
from ..parsers.threemf import parse_3mf
from ..storage import guess_mime
from ..util import basename, display_stem, name_variants, normalize_key, now, object_key

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

ROLES = ("original", "edited")
AUTO_LINK_THRESHOLD = 60


def job_keys(filename: str, objects: list[str] | None) -> list[tuple[str, int]]:
    keys: list[tuple[str, int]] = []
    for i, key in enumerate(name_variants(display_stem(filename))):
        keys.append((key, 100 - i * 10))
    for obj in objects or []:
        key = object_key(obj)
        if len(key) >= 3:
            keys.append((key, 60))
    return keys


def model_file_keys(mf: ModelFile) -> set[str]:
    keys = {normalize_key(mf.name)}
    info = mf.info or {}
    for name in info.get("objects", []) + info.get("source_files", []):
        keys.add(object_key(name))
    return {k for k in keys if len(k) >= 3}


class ProjectService:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx

    # -- model files ------------------------------------------------------------------

    def add_model_file(self, s: Session, project: Project, src: Path, *, name: str, role: str,
                       source: str = "upload", source_path: str | None = None,
                       source_mtime: float | None = None, move: bool = False) -> ModelFile:
        """Store a model file in ``project``. Re-adding identical content returns the existing row;
        new content under an existing name becomes the next version."""
        role = role if role in ROLES else "original"
        ext = Path(name).suffix.lower()
        info = None
        settings = None
        thumbnail_bytes = None
        if ext == ".3mf":
            try:
                parsed = parse_3mf(src)
                info = parsed.to_json()
                settings = parsed.settings or None
                thumbnail_bytes = parsed.thumbnail
            except Exception as exc:  # malformed archives shouldn't block storing the file
                log.info("couldn't parse 3MF %s: %s", name, exc)
                info = {"error": str(exc)[:200]}
        blob = self.ctx.store.ingest_path(s, src, name=name, mime=guess_mime(name), compress=False, move=move)

        versions = s.execute(select(ModelFile).where(ModelFile.project_id == project.id, ModelFile.name == name)
                             .order_by(ModelFile.version.desc())).scalars().all()
        if versions and versions[0].file_id == blob.id:
            return versions[0]
        mf = ModelFile(project_id=project.id, file_id=blob.id, name=name, role=role,
                       version=(versions[0].version + 1) if versions else 1, source=source,
                       source_path=source_path, source_mtime=source_mtime, info=info, settings=settings)
        if thumbnail_bytes:
            mf.thumbnail_file_id = self.ctx.store.ingest_bytes(s, thumbnail_bytes, name="thumbnail.png").id
        s.add(mf)
        project.updated_at = now()
        s.flush()
        return mf

    def preview(self, model_file_id: int) -> tuple[StoredFile | None, str | None, str | None]:
        """Return (blob, format, error) for the 3D viewer, converting 3MF to STL on first use."""
        with self.ctx.db.session() as s:
            mf = s.get(ModelFile, model_file_id)
            if mf is None:
                raise LookupError("model file not found")
            ext = Path(mf.name).suffix.lower()
            if ext in (".stl", ".obj"):
                return s.get(StoredFile, mf.file_id), ext[1:], None
            if ext != ".3mf":
                return None, None, "Preview isn't available for this file type"
            if mf.preview_file_id:
                return s.get(StoredFile, mf.preview_file_id), "stl", None
            if mf.preview_error:
                return None, None, mf.preview_error
            src_blob = s.get(StoredFile, mf.file_id)
            src_path, is_temp = self.ctx.store.materialize(src_blob)
            out = self.ctx.store.temp_path(".stl")
            try:
                threemf_to_stl(src_path, out)
                blob = self.ctx.store.ingest_path(s, out, name="preview.stl", mime="model/stl", move=True)
                mf.preview_file_id = blob.id
                s.commit()
                return blob, "stl", None
            except (MeshError, Exception) as exc:
                mf.preview_error = str(exc)[:500] or exc.__class__.__name__
                s.commit()
                return None, None, mf.preview_error
            finally:
                out.unlink(missing_ok=True)
                if is_temp:
                    src_path.unlink(missing_ok=True)

    # -- inbox -------------------------------------------------------------------------

    def inbox_project(self, s: Session, name: str) -> Project:
        key = normalize_key(name) or name.lower()
        project = s.execute(select(Project).where(Project.inbox_key == key)).scalars().first()
        if project is None:
            project = s.execute(select(Project).where(func.lower(Project.name) == name.lower())).scalars().first()
            if project is not None and project.inbox_key is None:
                project.inbox_key = key
        if project is None:
            project = Project(name=name, inbox_key=key)
            s.add(project)
            s.flush()
        return project

    # -- linking prints to projects ------------------------------------------------------

    def _project_index(self, s: Session) -> dict[str, list[tuple[int, int | None]]]:
        index: dict[str, list[tuple[int, int | None]]] = {}
        projects = s.execute(select(Project).options(selectinload(Project.files))).scalars().all()
        for project in projects:
            for key in {normalize_key(project.name), project.inbox_key or ""}:
                if len(key) >= 3:
                    index.setdefault(key, []).append((project.id, None))
            for mf in project.files:
                for key in model_file_keys(mf):
                    index.setdefault(key, []).append((project.id, mf.id))
        return index

    def auto_link_job(self, job_id: int, index: dict | None = None) -> bool:
        with self.ctx.db.session() as s:
            job = s.get(Job, job_id)
            if job is None or job.link_source == "manual":
                return False
            if job.project_id is not None and job.project_file_id is not None:
                return False
            index = index if index is not None else self._project_index(s)
            scores: dict[int, int] = {}
            matched_files: dict[int, set[int]] = {}
            for key, weight in job_keys(job.filename, job.objects):
                for project_id, mf_id in index.get(key, []):
                    scores[project_id] = max(scores.get(project_id, 0), weight)
                    if mf_id is not None:
                        matched_files.setdefault(project_id, set()).add(mf_id)
            if job.project_id is not None:
                project_id = job.project_id  # keep the existing link, maybe fill in the file
            else:
                candidates = [(score, pid) for pid, score in scores.items() if score >= AUTO_LINK_THRESHOLD]
                if not candidates:
                    return False
                best = max(score for score, _ in candidates)
                tied = [pid for score, pid in candidates if score == best]
                if len(tied) > 1:
                    tied.sort(key=lambda pid: s.get(Project, pid).updated_at, reverse=True)
                project_id = tied[0]
                job.project_id = project_id
                job.link_source = "auto"
            job.project_file_id = self._pick_version(s, project_id, matched_files.get(project_id, set()),
                                                     job.start_time) or job.project_file_id
            s.commit()
            return True

    @staticmethod
    def _pick_version(s: Session, project_id: int, matched: set[int], start_time: float) -> int | None:
        """The edited 3MF most likely used for the print: the latest one saved before it started."""
        files = s.execute(select(ModelFile).where(ModelFile.project_id == project_id,
                                                  ModelFile.role == "edited")).scalars().all()
        files = [f for f in files if f.name.lower().endswith(".3mf")]
        if not files:
            return None
        preferred = [f for f in files if f.id in matched] or files
        before = [f for f in preferred if (f.source_mtime or f.created_at) <= start_time + 120]
        pool = before or preferred
        pool.sort(key=lambda f: (f.source_mtime or f.created_at, f.version))
        return pool[-1].id

    def relink_recent(self, limit: int = 1000) -> int:
        """Try to auto-link recent unlinked jobs (called when model files change)."""
        with self.ctx.db.session() as s:
            index = self._project_index(s)
            job_ids = s.execute(select(Job.id).where(
                (Job.link_source.is_(None)) | ((Job.link_source == "auto") & Job.project_file_id.is_(None))
            ).order_by(Job.start_time.desc()).limit(limit)).scalars().all()
        linked = 0
        for job_id in job_ids:
            if self.auto_link_job(job_id, index):
                linked += 1
                self.ctx.bus.publish("job_updated", {"job_id": job_id})
        return linked


def stem_for(name: str) -> str:
    return display_stem(basename(name))
