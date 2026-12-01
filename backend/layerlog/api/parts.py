"""Parts checklist for multi-part models."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..context import AppContext
from ..models import Job, JobPart, Part, Project
from ..services.parts import part_key
from .deps import get_ctx, get_session, not_found

router = APIRouter(tags=["parts"])


class PartIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    quantity: int = Field(default=1, ge=1, le=999)
    group: str | None = Field(default=None, max_length=200)
    color: str | None = Field(default=None, max_length=50)
    file_name: str | None = Field(default=None, max_length=500)
    notes: str | None = None


class PartPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=300)
    quantity: int | None = Field(default=None, ge=1, le=999)
    group: str | None = Field(default=None, max_length=200)
    color: str | None = Field(default=None, max_length=50)
    file_name: str | None = Field(default=None, max_length=500)
    notes: str | None = None
    done: bool | None = None
    extra_count: int | None = Field(default=None, ge=0, le=9999)


class GenerateIn(BaseModel):
    source: str = Field(pattern="^(files|objects)$")


class JobPartIn(BaseModel):
    part_id: int
    quantity: int = Field(ge=0, le=999)


class JobPartsIn(BaseModel):
    items: list[JobPartIn] = []
    reset: bool = False  # back to automatic detection


def _project(s: Session, project_id: int) -> Project:
    project = s.get(Project, project_id)
    if project is None:
        raise not_found("Project not found")
    return project


def _parts_response(s: Session, ctx: AppContext, project_id: int) -> dict:
    data = ctx.parts.progress(s, project_id)
    suggestions = ctx.parts.suggestions(s, project_id)
    data["suggestions"] = {"files": len(suggestions["files"]), "objects": len(suggestions["objects"])}
    return data


@router.get("/projects/{project_id}/parts")
def list_parts(project_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    _project(s, project_id)
    return _parts_response(s, ctx, project_id)


@router.get("/projects/{project_id}/parts/suggestions")
def part_suggestions(project_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    _project(s, project_id)
    return ctx.parts.suggestions(s, project_id)


@router.post("/projects/{project_id}/parts", status_code=201)
def add_part(project_id: int, body: PartIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    _project(s, project_id)
    order = s.execute(select(func.max(Part.sort_order)).where(Part.project_id == project_id)).scalar() or 0
    keys = [k for k in {part_key(body.name), part_key(body.file_name or "")} if k]
    s.add(Part(project_id=project_id, name=body.name.strip(), quantity=body.quantity, group=body.group or None,
               color=body.color or None, file_name=body.file_name or None, notes=body.notes, match_keys=keys,
               sort_order=order + 1))
    s.flush()
    ctx.parts.reassign_project(s, project_id)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": project_id})
    return _parts_response(s, ctx, project_id)


@router.post("/projects/{project_id}/parts/generate")
def generate_parts(project_id: int, body: GenerateIn, s: Session = Depends(get_session),
                   ctx: AppContext = Depends(get_ctx)):
    _project(s, project_id)
    created = ctx.parts.generate(s, project_id, body.source)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": project_id})
    return {"created": created, **_parts_response(s, ctx, project_id)}


@router.patch("/parts/{part_id}")
def update_part(part_id: int, body: PartPatch, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    part = s.get(Part, part_id)
    if part is None:
        raise not_found("Part not found")
    changes = body.model_dump(exclude_unset=True)
    for key, value in changes.items():
        if isinstance(value, str):
            value = value.strip() or None
        if key == "name" and value is None:
            continue
        setattr(part, key, value)
    if "file_name" in changes and part.file_name:
        part.match_keys = sorted(set(part.match_keys or []) | {part_key(part.file_name)})
    s.flush()
    ctx.parts.reassign_project(s, part.project_id)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": part.project_id})
    return _parts_response(s, ctx, part.project_id)


@router.delete("/parts/{part_id}")
def delete_part(part_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    part = s.get(Part, part_id)
    if part is None:
        raise not_found("Part not found")
    project_id = part.project_id
    s.delete(part)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": project_id})
    return _parts_response(s, ctx, project_id)


@router.get("/jobs/{job_id}/parts")
def job_parts(job_id: int, s: Session = Depends(get_session)):
    job = s.get(Job, job_id)
    if job is None:
        raise not_found("Job not found")
    available = list(s.execute(select(Part).where(Part.project_id == job.project_id)
                               .order_by(Part.group, Part.sort_order, Part.name)).scalars()) if job.project_id else []
    links = {link.part_id: link for link in s.execute(select(JobPart).where(JobPart.job_id == job_id)).scalars()}
    return {
        "locked": job.parts_locked,
        "items": [{"part_id": p.id, "name": p.name, "group": p.group, "color": p.color, "needed": p.quantity,
                   "quantity": links[p.id].quantity, "source": links[p.id].source}
                  for p in available if p.id in links],
        "available": [{"id": p.id, "name": p.name, "group": p.group} for p in available],
    }


@router.put("/jobs/{job_id}/parts")
def set_job_parts(job_id: int, body: JobPartsIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    """Set which parts a print produced (locks out auto-detection), or ``reset`` to auto."""
    job = s.get(Job, job_id)
    if job is None:
        raise not_found("Job not found")
    s.execute(delete(JobPart).where(JobPart.job_id == job_id))
    if body.reset:
        job.parts_locked = False
        s.flush()
        ctx.parts.assign(s, job)
    else:
        valid = set(s.execute(select(Part.id).where(Part.project_id == job.project_id)).scalars()) if job.project_id else set()
        for item in body.items:
            if item.part_id not in valid:
                raise HTTPException(400, "part doesn't belong to this print's project")
            if item.quantity > 0:
                s.add(JobPart(job_id=job_id, part_id=item.part_id, quantity=item.quantity, source="manual"))
        job.parts_locked = True
    s.commit()
    ctx.bus.publish("job_updated", {"job_id": job_id})
    if job.project_id:
        ctx.bus.publish("projects_changed", {"project_id": job.project_id})
    return job_parts(job_id, s)


@router.get("/builds")
def builds_in_progress(s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    """Multi-part projects that still have parts left to print (for the dashboard)."""
    project_ids = list(s.execute(select(Part.project_id).distinct()).scalars())
    summary = ctx.parts.summary(s, project_ids)
    last = dict(s.execute(select(Job.project_id, func.max(Job.start_time)).where(Job.project_id.in_(project_ids))
                          .group_by(Job.project_id)).all())
    out = []
    for project in s.execute(select(Project).where(Project.id.in_(project_ids))).scalars():
        entry = summary.get(project.id, {"parts_total": 0, "parts_done": 0})
        if entry["parts_total"] and entry["parts_done"] < entry["parts_total"]:
            out.append({"id": project.id, "name": project.name, **entry, "last_printed": last.get(project.id)})
    out.sort(key=lambda b: -(b["last_printed"] or 0))
    return out
