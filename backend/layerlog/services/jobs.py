"""Turns Moonraker history events into archived, enriched job records."""

from __future__ import annotations

import asyncio
import logging
import posixpath
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from ..models import Attachment, DeletedJob, Job, JobFilament, JobSettings, Printer, RemoteFileCache, StoredFile
from ..moonraker.client import MoonrakerError, web_origin
from ..parsers.gcode import GcodeInfo, parse_gcode_file, parse_gcode_stream
from ..parsers.settings import filaments_from_slicer, spool_to_filament
from .lineage import revision_key_from_gcode, revision_key_from_meta
from ..util import basename, clean_setting, filament_grams, now, to_float

if TYPE_CHECKING:
    from ..context import AppContext
    from ..moonraker.connection import PrinterConnection

log = logging.getLogger(__name__)

TERMINAL_STATUSES = {"completed", "cancelled", "error", "klippy_shutdown", "klippy_disconnect",
                     "interrupted", "server_exit"}
HISTORY_PAGE = 100
HISTORY_MAX_PAGES = 1000  # 100,000 prints

FAILED_STATUSES = {"error", "klippy_shutdown", "klippy_disconnect", "interrupted", "server_exit"}
VIDEO_EXTENSIONS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".gif")
_TIMELAPSE_SUFFIX = re.compile(r"^[\d_\-.: T]+$")
DEFAULT_DENSITY = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "PA": 1.14,
                   "NYLON": 1.14, "PC": 1.20, "HIPS": 1.04, "PVA": 1.23, "PP": 0.9}
MAX_SNAPSHOT_BYTES = 25 * 1024 * 1024
MAX_THUMBNAIL_BYTES = 8 * 1024 * 1024


def job_uid(payload: dict[str, Any]) -> str:
    return f"{payload.get('job_id')}:{int(to_float(payload.get('start_time')) or 0)}"


def apply_history_payload(job: Job, payload: dict[str, Any]) -> None:
    job.remote_job_id = str(payload.get("job_id"))
    job.filename = payload.get("filename") or job.filename
    job.status = payload.get("status") or job.status
    job.start_time = to_float(payload.get("start_time")) or job.start_time
    job.end_time = to_float(payload.get("end_time")) or None
    for attr, key in (("print_duration", "print_duration"), ("total_duration", "total_duration"),
                      ("filament_used_mm", "filament_used")):
        value = to_float(payload.get(key))
        if value is not None:
            setattr(job, attr, value)
    meta = payload.get("metadata") or {}
    if meta:
        job.remote_metadata = meta
    for attr, key in (("estimated_time", "estimated_time"), ("layer_height", "layer_height"),
                      ("first_layer_height", "first_layer_height"), ("nozzle_diameter", "nozzle_diameter"),
                      ("object_height", "object_height"), ("filament_estimated_mm", "filament_total"),
                      ("filament_estimated_g", "filament_weight_total"),
                      ("first_layer_extruder_temp", "first_layer_extr_temp"),
                      ("first_layer_bed_temp", "first_layer_bed_temp")):
        value = to_float(meta.get(key))
        if value is not None:
            setattr(job, attr, value)
    if meta.get("layer_count"):
        job.layer_count = int(meta["layer_count"])
    if meta.get("slicer") and not job.slicer:
        job.slicer = meta["slicer"]
        job.slicer_version = meta.get("slicer_version")
    if meta and (not job.revision_key or job.revision_key.startswith("meta:")):
        job.revision_key = revision_key_from_meta(meta)  # replaced by a precise key once the G-code is read
    aux = payload.get("auxiliary_data")
    if aux:
        job.auxiliary_data = aux


def spool_ids_from_aux(aux: list[Any] | None) -> list[int]:
    ids: list[int] = []
    for entry in aux or []:
        if isinstance(entry, dict) and entry.get("provider") == "spoolman" and entry.get("name") == "spool_ids":
            for value in entry.get("value") or []:
                if isinstance(value, int) and value not in ids:
                    ids.append(value)
    return ids


def match_timelapse(files: list[dict[str, Any]], gcode_filename: str, start: float, end: float | None,
                    used: set[str]) -> dict[str, Any] | None:
    """Find the rendered timelapse for a print.

    moonraker-timelapse names videos ``timelapse_<gcode basename>_<YYYYMMDD_HHMM>.mp4``; the
    basename includes ``.gcode`` in current versions, older ones stripped it.
    """
    base = basename(gcode_filename)
    stem = base.rsplit(".", 1)[0] if "." in base else base
    prefixes = [f"timelapse_{base}_", f"timelapse_{stem}_"]
    target = end or start
    best: tuple[float, dict[str, Any]] | None = None
    for item in files:
        path = item.get("path") or item.get("filename") or ""
        name = basename(path)
        if not name.lower().endswith(VIDEO_EXTENSIONS) or path in used:
            continue
        rest = None
        for prefix in prefixes:
            if name.startswith(prefix):
                rest = name[len(prefix):].rsplit(".", 1)[0]
                break
        if rest is None or not _TIMELAPSE_SUFFIX.match(rest):
            continue
        modified = to_float(item.get("modified")) or 0.0
        if modified < start - 60 or modified > target + 6 * 3600:
            continue
        score = abs(modified - target)
        if best is None or score < best[0]:
            best = (score, item)
    return best[1] if best else None


def _sniff_image(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


class JobService:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx
        self._job_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._download_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._sync_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._timelapse_tasks: dict[int, asyncio.Task] = {}
        self._timelapse_wakeups: dict[int, asyncio.Event] = defaultdict(asyncio.Event)

    @property
    def db(self):
        return self.ctx.db

    def _publish(self, job_id: int) -> None:
        self.ctx.bus.publish("job_updated", {"job_id": job_id})

    # -- entry points --------------------------------------------------------------------

    async def handle_history_event(self, conn: "PrinterConnection", action: str, payload: dict[str, Any]) -> None:
        job_id, _needs_work = await asyncio.to_thread(self._upsert, conn.id, payload)
        if job_id is None:
            return  # a print you deleted
        status = payload.get("status")
        if action == "added" or status == "in_progress":
            self._set_current(conn, job_id)
        elif conn.current_job_id == job_id:
            conn.current_job_id = None
        conn.publish(force=True)
        await self.process(conn, job_id, live=True, finished_now=(action == "finished"))

    async def sync_history(self, conn: "PrinterConnection") -> None:
        """Catch up on jobs started while we weren't connected (and the initial import)."""
        async with self._sync_locks[conn.id]:
            with self.db.session() as s:
                printer = s.get(Printer, conn.id)
                if printer is None:
                    return
                first_sync = not printer.history_imported
                import_all = printer.import_history
                added_at = printer.created_at
                open_jobs = s.execute(
                    select(Job.remote_job_id).where(Job.printer_id == conn.id, Job.status == "in_progress")
                ).scalars().all()

            payloads: dict[str, dict[str, Any]] = {}
            if first_sync and not import_all:
                result = await conn.client.history_list(limit=1, order="desc")
                payloads.update({job_uid(j): j for j in result.get("jobs", []) if j.get("status") == "in_progress"})
            else:
                # Always read the whole history: relying on a "since" timestamp misses prints
                # when the printer's clock jumps, and some Moonraker builds (e.g. Creality's)
                # cap the page size or ignore the sort order. Only new or changed entries are
                # processed below, so this stays cheap.
                fetched = await self._fetch_history(conn)
                if not import_all:  # you chose to start fresh: only prints since the printer was added
                    fetched = {uid: j for uid, j in fetched.items()
                               if j.get("status") == "in_progress" or (to_float(j.get("start_time")) or 0) >= added_at - 60}
                payloads.update(fetched)
            for remote_id in open_jobs:
                if remote_id:
                    try:
                        result = await conn.client.get("/server/history/job", uid=remote_id)
                        job = result.get("job") if isinstance(result, dict) else None
                        if job:
                            payloads[job_uid(job)] = job
                    except MoonrakerError as exc:
                        if exc.status == 404:
                            await asyncio.to_thread(self._mark_lost, conn.id, remote_id)

            # Phase 1: record every print straight away (history data only, which is quick), so
            # the list is complete within seconds even for a printer with years of history.
            ordered = sorted(payloads.values(), key=lambda j: to_float(j.get("start_time")) or 0)
            work = await asyncio.to_thread(self._upsert_many, conn.id, ordered)
            for job_id, payload in work:
                if payload.get("status") == "in_progress":
                    self._set_current(conn, job_id)
            backfilled = [job_id for job_id, payload in work if payload.get("status") != "in_progress"]
            if work:
                log.info("[%s] synced %d new or changed history entries (of %d)", conn.config.name,
                         len(work), len(ordered))

            max_start = max((to_float(j.get("start_time")) or 0 for j in ordered), default=None)
            with self.db.session() as s:
                printer = s.get(Printer, conn.id)
                if printer is not None:
                    printer.history_imported = True  # a restart resumes phase 2, not the import
                    if max_start:
                        printer.sync_cursor = max(printer.sync_cursor or 0, max_start)
                    elif printer.sync_cursor is None:
                        printer.sync_cursor = now()
                    s.commit()
            if backfilled and conn.config.capture_timelapse and conn.has_timelapse:
                await asyncio.to_thread(self._mark_timelapse_waiting, backfilled)
                self.ensure_timelapse_poller(conn)
            elif backfilled:
                await asyncio.to_thread(self._mark_timelapse_none, backfilled)
            conn.publish(force=True)
            self.ctx.bus.publish("jobs_synced", {"printer_id": conn.id, "count": len(work)})

            # Phase 2: archive G-code, thumbnails and filament use, newest print first. This is
            # the slow part (a download per print); prints show up in phase 1 regardless.
            if work:
                conn.import_progress = {"done": 0, "total": len(work)}
                conn.publish(force=True)
                last_refresh = time.monotonic()
                for done, (job_id, payload) in enumerate(reversed(work), start=1):
                    try:
                        await self.process(conn, job_id, live=payload.get("status") == "in_progress", backfill=True)
                    except Exception:
                        log.exception("[%s] failed processing job %s", conn.config.name, job_id)
                    conn.import_progress = {"done": done, "total": len(work)}
                    conn.publish()
                    if time.monotonic() - last_refresh > 5:
                        self.ctx.bus.publish("jobs_synced", {"printer_id": conn.id, "count": done})
                        last_refresh = time.monotonic()
                conn.import_progress = None
                conn.publish(force=True)
                self.ctx.bus.publish("jobs_synced", {"printer_id": conn.id, "count": len(work)})

    async def on_spool_changed(self, conn: "PrinterConnection", spool_id: int | None) -> None:
        if spool_id is None or conn.current_job_id is None:
            return
        job_id = conn.current_job_id
        async with self._job_locks[job_id]:
            await self._capture_spools(conn, job_id, [spool_id])
        self._publish(job_id)

    def _set_current(self, conn: "PrinterConnection", job_id: int) -> None:
        conn.current_job_id = job_id
        with self.db.session() as s:
            job = s.get(Job, job_id)
            conn.current_job_estimate = job.estimated_time if job else None
            conn.current_job_thumbnail = job.thumbnail_file_id if job else None

    # -- database helpers ----------------------------------------------------------------

    async def _fetch_history(self, conn: "PrinterConnection") -> dict[str, dict[str, Any]]:
        """Every entry in Moonraker's history, keyed by uid.

        Pages until the reported total is reached or a page brings nothing new, so it works
        whatever page size the server allows and whichever order it returns, and can't loop
        forever on a server that ignores ``start``."""
        payloads: dict[str, dict[str, Any]] = {}
        start = 0
        for _ in range(HISTORY_MAX_PAGES):
            result = await conn.client.history_list(limit=HISTORY_PAGE, start=start, order="desc")
            batch = (result.get("jobs") or []) if isinstance(result, dict) else []
            before = len(payloads)
            for entry in batch:
                payloads[job_uid(entry)] = entry
            total = result.get("count") if isinstance(result, dict) else None
            start += len(batch)
            if not batch or len(payloads) == before:
                break
            if isinstance(total, int) and len(payloads) >= total:
                break
        return payloads

    def _upsert(self, printer_id: int, payload: dict[str, Any]) -> tuple[int | None, bool]:
        """Insert or update a print from a history entry. Returns (job id, needs processing);
        the id is None for a print you deleted."""
        uid = job_uid(payload)
        with self.db.session() as s:
            job = s.execute(select(Job).where(Job.printer_id == printer_id, Job.remote_uid == uid)).scalar_one_or_none()
            if job is None and s.get(DeletedJob, (printer_id, uid)) is not None:
                return None, False
            created = job is None
            if job is None:
                job = Job(printer_id=printer_id, remote_uid=uid, filename=payload.get("filename") or "unknown",
                          start_time=to_float(payload.get("start_time")) or now())
                s.add(job)
            before = (job.status, job.end_time, job.print_duration)
            apply_history_payload(job, payload)
            changed = before != (job.status, job.end_time, job.print_duration)
            s.commit()
            return job.id, created or changed or job.status == "in_progress" or job.archive_state == "pending"

    def _upsert_many(self, printer_id: int, payloads: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
        """Insert or update many history entries in one transaction. Returns the
        (job id, entry) pairs that need processing, in the order given."""
        out: list[tuple[int, dict[str, Any]]] = []
        with self.db.session() as s:
            existing = {job.remote_uid: job for job in s.execute(select(Job).where(Job.printer_id == printer_id)).scalars()}
            deleted = set(s.execute(select(DeletedJob.remote_uid).where(DeletedJob.printer_id == printer_id)).scalars())
            pending: list[tuple[Job, dict[str, Any], bool]] = []
            for payload in payloads:
                uid = job_uid(payload)
                job = existing.get(uid)
                if job is None and uid in deleted:
                    continue  # deleted by you: don't import it again
                created = job is None
                if job is None:
                    job = Job(printer_id=printer_id, remote_uid=uid, filename=payload.get("filename") or "unknown",
                              start_time=to_float(payload.get("start_time")) or now())
                    s.add(job)
                    existing[uid] = job
                before = (job.status, job.end_time, job.print_duration)
                apply_history_payload(job, payload)
                changed = before != (job.status, job.end_time, job.print_duration)
                needs_work = created or changed or job.status == "in_progress" or job.archive_state == "pending"
                pending.append((job, payload, needs_work))
            s.commit()
            out = [(job.id, payload) for job, payload, needs_work in pending if needs_work]
        return out

    def delete_jobs(self, job_ids: list[int]) -> tuple[int, int]:
        """Delete prints for good: remembered so history sync never imports them again.
        Returns (deleted, bytes freed on disk)."""
        if not job_ids:
            return 0, 0
        with self.db.session() as s:
            before = s.execute(select(func.coalesce(func.sum(StoredFile.stored_size), 0))).scalar_one()
            deleted = 0
            for job in s.execute(select(Job).where(Job.id.in_(job_ids))).scalars():
                if job.printer_id is not None and s.get(DeletedJob, (job.printer_id, job.remote_uid)) is None:
                    s.add(DeletedJob(printer_id=job.printer_id, remote_uid=job.remote_uid, filename=job.filename))
                s.delete(job)
                deleted += 1
            s.commit()
            self.ctx.store.collect_garbage(s)
            after = s.execute(select(func.coalesce(func.sum(StoredFile.stored_size), 0))).scalar_one()
        for job_id in job_ids:
            self.ctx.bus.publish("job_deleted", {"job_id": job_id})
        return deleted, int(before - after)

    def _mark_lost(self, printer_id: int, remote_job_id: str) -> None:
        with self.db.session() as s:
            for job in s.execute(select(Job).where(Job.printer_id == printer_id, Job.remote_job_id == remote_job_id,
                                                   Job.status == "in_progress")).scalars():
                job.status = "interrupted"
            s.commit()

    def _mark_timelapse_waiting(self, job_ids: list[int]) -> None:
        with self.db.session() as s:
            for job in s.execute(select(Job).where(Job.id.in_(job_ids), Job.timelapse_state == "none")).scalars():
                job.timelapse_state = "waiting"
            s.commit()

    def _mark_timelapse_none(self, job_ids: list[int]) -> None:
        with self.db.session() as s:
            for job in s.execute(select(Job).where(Job.id.in_(job_ids), Job.timelapse_state == "waiting")).scalars():
                job.timelapse_state = "none"
            s.commit()

    # -- processing pipeline -------------------------------------------------------------

    async def process(self, conn: "PrinterConnection", job_id: int, *, live: bool,
                      finished_now: bool = False, backfill: bool = False) -> None:
        async with self._job_locks[job_id]:
            with self.db.session() as s:
                job = s.get(Job, job_id)
                if job is None:
                    return
                archive_state = job.archive_state
                status = job.status
                has_thumbnail = job.thumbnail_file_id is not None
                aux_spools = spool_ids_from_aux(job.auxiliary_data)
                known_spools = list(job.spool_ids or [])

            if archive_state in ("pending", "error"):
                if conn.config.archive_gcode:
                    await self._archive(conn, job_id)
                else:
                    await asyncio.to_thread(self._set_fields, job_id, archive_state="disabled")
            with self.db.session() as s:
                job = s.get(Job, job_id)
                has_thumbnail = job.thumbnail_file_id is not None
            if not has_thumbnail:
                await self._moonraker_thumbnail(conn, job_id)

            await asyncio.to_thread(self._ensure_slicer_filaments, job_id)

            if conn.has_spoolman:
                wanted = [i for i in aux_spools if i not in known_spools]
                if live and status == "in_progress" and not known_spools and not backfill:
                    try:
                        active = await conn.client.active_spool_id()
                    except MoonrakerError:
                        active = None
                    if active is not None:
                        wanted.append(active)
                if wanted:
                    await self._capture_spools(conn, job_id, wanted)

            if status in TERMINAL_STATUSES:
                await asyncio.to_thread(self._finalize_usage, job_id)
            if finished_now:
                if conn.config.snapshot_on_finish:
                    await self._snapshot(conn, job_id)
                if conn.config.capture_timelapse and conn.has_timelapse:
                    await asyncio.to_thread(self._set_fields, job_id, timelapse_state="waiting")
                    self.ensure_timelapse_poller(conn)
            # the OrcaSlicer plugin's record of this slice beats guessing the project from names
            await asyncio.to_thread(self.ctx.slices.link_for_job, job_id)
            await asyncio.to_thread(self.ctx.projects.auto_link_job, job_id)
            await asyncio.to_thread(self.ctx.parts.assign_job, job_id)
            if conn.current_job_id == job_id:
                self._set_current(conn, job_id)
                conn.publish(force=True)
        self._publish(job_id)

    def _set_fields(self, job_id: int, **fields: Any) -> None:
        with self.db.session() as s:
            job = s.get(Job, job_id)
            if job is not None:
                for key, value in fields.items():
                    setattr(job, key, value)
                s.commit()

    async def _archive(self, conn: "PrinterConnection", job_id: int) -> None:
        with self.db.session() as s:
            job = s.get(Job, job_id)
            filename = job.filename
            meta = job.remote_metadata or {}
        try:
            current = await conn.client.file_metadata(filename)
        except MoonrakerError as exc:
            if exc.status == 404:
                await asyncio.to_thread(self._set_fields, job_id, archive_state="missing",
                                        archive_error="File no longer exists on the printer")
            else:
                await asyncio.to_thread(self._set_fields, job_id, archive_state="error", archive_error=str(exc)[:500])
            return
        size = int(current.get("size") or 0)
        modified = to_float(current.get("modified")) or 0.0
        job_modified = to_float(meta.get("modified"))
        job_size = meta.get("size")
        if (job_modified and modified and abs(job_modified - modified) > 2) or (job_size and size and job_size != size):
            await asyncio.to_thread(self._set_fields, job_id, archive_state="changed",
                                    archive_error="File was modified on the printer after this print")
            return

        cached_blob = await asyncio.to_thread(self._cached_blob, conn.id, filename, size, modified)
        try:
            if cached_blob is not None:
                await asyncio.to_thread(self._attach_cached_gcode, job_id, cached_blob)
            else:
                tmp = self.ctx.store.temp_path(".gcode")
                try:
                    async with self._download_locks[conn.id]:
                        await conn.client.download("gcodes", filename, tmp)
                    await asyncio.to_thread(self._store_gcode, job_id, conn.id, tmp, filename, size, modified)
                finally:
                    tmp.unlink(missing_ok=True)
        except MoonrakerError as exc:
            await asyncio.to_thread(self._set_fields, job_id, archive_state="error", archive_error=str(exc)[:500])
        except Exception as exc:
            log.exception("archiving job %s failed", job_id)
            await asyncio.to_thread(self._set_fields, job_id, archive_state="error", archive_error=str(exc)[:500])

    def _cached_blob(self, printer_id: int, path: str, size: int, modified: float) -> int | None:
        with self.db.session() as s:
            row = s.get(RemoteFileCache, (printer_id, path, size, modified))
            if row is None:
                return None
            blob = s.get(StoredFile, row.file_id)
            if blob is None or not self.ctx.store.path(blob.sha256, blob.compressed).exists():
                return None
            return blob.id

    def _store_gcode(self, job_id: int, printer_id: int, tmp: Path, filename: str, size: int, modified: float) -> None:
        with open(tmp, "rb") as fh:
            info = parse_gcode_file(fh)
        with self.db.session() as s:
            blob = self.ctx.store.ingest_path(s, tmp, name=basename(filename), mime="text/x-gcode", compress=True)
            s.merge(RemoteFileCache(printer_id=printer_id, path=filename, size=size, modified=modified, file_id=blob.id))
            self._apply_gcode_info(s, s.get(Job, job_id), info, blob)
            s.commit()

    def _attach_cached_gcode(self, job_id: int, blob_id: int) -> None:
        with self.db.session() as s:
            blob = s.get(StoredFile, blob_id)
            info = parse_gcode_stream(self.ctx.store.iter_chunks(blob))
            self._apply_gcode_info(s, s.get(Job, job_id), info, blob)
            s.commit()

    def reparse(self, job_id: int) -> bool:
        """Re-extract settings from an already archived G-code file."""
        with self.db.session() as s:
            job = s.get(Job, job_id)
            if job is None or job.gcode_file_id is None:
                return False
            blob = s.get(StoredFile, job.gcode_file_id)
            info = parse_gcode_stream(self.ctx.store.iter_chunks(blob))
            self._apply_gcode_info(s, job, info, blob)
            for filament in [f for f in job.filaments if f.source == "slicer"]:
                s.delete(filament)
            s.commit()
        self._ensure_slicer_filaments(job_id)
        self._finalize_usage(job_id)
        self.ctx.parts.assign_job(job_id)
        return True

    def _apply_gcode_info(self, s, job: Job, info: GcodeInfo, blob: StoredFile) -> None:
        job.gcode_file_id = blob.id
        job.archive_state = "archived"
        job.archive_error = None
        thumb = info.best_thumbnail()
        if thumb is not None:
            thumb_blob = self.ctx.store.ingest_bytes(s, thumb.data, name=f"thumb.{thumb.format}", mime=thumb.mime)
            job.thumbnail_file_id = thumb_blob.id
        if info.slicer:
            job.slicer = info.slicer
            job.slicer_version = info.slicer_version or job.slicer_version
        cfg = info.config
        job.print_profile = clean_setting(cfg.get("print_settings_id")) or job.print_profile
        job.filament_profile = clean_setting(cfg.get("filament_settings_id")) or job.filament_profile
        job.printer_profile = clean_setting(cfg.get("printer_settings_id")) or job.printer_profile
        if info.objects:
            job.objects = info.objects
        job.object_bounds = info.object_bounds
        job.revision_key = revision_key_from_gcode(info)
        job.object_height = job.object_height or info.max_z
        job.estimated_time = job.estimated_time or info.estimated_time
        job.layer_count = job.layer_count or info.layer_count
        job.layer_height = job.layer_height or to_float(cfg.get("layer_height"))
        job.first_layer_height = job.first_layer_height or to_float(
            cfg.get("initial_layer_print_height") or cfg.get("first_layer_height"))
        job.nozzle_diameter = job.nozzle_diameter or to_float(str(cfg.get("nozzle_diameter", "")).split(",")[0])
        if cfg or info.header:
            existing = s.get(JobSettings, job.id)
            if existing is None:
                s.add(JobSettings(job_id=job.id, config=cfg, header=info.header))
            else:
                existing.config = cfg
                existing.header = info.header

    async def _moonraker_thumbnail(self, conn: "PrinterConnection", job_id: int) -> None:
        with self.db.session() as s:
            job = s.get(Job, job_id)
            meta = job.remote_metadata or {}
            filename = job.filename
        thumbs = [t for t in meta.get("thumbnails") or [] if isinstance(t, dict) and t.get("relative_path")]
        if not thumbs:
            return
        best = max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
        directory = posixpath.dirname(filename)
        path = posixpath.join(directory, best["relative_path"]) if directory else best["relative_path"]
        tmp = self.ctx.store.temp_path()
        try:
            await conn.client.download("gcodes", path, tmp, max_bytes=MAX_THUMBNAIL_BYTES)
            data = tmp.read_bytes()
            kind = _sniff_image(data)
            if kind is None:
                return

            def _save() -> None:
                with self.db.session() as s:
                    blob = self.ctx.store.ingest_bytes(s, data, name=f"thumb.{kind}")
                    s.get(Job, job_id).thumbnail_file_id = blob.id
                    s.commit()

            await asyncio.to_thread(_save)
        except MoonrakerError:
            pass
        finally:
            tmp.unlink(missing_ok=True)

    def _ensure_slicer_filaments(self, job_id: int) -> None:
        with self.db.session() as s:
            job = s.get(Job, job_id)
            if job is None or job.filaments:
                return
            settings = s.get(JobSettings, job_id)
            config = settings.config if settings else {}
            header = (settings.header or {}) if settings else {}
            records = filaments_from_slicer(config, header, job.remote_metadata or {})
            for record in records:
                job.filaments.append(JobFilament(**record))
            s.commit()

    async def _capture_spools(self, conn: "PrinterConnection", job_id: int, spool_ids: list[int]) -> None:
        spools = []
        for spool_id in spool_ids:
            try:
                spool = await conn.client.spoolman_get(f"/v1/spool/{int(spool_id)}")
                if isinstance(spool, dict):
                    spools.append(spool)
            except (MoonrakerError, ValueError) as exc:
                log.info("[%s] couldn't fetch spool %s: %s", conn.config.name, spool_id, exc)
                spools.append({"id": int(spool_id)})
        if spools:
            await asyncio.to_thread(self._attach_spools, job_id, spools)

    def _attach_spools(self, job_id: int, spools: list[dict[str, Any]]) -> None:
        with self.db.session() as s:
            job = s.get(Job, job_id)
            if job is None:
                return
            ids = list(job.spool_ids or [])
            for spool in spools:
                record = spool_to_filament(spool)
                sid = record["spool_id"]
                if sid not in ids:
                    ids.append(sid)
                existing = next((f for f in job.filaments if f.spool_id == sid), None)
                if existing is None:
                    free = [f for f in job.filaments if f.spool_id is None and f.source == "slicer"]
                    material = (record.get("material") or "").lower()
                    if len(job.filaments) == 1 and free:
                        existing = free[0]
                    else:
                        existing = next((f for f in free if (f.material or "").lower() == material and material), None)
                if existing is None:
                    existing = JobFilament(slot=max((f.slot for f in job.filaments), default=-1) + 1)
                    job.filaments.append(existing)
                existing.source = "spoolman"
                for key in ("material", "name", "vendor", "color_hex", "density", "diameter", "spool_id", "spool"):
                    if record.get(key) is not None:
                        setattr(existing, key, record[key])
                if record.get("cost_per_kg") is not None:
                    existing.cost_per_kg = record["cost_per_kg"]
            job.spool_ids = ids
            s.commit()

    def _finalize_usage(self, job_id: int) -> None:
        with self.db.session() as s:
            job = s.get(Job, job_id)
            if job is None or not job.filaments:
                return
            actual = job.filament_used_mm
            if actual is None:
                return
            if len(job.filaments) == 1:
                f = job.filaments[0]
                f.used_mm = actual
                f.used_g = _grams_for(f, actual)
            else:
                est_total = sum(f.estimated_mm or 0 for f in job.filaments)
                if est_total <= 0:
                    return
                ratio = actual / est_total
                for f in job.filaments:
                    if f.estimated_mm:
                        f.used_mm = f.estimated_mm * ratio
                        f.used_g = _grams_for(f, f.used_mm)
            s.commit()

    async def _snapshot(self, conn: "PrinterConnection", job_id: int) -> None:
        url = conn.config.snapshot_url
        if not url:
            try:
                cams = await conn.client.webcams()
            except MoonrakerError:
                cams = []
            cam = next((c for c in cams if c.get("enabled", True) and c.get("snapshot_url")), None)
            url = cam.get("snapshot_url") if cam else None
        if not url:
            return
        if "://" in url:
            candidates = [url]
        else:
            # Relative webcam URLs are usually served by nginx on the web UI's port, not
            # Moonraker's; fall back to the Moonraker origin for setups without a proxy.
            path = "/" + url.lstrip("/")
            candidates = list(dict.fromkeys([web_origin(conn.client.base_url) + path, conn.client.base_url + path]))
        tmp = self.ctx.store.temp_path()
        try:
            for candidate in candidates:
                try:
                    await conn.client.download_url(candidate, tmp, max_bytes=MAX_SNAPSHOT_BYTES)
                except MoonrakerError as exc:
                    log.info("[%s] snapshot from %s failed: %s", conn.config.name, candidate, exc)
                    continue
                data = tmp.read_bytes()
                kind = _sniff_image(data)
                if kind is None:
                    log.info("[%s] snapshot URL %s did not return an image", conn.config.name, candidate)
                    continue
                await asyncio.to_thread(self._add_attachment_bytes, job_id, data, "snapshot",
                                        f"finished.{kind}", None)
                return
        finally:
            tmp.unlink(missing_ok=True)

    def _add_attachment_bytes(self, job_id: int, data: bytes, kind: str, name: str, remote_path: str | None) -> None:
        with self.db.session() as s:
            blob = self.ctx.store.ingest_bytes(s, data, name=name)
            s.add(Attachment(job_id=job_id, file_id=blob.id, kind=kind, name=name, remote_path=remote_path))
            s.commit()

    def _add_attachment_path(self, job_id: int, path: Path, kind: str, name: str, remote_path: str | None) -> None:
        with self.db.session() as s:
            blob = self.ctx.store.ingest_path(s, path, name=name, compress=False, move=True)
            s.add(Attachment(job_id=job_id, file_id=blob.id, kind=kind, name=name, remote_path=remote_path))
            s.commit()

    # -- timelapse -------------------------------------------------------------------------

    def ensure_timelapse_poller(self, conn: "PrinterConnection") -> None:
        task = self._timelapse_tasks.get(conn.id)
        if task is not None and not task.done():
            self._timelapse_wakeups[conn.id].set()
            return
        self._timelapse_tasks[conn.id] = self.ctx.spawn(self._timelapse_loop(conn), f"timelapse-{conn.id}")

    def wake_timelapse_poller(self, conn: "PrinterConnection") -> None:
        self.ensure_timelapse_poller(conn)

    async def _timelapse_loop(self, conn: "PrinterConnection") -> None:
        wakeup = self._timelapse_wakeups[conn.id]
        first = True
        while conn.connection == "online" or first:
            first = False
            remaining = await self.check_timelapses(conn)
            if remaining == 0:
                return
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass
            wakeup.clear()
            await asyncio.sleep(2)  # let the file finish moving into place

    async def check_timelapses(self, conn: "PrinterConnection") -> int:
        """Attach rendered timelapses to jobs waiting for one. Returns the number still waiting."""
        with self.db.session() as s:
            waiting = s.execute(select(Job.id, Job.filename, Job.start_time, Job.end_time).where(
                Job.printer_id == conn.id, Job.timelapse_state == "waiting")).all()
            used = set(s.execute(select(Attachment.remote_path).join(Job).where(
                Job.printer_id == conn.id, Attachment.kind == "timelapse")).scalars())
        if not waiting:
            return 0
        try:
            files = await conn.client.list_files("timelapse")
        except MoonrakerError as exc:
            if exc.status in (400, 404):
                files = []
            else:
                return len(waiting)
        deadline = self.ctx.settings.timelapse_wait_minutes * 60
        still_waiting = 0
        names = {item.get("path"): item for item in files}
        for job_id, filename, start, end in waiting:
            match = match_timelapse(files, filename, start, end, used)
            if match is None:
                if now() - (end or start) > deadline:
                    await asyncio.to_thread(self._set_fields, job_id, timelapse_state="not_found")
                    self._publish(job_id)
                else:
                    still_waiting += 1
                continue
            path = match.get("path")
            used.add(path)
            try:
                await self._download_timelapse(conn, job_id, path, names)
                await asyncio.to_thread(self._set_fields, job_id, timelapse_state="found")
            except MoonrakerError as exc:
                log.warning("[%s] timelapse download failed: %s", conn.config.name, exc)
                still_waiting += 1
                continue
            self._publish(job_id)
        return still_waiting

    async def _download_timelapse(self, conn: "PrinterConnection", job_id: int, path: str,
                                  listing: dict[str, Any]) -> None:
        tmp = self.ctx.store.temp_path(Path(path).suffix)
        try:
            async with self._download_locks[conn.id]:
                await conn.client.download("timelapse", path, tmp)
            await asyncio.to_thread(self._add_attachment_path, job_id, tmp, "timelapse", basename(path), path)
        finally:
            tmp.unlink(missing_ok=True)
        preview = path.rsplit(".", 1)[0] + ".jpg"
        if preview in listing:
            tmp = self.ctx.store.temp_path(".jpg")
            try:
                await conn.client.download("timelapse", preview, tmp, max_bytes=MAX_SNAPSHOT_BYTES)
                await asyncio.to_thread(self._add_attachment_path, job_id, tmp, "timelapse_preview",
                                        basename(preview), preview)
            except MoonrakerError:
                pass
            finally:
                tmp.unlink(missing_ok=True)

    # -- user actions ---------------------------------------------------------------------

    async def refresh(self, job_id: int) -> None:
        """Retry archiving / timelapse lookup for a job (user-triggered)."""
        with self.db.session() as s:
            job = s.get(Job, job_id)
            if job is None:
                raise LookupError("job not found")
            printer_id = job.printer_id
            if job.archive_state in ("error", "missing", "disabled", "changed"):
                job.archive_state = "pending"
            if job.timelapse_state in ("not_found", "none") and job.status in TERMINAL_STATUSES:
                job.timelapse_state = "waiting"
            s.commit()
        conn = self.ctx.printers.get(printer_id)
        if conn is None or conn.connection != "online":
            raise RuntimeError("printer is not connected")
        await self.process(conn, job_id, live=False, backfill=True)
        await self.check_timelapses(conn)
        self._publish(job_id)

    async def reprint(self, job_id: int, printer_id: int | None, start: bool) -> dict[str, Any]:
        with self.db.session() as s:
            job = s.get(Job, job_id)
            if job is None:
                raise LookupError("job not found")
            if job.gcode_file_id is None:
                raise ValueError("this job has no archived G-code")
            blob = s.get(StoredFile, job.gcode_file_id)
            target_printer = printer_id or job.printer_id
            filename = basename(job.filename)
        conn = self.ctx.printers.get(target_printer)
        if conn is None or conn.connection != "online":
            raise RuntimeError("printer is not connected")
        if start and (conn.klippy_state != "ready" or conn.print_state in ("printing", "paused")):
            raise RuntimeError("printer is busy or not ready")
        path, is_temp = await asyncio.to_thread(self.ctx.store.materialize, blob)
        try:
            result = await conn.client.upload_gcode(path, f"layerlog/{filename}", start_print=start)
        finally:
            if is_temp:
                path.unlink(missing_ok=True)
        item = result.get("item") or {}
        if item.get("path") and item.get("size") is not None and item.get("modified") is not None:
            def _cache() -> None:
                with self.db.session() as s:
                    s.merge(RemoteFileCache(printer_id=conn.id, path=item["path"], size=int(item["size"]),
                                            modified=float(item["modified"]), file_id=blob.id))
                    s.commit()
            await asyncio.to_thread(_cache)
        return {"path": item.get("path"), "print_started": bool(result.get("print_started")),
                "printer_id": conn.id}


def _grams_for(f: JobFilament, mm: float | None) -> float | None:
    if mm is None:
        return None
    if f.estimated_g and f.estimated_mm:
        return round(f.estimated_g / f.estimated_mm * mm, 2)
    density = f.density or DEFAULT_DENSITY.get((f.material or "").upper().split("-")[0].strip())
    grams = filament_grams(mm, f.diameter, density)
    return round(grams, 2) if grams is not None else None


__all__ = ["JobService", "match_timelapse", "TERMINAL_STATUSES", "FAILED_STATUSES"]
