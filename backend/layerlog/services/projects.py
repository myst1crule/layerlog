"""Projects: original + edited model files, and filing prints under them."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import Job, JobSettings, ModelFile, Part, Project, StoredFile
from ..parsers.mesh import MeshError, stl_stats, threemf_to_stl
from ..parsers.threemf import parse_3mf
from ..storage import guess_mime
from ..util import (basename, display_stem, is_generic_stem, name_variants, normalize_key, now, object_key,
                    object_stem, pretty_name)
from .lineage import job_model_stem

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

ROLES = ("original", "edited")
AUTO_LINK_THRESHOLD = 60


def job_keys(filename: str, objects: list[str] | None, stem: str | None = None) -> list[tuple[str, int]]:
    """(key, weight) pairs used to match a print to a project; higher weight = stronger evidence."""
    keys: list[tuple[str, int]] = []
    if stem:
        key = normalize_key(stem)
        if len(key) >= 3:
            keys.append((key, 95))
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


def project_keys(project: Project) -> set[str]:
    keys = {normalize_key(project.name), project.inbox_key or "", *(project.match_keys or [])}
    return {k for k in keys if len(k) >= 3}


def mesh_info(path: Path, ext: str, preview_out: Path | None = None) -> dict[str, Any] | None:
    """Triangle count and bounding-box size, so edits between versions can be described."""
    if ext == ".3mf":
        if preview_out is None:
            raise ValueError("preview_out required for 3MF")
        stats = threemf_to_stl(path, preview_out)
    elif ext == ".stl":
        stats = stl_stats(path)
    else:
        return None
    size = [round(hi - lo, 2) for lo, hi in zip(stats.min, stats.max)]
    return {"triangles": stats.triangles, "size": size}


class ProjectService:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx
        self._link_lock = threading.Lock()

    # -- model files ------------------------------------------------------------------

    def add_model_file(self, s: Session, project: Project, src: Path, *, name: str, role: str,
                       source: str = "upload", source_path: str | None = None,
                       source_mtime: float | None = None, move: bool = False) -> ModelFile:
        """Store a model file in ``project``. Re-adding identical content returns the existing row;
        new content under an existing name becomes the next version."""
        role = role if role in ROLES else "original"
        ext = Path(name).suffix.lower()
        info: dict[str, Any] | None = None
        settings = None
        thumbnail_bytes = None
        preview_path: Path | None = None
        preview_error: str | None = None
        if ext == ".3mf":
            try:
                parsed = parse_3mf(src)
                info = parsed.to_json()
                settings = parsed.settings or None
                thumbnail_bytes = parsed.thumbnail
            except Exception as exc:  # malformed archives shouldn't block storing the file
                log.info("couldn't parse 3MF %s: %s", name, exc)
                info = {"error": str(exc)[:200]}
        if ext in (".3mf", ".stl"):
            preview_path = self.ctx.store.temp_path(".stl") if ext == ".3mf" else None
            try:
                mesh = mesh_info(src, ext, preview_path)
                if mesh:
                    info = {**(info or {}), "mesh": mesh}
            except (MeshError, Exception) as exc:
                preview_error = str(exc)[:500] or exc.__class__.__name__
                if preview_path:
                    preview_path.unlink(missing_ok=True)
                    preview_path = None
        try:
            blob = self.ctx.store.ingest_path(s, src, name=name, mime=guess_mime(name), compress=False, move=move)
            versions = s.execute(select(ModelFile).where(ModelFile.project_id == project.id, ModelFile.name == name)
                                 .order_by(ModelFile.version.desc())).scalars().all()
            if versions and versions[0].file_id == blob.id:
                return versions[0]
            mf = ModelFile(project_id=project.id, file_id=blob.id, name=name, role=role,
                           version=(versions[0].version + 1) if versions else 1, source=source,
                           source_path=source_path, source_mtime=source_mtime, info=info, settings=settings,
                           preview_error=preview_error if ext == ".3mf" else None)
            if thumbnail_bytes:
                mf.thumbnail_file_id = self.ctx.store.ingest_bytes(s, thumbnail_bytes, name="thumbnail.png").id
            if preview_path is not None and preview_path.exists():
                mf.preview_file_id = self.ctx.store.ingest_path(s, preview_path, name="preview.stl",
                                                                mime="model/stl", move=True).id
            s.add(mf)
            project.updated_at = now()
            s.flush()
            return mf
        finally:
            if preview_path is not None:
                preview_path.unlink(missing_ok=True)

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

    # -- finding / creating projects ---------------------------------------------------------

    @staticmethod
    def find_by_key(s: Session, key: str) -> Project | None:
        if not key:
            return None
        for project in s.execute(select(Project).order_by(Project.id)).scalars():
            if key in project_keys(project):
                return project
        return None

    def inbox_project(self, s: Session, name: str) -> Project:
        key = normalize_key(name) or name.lower()
        project = self.find_by_key(s, key)
        if project is not None and project.inbox_key is None:
            project.inbox_key = key
        if project is not None and project.auto_created:
            # a folder you organise yourself beats a name guessed from G-code
            self.rename(project, name)
            project.auto_created = False
        if project is None:
            project = Project(name=name, inbox_key=key, match_keys=[key])
            s.add(project)
            s.flush()
        return project

    def rename(self, project: Project, new_name: str) -> None:
        """Rename but keep matching on the old name, so future prints still find this project."""
        old_key = normalize_key(project.name)
        if old_key and old_key not in (project.match_keys or []):
            project.match_keys = [*(project.match_keys or []), old_key]
        project.name = new_name

    def merge(self, source_id: int, target_id: int) -> None:
        """Move all prints and files of ``source`` into ``target`` and delete ``source``."""
        if source_id == target_id:
            raise ValueError("can't merge a project into itself")
        with self._link_lock, self.ctx.db.session() as s:
            source = s.execute(select(Project).where(Project.id == source_id)
                               .options(selectinload(Project.files))).scalar_one_or_none()
            target = s.execute(select(Project).where(Project.id == target_id)
                               .options(selectinload(Project.files))).scalar_one_or_none()
            if source is None or target is None:
                raise LookupError("project not found")
            for job in s.execute(select(Job).where(Job.project_id == source_id)).scalars():
                job.project_id = target_id
            for part in s.execute(select(Part).where(Part.project_id == source_id)).scalars():
                part.project_id = target_id
            latest: dict[str, int] = {}
            for mf in target.files:
                latest[mf.name] = max(latest.get(mf.name, 0), mf.version)
            for mf in sorted(source.files, key=lambda f: (f.source_mtime or f.created_at, f.version)):
                if mf.name in latest:
                    latest[mf.name] += 1
                    mf.version = latest[mf.name]
                else:
                    latest[mf.name] = mf.version
                mf.project = target  # moves it between the two collections
            target.match_keys = sorted(project_keys(target) | project_keys(source))
            target.inbox_key = target.inbox_key or source.inbox_key
            target.description = target.description or source.description
            target.source_url = target.source_url or source.source_url
            target.tags = sorted(set(target.tags or []) | set(source.tags or []))
            target.auto_created = target.auto_created and source.auto_created
            target.category_id = target.category_id or source.category_id
            target.updated_at = now()
            s.flush()
            s.delete(source)
            s.flush()
            self.ctx.parts.reassign_project(s, target_id)
            s.commit()

    # -- linking prints to projects ------------------------------------------------------

    def _project_index(self, s: Session) -> dict[str, list[tuple[int, int | None]]]:
        index: dict[str, list[tuple[int, int | None]]] = {}
        projects = s.execute(select(Project).options(selectinload(Project.files))).scalars().all()
        for project in projects:
            for key in project_keys(project):
                index.setdefault(key, []).append((project.id, None))
            for mf in project.files:
                for key in model_file_keys(mf):
                    index.setdefault(key, []).append((project.id, mf.id))
        return index

    def auto_link_job(self, job_id: int, index: dict | None = None) -> bool:
        """File a print under the best-matching project, creating one for new models.

        Returns True if the job's project or project file changed.
        """
        with self._link_lock, self.ctx.db.session() as s:
            job = s.get(Job, job_id)
            if job is None or job.link_source in ("manual", "slicer"):
                return False
            if job.project_id is not None and job.project_file_id is not None:
                return False
            settings = s.get(JobSettings, job_id)
            stem = job_model_stem(job, settings.config if settings else None)
            index = index if index is not None else self._project_index(s)
            scores: dict[int, int] = {}
            matched_files: dict[int, set[int]] = {}
            for key, weight in job_keys(job.filename, job.objects, stem):
                for project_id, mf_id in index.get(key, []):
                    scores[project_id] = max(scores.get(project_id, 0), weight)
                    if mf_id is not None:
                        matched_files.setdefault(project_id, set()).add(mf_id)
            changed = False
            if job.project_id is not None:
                project_id = job.project_id  # keep the existing link, maybe fill in the file
            else:
                candidates = [(score, pid) for pid, score in scores.items() if score >= AUTO_LINK_THRESHOLD]
                if candidates:
                    best = max(score for score, _ in candidates)
                    tied = [pid for score, pid in candidates if score == best]
                    if len(tied) > 1:
                        tied.sort(key=lambda pid: s.get(Project, pid).updated_at, reverse=True)
                    project_id = tied[0]
                else:
                    project = self._create_for_job(s, job, stem, index)
                    if project is None:
                        return False
                    project_id = project.id
                job.project_id = project_id
                job.link_source = "auto"
                changed = True
            version = self._pick_version(s, project_id, matched_files.get(project_id, set()), job.start_time)
            if version and version != job.project_file_id:
                job.project_file_id = version
                changed = True
            s.commit()
            return changed

    def _create_for_job(self, s: Session, job: Job, stem: str, index: dict) -> Project | None:
        if not self.ctx.settings.auto_projects:
            return None
        name = stem
        if is_generic_stem(name) and job.objects:
            name = object_stem(job.objects[0])  # e.g. "plate_1.gcode" holding "Benchy.stl"
        if is_generic_stem(name):
            return None
        key = normalize_key(name)
        project = self.find_by_key(s, key)
        if project is None:
            project = Project(name=pretty_name(name), auto_created=True, match_keys=[key])
            s.add(project)
            s.flush()
            log.info("created project %r for %s", project.name, job.filename)
        index.setdefault(key, []).append((project.id, None))
        return project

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
        """Try to file unlinked prints (oldest first, so auto-created projects are named after
        the first print of a model)."""
        with self.ctx.db.session() as s:
            index = self._project_index(s)
            with_project_files = select(ModelFile.project_id).where(ModelFile.role == "edited")
            job_ids = s.execute(select(Job.id).where(
                (Job.link_source.is_(None))
                | ((Job.link_source == "auto") & Job.project_file_id.is_(None) & Job.project_id.in_(with_project_files))
            ).order_by(Job.start_time.desc()).limit(limit)).scalars().all()
        linked = 0
        for job_id in reversed(job_ids):
            if self.auto_link_job(job_id, index):
                linked += 1
                self.ctx.parts.assign_job(job_id)
                self.ctx.bus.publish("job_updated", {"job_id": job_id})
        return linked


def stem_for(name: str) -> str:
    return display_stem(basename(name))
