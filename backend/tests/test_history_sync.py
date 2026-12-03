"""History import against Moonraker setups that behave differently from the reference one."""

import time

import httpx
import pytest

from devtools import samples
from devtools.fake_moonraker import Sim, create_app as create_fake
from layerlog.config import Settings
from layerlog.main import create_app

from .conftest import ServerThread, wait_for


def _settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                    auth_username=None, auth_password=None, timelapse_wait_minutes=0.0, log_level="WARNING")


def _history(sim: Sim, count: int, newest: float) -> None:
    data = samples.orca_gcode(body_lines=5)
    for n in range(count):
        start = newest - (count - 1 - n) * 3600
        sim.add_file(f"part_{n}.gcode", data, modified=start - 60)
        job = sim.new_job(f"part_{n}.gcode", start)
        sim.finish_job(job, "completed", start + 1800)


@pytest.fixture
def connect(tmp_path):
    stack = []

    def _connect(sim: Sim):
        fake = ServerThread(create_fake(sim)).__enter__()
        app = ServerThread(create_app(_settings(tmp_path))).__enter__()
        api = httpx.Client(base_url=app.url, timeout=30)
        stack.extend([api.close, lambda: app.__exit__(None, None, None), lambda: fake.__exit__(None, None, None)])
        printer = api.post("/api/printers", json={"name": "Hi", "url": fake.url}).json()
        wait_for(lambda: api.get("/api/printers").json()[0]["status"]["connection"] == "online", message="online")
        return api, printer, fake

    yield _connect
    for close in stack:
        close()


def test_imports_everything_whatever_the_page_size_or_order(connect):
    """A server that returns at most 50 entries per page, oldest first: before the fix only the
    oldest page was imported, so the newest prints shown were months old."""
    sim = Sim("hi", ["history", "file_manager"])
    newest = time.time() - 600
    _history(sim, 130, newest)
    sim.history_page_cap = 50
    sim.history_ignores_order = True
    api, _printer, _fake = connect(sim)
    jobs = wait_for(lambda: (r := api.get("/api/jobs", params={"limit": 5}).json())["total"] == 130 and r,
                    timeout=60, message="all 130 prints imported")
    assert jobs["items"][0]["filename"] == "part_129.gcode"
    assert abs(jobs["items"][0]["start_time"] - newest) < 1


def test_long_history_is_listed_at_once_and_processed_newest_first(connect):
    """A printer with a long history and slow downloads: every print must be listed within
    seconds (before the fix, prints appeared one by one, oldest first, as each G-code was
    downloaded, so the newest were missing for a long time)."""
    sim = Sim("hi", ["history", "file_manager"])
    newest = time.time() - 600
    _history(sim, 30, newest)
    sim.download_delay = 0.4  # 30 prints: ~12 s of downloads
    api, _printer, _fake = connect(sim)
    jobs = wait_for(lambda: (r := api.get("/api/jobs", params={"limit": 1}).json())["total"] == 30 and r,
                    timeout=5, message="all 30 prints listed")
    assert jobs["items"][0]["filename"] == "part_29.gcode"
    progress = wait_for(lambda: api.get("/api/printers").json()[0]["status"]["import_progress"],
                        timeout=5, message="import progress shown")
    assert progress["total"] == 30 and progress["done"] < 30
    # the newest prints are processed first
    wait_for(lambda: len(sim.downloads) >= 3, timeout=10, message="downloads started")
    assert sim.downloads[:3] == ["part_29.gcode", "part_28.gcode", "part_27.gcode"]
    wait_for(lambda: api.get("/api/printers").json()[0]["status"]["import_progress"] is None,
             timeout=40, message="import finished")
    assert sorted(sim.downloads) == sorted(f"part_{n}.gcode" for n in range(30))


def test_deleted_print_is_not_imported_again(connect):
    sim = Sim("hi", ["history", "file_manager"])
    _history(sim, 3, time.time() - 600)
    api, printer, _fake = connect(sim)
    jobs = wait_for(lambda: (r := api.get("/api/jobs").json())["total"] == 3 and r["items"], message="imported")
    newest = jobs[0]
    assert api.delete(f"/api/jobs/{newest['id']}").status_code == 204

    # a new print arrives and the history is synced again: the deleted one stays gone
    sim.add_file("part_new.gcode", samples.orca_gcode(body_lines=5))
    job = sim.new_job("part_new.gcode", time.time() - 60)
    sim.finish_job(job, "completed", time.time() - 30)
    api.post(f"/api/printers/{printer['id']}/sync")
    names = wait_for(lambda: (r := {j["filename"] for j in api.get("/api/jobs").json()["items"]})
                     and "part_new.gcode" in r and r, message="synced")
    assert newest["filename"] not in names and len(names) == 3


def test_warns_when_the_printer_clock_is_wrong(connect):
    sim = Sim("hi", ["history", "file_manager"])
    sim.clock_offset = -61 * 86400
    api, _printer, _fake = connect(sim)
    warnings = api.get("/api/printers").json()[0]["status"]["warnings"]
    assert any("clock is 61 days behind" in w for w in warnings), warnings


def test_no_clock_warning_when_the_clock_is_right(connect):
    sim = Sim("hi", ["history", "file_manager"])
    api, _printer, _fake = connect(sim)
    assert not any("clock" in w for w in api.get("/api/printers").json()[0]["status"]["warnings"])
