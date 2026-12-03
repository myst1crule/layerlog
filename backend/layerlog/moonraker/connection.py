"""A persistent JSON-RPC websocket connection to one Moonraker instance."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .. import __version__
from .client import MoonrakerClient, MoonrakerError, websocket_url

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

CLOCK_WARN_SECONDS = 300


def describe_offset(seconds: float) -> str:
    """-5_270_400 -> "61 days behind"."""
    span = abs(seconds)
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if span >= size:
            count = round(span / size)
            break
    else:
        unit, count = "second", round(span)
    return f"{count} {unit}{'' if count == 1 else 's'} {'ahead' if seconds > 0 else 'behind'}"


SUBSCRIBE_OBJECTS: dict[str, list[str] | None] = {
    "print_stats": None,
    "virtual_sdcard": ["progress", "is_active", "file_position"],
    "display_status": ["progress", "message"],
    "extruder": ["temperature", "target"],
    "heater_bed": ["temperature", "target"],
    "webhooks": ["state", "state_message"],
}


@dataclass
class PrinterConfig:
    id: int
    name: str
    url: str
    api_key: str | None
    archive_gcode: bool
    capture_timelapse: bool
    snapshot_on_finish: bool
    snapshot_url: str | None


class PrinterConnection:
    def __init__(self, ctx: "AppContext", config: PrinterConfig) -> None:
        self.ctx = ctx
        self.config = config
        self.client = MoonrakerClient(config.url, config.api_key)
        self.connection = "connecting"
        self.error: str | None = None
        self.klippy_state: str | None = None
        self.klippy_message: str | None = None
        self.components: set[str] = set()
        self.status: dict[str, dict[str, Any]] = {}
        self.server_info: dict[str, Any] = {}
        self.clock_offset: float | None = None  # printer clock minus ours, seconds
        self.import_progress: dict[str, int] | None = None  # history being processed: {"done", "total"}
        self.printer_info: dict[str, Any] = {}
        self.current_job_id: int | None = None
        self.current_job_estimate: float | None = None
        self.current_job_thumbnail: int | None = None
        self._ws = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._task: asyncio.Task | None = None
        self._publish_handle: asyncio.TimerHandle | None = None
        self._last_publish = 0.0
        self._stopping = False

    @property
    def id(self) -> int:
        return self.config.id

    @property
    def has_history(self) -> bool:
        return "history" in self.components

    @property
    def has_spoolman(self) -> bool:
        return "spoolman" in self.components

    @property
    def has_timelapse(self) -> bool:
        return "timelapse" in self.components

    @property
    def print_state(self) -> str | None:
        return self.status.get("print_stats", {}).get("state")

    # -- lifecycle ------------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"printer-{self.id}")

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        await self.client.aclose()
        if self._publish_handle:
            self._publish_handle.cancel()

    async def _run(self) -> None:
        backoff = 2.0
        while not self._stopping:
            started = time.monotonic()
            try:
                await self._connect_once()
                self.error = None
            except asyncio.CancelledError:
                raise
            except (OSError, WebSocketException, MoonrakerError, asyncio.TimeoutError) as exc:
                self.error = f"{exc.__class__.__name__}: {exc}" if str(exc) else exc.__class__.__name__
                log.info("[%s] connection error: %s", self.config.name, self.error)
            except Exception as exc:  # pragma: no cover - defensive
                self.error = f"{exc.__class__.__name__}: {exc}"
                log.exception("[%s] unexpected connection failure", self.config.name)
            self.connection = "offline"
            self.klippy_state = None
            self.publish(force=True)
            if time.monotonic() - started > 60:
                backoff = 2.0
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _connect_once(self) -> None:
        headers = {"X-Api-Key": self.config.api_key} if self.config.api_key else {}
        self.connection = "connecting"
        self.publish(force=True)
        async with connect(websocket_url(self.client.base_url), additional_headers=headers,
                           max_size=64 * 1024 * 1024, open_timeout=10, ping_interval=20,
                           ping_timeout=20) as ws:
            self._ws = ws
            reader = asyncio.create_task(self._reader(ws))
            try:
                await self._on_connected()
                await reader
            finally:
                reader.cancel()
                self._ws = None
                for fut in self._pending.values():
                    if not fut.done():
                        fut.set_exception(MoonrakerError("connection closed"))
                self._pending.clear()

    async def _on_connected(self) -> None:
        identify: dict[str, Any] = {
            "client_name": "Layerlog",
            "version": __version__,
            "type": "other",
            "url": "http://localhost/layerlog",
        }
        if self.config.api_key:
            identify["api_key"] = self.config.api_key
        await self.call("server.connection.identify", identify)
        self.server_info = await self.call("server.info")
        self.clock_offset = await self.client.clock_offset()
        if self.clock_offset is not None and abs(self.clock_offset) > CLOCK_WARN_SECONDS:
            log.warning("[%s] printer clock is %s", self.config.name, describe_offset(self.clock_offset))
        self.components = set(self.server_info.get("components", []))
        self.klippy_state = self.server_info.get("klippy_state")
        self.connection = "online"
        if self.klippy_state == "ready":
            await self._subscribe()
        self.publish(force=True)
        await self.ctx.printers.save_info(self)
        if self.has_history:
            self.ctx.spawn(self.ctx.jobs.sync_history(self), f"sync-{self.id}")
        else:
            log.warning("[%s] Moonraker [history] component is not enabled; prints won't be recorded",
                        self.config.name)
        self.ctx.jobs.ensure_timelapse_poller(self)

    async def _subscribe(self) -> None:
        try:
            self.printer_info = await self.call("printer.info")
            self.klippy_message = self.printer_info.get("state_message")
            result = await self.call("printer.objects.subscribe", {"objects": SUBSCRIBE_OBJECTS})
            self.status = result.get("status", {})
        except MoonrakerError as exc:
            log.info("[%s] subscribe failed: %s", self.config.name, exc)

    # -- JSON-RPC ---------------------------------------------------------------------

    async def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> Any:
        ws = self._ws
        if ws is None:
            raise MoonrakerError("not connected")
        req_id = next(self._ids)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": req_id}
        if params is not None:
            message["params"] = params
        try:
            await ws.send(json.dumps(message))
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(req_id, None)

    async def _reader(self, ws) -> None:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                fut = self._pending.get(msg["id"])
                if fut and not fut.done():
                    if "error" in msg:
                        err = msg["error"] or {}
                        fut.set_exception(MoonrakerError(err.get("message", "error"), err.get("code")))
                    else:
                        fut.set_result(msg["result"])
            elif "method" in msg:
                try:
                    self._on_notification(msg["method"], msg.get("params") or [])
                except Exception:  # pragma: no cover - defensive
                    log.exception("[%s] failed handling %s", self.config.name, msg.get("method"))

    def _on_notification(self, method: str, params: list[Any]) -> None:
        first = params[0] if params else {}
        jobs = self.ctx.jobs
        if method == "notify_status_update":
            for obj, fields in (first or {}).items():
                if isinstance(fields, dict):
                    self.status.setdefault(obj, {}).update(fields)
            self.publish()
        elif method == "notify_history_changed":
            action, job = first.get("action"), first.get("job")
            if action and job:
                self.ctx.spawn(jobs.handle_history_event(self, action, job), f"history-{self.id}")
        elif method == "notify_klippy_ready":
            self.klippy_state = "ready"
            self.ctx.spawn(self._after_ready(), f"ready-{self.id}")
        elif method in ("notify_klippy_shutdown", "notify_klippy_disconnected"):
            self.klippy_state = "shutdown" if method.endswith("shutdown") else "disconnected"
            self.publish(force=True)
        elif method == "notify_timelapse_event":
            if isinstance(first, dict) and first.get("action") == "render" and first.get("status") == "success":
                self.ctx.jobs.wake_timelapse_poller(self)
        elif method == "notify_filelist_changed":
            item = first.get("item") or {}
            if item.get("root") == "timelapse" and first.get("action") in ("create_file", "move_file"):
                self.ctx.jobs.wake_timelapse_poller(self)
        elif method == "notify_active_spool_set":
            self.ctx.spawn(jobs.on_spool_changed(self, first.get("spool_id")), f"spool-{self.id}")

    async def _after_ready(self) -> None:
        await self._subscribe()
        self.publish(force=True)

    # -- live status --------------------------------------------------------------------

    def publish(self, force: bool = False) -> None:
        """Push live status to browsers, throttled to ~1 Hz unless forced."""
        loop = asyncio.get_running_loop()
        elapsed = time.monotonic() - self._last_publish
        if force or elapsed >= 1.0:
            if self._publish_handle:
                self._publish_handle.cancel()
                self._publish_handle = None
            self._last_publish = time.monotonic()
            self.ctx.bus.publish("printer_status", self.snapshot())
        elif self._publish_handle is None:
            self._publish_handle = loop.call_later(1.0 - elapsed, self._delayed_publish)

    def _delayed_publish(self) -> None:
        self._publish_handle = None
        self._last_publish = time.monotonic()
        self.ctx.bus.publish("printer_status", self.snapshot())

    def snapshot(self) -> dict[str, Any]:
        ps = self.status.get("print_stats", {})
        vsd = self.status.get("virtual_sdcard", {})
        ds = self.status.get("display_status", {})
        state = ps.get("state") if self.klippy_state == "ready" else None
        progress = ds.get("progress") or vsd.get("progress") or 0.0
        duration = ps.get("print_duration") or 0.0
        eta = None
        if state in ("printing", "paused") and progress > 0:
            estimates = []
            if progress > 0.02:
                estimates.append(duration / progress - duration)
            if self.current_job_estimate:
                estimates.append(self.current_job_estimate - duration)
            estimates = [e for e in estimates if e >= 0]
            eta = sum(estimates) / len(estimates) if estimates else None
        temps = {}
        for heater in ("extruder", "heater_bed"):
            if heater in self.status:
                temps[heater] = {
                    "temperature": self.status[heater].get("temperature"),
                    "target": self.status[heater].get("target"),
                }
        info = ps.get("info") or {}
        warnings = []
        if self.connection == "online" and not self.has_history:
            warnings.append("Moonraker's [history] component is disabled, so prints can't be recorded.")
        if self.connection == "online" and self.clock_offset is not None and abs(self.clock_offset) > CLOCK_WARN_SECONDS:
            warnings.append(f"This printer's clock is {describe_offset(self.clock_offset)}. Moonraker dates prints with "
                            "it, so they show up with the wrong date here and in its own history. Turn on automatic "
                            "time (NTP) on the printer and make sure it can reach the internet.")
        return {
            "printer_id": self.id,
            "name": self.config.name,
            "connection": self.connection,
            "error": self.error,
            "klippy_state": self.klippy_state,
            "klippy_message": self.klippy_message if self.klippy_state not in (None, "ready") else None,
            "state": state,
            "filename": ps.get("filename") or None,
            "progress": progress,
            "print_duration": duration,
            "total_duration": ps.get("total_duration"),
            "filament_used": ps.get("filament_used"),
            "eta": eta,
            "message": ds.get("message") or ps.get("message") or None,
            "current_layer": info.get("current_layer"),
            "total_layer": info.get("total_layer"),
            "temps": temps,
            "current_job_id": self.current_job_id if state in ("printing", "paused") else None,
            "thumbnail_file_id": self.current_job_thumbnail if state in ("printing", "paused") else None,
            "features": {
                "history": self.has_history,
                "spoolman": self.has_spoolman,
                "timelapse": self.has_timelapse,
            },
            "warnings": warnings,
            "import_progress": self.import_progress,
        }
