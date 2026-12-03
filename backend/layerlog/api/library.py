"""Library: nested categories, tags, and a file-browser style listing of models and prints.

A print's *effective* category is its own ``category_id`` if set, otherwise its project's.
Putting a model (project) in a category therefore files all its prints - including future
reprints - in one go, while single prints can still be moved somewhere else.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..context import AppContext
from ..models import Category, Job, Project
from .deps import get_ctx, get_session, not_found
from .filters import hide_clause
from .serialize import file_url, job_brief

router = APIRouter(tags=["library"])

MAX_DEPTH = 8


# -- category tree helpers ------------------------------------------------------------------------

class Tree:
    def __init__(self, s: Session) -> None:
        self.cats: dict[int, Category] = {c.id: c for c in s.execute(select(Category)).scalars()}
        self.children: dict[int | None, list[int]] = defaultdict(list)
        for cat in sorted(self.cats.values(), key=lambda c: c.name.lower()):
            parent = cat.parent_id if cat.parent_id in self.cats else None
            self.children[parent].append(cat.id)

    def ancestors(self, cid: int | None) -> list[Category]:
        out: list[Category] = []
        seen: set[int] = set()
        while cid is not None and cid in self.cats and cid not in seen:
            seen.add(cid)
            out.append(self.cats[cid])
            cid = self.cats[cid].parent_id
        return list(reversed(out))

    def subtree(self, cid: int) -> set[int]:
        out, stack = set(), [cid]
        while stack:
            current = stack.pop()
            if current in out:
                continue
            out.add(current)
            stack.extend(self.children.get(current, []))
        return out

    def depth(self, cid: int | None) -> int:
        return len(self.ancestors(cid))

    def path(self, cid: int | None) -> list[dict[str, Any]]:
        return [{"id": c.id, "name": c.name} for c in self.ancestors(cid)]


class Index:
    """Light per-request snapshot of which prints/models live in which category."""

    def __init__(self, s: Session, tree: Tree) -> None:
        self.tree = tree
        self.project_cat: dict[int, int | None] = dict(s.execute(select(Project.id, Project.category_id)).all())
        self.jobs = s.execute(select(Job.id, Job.category_id, Job.project_id, Job.start_time,
                                     Job.thumbnail_file_id)).all()
        self.effective: dict[int, int | None] = {}
        for jid, cid, pid, _start, _thumb in self.jobs:
            eff = cid if cid in tree.cats else None
            if eff is None and pid is not None:
                eff = self.project_cat.get(pid)
                eff = eff if eff in tree.cats else None
            self.effective[jid] = eff

    def counts(self) -> tuple[dict[int, dict[str, int]], dict[str, int]]:
        direct_prints: dict[int | None, int] = defaultdict(int)
        direct_models: dict[int | None, int] = defaultdict(int)
        for eff in self.effective.values():
            direct_prints[eff] += 1
        for cid in self.project_cat.values():
            direct_models[cid if cid in self.tree.cats else None] += 1
        totals: dict[int, dict[str, int]] = {}

        def visit(cid: int) -> tuple[int, int]:
            models, prints = direct_models.get(cid, 0), direct_prints.get(cid, 0)
            for child in self.tree.children.get(cid, []):
                m, p = visit(child)
                models += m
                prints += p
            totals[cid] = {"model_count": models, "print_count": prints,
                           "direct_model_count": direct_models.get(cid, 0),
                           "direct_print_count": direct_prints.get(cid, 0)}
            return models, prints

        for root in self.tree.children.get(None, []):
            visit(root)
        return totals, {"model_count": direct_models.get(None, 0), "print_count": direct_prints.get(None, 0)}

    def thumbnails(self, cids: set[int] | None, limit: int = 4) -> list[str]:
        """Most recent distinct print thumbnails in a set of categories (None = uncategorized)."""
        rows = sorted(self.jobs, key=lambda r: r[3], reverse=True)
        out: list[str] = []
        for jid, _cid, _pid, _start, thumb in rows:
            eff = self.effective[jid]
            if thumb and ((cids is None and eff is None) or (cids is not None and eff in cids)):
                url = file_url(thumb)
                if url not in out:
                    out.append(url)
                    if len(out) >= limit:
                        break
        return out


def category_json(cat: Category, tree: Tree, totals: dict[int, dict[str, int]]) -> dict[str, Any]:
    return {
        "id": cat.id,
        "name": cat.name,
        "parent_id": cat.parent_id,
        "color": cat.color,
        "path": tree.path(cat.id),
        "child_count": len(tree.children.get(cat.id, [])),
        **totals.get(cat.id, {"model_count": 0, "print_count": 0, "direct_model_count": 0, "direct_print_count": 0}),
    }


def category_subtree_ids(s: Session, cid: int) -> set[int]:
    return Tree(s).subtree(cid)


def _check_category(s: Session, cid: int | None) -> None:
    if cid is not None and s.get(Category, cid) is None:
        raise HTTPException(400, "unknown category")


def _sibling_conflict(s: Session, name: str, parent_id: int | None, exclude: int | None = None) -> bool:
    stmt = select(Category.id).where(func.lower(Category.name) == name.lower())
    stmt = stmt.where(Category.parent_id.is_(None) if parent_id is None else Category.parent_id == parent_id)
    if exclude is not None:
        stmt = stmt.where(Category.id != exclude)
    return s.execute(stmt).first() is not None


# -- categories ------------------------------------------------------------------------------------

class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    parent_id: int | None = None
    color: str | None = Field(default=None, max_length=9)


class CategoryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    parent_id: int | None = None
    color: str | None = Field(default=None, max_length=9)


@router.get("/categories")
def list_categories(s: Session = Depends(get_session)):
    tree = Tree(s)
    totals, uncategorized = Index(s, tree).counts()
    ordered: list[dict[str, Any]] = []

    def walk(parent: int | None) -> None:
        for cid in tree.children.get(parent, []):
            ordered.append(category_json(tree.cats[cid], tree, totals))
            walk(cid)

    walk(None)
    return {"categories": ordered, "uncategorized": uncategorized}


@router.post("/categories", status_code=201)
def create_category(body: CategoryIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    name = body.name.strip()
    _check_category(s, body.parent_id)
    if body.parent_id is not None and Tree(s).depth(body.parent_id) >= MAX_DEPTH:
        raise HTTPException(400, f"categories can be nested at most {MAX_DEPTH} levels deep")
    if _sibling_conflict(s, name, body.parent_id):
        raise HTTPException(409, f"“{name}” already exists here")
    cat = Category(name=name, parent_id=body.parent_id, color=body.color)
    s.add(cat)
    s.commit()
    ctx.bus.publish("library_changed", {})
    if body.parent_id is not None:
        ctx.organizer.request_resort(body.parent_id)  # do some of the parent's models belong in here?
    tree = Tree(s)
    return category_json(cat, tree, Index(s, tree).counts()[0])


@router.patch("/categories/{category_id}")
def update_category(category_id: int, body: CategoryPatch, s: Session = Depends(get_session),
                    ctx: AppContext = Depends(get_ctx)):
    cat = s.get(Category, category_id)
    if cat is None:
        raise not_found("Category not found")
    changes = body.model_dump(exclude_unset=True)
    tree = Tree(s)
    new_parent = changes.get("parent_id", cat.parent_id)
    if "parent_id" in changes:
        _check_category(s, new_parent)
        if new_parent is not None and new_parent in tree.subtree(category_id):
            raise HTTPException(400, "a category can't be moved inside itself")
        if new_parent is not None and tree.depth(new_parent) + _height(tree, category_id) > MAX_DEPTH:
            raise HTTPException(400, f"categories can be nested at most {MAX_DEPTH} levels deep")
    new_name = (changes.get("name") or cat.name).strip()
    if _sibling_conflict(s, new_name, new_parent, exclude=category_id):
        raise HTTPException(409, f"“{new_name}” already exists there")
    cat.name = new_name
    cat.parent_id = new_parent
    if "color" in changes:
        cat.color = changes["color"] or None
    s.commit()
    ctx.bus.publish("library_changed", {})
    tree = Tree(s)
    return category_json(cat, tree, Index(s, tree).counts()[0])


def _height(tree: Tree, cid: int) -> int:
    children = tree.children.get(cid, [])
    return 1 + max((_height(tree, c) for c in children), default=0)


@router.delete("/categories/{category_id}", status_code=204)
def delete_category(category_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    """Delete a category. Its sub-categories, models and prints move up to its parent."""
    cat = s.get(Category, category_id)
    if cat is None:
        raise not_found("Category not found")
    parent = cat.parent_id
    for child in s.execute(select(Category).where(Category.parent_id == category_id)).scalars():
        name = child.name
        if _sibling_conflict(s, name, parent, exclude=child.id):
            child.name = f"{name} ({cat.name})"
        child.parent_id = parent
    for project in s.execute(select(Project).where(Project.category_id == category_id)).scalars():
        project.category_id = parent
    for job in s.execute(select(Job).where(Job.category_id == category_id)).scalars():
        job.category_id = parent
    s.flush()
    s.delete(cat)
    s.commit()
    ctx.bus.publish("library_changed", {})


# -- tags ------------------------------------------------------------------------------------------

def _has_tag(column, tag: str):
    values = func.json_each(column).table_valued("value")
    return exists(select(1).select_from(values).where(values.c.value == tag))


def tag_filter(tag: str):
    """Prints tagged ``tag`` directly or through their model."""
    return or_(_has_tag(Job.tags, tag), Job.project.has(_has_tag(Project.tags, tag)))


class TagRename(BaseModel):
    old: str = Field(min_length=1)
    new: str = Field(min_length=1, max_length=60)


@router.get("/tags")
def list_tags(s: Session = Depends(get_session)):
    counts: dict[str, dict[str, int]] = defaultdict(lambda: {"print_count": 0, "model_count": 0})
    for tags in s.execute(select(Job.tags)).scalars():
        for tag in tags or []:
            counts[tag]["print_count"] += 1
    for tags in s.execute(select(Project.tags)).scalars():
        for tag in tags or []:
            counts[tag]["model_count"] += 1
    return sorted(({"name": name, **c} for name, c in counts.items()), key=lambda t: t["name"].lower())


def _retag(s: Session, old: str, new: str | None) -> int:
    changed = 0
    for model in (Job, Project):
        for row in s.execute(select(model).where(_has_tag(model.tags, old))).scalars():
            tags = [t for t in row.tags or [] if t != old]
            if new and new not in tags:
                tags.append(new)
            row.tags = sorted(tags)
            changed += 1
    return changed


@router.post("/tags/rename")
def rename_tag(body: TagRename, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    """Rename a tag everywhere; renaming onto an existing tag merges the two."""
    changed = _retag(s, body.old, body.new.strip())
    s.commit()
    ctx.bus.publish("library_changed", {})
    ctx.bus.publish("projects_changed", {})
    return {"changed": changed}


@router.delete("/tags/{name}")
def delete_tag(name: str, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    changed = _retag(s, name, None)
    s.commit()
    ctx.bus.publish("library_changed", {})
    ctx.bus.publish("projects_changed", {})
    return {"changed": changed}


# -- bulk actions ------------------------------------------------------------------------------------

class Selection(BaseModel):
    jobs: list[int] = []
    projects: list[int] = []


class MoveIn(Selection):
    category_id: int | None = None


class CombineIn(Selection):
    name: str | None = Field(None, max_length=200)  # a new project...
    into: int | None = None  # ...or an existing one
    category_id: int | None = None  # folder for a new project (default: the items' common folder)


@router.post("/library/combine")
async def combine_items(body: CombineIn, ctx: AppContext = Depends(get_ctx)):
    """Link models and/or prints into one multi-part project: each becomes a part of it."""
    if not body.jobs and not body.projects:
        raise HTTPException(400, "Select at least one model or print")
    if body.into is None and not (body.name or "").strip():
        raise HTTPException(400, "Give the project a name, or pick an existing one")
    try:
        project_id = await asyncio.to_thread(ctx.projects.combine, project_ids=body.projects, job_ids=body.jobs,
                                             name=body.name, into=body.into, category_id=body.category_id if "category_id" in body.model_fields_set else "infer")
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    ctx.bus.publish("projects_changed", {"project_id": project_id})
    ctx.bus.publish("library_changed", {})
    return {"project_id": project_id}


class TagEditIn(Selection):
    add: list[str] = []
    remove: list[str] = []


@router.post("/library/move")
def move_items(body: MoveIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    """Put models and/or prints into a category (``null`` = Uncategorized)."""
    _check_category(s, body.category_id)
    for project in s.execute(select(Project).where(Project.id.in_(body.projects))).scalars():
        project.category_id = body.category_id
    s.flush()
    for job in s.execute(select(Job).where(Job.id.in_(body.jobs)).options(joinedload(Job.project))).scalars():
        inherited = job.project.category_id if job.project else None
        # matching the model's category -> just inherit it, so future moves of the model carry the print along
        job.category_id = None if body.category_id == inherited else body.category_id
    s.commit()
    ctx.bus.publish("library_changed", {})
    ctx.bus.publish("projects_changed", {})
    return {"ok": True}


@router.post("/library/tags")
def edit_tags(body: TagEditIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    add = [t.strip() for t in body.add if t.strip()]
    remove = set(t.strip() for t in body.remove)
    rows = list(s.execute(select(Project).where(Project.id.in_(body.projects))).scalars())
    rows += list(s.execute(select(Job).where(Job.id.in_(body.jobs))).scalars())
    for row in rows:
        tags = [t for t in row.tags or [] if t not in remove]
        row.tags = sorted(set(tags) | set(add))
    s.commit()
    ctx.bus.publish("library_changed", {})
    ctx.bus.publish("projects_changed", {})
    return {"ok": True, "changed": len(rows)}


# -- browsing ----------------------------------------------------------------------------------------

def _print_json(job: Job, index: Index) -> dict[str, Any]:
    data = job_brief(job)
    data["category_id"] = job.category_id
    data["effective_category_id"] = index.effective.get(job.id)
    return data


@router.get("/library")
def browse(
    s: Session = Depends(get_session),
    category: str | None = Query(None, description="category id, or 'uncategorized'"),
    model: int | None = None,
    tag: str | None = None,
    view: str | None = Query(None, description="'all' to list everything"),
    q: str | None = None,
    mode: str = Query("models", pattern="^(models|prints)$"),
    sort: str = Query("recent", pattern="^(recent|oldest|name|count)$"),
    hide: str | None = Query(None, description="comma separated results to leave out: failed,cancelled"),
    limit: int = Query(300, ge=1, le=2000),
    offset: int = Query(0, ge=0),
):
    """One "directory" of the library: sub-folders, models (which open like folders) and prints."""
    from .projects import _project_summaries  # local import: avoids a circular import at load time

    tree = Tree(s)
    index = Index(s, tree)
    totals, uncategorized = index.counts()
    location: dict[str, Any] = {"type": "root"}
    path: list[dict[str, Any]] = []
    folders: list[dict[str, Any]] = []
    model_ids: list[int] = []
    job_ids: list[int] = []
    flat_mode = mode

    if model is not None:
        project = s.get(Project, model)
        if project is None:
            raise not_found("Model not found")
        location = {"type": "model", "model": {"id": project.id, "name": project.name,
                                                "category_id": project.category_id}}
        path = tree.path(project.category_id)
        job_ids = list(s.execute(select(Job.id).where(Job.project_id == model)).scalars())
        flat_mode = "prints"
    elif tag:
        location = {"type": "tag", "tag": tag}
        model_ids = list(s.execute(select(Project.id).where(_has_tag(Project.tags, tag))).scalars())
        job_ids = list(s.execute(select(Job.id).where(tag_filter(tag))).scalars())
    elif q and q.strip():
        like = f"%{q.strip()}%"
        location = {"type": "search", "q": q.strip()}
        model_ids = list(s.execute(select(Project.id).where(or_(Project.name.ilike(like),
                                                                Project.description.ilike(like)))).scalars())
        job_ids = list(s.execute(select(Job.id).where(or_(
            Job.filename.ilike(like), Job.title.ilike(like), Job.notes.ilike(like),
            Job.project.has(Project.name.ilike(like))))).scalars())
    elif view == "all":
        location = {"type": "all"}
        model_ids = list(index.project_cat)
        job_ids = [row[0] for row in index.jobs]
    elif category == "uncategorized":
        location = {"type": "uncategorized"}
        model_ids = [pid for pid, cid in index.project_cat.items() if cid not in tree.cats]
        job_ids = [jid for jid, eff in index.effective.items() if eff is None]
    elif category:
        try:
            cid = int(category)
        except ValueError:
            raise HTTPException(400, "category must be an id or 'uncategorized'") from None
        if cid not in tree.cats:
            raise not_found("Category not found")
        location = {"type": "category", "category": category_json(tree.cats[cid], tree, totals)}
        path = tree.path(cid)
        for child in tree.children.get(cid, []):
            folder = category_json(tree.cats[child], tree, totals)
            folder["thumbnails"] = index.thumbnails(tree.subtree(child))
            folders.append(folder)
        model_ids = [pid for pid, pcid in index.project_cat.items() if pcid == cid]
        job_ids = [jid for jid, eff in index.effective.items() if eff == cid]
    else:
        for child in tree.children.get(None, []):
            folder = category_json(tree.cats[child], tree, totals)
            folder["thumbnails"] = index.thumbnails(tree.subtree(child))
            folders.append(folder)
        if uncategorized["model_count"] or uncategorized["print_count"]:
            folders.append({"id": None, "virtual": "uncategorized", "name": "Uncategorized", "color": None,
                            "child_count": 0, **uncategorized, "thumbnails": index.thumbnails(None)})

    # models mode: show models as folders; prints only when their model isn't listed here
    if flat_mode == "prints":
        model_ids = []
    else:
        listed = set(model_ids)
        job_project = {row[0]: row[2] for row in index.jobs}
        job_ids = [jid for jid in job_ids if job_project.get(jid) not in listed]

    models: list[dict[str, Any]] = []
    if model_ids:
        projects = list(s.execute(select(Project).where(Project.id.in_(model_ids))
                                  .options(selectinload(Project.files))).scalars())
        models = _project_summaries(s, projects)
        by_id = {p.id: p for p in projects}
        for m in models:
            m["category_id"] = by_id[m["id"]].category_id
        key = {
            "recent": lambda m: -(m["last_printed"] or m["updated_at"] or 0),
            "oldest": lambda m: (m["last_printed"] or m["created_at"] or 0),
            "name": lambda m: m["name"].lower(),
            "count": lambda m: -m["job_count"],
        }[sort]
        models.sort(key=key)

    order = {
        "recent": [Job.start_time.desc()],
        "oldest": [Job.start_time.asc()],
        "name": [func.lower(func.coalesce(Job.title, Job.filename)), Job.start_time.desc()],
        "count": [Job.start_time.desc()],
    }[sort]
    hidden = hide_clause(hide)
    if hidden is not None and job_ids:  # like a file browser's view options: only the listed prints
        job_ids = list(s.execute(select(Job.id).where(Job.id.in_(job_ids), hidden)).scalars())
    total_prints = len(job_ids)
    prints: list[dict[str, Any]] = []
    if job_ids:
        jobs = s.execute(select(Job).where(Job.id.in_(job_ids)).options(
            selectinload(Job.filaments), joinedload(Job.printer), joinedload(Job.project))
            .order_by(*order).limit(limit).offset(offset)).unique().scalars().all()
        prints = [_print_json(j, index) for j in jobs]

    return {
        "location": location,
        "path": path,
        "mode": flat_mode,
        "folders": folders,
        "models": models,
        "prints": prints,
        "total_prints": total_prints,
    }
