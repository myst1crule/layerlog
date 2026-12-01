from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..context import AppContext
from ..models import Job, ModelFile, Project
from ..services.projects import ROLES
from ..util import MODEL_EXTENSIONS
from .deps import get_ctx, get_session, not_found
from .files import blob_response
from .serialize import job_brief, model_file_json, project_brief

router = APIRouter(tags=["projects"])


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    source_url: str | None = Field(default=None, max_length=1000)
    tags: list[str] = []


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    source_url: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None


class ModelFilePatch(BaseModel):
    role: str | None = None
    notes: str | None = None


def _project_summaries(s: Session, projects: list[Project]) -> list[dict]:
    ids = [p.id for p in projects]
    stats = {pid: (count, last) for pid, count, last in s.execute(
        select(Job.project_id, func.count(Job.id), func.max(Job.start_time))
        .where(Job.project_id.in_(ids)).group_by(Job.project_id)).all()}
    latest_thumbs = dict(s.execute(
        select(Job.project_id, Job.thumbnail_file_id)
        .where(Job.project_id.in_(ids), Job.thumbnail_file_id.is_not(None))
        .order_by(Job.start_time.asc())).all())  # later rows win -> most recent print
    out = []
    for p in projects:
        thumb = next((f.thumbnail_file_id for f in reversed(p.files) if f.thumbnail_file_id), None)
        thumb = thumb or latest_thumbs.get(p.id)
        count, last = stats.get(p.id, (0, None))
        out.append(project_brief(p, count, last, thumb))
    return out


@router.get("/projects")
def list_projects(q: str | None = None, s: Session = Depends(get_session)):
    stmt = select(Project).options(selectinload(Project.files)).order_by(Project.updated_at.desc())
    if q:
        stmt = stmt.where(Project.name.ilike(f"%{q.strip()}%"))
    return _project_summaries(s, list(s.execute(stmt).scalars().all()))


@router.post("/projects", status_code=201)
def create_project(body: ProjectIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    project = Project(name=body.name.strip(), description=body.description, source_url=body.source_url,
                      tags=sorted({t.strip() for t in body.tags if t.strip()}))
    s.add(project)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": project.id})
    return _project_summaries(s, [project])[0]


def _load_project(s: Session, project_id: int) -> Project:
    project = s.execute(select(Project).where(Project.id == project_id).options(
        selectinload(Project.files).joinedload(ModelFile.file))).unique().scalar_one_or_none()
    if project is None:
        raise not_found("Project not found")
    return project


@router.get("/projects/{project_id}")
def get_project(project_id: int, s: Session = Depends(get_session)):
    project = _load_project(s, project_id)
    jobs = s.execute(select(Job).where(Job.project_id == project_id).options(
        selectinload(Job.filaments), joinedload(Job.printer), joinedload(Job.project))
        .order_by(Job.start_time.desc())).unique().scalars().all()
    data = _project_summaries(s, [project])[0]
    data["files"] = [model_file_json(f) for f in sorted(project.files, key=lambda f: (f.name.lower(), -f.version))]
    data["jobs"] = [job_brief(j) for j in jobs]
    return data


@router.patch("/projects/{project_id}")
def update_project(project_id: int, body: ProjectPatch, s: Session = Depends(get_session),
                   ctx: AppContext = Depends(get_ctx)):
    project = _load_project(s, project_id)
    changes = body.model_dump(exclude_unset=True)
    if "tags" in changes:
        changes["tags"] = sorted({t.strip() for t in changes["tags"] or [] if t.strip()})
    for key, value in changes.items():
        setattr(project, key, value)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": project_id})
    return get_project(project_id, s)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    project = _load_project(s, project_id)
    for job in s.execute(select(Job).where(Job.project_id == project_id)).scalars():
        job.project_id = None
        job.project_file_id = None
        job.link_source = "manual"  # don't immediately auto-link it back
    s.delete(project)
    s.commit()
    ctx.store.collect_garbage(s)
    ctx.bus.publish("projects_changed", {"project_id": project_id})


@router.post("/projects/{project_id}/files", status_code=201)
async def upload_model_files(project_id: int, files: list[UploadFile] = File(...), role: str = Form("original"),
                             ctx: AppContext = Depends(get_ctx)):
    if role not in ROLES:
        raise HTTPException(400, f"role must be one of {', '.join(ROLES)}")
    staged = []
    try:
        for upload in files:
            name = Path(upload.filename or "model").name
            if Path(name).suffix.lower() not in MODEL_EXTENSIONS:
                raise HTTPException(400, f"{name}: unsupported file type (use {', '.join(MODEL_EXTENSIONS)})")
            tmp = ctx.store.temp_path(Path(name).suffix)
            with open(tmp, "wb") as fh:
                while chunk := await upload.read(1024 * 1024):
                    fh.write(chunk)
            staged.append((name, tmp))

        def _store() -> list[dict]:
            with ctx.db.session() as s:
                project = s.get(Project, project_id)
                if project is None:
                    raise LookupError
                created = [ctx.projects.add_model_file(s, project, tmp, name=name, role=role, move=True)
                           for name, tmp in staged]
                s.commit()
                return [model_file_json(s.get(ModelFile, mf.id)) for mf in created]

        try:
            result = await asyncio.to_thread(_store)
        except LookupError:
            raise not_found("Project not found")
    finally:
        for _, tmp in staged:
            tmp.unlink(missing_ok=True)
    await asyncio.to_thread(ctx.projects.relink_recent)
    ctx.bus.publish("projects_changed", {"project_id": project_id})
    return result


@router.patch("/model-files/{model_file_id}")
def update_model_file(model_file_id: int, body: ModelFilePatch, s: Session = Depends(get_session),
                      ctx: AppContext = Depends(get_ctx)):
    mf = s.get(ModelFile, model_file_id)
    if mf is None:
        raise not_found("Model file not found")
    changes = body.model_dump(exclude_unset=True)
    if "role" in changes and changes["role"] not in ROLES:
        raise HTTPException(400, f"role must be one of {', '.join(ROLES)}")
    for key, value in changes.items():
        if value is not None or key == "notes":
            setattr(mf, key, value)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": mf.project_id})
    return model_file_json(mf)


@router.delete("/model-files/{model_file_id}", status_code=204)
def delete_model_file(model_file_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    mf = s.get(ModelFile, model_file_id)
    if mf is None:
        raise not_found("Model file not found")
    project_id = mf.project_id
    for job in s.execute(select(Job).where(Job.project_file_id == model_file_id)).scalars():
        job.project_file_id = None
    s.delete(mf)
    s.commit()
    ctx.store.collect_garbage(s)
    ctx.bus.publish("projects_changed", {"project_id": project_id})


@router.get("/model-files/{model_file_id}/preview")
async def model_preview(model_file_id: int, ctx: AppContext = Depends(get_ctx)):
    try:
        blob, fmt, error = await asyncio.to_thread(ctx.projects.preview, model_file_id)
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    if blob is None:
        return JSONResponse({"detail": error}, status_code=422)
    response = blob_response(ctx, blob, inline=True, name=f"preview.{fmt}")
    response.headers["X-Preview-Format"] = fmt or "stl"
    return response


@router.get("/model-files/{model_file_id}/settings")
def model_settings(model_file_id: int, s: Session = Depends(get_session)):
    mf = s.get(ModelFile, model_file_id)
    if mf is None:
        raise not_found("Model file not found")
    return {"settings": mf.settings or {}}
