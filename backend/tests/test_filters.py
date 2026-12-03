"""Hiding failed and cancelled prints in Print history and the Library."""

import time

import httpx

from devtools import samples
from devtools.fake_moonraker import Sim, create_app as create_fake
from layerlog.config import Settings
from layerlog.main import create_app

from .conftest import ServerThread, wait_for


def test_hide_failed_and_cancelled(tmp_path):
    sim = Sim("voron", ["history", "file_manager"])
    now = time.time()
    for n, status in enumerate(["completed", "cancelled", "error", "completed", "error"]):
        sim.add_file(f"p{n}.gcode", samples.orca_gcode(body_lines=5), modified=now - 9000)
        sim.finish_job(sim.new_job(f"p{n}.gcode", now - 8000 + n * 100), status, now - 7000 + n * 100)
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=0.0, log_level="WARNING")
    with ServerThread(create_fake(sim)) as fake, ServerThread(create_app(settings)) as app, \
            httpx.Client(base_url=app.url, timeout=30) as api:
        api.post("/api/printers", json={"name": "Voron", "url": fake.url})
        jobs = wait_for(lambda: (r := api.get("/api/jobs").json())["total"] == 5 and r["items"], message="import")
        ids = {j["filename"]: j["id"] for j in jobs}
        # your own verdict counts: a "completed" print you marked failed, an error you marked good
        api.patch(f"/api/jobs/{ids['p3.gcode']}", json={"outcome": "failed"})
        api.patch(f"/api/jobs/{ids['p4.gcode']}", json={"outcome": "success"})

        def names(path, **params):
            data = api.get(path, params=params).json()
            return sorted(j["filename"] for j in (data["items"] if "items" in data else data["prints"]))

        assert names("/api/jobs") == ["p0.gcode", "p1.gcode", "p2.gcode", "p3.gcode", "p4.gcode"]
        assert names("/api/jobs", hide="failed") == ["p0.gcode", "p1.gcode", "p4.gcode"]
        assert names("/api/jobs", hide="cancelled") == ["p0.gcode", "p2.gcode", "p3.gcode", "p4.gcode"]
        assert names("/api/jobs", hide="failed,cancelled") == ["p0.gcode", "p4.gcode"]
        assert api.get("/api/jobs", params={"hide": "failed"}).json()["total"] == 3
        library = {"view": "all", "mode": "prints"}
        assert names("/api/library", **library, hide="failed,cancelled") == ["p0.gcode", "p4.gcode"]
        listing = api.get("/api/library", params={**library, "hide": "cancelled"}).json()
        assert listing["total_prints"] == 4
        assert api.get("/api/jobs", params={"hide": "printing"}).status_code == 400
