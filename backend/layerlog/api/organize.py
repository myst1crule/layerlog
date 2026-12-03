"""Auto-organize suggestions: list, accept, dismiss, and ask for more."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..context import AppContext
from ..models import Project, Suggestion
from ..services.organize import load_profiles
from .deps import get_ctx, get_session
from .library import Tree
from .serialize import file_url

router = APIRouter(prefix="/organize", tags=["organize"])


def suggestion_json(row: Suggestion, project: Project, tree: Tree, thumb: int | None) -> dict[str, Any]:
    return {
        "id": row.id,
        "project": {"id": project.id, "name": project.name, "category_id": project.category_id,
                    "thumbnail_url": file_url(thumb)},
        # set for a filed model: the suggestion is to move it from here
        "current": {"id": project.category_id, "path": tree.path(project.category_id)}
        if project.category_id in tree.cats else None,
        "source": row.source,
        "category": {"id": row.category_id, "path": tree.path(row.category_id)} if row.category_id in tree.cats else None,
        "new_folder": row.new_folder,
        "tags": row.tags or [],
        "confidence": row.confidence,
        "reason": row.reason,
        "similar": row.similar or [],
        "status": row.status,
        "created_at": row.created_at,
        "decided_at": row.decided_at,
    }


@router.get("/suggestions")
def list_suggestions(status: str = "pending", project_id: int | None = None, folder: int | None = None,
                     uncategorized: bool = False, s: Session = Depends(get_session)):
    """folder: suggested moves for the models in that folder; uncategorized: only new models."""
    query = select(Suggestion, Project).join(Project, Project.id == Suggestion.project_id)
    if project_id is not None:
        query = query.where(Suggestion.project_id == project_id)
    elif status != "all":
        query = query.where(Suggestion.status.in_(status.split(",")))
    if folder is not None:
        query = query.where(Project.category_id == folder)
    elif uncategorized:
        query = query.where(Project.category_id.is_(None))
    rows = s.execute(query.order_by(Suggestion.confidence.desc(), Suggestion.created_at.desc()).limit(500)).all()
    tree = Tree(s)
    profiles = load_profiles(s, [p.id for _, p in rows]) if rows else {}
    return [suggestion_json(row, project, tree, getattr(profiles.get(project.id), "thumbnail_file_id", None))
            for row, project in rows]


class AcceptIn(BaseModel):
    category_id: int | None = None


@router.post("/suggestions/{suggestion_id}/accept")
def accept(suggestion_id: int, body: AcceptIn | None = None, ctx: AppContext = Depends(get_ctx)):
    if not ctx.organizer.accept(suggestion_id, body.category_id if body else None):
        raise HTTPException(404, "No open suggestion with that id")
    return {"ok": True}


@router.post("/suggestions/{suggestion_id}/dismiss")
def dismiss(suggestion_id: int, ctx: AppContext = Depends(get_ctx)):
    if not ctx.organizer.dismiss(suggestion_id):
        raise HTTPException(404, "Suggestion not found")
    return {"ok": True}


class ManyIn(BaseModel):
    ids: list[int] = Field(max_length=1000)


@router.post("/suggestions/accept")
def accept_many(body: ManyIn, ctx: AppContext = Depends(get_ctx)):
    return {"accepted": sum(1 for i in body.ids if ctx.organizer.accept(i))}


class RunIn(BaseModel):
    project_ids: list[int] | None = Field(None, max_length=2000)  # default: every uncategorized model
    claude: Literal["yes", "no", "auto"] = "yes"


@router.post("/run", status_code=202)
async def run(body: RunIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    """Work out suggestions now (in the background). Models you already decided on are left alone."""
    if ctx.organizer.state["running"]:
        raise HTTPException(409, "Already working on suggestions")
    query = select(Project.id).where(Project.category_id.is_(None)) if body.project_ids is None else \
        select(Project.id).where(Project.id.in_(body.project_ids))
    decided = select(Suggestion.project_id).where(Suggestion.status.in_(("accepted", "dismissed")))
    ids = list(s.execute(query.where(Project.id.not_in(decided))).scalars())
    s.close()
    if ids:
        ctx.spawn(asyncio.to_thread(ctx.organizer.suggest, ids, body.claude), "organize-run")
    return {"queued": len(ids)}


@router.get("/duplicates")
async def duplicates(ctx: AppContext = Depends(get_ctx)):
    """Models you seem to have twice (same mesh, same thumbnail or near-identical names)."""
    pairs = await asyncio.to_thread(ctx.duplicates.find)
    return await asyncio.to_thread(ctx.duplicates.to_json, pairs)


class PairIn(BaseModel):
    a: int
    b: int


@router.post("/duplicates/dismiss")
def dismiss_duplicate(body: PairIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    if body.a == body.b or s.get(Project, body.a) is None or s.get(Project, body.b) is None:
        raise HTTPException(404, "Model not found")
    s.close()
    ctx.duplicates.dismiss(body.a, body.b)
    return {"ok": True}


@router.get("/status")
def status(s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    rows = s.execute(select(Project.category_id).join(Suggestion, Suggestion.project_id == Project.id)
                     .where(Suggestion.status == "pending")).scalars().all()
    tree = Tree(s)
    moves: dict[int, int] = {}
    for cid in rows:
        if cid is not None:
            moves[cid] = moves.get(cid, 0) + 1
    ready, why = ctx.organizer.claude.ready()
    # never wait for a duplicate scan here: the last result (None before the first one) and a
    # nudge to refresh it in the background
    duplicates = ctx.duplicates.cached_count()
    ctx.duplicates.refresh_soon()
    return {**ctx.organizer.state, "pending": len(rows), "pending_new": sum(1 for c in rows if c is None),
            "duplicates": duplicates,
            "moves": [{"folder": {"id": cid, "path": tree.path(cid)}, "count": n} for cid, n in sorted(moves.items())],
            "claude_ready": ready, "claude_unavailable": why}
