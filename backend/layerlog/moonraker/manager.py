"""Owns one PrinterConnection per enabled printer."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from ..models import Printer
from .connection import PrinterConfig, PrinterConnection

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)


def config_from_row(row: Printer) -> PrinterConfig:
    return PrinterConfig(
        id=row.id, name=row.name, url=row.url, api_key=row.api_key,
        archive_gcode=row.archive_gcode, capture_timelapse=row.capture_timelapse,
        snapshot_on_finish=row.snapshot_on_finish, snapshot_url=row.snapshot_url,
    )


class PrinterManager:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx
        self.connections: dict[int, PrinterConnection] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        with self.ctx.db.session() as s:
            rows = s.execute(select(Printer).where(Printer.enabled.is_(True))).scalars().all()
            configs = [config_from_row(r) for r in rows]
        for config in configs:
            self._start(config)

    def _start(self, config: PrinterConfig) -> None:
        conn = PrinterConnection(self.ctx, config)
        self.connections[config.id] = conn
        conn.start()

    async def stop(self) -> None:
        for conn in list(self.connections.values()):
            await conn.stop()
        self.connections.clear()

    async def reload(self, printer_id: int) -> None:
        """(Re)start the connection after a printer was created, edited or deleted."""
        async with self._lock:
            old = self.connections.pop(printer_id, None)
            if old:
                await old.stop()
            with self.ctx.db.session() as s:
                row = s.get(Printer, printer_id)
                config = config_from_row(row) if row and row.enabled else None
            if config:
                self._start(config)
            else:
                self.ctx.bus.publish("printer_status", {"printer_id": printer_id, "connection": "disabled"})

    def get(self, printer_id: int | None) -> PrinterConnection | None:
        return self.connections.get(printer_id) if printer_id is not None else None

    def status(self, printer_id: int) -> dict[str, Any]:
        conn = self.connections.get(printer_id)
        if conn is None:
            return {"printer_id": printer_id, "connection": "disabled"}
        return conn.snapshot()

    async def save_info(self, conn: PrinterConnection) -> None:
        info = {
            "moonraker_version": conn.server_info.get("moonraker_version"),
            "klipper_version": conn.printer_info.get("software_version"),
            "hostname": conn.printer_info.get("hostname"),
            "components": sorted(conn.components),
        }

        def _save() -> None:
            with self.ctx.db.session() as s:
                row = s.get(Printer, conn.id)
                if row is not None:
                    row.info = info
                    s.commit()

        await asyncio.to_thread(_save)
