from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import Job, Printer
from .deps import get_session
from .serialize import effective_outcome

router = APIRouter(tags=["stats"])


@router.get("/stats")
def stats(printer_id: int | None = None, since: float | None = None, until: float | None = None,
          tz: str | None = None, months: int = 12, s: Session = Depends(get_session)):
    try:
        zone = ZoneInfo(tz) if tz else None
    except (ZoneInfoNotFoundError, ValueError):
        zone = None
    stmt = select(Job).options(selectinload(Job.filaments))
    if printer_id is not None:
        stmt = stmt.where(Job.printer_id == printer_id)
    if since is not None:
        stmt = stmt.where(Job.start_time >= since)
    if until is not None:
        stmt = stmt.where(Job.start_time < until)
    jobs = s.execute(stmt).scalars().all()
    printers = {p.id: p.name for p in s.execute(select(Printer)).scalars()}

    totals = defaultdict(float)
    by_month: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_material: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_printer: dict[int | None, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_color: dict[str, float] = defaultdict(float)
    reasons: dict[str, int] = defaultdict(int)
    by_hour = [0] * 24

    for job in jobs:
        result = effective_outcome(job)
        grams = sum((f.used_g if f.used_g is not None else (f.estimated_g or 0)) for f in job.filaments
                    if job.status != "in_progress")
        cost = sum(f.cost or 0 for f in job.filaments if job.status != "in_progress")
        seconds = job.print_duration or 0
        started = datetime.fromtimestamp(job.start_time, zone)
        month = started.strftime("%Y-%m")
        by_hour[started.hour] += 1

        totals["jobs"] += 1
        totals[result] += 1
        totals["print_seconds"] += seconds
        totals["filament_g"] += grams
        totals["cost"] += cost
        for bucket in (by_month[month], by_printer[job.printer_id]):
            bucket["jobs"] += 1
            bucket[result] += 1
            bucket["print_seconds"] += seconds
            bucket["filament_g"] += grams
        for f in job.filaments:
            g = f.used_g if f.used_g is not None else (f.estimated_g or 0)
            if job.status == "in_progress":
                continue
            material = (f.material or "Unknown").upper()
            by_material[material]["filament_g"] += g
            by_material[material]["jobs"] += 1
            if f.color_hex:
                by_color[f.color_hex] += g
        if result == "failed" and job.failure_reason:
            reasons[job.failure_reason] += 1

    finished = totals["success"] + totals["failed"]
    month_keys = sorted(by_month)[-months:]
    return {
        "totals": {
            "jobs": int(totals["jobs"]),
            "success": int(totals["success"]),
            "failed": int(totals["failed"]),
            "cancelled": int(totals["cancelled"]),
            "printing": int(totals["printing"]),
            "print_seconds": totals["print_seconds"],
            "filament_g": round(totals["filament_g"], 1),
            "cost": round(totals["cost"], 2),
            "success_rate": (totals["success"] / finished) if finished else None,
        },
        "by_month": [{"month": m, **{k: round(v, 2) for k, v in by_month[m].items()}} for m in month_keys],
        "by_material": sorted(({"material": m, **{k: round(v, 1) for k, v in d.items()}}
                               for m, d in by_material.items()), key=lambda r: -r["filament_g"]),
        "by_printer": sorted(({"printer_id": pid, "name": printers.get(pid, "Deleted printer"),
                               **{k: round(v, 2) for k, v in d.items()}} for pid, d in by_printer.items()),
                             key=lambda r: -r["jobs"]),
        "by_color": sorted(({"color_hex": c, "filament_g": round(g, 1)} for c, g in by_color.items()),
                           key=lambda r: -r["filament_g"])[:24],
        "by_hour": by_hour,
        "failure_reasons": sorted(({"reason": r, "count": c} for r, c in reasons.items()), key=lambda r: -r["count"]),
    }
