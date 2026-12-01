"""JSON shapes returned by the API."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..models import Attachment, Job, JobFilament, ModelFile, Printer, Project, StoredFile
from ..services.jobs import FAILED_STATUSES
from ..util import display_stem


def file_url(file_id: int | None) -> str | None:
    return f"/api/files/{file_id}" if file_id else None


def effective_outcome(job: Job) -> str:
    if job.outcome in ("success", "failed"):
        return job.outcome
    if job.status == "in_progress":
        return "printing"
    if job.status == "completed":
        return "success"
    if job.status == "cancelled":
        return "cancelled"
    if job.status in FAILED_STATUSES:
        return "failed"
    return job.status


def filament_json(f: JobFilament) -> dict[str, Any]:
    return {
        "id": f.id,
        "slot": f.slot,
        "source": f.source,
        "material": f.material,
        "name": f.name,
        "vendor": f.vendor,
        "color_hex": f.color_hex,
        "spool_id": f.spool_id,
        "spool": f.spool,
        "density": f.density,
        "diameter": f.diameter,
        "cost_per_kg": f.cost_per_kg,
        "estimated_mm": f.estimated_mm,
        "estimated_g": f.estimated_g,
        "used_mm": f.used_mm,
        "used_g": f.used_g,
        "cost": f.cost,
    }


def job_brief(job: Job) -> dict[str, Any]:
    grams = [f.used_g if f.used_g is not None else f.estimated_g for f in job.filaments]
    costs = [f.cost for f in job.filaments if f.cost is not None]
    return {
        "id": job.id,
        "title": job.title or display_stem(job.filename),
        "custom_title": job.title,
        "filename": job.filename,
        "status": job.status,
        "outcome": job.outcome,
        "result": effective_outcome(job),
        "printer_id": job.printer_id,
        "printer_name": job.printer.name if job.printer else None,
        "start_time": job.start_time,
        "end_time": job.end_time,
        "print_duration": job.print_duration,
        "total_duration": job.total_duration,
        "estimated_time": job.estimated_time,
        "thumbnail_url": file_url(job.thumbnail_file_id),
        "filaments": [
            {"material": f.material, "color_hex": f.color_hex, "name": f.name, "vendor": f.vendor}
            for f in job.filaments
        ],
        "filament_g": round(sum(g for g in grams if g), 2) if any(grams) else None,
        "cost": round(sum(costs), 2) if costs else None,
        "rating": job.rating,
        "tags": job.tags or [],
        "project_id": job.project_id,
        "project_name": job.project.name if job.project else None,
        "category_id": job.category_id,
        "effective_category_id": job.category_id or (job.project.category_id if job.project else None),
        "timelapse_state": job.timelapse_state,
        "archive_state": job.archive_state,
        "layer_height": job.layer_height,
        "failure_reason": job.failure_reason,
    }


def blob_json(blob: StoredFile | None) -> dict[str, Any] | None:
    if blob is None:
        return None
    return {"id": blob.id, "size": blob.size, "mime": blob.mime, "url": file_url(blob.id), "sha256": blob.sha256}


def attachment_json(a: Attachment) -> dict[str, Any]:
    return {
        "id": a.id,
        "kind": a.kind,
        "name": a.name,
        "url": file_url(a.file_id),
        "mime": a.file.mime if a.file else None,
        "size": a.file.size if a.file else None,
        "remote_path": a.remote_path,
        "created_at": a.created_at,
    }


def model_file_json(mf: ModelFile) -> dict[str, Any]:
    ext = Path(mf.name).suffix.lower()
    return {
        "id": mf.id,
        "project_id": mf.project_id,
        "name": mf.name,
        "role": mf.role,
        "version": mf.version,
        "ext": ext,
        "source": mf.source,
        "source_path": mf.source_path,
        "source_mtime": mf.source_mtime,
        "size": mf.file.size if mf.file else None,
        "url": file_url(mf.file_id),
        "thumbnail_url": file_url(mf.thumbnail_file_id),
        "previewable": ext in (".stl", ".obj", ".3mf") and not mf.preview_error,
        "preview_error": mf.preview_error,
        "info": mf.info,
        "notes": mf.notes,
        "created_at": mf.created_at,
    }


def job_detail(job: Job, settings_summary: list[dict[str, Any]], has_settings: bool,
               printer_online: bool) -> dict[str, Any]:
    data = job_brief(job)
    data.update({
        "remote_job_id": job.remote_job_id,
        "notes": job.notes,
        "slicer": job.slicer,
        "slicer_version": job.slicer_version,
        "layer_height": job.layer_height,
        "first_layer_height": job.first_layer_height,
        "nozzle_diameter": job.nozzle_diameter,
        "object_height": job.object_height,
        "layer_count": job.layer_count,
        "first_layer_extruder_temp": job.first_layer_extruder_temp,
        "first_layer_bed_temp": job.first_layer_bed_temp,
        "filament_used_mm": job.filament_used_mm,
        "filament_estimated_mm": job.filament_estimated_mm,
        "filament_estimated_g": job.filament_estimated_g,
        "profiles": {"print": job.print_profile, "filament": job.filament_profile, "printer": job.printer_profile},
        "objects": job.objects or [],
        "archive_error": job.archive_error,
        "gcode": blob_json(job.gcode_file),
        "filaments": [filament_json(f) for f in job.filaments],
        "attachments": [attachment_json(a) for a in job.attachments],
        "project": {"id": job.project.id, "name": job.project.name,
                    "category_id": job.project.category_id} if job.project else None,
        "project_file": model_file_json(job.project_file) if job.project_file else None,
        "link_source": job.link_source,
        "settings_summary": settings_summary,
        "has_settings": has_settings,
        "printer_online": printer_online,
        "spool_ids": job.spool_ids or [],
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    })
    return data


def printer_json(p: Printer, status: dict[str, Any], stats: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": p.id,
        "name": p.name,
        "url": p.url,
        "has_api_key": bool(p.api_key),
        "enabled": p.enabled,
        "archive_gcode": p.archive_gcode,
        "capture_timelapse": p.capture_timelapse,
        "snapshot_on_finish": p.snapshot_on_finish,
        "snapshot_url": p.snapshot_url,
        "import_history": p.import_history,
        "history_imported": p.history_imported,
        "info": p.info or {},
        "created_at": p.created_at,
        "status": status,
        "stats": stats or {},
    }


def project_brief(p: Project, job_count: int, last_printed: float | None, thumbnail_id: int | None,
                  revision_count: int = 0) -> dict[str, Any]:
    originals = sum(1 for f in p.files if f.role == "original")
    edited = sum(1 for f in p.files if f.role == "edited")
    return {
        "id": p.id,
        "name": p.name,
        "description": p.description,
        "source_url": p.source_url,
        "tags": p.tags or [],
        "file_count": len(p.files),
        "original_count": originals,
        "edited_count": edited,
        "job_count": job_count,
        "revision_count": revision_count,
        "auto_created": p.auto_created,
        "category_id": p.category_id,
        "last_printed": last_printed,
        "thumbnail_url": file_url(thumbnail_id),
        "created_at": p.created_at,
        "updated_at": p.updated_at,
    }
