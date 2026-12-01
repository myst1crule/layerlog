from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import __version__
from ..context import AppContext
from ..models import Job, ModelFile, Project, StoredFile
from .deps import get_ctx, get_session

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    return {"ok": True, "version": __version__}


@router.get("/system")
def system(s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    blobs, raw, stored = s.execute(select(func.count(StoredFile.id), func.sum(StoredFile.size),
                                          func.sum(StoredFile.stored_size))).one()
    settings = ctx.settings
    return {
        "version": __version__,
        "auth_enabled": settings.auth_enabled,
        "inbox": {
            "enabled": settings.inbox_dir is not None,
            "path": str(settings.inbox_dir) if settings.inbox_dir else None,
            "interval": settings.inbox_scan_interval,
            "last_scan": ctx.inbox.last_scan,
            "last_error": ctx.inbox.last_error,
        },
        "storage": {"files": blobs or 0, "raw_bytes": raw or 0, "stored_bytes": stored or 0,
                    "data_dir": str(settings.data_dir)},
        "counts": {
            "jobs": s.execute(select(func.count(Job.id))).scalar_one(),
            "projects": s.execute(select(func.count(Project.id))).scalar_one(),
            "model_files": s.execute(select(func.count(ModelFile.id))).scalar_one(),
        },
        "timelapse_wait_minutes": settings.timelapse_wait_minutes,
    }


@router.post("/system/inbox/scan")
async def scan_inbox(ctx: AppContext = Depends(get_ctx)):
    if ctx.settings.inbox_dir is None:
        return {"added": 0, "enabled": False}
    added = await asyncio.to_thread(ctx.inbox.scan)
    if added:
        await asyncio.to_thread(ctx.projects.relink_recent)
        ctx.bus.publish("projects_changed", {"added": added})
    return {"added": added, "enabled": True}


@router.post("/system/relink")
async def relink(ctx: AppContext = Depends(get_ctx)):
    linked = await asyncio.to_thread(ctx.projects.relink_recent, 100000)
    return {"linked": linked}


@router.post("/system/gc")
def garbage_collect(s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    return {"removed": ctx.store.collect_garbage(s)}


@router.get("/events")
async def events(request: Request, ctx: AppContext = Depends(get_ctx)):
    """Server-Sent Events stream: printer_status, job_updated, job_deleted, projects_changed, ..."""

    async def stream():
        async with ctx.bus.subscribe() as queue:
            yield "retry: 3000\n\n"
            for conn in list(ctx.printers.connections.values()):
                yield f"event: printer_status\ndata: {json.dumps(conn.snapshot())}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event, data = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: {event}\ndata: {json.dumps(data)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
