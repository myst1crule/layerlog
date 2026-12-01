from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..context import AppContext
from ..models import Job, Printer
from ..moonraker.client import MoonrakerClient, MoonrakerError, candidate_urls, normalize_url
from .deps import get_ctx, get_session, not_found
from .serialize import printer_json

router = APIRouter(prefix="/printers", tags=["printers"])


class PrinterIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=500)
    api_key: str | None = None
    enabled: bool = True
    archive_gcode: bool = True
    capture_timelapse: bool = True
    snapshot_on_finish: bool = True
    snapshot_url: str | None = None
    import_history: bool = True


class PrinterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = None
    api_key: str | None = None  # "" clears the key
    enabled: bool | None = None
    archive_gcode: bool | None = None
    capture_timelapse: bool | None = None
    snapshot_on_finish: bool | None = None
    snapshot_url: str | None = None


class TestIn(BaseModel):
    url: str
    api_key: str | None = None


def _stats(s: Session) -> dict[int, dict]:
    rows = s.execute(select(Job.printer_id, func.count(Job.id), func.sum(Job.print_duration), func.max(Job.start_time))
                     .group_by(Job.printer_id)).all()
    return {pid: {"jobs": count, "print_seconds": seconds or 0, "last_print": last} for pid, count, seconds, last in rows}


@router.get("")
def list_printers(s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    stats = _stats(s)
    printers = s.execute(select(Printer).order_by(Printer.name)).scalars().all()
    return [printer_json(p, ctx.printers.status(p.id), stats.get(p.id)) for p in printers]


@router.post("/test")
async def test_connection(body: TestIn):
    errors = []
    for url in candidate_urls(body.url):
        async with MoonrakerClient(url, body.api_key or None, timeout=6.0) as client:
            try:
                server = await client.server_info()
            except MoonrakerError as exc:
                errors.append(f"{url}: {exc}")
                continue
            printer = {}
            try:
                printer = await client.printer_info()
            except MoonrakerError:
                pass
            components = server.get("components", [])
            warnings = []
            if "history" not in components:
                warnings.append("Moonraker's [history] component isn't enabled - add [history] to moonraker.conf "
                                "or prints won't be recorded.")
            if "timelapse" not in components:
                warnings.append("moonraker-timelapse isn't installed; timelapses won't be collected.")
            return {
                "ok": True,
                "url": url,
                "moonraker_version": server.get("moonraker_version"),
                "klippy_state": server.get("klippy_state"),
                "klipper_version": printer.get("software_version"),
                "hostname": printer.get("hostname"),
                "components": components,
                "warnings": warnings,
            }
    return {"ok": False, "errors": errors}


@router.post("", status_code=201)
async def create_printer(body: PrinterIn, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    printer = Printer(**body.model_dump())
    printer.url = normalize_url(body.url)
    printer.api_key = body.api_key or None
    printer.snapshot_url = body.snapshot_url or None
    s.add(printer)
    s.commit()
    await ctx.printers.reload(printer.id)
    return printer_json(printer, ctx.printers.status(printer.id))


@router.get("/{printer_id}")
def get_printer(printer_id: int, s: Session = Depends(get_session), ctx: AppContext = Depends(get_ctx)):
    printer = s.get(Printer, printer_id)
    if printer is None:
        raise not_found("Printer not found")
    return printer_json(printer, ctx.printers.status(printer_id), _stats(s).get(printer_id))


@router.patch("/{printer_id}")
async def update_printer(printer_id: int, body: PrinterPatch, s: Session = Depends(get_session),
                         ctx: AppContext = Depends(get_ctx)):
    printer = s.get(Printer, printer_id)
    if printer is None:
        raise not_found("Printer not found")
    changes = body.model_dump(exclude_unset=True)
    if "url" in changes and changes["url"]:
        changes["url"] = normalize_url(changes["url"])
    if "api_key" in changes:
        changes["api_key"] = changes["api_key"] or None
    if "snapshot_url" in changes:
        changes["snapshot_url"] = changes["snapshot_url"] or None
    for key, value in changes.items():
        if value is not None or key in ("api_key", "snapshot_url"):
            setattr(printer, key, value)
    s.commit()
    await ctx.printers.reload(printer_id)
    return printer_json(printer, ctx.printers.status(printer_id))


@router.delete("/{printer_id}", status_code=204)
async def delete_printer(printer_id: int, delete_jobs: bool = False, s: Session = Depends(get_session),
                         ctx: AppContext = Depends(get_ctx)):
    printer = s.get(Printer, printer_id)
    if printer is None:
        raise not_found("Printer not found")
    if delete_jobs:
        for job in s.execute(select(Job).where(Job.printer_id == printer_id)).scalars():
            s.delete(job)
    s.delete(printer)
    s.commit()
    await ctx.printers.reload(printer_id)
    if delete_jobs:
        ctx.store.collect_garbage(s)


@router.post("/{printer_id}/sync")
async def sync_printer(printer_id: int, ctx: AppContext = Depends(get_ctx)):
    conn = ctx.printers.get(printer_id)
    if conn is None or conn.connection != "online":
        raise HTTPException(409, "Printer is not connected")
    ctx.spawn(ctx.jobs.sync_history(conn), f"sync-{printer_id}")
    return {"ok": True}


@router.get("/{printer_id}/webcams")
async def printer_webcams(printer_id: int, ctx: AppContext = Depends(get_ctx)):
    conn = ctx.printers.get(printer_id)
    if conn is None or conn.connection != "online":
        raise HTTPException(409, "Printer is not connected")
    try:
        return await conn.client.webcams()
    except MoonrakerError as exc:
        raise HTTPException(502, str(exc)) from exc
