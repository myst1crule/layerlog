"""Slices sent by the OrcaSlicer plugin, and the plugin download."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..context import AppContext
from ..models import SliceRecord
from .deps import get_ctx, get_session

router = APIRouter(tags=["slices"])

PLUGIN_FILE = Path(__file__).resolve().parent.parent / "plugin_files" / "layerlog_sync.py"
_SHA = re.compile(r"^[0-9a-fA-F]{64}$")
MAX_PROJECT_BYTES = 1024 * 1024 * 1024


@router.post("/slices", status_code=201)
async def receive_slice(meta: str = Form(...), project: UploadFile | None = File(None),
                        ctx: AppContext = Depends(get_ctx)):
    """Called by the OrcaSlicer plugin after each slice."""
    try:
        data = json.loads(meta)
    except ValueError:
        raise HTTPException(400, "meta must be JSON") from None
    if not isinstance(data, dict) or not str(data.get("output_name") or "").strip():
        raise HTTPException(400, "meta.output_name is required")
    if data.get("gcode_sha256") and not _SHA.match(str(data["gcode_sha256"])):
        raise HTTPException(400, "meta.gcode_sha256 must be a hex SHA-256")
    tmp = None
    filename = None
    if project is not None and project.filename:
        filename = Path(project.filename).name
        if not filename.lower().endswith(".3mf"):
            raise HTTPException(400, "project must be a .3mf file")
        tmp = ctx.store.temp_path(".3mf")
        size = 0
        with open(tmp, "wb") as fh:
            while chunk := await project.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_PROJECT_BYTES:
                    tmp.unlink(missing_ok=True)
                    raise HTTPException(413, "project file too large")
                fh.write(chunk)
    try:
        return await asyncio.to_thread(ctx.slices.ingest, data, tmp, filename)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


@router.get("/slices")
def list_slices(limit: int = Query(20, ge=1, le=200), s: Session = Depends(get_session),
                ctx: AppContext = Depends(get_ctx)):
    records = s.execute(select(SliceRecord).order_by(SliceRecord.received_at.desc()).limit(limit)).scalars().all()
    return [ctx.slices.to_json(s, r) for r in records]


_URL = re.compile(r"^https?://[^\s/?#\"'\\<>]+(/[^\s?#\"'\\<>]*)?$")


@router.get("/plugins/orcaslicer")
def download_orca_plugin(request: Request, url: str | None = Query(None, max_length=500)):
    """The OrcaSlicer plugin, pre-configured with Layerlog's address: the one the browser used
    (``url``, sent by the web UI - right even behind a reverse proxy) or the one this request reached."""
    source = PLUGIN_FILE.read_text(encoding="utf-8")
    if url is not None and not _URL.match(url):
        raise HTTPException(400, "url must be an http(s) address")
    base = (url or str(request.base_url)).rstrip("/")
    source = source.replace('DEFAULT_URL = "http://layerlog.local:8000"', f"DEFAULT_URL = {json.dumps(base)}", 1)
    return Response(source, media_type="text/x-python",
                    headers={"Content-Disposition": 'attachment; filename="layerlog_sync.py"'})
