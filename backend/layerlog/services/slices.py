"""Slices reported by the OrcaSlicer plugin, and linking them to the prints they produced.

The plugin sends, for every slice: the G-code's SHA-256 and output file name, plus the
project 3MF as last saved. The 3MF is stored once per distinct content (identical re-sends
are deduplicated by hash; changed content becomes the next version of the project file).

A print is matched to a slice by the archived G-code's hash first (exact), then by file
name (most recent slice with that name before the print started - Moonraker or other
post-processors may have modified the file). A link is refused when the 3MF's objects and
the print's objects have nothing in common, which catches a stale or wrong project file.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..models import Job, JobPart, Project, SliceRecord, StoredFile
from ..util import basename, display_stem, normalize_key, now
from .parts import part_key

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

NAME_MATCH_DAYS = 30
CLOCK_SLACK = 300  # seconds: the slicing PC's clock vs. the printer's
DUPLICATE_WINDOW = 600  # export + upload can report the same slice twice


def objects_overlap(slice_objects: list[str] | None, job_objects: list[str] | None) -> bool:
    a = {part_key(o) for o in slice_objects or []} - {""}
    b = {part_key(o) for o in job_objects or []} - {""}
    return not a or not b or bool(a & b)


class SliceService:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx

    # -- receiving slices ---------------------------------------------------------------------

    def ingest(self, meta: dict[str, Any], project_file: Path | None, project_filename: str | None) -> dict[str, Any]:
        sha = (meta.get("gcode_sha256") or "").lower() or None
        output_name = basename(str(meta["output_name"]))
        sliced_at = float(meta.get("sliced_at") or now())
        with self.ctx.db.session() as s:
            record = None
            if sha:
                record = s.execute(select(SliceRecord).where(
                    SliceRecord.gcode_sha256 == sha, SliceRecord.output_name == output_name,
                    SliceRecord.sliced_at >= sliced_at - DUPLICATE_WINDOW,
                    SliceRecord.sliced_at <= sliced_at + DUPLICATE_WINDOW)).scalars().first()
            if record is None:
                record = SliceRecord(gcode_sha256=sha, output_name=output_name, sliced_at=sliced_at)
                s.add(record)
            record.host = meta.get("host") or record.host
            record.slicer_version = meta.get("slicer_version") or record.slicer_version
            record.project_path = meta.get("project_path") or record.project_path
            record.project_dirty = bool(meta.get("project_dirty"))
            if project_file is not None:
                name = meta.get("project_name") or display_stem(project_filename or output_name)
                project = self._project_for(s, display_stem(name))
                filename = basename(project_filename or f"{display_stem(name)}.3mf")
                mf = self.ctx.projects.add_model_file(
                    s, project, project_file, name=filename, role="edited", source="orca",
                    source_path=meta.get("project_path"), source_mtime=meta.get("project_saved_at"), move=True)
                record.project_name = project.name
                record.project_id = project.id
                record.model_file_id = mf.id
                record.objects = list((mf.info or {}).get("objects") or [])
                record.status = "waiting"
                record.note = None
            elif record.model_file_id is None:
                record.status = "no_project"
                record.note = "The project wasn't saved, so no 3MF was attached."
            s.commit()
            record_id = record.id
        linked = self.link_candidates(record_id)
        with self.ctx.db.session() as s:
            record = s.get(SliceRecord, record_id)
            result = self.to_json(s, record)
        result["linked_now"] = linked
        self.ctx.bus.publish("projects_changed", {"project_id": result["project_id"]})
        return result

    def _project_for(self, s: Session, name: str) -> Project:
        key = normalize_key(name) or name.lower()
        project = self.ctx.projects.find_by_key(s, key)
        if project is not None and project.auto_created:
            # the project file's name is one you chose: it beats a name guessed from G-code
            self.ctx.projects.rename(project, name)
            project.auto_created = False
        if project is None:
            project = Project(name=name, match_keys=[key])
            s.add(project)
            s.flush()
        return project

    # -- linking prints ------------------------------------------------------------------------

    def _find_slice(self, s: Session, job: Job) -> tuple[SliceRecord | None, str | None]:
        name = basename(job.filename)
        if job.gcode_file_id:
            blob = s.get(StoredFile, job.gcode_file_id)
            if blob is not None:
                same = s.execute(select(SliceRecord).where(SliceRecord.gcode_sha256 == blob.sha256)).scalars().all()
                if same:
                    # identical G-code can be exported under several names (a reprint, a renamed
                    # copy): prefer the slice with this file name, then the latest one made before
                    # the print started, then the earliest one after it
                    def rank(r: SliceRecord) -> tuple[bool, bool, float]:
                        before = r.sliced_at <= job.start_time + CLOCK_SLACK
                        return r.output_name == name, before, r.sliced_at if before else -r.sliced_at
                    return max(same, key=rank), "hash"
        record = s.execute(select(SliceRecord).where(
            SliceRecord.output_name == name,
            SliceRecord.sliced_at <= job.start_time + CLOCK_SLACK,
            SliceRecord.sliced_at >= job.start_time - NAME_MATCH_DAYS * 86400,
        ).order_by(SliceRecord.sliced_at.desc())).scalars().first()
        return (record, "name") if record is not None else (None, None)

    def link_for_job(self, job_id: int) -> bool:
        """Link a print to the slice it came from. Returns True if its project link changed."""
        with self.ctx.db.session() as s:
            job = s.get(Job, job_id)
            if job is None or job.link_source == "manual":
                return False
            record, match = self._find_slice(s, job)
            if record is None:
                return False
            if record.model_file_id is None or record.project_id is None:
                job.slice_id, job.slice_match = record.id, match
                s.commit()
                return False
            if not objects_overlap(record.objects, job.objects):
                record.status = "mismatch"
                record.note = f"Print “{display_stem(job.filename)}” has none of this project's objects."
                s.commit()
                return False
            changed = job.project_id != record.project_id or job.project_file_id != record.model_file_id
            if job.project_id != record.project_id:
                s.execute(delete(JobPart).where(JobPart.job_id == job.id))
                job.parts_locked = False
            job.slice_id, job.slice_match = record.id, match
            job.project_id = record.project_id
            job.project_file_id = record.model_file_id
            job.link_source = "slicer"
            record.status = "linked"
            record.note = None
            s.flush()
            self.ctx.parts.assign(s, job)
            s.commit()
        if changed:
            self.ctx.bus.publish("job_updated", {"job_id": job_id})
        return changed

    def link_candidates(self, record_id: int) -> int:
        """After a slice arrives, link prints that already started from it."""
        with self.ctx.db.session() as s:
            record = s.get(SliceRecord, record_id)
            if record is None:
                return 0
            ids: set[int] = set()
            if record.gcode_sha256:
                ids |= set(s.execute(select(Job.id).join(StoredFile, StoredFile.id == Job.gcode_file_id)
                                     .where(StoredFile.sha256 == record.gcode_sha256)).scalars())
            for job_id, filename in s.execute(select(Job.id, Job.filename).where(
                    Job.start_time >= record.sliced_at - CLOCK_SLACK,
                    Job.start_time <= record.sliced_at + NAME_MATCH_DAYS * 86400)).all():
                if basename(filename) == record.output_name:
                    ids.add(job_id)
        return sum(1 for job_id in sorted(ids) if self.link_for_job(job_id))

    # -- presentation ----------------------------------------------------------------------------

    @staticmethod
    def to_json(s: Session, record: SliceRecord) -> dict[str, Any]:
        jobs = s.execute(select(Job.id).where(Job.slice_id == record.id).order_by(Job.start_time)).scalars().all()
        mf = record.model_file
        return {
            "id": record.id,
            "sliced_at": record.sliced_at,
            "received_at": record.received_at,
            "output_name": record.output_name,
            "gcode_sha256": record.gcode_sha256,
            "host": record.host,
            "slicer_version": record.slicer_version,
            "project_id": record.project_id,
            "project_name": record.project_name,
            "project_path": record.project_path,
            "project_dirty": record.project_dirty,
            "project_file": {"id": mf.id, "name": mf.name, "version": mf.version} if mf else None,
            "objects": record.objects or [],
            "status": record.status,
            "note": record.note,
            "job_ids": list(jobs),
        }
