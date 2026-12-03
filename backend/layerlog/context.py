"""Application-wide service container."""

from __future__ import annotations

import asyncio
import logging
from typing import Coroutine

from .config import Settings
from .db import Database
from .events import EventBus
from .storage import BlobStore

log = logging.getLogger(__name__)


class AppContext:
    def __init__(self, settings: Settings) -> None:
        from .moonraker.manager import PrinterManager
        from .services.inbox import InboxWatcher
        from .services.jobs import JobService
        from .services.duplicates import DuplicateFinder
        from .services.organize import Organizer
        from .services.parts import PartService
        from .services.projects import ProjectService
        from .services.settings import SettingsService
        from .services.slices import SliceService

        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(settings.db_path)
        self.store = BlobStore(settings.blob_dir, settings.tmp_dir)
        self.bus = EventBus()
        self.settings_store = SettingsService(self)
        self.printers = PrinterManager(self)
        self.jobs = JobService(self)
        self.projects = ProjectService(self)
        self.parts = PartService(self)
        self.slices = SliceService(self)
        self.inbox = InboxWatcher(self)
        self.organizer = Organizer(self)
        self.duplicates = DuplicateFinder(self)
        self._tasks: set[asyncio.Task] = set()

    def spawn(self, coro: Coroutine, name: str | None = None) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("background task %s failed", task.get_name(), exc_info=task.exception())

    async def start(self) -> None:
        self.db.init()
        for leftover in self.settings.tmp_dir.glob("*"):
            leftover.unlink(missing_ok=True)
        self.bus.bind(asyncio.get_running_loop())
        from .services.lineage import backfill

        self.spawn(asyncio.to_thread(backfill, self), "lineage-backfill")
        await self.printers.start()
        if self.settings.inbox_dir:
            self.spawn(self.inbox.run(), "inbox")
        self.spawn(self.organizer.run(), "organize")

    async def stop(self) -> None:
        await self.printers.stop()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self.db.engine.dispose()
