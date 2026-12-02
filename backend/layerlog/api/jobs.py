from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, exists, func, or_, select, true
from sqlalchemy.orm import Session, joinedload, selectinload

from ..context import AppContext
from ..models import Attachment, Category, Job, JobFilament, JobPart, JobSettings, ModelFile, Project, SliceRecord
from ..parsers.settings import GROUP_ORDER, SUMMARY_FIELDS, summarize
from ..services.jobs import FAILED_STATUSES
from ..services.lineage import job_lineage
from ..util import clean_setting, normalize_color
from .deps import get_ctx, get_session, not_found
from .filters import hide_clause
from .library import Tree, tag_filter
from .serialize import attachment_json, filament_json, job_brief, job_detail

router = APIRouter(tags=["jobs"])

RESULTS = ("success", "failed", "cancelled", "printing")
_KEY_GROUPS = {key: group for group, _label, keys, _unit in SUMMARY_FIELDS for key in keys}


def _result_clause(result: str):
    if result == "success":
        return or_(Job.outcome == "success", (Job.status == "completed") & Job.outcome.is_(None))
    if result == "failed":
        return or_(Job.outcome == "failed", Job.status.in_(FAILED_STATUSES) & Job.outcome.is_(None))
    if result == "cancelled":
        return (Job.status == "cancelled") & Job.outcome.is_(None)
    if result == "printing":
        return Job.status == "in_progress"
    raise HTTPException(400, f"unknown result filter {result}")


def _load_job(s: Session, job_id: int) -> Job:
    job = s.execute(select(Job).where(Job.id == job_id).options(
        selectinload(Job.filaments), selectinload(Job.attachments).joinedload(Attachment.file),
        joinedload(Job.printer), joinedload(Job.project), joinedload(Job.project_file).joinedload(ModelFile.file),
        joinedload(Job.gcode_file),
    )).unique().scalar_one_or_none()
    if job is None:
        raise not_found("Job not found")
    return job


def _detail(s: Session, ctx: AppContext, job: Job) -> dict:
    settings = s.get(JobSettings, job.id)
    conn = ctx.printers.get(job.printer_id)
    data = job_detail(job, summarize(settings.config) if settings else [], settings is not None,
                      bool(conn and conn.connection == "online"))
    effective = data["effective_category_id"]
    data["category"] = {"id": effective, "path": Tree(s).path(effective)} if effective else None
    data["category_source"] = "print" if job.category_id else ("model" if effective else None)
    record = s.get(SliceRecord, job.slice_id) if job.slice_id else None
    data["slice"] = {"id": record.id, "sliced_at": record.sliced_at, "match": job.slice_match,
                     "project_dirty": record.project_dirty, "project_path": record.project_path,
                     "slicer_version": record.slicer_version} if record else None
    return data


@router.get("/jobs")
def list_jobs(
    s: Session = Depends(get_session),
    printer_id: int | None = None,
    project_id: int | None = None,
    result: str | None = Query(None, description="comma separated: success,failed,cancelled,printing"),
    hide: str | None = Query(None, description="comma separated results to leave out: failed,cancelled"),
    q: str | None = None,
    tag: str | None = None,
    category: str | None = Query(None, description="category id (includes sub-categories) or 'none'"),
    material: str | None = None,
    since: float | None = None,
    until: float | None = None,
    min_rating: int | None = None,
    has_timelapse: bool | None = None,
    sort: str = "newest",
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    stmt = select(Job)
    if printer_id is not None:
        stmt = stmt.where(Job.printer_id == printer_id)
    if project_id is not None:
        stmt = stmt.where(Job.project_id == project_id)
    if result:
        stmt = stmt.where(or_(*[_result_clause(r.strip()) for r in result.split(",") if r.strip()]))
    hidden = hide_clause(hide)
    if hidden is not None:
        stmt = stmt.where(hidden)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Job.filename.ilike(like), Job.title.ilike(like), Job.notes.ilike(like),
                              Job.project.has(Project.name.ilike(like))))
    if tag:
        stmt = stmt.where(tag_filter(tag))
    if category == "none":
        stmt = stmt.where(Job.category_id.is_(None),
                          or_(Job.project_id.is_(None), Job.project.has(Project.category_id.is_(None))))
    elif category:
        try:
            ids = Tree(s).subtree(int(category))
        except ValueError:
            raise HTTPException(400, "category must be an id or 'none'") from None
        stmt = stmt.where(or_(Job.category_id.in_(ids),
                              Job.category_id.is_(None) & Job.project.has(Project.category_id.in_(ids))))
    if material:
        stmt = stmt.where(exists(select(1).where(JobFilament.job_id == Job.id,
                                                 func.lower(JobFilament.material) == material.lower())))
    if since is not None:
        stmt = stmt.where(Job.start_time >= since)
    if until is not None:
        stmt = stmt.where(Job.start_time < until)
    if min_rating:
        stmt = stmt.where(Job.rating >= min_rating)
    if has_timelapse is not None:
        stmt = stmt.where((Job.timelapse_state == "found") if has_timelapse else (Job.timelapse_state != "found"))
    total = s.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    order = {
        "newest": [Job.start_time.desc()],
        "oldest": [Job.start_time.asc()],
        "longest": [Job.print_duration.desc().nulls_last()],
        "rating": [Job.rating.desc().nulls_last(), Job.start_time.desc()],
    }.get(sort, [Job.start_time.desc()])
    jobs = s.execute(stmt.options(selectinload(Job.filaments), joinedload(Job.printer), joinedload(Job.project))
                     .order_by(*order).limit(limit).offset(offset)).unique().scalars().all()
    return {"total": total, "items": [job_brief(j) for j in jobs]}


@router.get("/jobs/facets")
def job_facets(s: Session = Depends(get_session)):
    tag_counts: dict[str, int] = {}
    for model in (Job, Project):
        values = func.json_each(model.tags).table_valued("value")
        for value, count in s.execute(select(values.c.value, func.count()).select_from(model).join(values, true())
                                      .group_by(values.c.value)).all():
            tag_counts[value] = tag_counts.get(value, 0) + count
    tag_rows = sorted(tag_counts.items(), key=lambda kv: -kv[1])
    materials = s.execute(select(JobFilament.material, func.count(func.distinct(JobFilament.job_id)))
                          .where(JobFilament.material.is_not(None)).group_by(func.upper(JobFilament.material))
                          .order_by(func.count().desc())).all()
    reasons = s.execute(select(Job.failure_reason, func.count()).where(Job.failure_reason.is_not(None))
                        .group_by(Job.failure_reason).order_by(func.count().desc())).all()
    return {
        "tags": [{"value": t, "count": c} for t, c in tag_rows],
        "materials": [{"value": m, "count": c} for m, c in materials],
        "failure_reasons": [{"value": r, "count": c} for r, c in reasons],
    }


@router.get("/jobs/{job_id}")
def get_job(job_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    return _detail(s, ctx, _load_job(s, job_id))


class JobPatch(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    notes: str | None = None
    rating: int | None = Field(default=None, ge=0, le=5)
    tags: list[str] | None = None
    outcome: str | None = None
    failure_reason: str | None = Field(default=None, max_length=200)
    project_id: int | None = None
    project_file_id: int | None = None
    category_id: int | None = None  # null = use the model's category


@router.patch("/jobs/{job_id}")
def update_job(job_id: int, body: JobPatch, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    job = _load_job(s, job_id)
    changes = body.model_dump(exclude_unset=True)
    if "outcome" in changes and changes["outcome"] not in (None, "success", "failed"):
        raise HTTPException(400, "outcome must be success, failed or null")
    if "rating" in changes and changes["rating"] == 0:
        changes["rating"] = None
    if "tags" in changes:
        changes["tags"] = sorted({t.strip() for t in changes["tags"] or [] if t.strip()})
    for key in ("title", "notes", "failure_reason"):
        if key in changes and isinstance(changes[key], str):
            changes[key] = changes[key].strip() or None
    if "project_id" in changes:
        pid = changes["project_id"]
        if pid is not None and s.get(Project, pid) is None:
            raise HTTPException(400, "unknown project")
        job.link_source = "manual"
        if pid != job.project_id and "project_file_id" not in changes:
            changes["project_file_id"] = None
    if changes.get("project_file_id") is not None:
        mf = s.get(ModelFile, changes["project_file_id"])
        target_project = changes.get("project_id", job.project_id)
        if mf is None or mf.project_id != target_project:
            raise HTTPException(400, "model file doesn't belong to the job's project")
        job.link_source = "manual"
    if changes.get("category_id") is not None:
        if s.get(Category, changes["category_id"]) is None:
            raise HTTPException(400, "unknown category")
        project = s.get(Project, changes.get("project_id", job.project_id)) if changes.get("project_id", job.project_id) else None
        if project is not None and project.category_id == changes["category_id"]:
            changes["category_id"] = None  # same as the model's: just inherit it
    for key, value in changes.items():
        setattr(job, key, value)
    if "project_id" in changes:
        # parts belong to a project: start over with detection in the new one
        s.execute(delete(JobPart).where(JobPart.job_id == job.id))
        job.parts_locked = False
        s.flush()
        ctx.parts.assign(s, job)
    s.commit()
    ctx.bus.publish("job_updated", {"job_id": job_id})
    s.expire_all()
    return _detail(s, ctx, _load_job(s, job_id))


@router.delete("/jobs/{job_id}", status_code=204)
def delete_job(job_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    if s.get(Job, job_id) is None:
        raise not_found("Job not found")
    s.close()
    ctx.jobs.delete_jobs([job_id])


@router.get("/jobs/{job_id}/lineage")
def get_job_lineage(job_id: int, s: Session = Depends(get_session)):
    """Where this print sits in its model's history, and what changed since the previous print."""
    try:
        data = job_lineage(s, job_id)
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    for key in ("previous", "next"):
        if data.get(key) is not None:
            data[key] = job_brief(data[key])
    return data


@router.get("/jobs/{job_id}/settings")
def job_settings(job_id: int, s: Session = Depends(get_session)):
    settings = s.get(JobSettings, job_id)
    if settings is None:
        raise not_found("No slicer settings recorded for this job")
    return {"config": settings.config, "header": settings.header or {}}


@router.post("/jobs/{job_id}/refresh")
async def refresh_job(job_id: int, ctx: AppContext = Depends(get_ctx)):
    try:
        await ctx.jobs.refresh(job_id)
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


@router.post("/jobs/{job_id}/reparse")
async def reparse_job(job_id: int, ctx: AppContext = Depends(get_ctx)):
    ok = await asyncio.to_thread(ctx.jobs.reparse, job_id)
    if not ok:
        raise HTTPException(409, "No archived G-code to parse")
    ctx.bus.publish("job_updated", {"job_id": job_id})
    return {"ok": True}


class ReprintIn(BaseModel):
    printer_id: int | None = None
    start: bool = False


@router.post("/jobs/{job_id}/reprint")
async def reprint_job(job_id: int, body: ReprintIn, ctx: AppContext = Depends(get_ctx)):
    try:
        return await ctx.jobs.reprint(job_id, body.printer_id, body.start)
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:  # upload failures etc.
        raise HTTPException(502, str(exc)) from exc


# -- attachments ------------------------------------------------------------------------

@router.post("/jobs/{job_id}/attachments", status_code=201)
def upload_attachments(job_id: int, files: list[UploadFile] = File(...), kind: str = Form("photo"),
                       s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    if s.get(Job, job_id) is None:
        raise not_found("Job not found")
    if kind not in ("photo", "timelapse", "other"):
        kind = "other"
    created = []
    for upload in files:
        name = Path(upload.filename or "upload").name
        tmp = ctx.store.temp_path(Path(name).suffix)
        with open(tmp, "wb") as fh:
            while chunk := upload.file.read(1024 * 1024):
                fh.write(chunk)
        blob = ctx.store.ingest_path(s, tmp, name=name, compress=False, move=True)
        att = Attachment(job_id=job_id, file_id=blob.id, kind=kind, name=name)
        s.add(att)
        s.flush()
        created.append(att)
    s.commit()
    ctx.bus.publish("job_updated", {"job_id": job_id})
    return [attachment_json(a) for a in created]


@router.delete("/attachments/{attachment_id}", status_code=204)
def delete_attachment(attachment_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    att = s.get(Attachment, attachment_id)
    if att is None:
        raise not_found("Attachment not found")
    job_id = att.job_id
    s.delete(att)
    s.commit()
    ctx.store.collect_garbage(s)
    ctx.bus.publish("job_updated", {"job_id": job_id})


# -- filaments ----------------------------------------------------------------------------

class FilamentIn(BaseModel):
    material: str | None = Field(default=None, max_length=50)
    name: str | None = Field(default=None, max_length=200)
    vendor: str | None = Field(default=None, max_length=100)
    color_hex: str | None = None
    spool_id: int | None = None
    used_g: float | None = Field(default=None, ge=0)
    cost_per_kg: float | None = Field(default=None, ge=0)


def _apply_filament(f: JobFilament, data: dict) -> None:
    for key, value in data.items():
        if key == "color_hex":
            value = normalize_color(value)
        elif isinstance(value, str):
            value = value.strip() or None
        setattr(f, key, value)
    f.source = "manual" if f.source == "slicer" else f.source


@router.post("/jobs/{job_id}/filaments", status_code=201)
def add_filament(job_id: int, body: FilamentIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    job = _load_job(s, job_id)
    f = JobFilament(slot=max((x.slot for x in job.filaments), default=-1) + 1, source="manual")
    _apply_filament(f, body.model_dump(exclude_unset=True))
    f.source = "manual"
    job.filaments.append(f)
    s.commit()
    ctx.bus.publish("job_updated", {"job_id": job_id})
    return filament_json(f)


@router.patch("/filaments/{filament_id}")
def update_filament(filament_id: int, body: FilamentIn, s: Session = Depends(get_session),
                    ctx: AppContext = Depends(get_ctx)):
    f = s.get(JobFilament, filament_id)
    if f is None:
        raise not_found("Filament not found")
    _apply_filament(f, body.model_dump(exclude_unset=True))
    s.commit()
    ctx.bus.publish("job_updated", {"job_id": f.job_id})
    return filament_json(f)


@router.delete("/filaments/{filament_id}", status_code=204)
def delete_filament(filament_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    f = s.get(JobFilament, filament_id)
    if f is None:
        raise not_found("Filament not found")
    job_id = f.job_id
    s.delete(f)
    s.commit()
    ctx.bus.publish("job_updated", {"job_id": job_id})


# -- settings comparison -----------------------------------------------------------------------

@router.get("/compare")
def compare_jobs(a: int, b: int, s: Session = Depends(get_session)):
    job_a, job_b = _load_job(s, a), _load_job(s, b)
    set_a, set_b = s.get(JobSettings, a), s.get(JobSettings, b)
    cfg_a = set_a.config if set_a else {}
    cfg_b = set_b.config if set_b else {}
    rows = []
    for key in sorted(set(cfg_a) | set(cfg_b)):
        va, vb = cfg_a.get(key), cfg_b.get(key)
        rows.append({
            "key": key,
            "group": _KEY_GROUPS.get(key, "Other"),
            "a": clean_setting(va) if va is not None else None,
            "b": clean_setting(vb) if vb is not None else None,
            "changed": va != vb,
        })
    order = {g: i for i, g in enumerate(GROUP_ORDER + ["Other"])}
    rows.sort(key=lambda r: (order.get(r["group"], 99), r["key"]))
    return {
        "a": job_brief(job_a),
        "b": job_brief(job_b),
        "has_settings": {"a": set_a is not None, "b": set_b is not None},
        "changed_count": sum(1 for r in rows if r["changed"]),
        "rows": rows,
    }
