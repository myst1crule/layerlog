from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import String, func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..context import AppContext
from ..models import Category, Job, ModelFile, Project, StoredFile
from ..services.lineage import project_history
from ..services.parts import PartService
from ..services.projects import ROLES
from ..util import MODEL_EXTENSIONS, display_stem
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
    category_id: int | None = None


class MergeIn(BaseModel):
    into: int


class ModelFilePatch(BaseModel):
    role: str | None = None
    notes: str | None = None


def _project_summaries(s: Session, projects: list[Project]) -> list[dict]:
    ids = [p.id for p in projects]
    parts = PartService.summary(s, ids)
    stats = {pid: (count, last, revisions) for pid, count, last, revisions in s.execute(
        select(Job.project_id, func.count(Job.id), func.max(Job.start_time),
               func.count(func.distinct(func.coalesce(Job.revision_key, func.cast(Job.id, String)))))
        .where(Job.project_id.in_(ids)).group_by(Job.project_id)).all()}
    latest_thumbs = dict(s.execute(
        select(Job.project_id, Job.thumbnail_file_id)
        .where(Job.project_id.in_(ids), Job.thumbnail_file_id.is_not(None))
        .order_by(Job.start_time.asc())).all())  # later rows win -> most recent print
    out = []
    for p in projects:
        thumb = next((f.thumbnail_file_id for f in reversed(p.files) if f.thumbnail_file_id), None)
        thumb = thumb or latest_thumbs.get(p.id)
        count, last, revisions = stats.get(p.id, (0, None, 0))
        brief = project_brief(p, count, last, thumb, revisions)
        brief.update(parts.get(p.id, {"parts_total": 0, "parts_done": 0}))
        out.append(brief)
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
    if changes.get("name") and changes["name"].strip() != project.name:
        ctx.projects.rename(project, changes.pop("name").strip())
    changes.pop("name", None)
    if changes.get("category_id") is not None and s.get(Category, changes["category_id"]) is None:
        raise HTTPException(400, "unknown category")
    for key, value in changes.items():
        setattr(project, key, value)
    s.commit()
    ctx.bus.publish("projects_changed", {"project_id": project_id})
    return get_project(project_id, s)


@router.get("/projects/{project_id}/history")
def get_project_history(project_id: int, s: Session = Depends(get_session)):
    """Prints of this project grouped into tracks and revisions, with what changed between them."""
    if s.get(Project, project_id) is None:
        raise not_found("Project not found")
    history = project_history(s, project_id)
    for track in history["tracks"]:
        for rev in track["revisions"]:
            rev["prints"] = [{**job_brief(p["job"]), "notes": p["job"].notes, "context": p["context"]}
                             for p in rev["prints"]]
            pf = rev.pop("project_file")
            rev["project_file"] = {"id": pf.id, "name": pf.name, "version": pf.version} if pf else None
    return history


@router.post("/projects/{project_id}/merge")
async def merge_project(project_id: int, body: MergeIn, ctx: AppContext = Depends(get_ctx)):
    """Move every print and file of this project into another one (``into``) and delete this one."""
    try:
        await asyncio.to_thread(ctx.projects.merge, project_id, body.into)
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await asyncio.to_thread(ctx.projects.relink_recent)
    ctx.duplicates.invalidate()
    ctx.bus.publish("projects_changed", {"project_id": body.into})
    return {"ok": True, "project_id": body.into}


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


def _object_list(ctx: AppContext, model_file_id: int) -> list[dict]:
    """Objects inside a 3MF (cached in the file's info; meshes are never stored separately)."""
    from ..parsers.mesh import list_objects

    with ctx.db.session() as s:
        mf = s.get(ModelFile, model_file_id)
        if mf is None:
            raise LookupError("model file not found")
        if not mf.name.lower().endswith(".3mf"):
            return []
        cached = (mf.info or {}).get("object_list")
        if cached is not None:
            return cached
        blob = s.get(StoredFile, mf.file_id)
        path, is_temp = ctx.store.materialize(blob)
        try:
            entries = [{"index": o.index, "name": o.name, "instances": o.instances, "triangles": o.triangles,
                        "size": list(o.size)} for o in list_objects(path)]
        except Exception as exc:  # malformed / unsupported: show the file without a tree
            entries = []
            mf.preview_error = mf.preview_error or str(exc)[:500]
        finally:
            if is_temp:
                path.unlink(missing_ok=True)
        mf.info = {**(mf.info or {}), "object_list": entries}
        s.commit()
        return entries


@router.get("/model-files/{model_file_id}/objects")
async def model_file_objects(model_file_id: int, ctx: AppContext = Depends(get_ctx)):
    try:
        return await asyncio.to_thread(_object_list, ctx, model_file_id)
    except LookupError as exc:
        raise not_found(str(exc)) from exc


@router.get("/model-files/{model_file_id}/objects/{index}/stl")
async def model_file_object_stl(model_file_id: int, index: int, download: bool = False,
                                ctx: AppContext = Depends(get_ctx)):
    """One object of a 3MF as an STL, generated on request from the stored 3MF."""
    from ..parsers.mesh import MeshError, object_to_stl

    with ctx.db.session() as s:
        mf = s.get(ModelFile, model_file_id)
        if mf is None:
            raise not_found("Model file not found")
        blob = s.get(StoredFile, mf.file_id)
        name = next((o["name"] for o in (mf.info or {}).get("object_list") or [] if o["index"] == index), None)
    src, is_temp = await asyncio.to_thread(ctx.store.materialize, blob)
    out = ctx.store.temp_path(".stl")
    try:
        await asyncio.to_thread(object_to_stl, src, index, out)
        data = out.read_bytes()
    except MeshError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        out.unlink(missing_ok=True)
        if is_temp:
            src.unlink(missing_ok=True)
    filename = f"{display_stem(name) if name else f'object-{index}'}.stl"
    disposition = "attachment" if download else "inline"
    return Response(data, media_type="model/stl", headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}", "X-Preview-Format": "stl"})


@router.get("/model-files/{model_file_id}/settings")
def model_settings(model_file_id: int, s: Session = Depends(get_session)):
    mf = s.get(ModelFile, model_file_id)
    if mf is None:
        raise not_found("Model file not found")
    return {"settings": mf.settings or {}}
