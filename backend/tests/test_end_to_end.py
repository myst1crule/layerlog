"""Full lifecycle against the simulated Moonraker: history import, live print, timelapse,
Spoolman, inbox projects, auto-linking, settings comparison and reprint."""

import time

import httpx
import pytest

from devtools import samples
from devtools.fake_moonraker import Sim, create_app as create_fake
from layerlog.config import Settings
from layerlog.main import create_app

from .conftest import ServerThread, wait_for


@pytest.fixture
def env(tmp_path):
    sim = Sim("voron")
    sim.spools = {3: {"id": 3, "price": 25.0, "initial_weight": 1000, "remaining_weight": 640,
                      "filament": {"id": 9, "name": "PolyTerra Orange", "material": "PLA", "color_hex": "f97316",
                                   "vendor": {"name": "Polymaker"}, "density": 1.24, "diameter": 1.75}}}
    # two historical prints, made while Layerlog wasn't running
    now = time.time()
    sim.add_file("benchy_PLA_1h2m.gcode", samples.orca_gcode(layer_height=0.2, infill=15), modified=now - 9000)
    sim.add_file("parts/clip.gcode", samples.orca_gcode(objects=["clip.stl_id_0_copy_0"], layer_height=0.28,
                                                        infill=40, color="#3B82F6", material="PETG"),
                 modified=now - 8000)
    sim.spool_id = 3
    old = sim.new_job("benchy_PLA_1h2m.gcode", now - 7200)
    sim.finish_job(old, "completed", now - 3500)
    sim.add_timelapse(old, now - 3450)
    sim.spool_id = None
    failed = sim.new_job("parts/clip.gcode", now - 3000)
    sim.finish_job(failed, "cancelled", now - 2500, 0.4)
    del sim.files["parts/clip.gcode"]  # deleted after printing: can't be archived

    inbox = tmp_path / "inbox"
    (inbox / "Benchy" / "originals").mkdir(parents=True)
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=inbox, inbox_scan_interval=0.5, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=1.0, log_level="WARNING")
    with ServerThread(create_fake(sim)) as fake, ServerThread(create_app(settings)) as app:
        with httpx.Client(base_url=app.url, timeout=30) as api, httpx.Client(base_url=fake.url, timeout=30) as ctl:
            yield {"sim": sim, "api": api, "ctl": ctl, "fake_url": fake.url, "inbox": inbox}


def test_full_lifecycle(env):
    api, ctl, sim, inbox = env["api"], env["ctl"], env["sim"], env["inbox"]

    # -- add printer: test connection first ------------------------------------------------
    probe = api.post("/api/printers/test", json={"url": env["fake_url"]}).json()
    assert probe["ok"] and probe["moonraker_version"] == "v0.9.3-sim"
    printer = api.post("/api/printers", json={"name": "Voron", "url": env["fake_url"]}).json()
    pid = printer["id"]

    # -- history import ----------------------------------------------------------------------
    jobs = wait_for(lambda: (r := api.get("/api/jobs").json())["total"] == 2 and r["items"], message="import")
    by_name = {j["filename"]: j for j in jobs}
    # prints are listed first and processed afterwards (G-code, filament use, timelapse):
    # wait for each one's finished state
    benchy = wait_for(lambda: (j := api.get(f"/api/jobs/{by_name['benchy_PLA_1h2m.gcode']['id']}").json())
                      ["timelapse_state"] == "found" and j["archive_state"] == "archived"
                      and j["filaments"] and j["filaments"][0]["used_g"] is not None and j,
                      message="backfilled print processed")
    assert benchy["result"] == "success"
    assert benchy["archive_state"] == "archived"
    assert benchy["gcode"]["size"] > 1000
    assert benchy["slicer"] == "OrcaSlicer"
    assert benchy["profiles"]["print"] == "0.20mm Standard @Voron"
    assert benchy["thumbnail_url"]
    kinds = sorted(a["kind"] for a in benchy["attachments"])
    assert kinds == ["timelapse", "timelapse_preview"]
    summary = {r["label"]: r["value"] for r in benchy["settings_summary"]}
    assert summary["Layer height"] == "0.2 mm"
    assert summary["Infill density"] == "15%"
    [fil] = benchy["filaments"]
    assert fil["source"] == "spoolman" and fil["spool_id"] == 3 and fil["vendor"] == "Polymaker"
    assert fil["used_g"] == pytest.approx(13.62, rel=0.01)
    assert fil["cost"] == pytest.approx(0.34, abs=0.01)

    clip = wait_for(lambda: (j := api.get(f"/api/jobs/{by_name['parts/clip.gcode']['id']}").json())
                    ["archive_state"] == "missing" and j["filaments"] and j["filaments"][0]["used_mm"] is not None
                    and j, message="cancelled print processed")
    assert clip["result"] == "cancelled"
    assert clip["archive_state"] == "missing"
    assert clip["thumbnail_url"]  # still recovered from Moonraker's .thumbs cache
    assert clip["filaments"][0]["material"] == "PETG"  # from Moonraker metadata
    assert clip["filaments"][0]["used_mm"] == pytest.approx(clip["filament_estimated_mm"] * 0.4, rel=0.01)

    # thumbnails / gcode download
    assert api.get(benchy["thumbnail_url"]).content.startswith(b"\x89PNG")
    gcode = api.get(benchy["gcode"]["url"], params={"download": 1, "name": "benchy.gcode"})
    assert gcode.status_code == 200 and b"CONFIG_BLOCK_START" in gcode.content
    video = api.get(next(a["url"] for a in benchy["attachments"] if a["kind"] == "timelapse"),
                    headers={"Range": "bytes=0-15"})
    assert video.status_code == 206 and len(video.content) == 16

    # -- live print -------------------------------------------------------------------------
    ctl.post("/_sim/files", params={"path": "benchy_PLA_1h2m.gcode"},
             content=samples.orca_gcode(layer_height=0.16, infill=25, walls=3))
    ctl.post("/_sim/spool", params={"spool_id": 3})
    ctl.post("/_sim/start", params={"filename": "benchy_PLA_1h2m.gcode"})
    live = wait_for(lambda: (r := api.get("/api/jobs", params={"result": "printing"}).json())["total"] == 1
                    and r["items"][0], message="live job")
    ctl.post("/_sim/progress", params={"progress": 0.5})
    status = wait_for(lambda: (p := api.get(f"/api/printers/{pid}").json()["status"])["progress"] == 0.5 and p,
                      message="live status")
    assert status["state"] == "printing" and status["current_job_id"] == live["id"]
    assert status["features"] == {"history": True, "spoolman": True, "timelapse": True}

    ctl.post("/_sim/finish", params={"status": "completed"})
    done = wait_for(lambda: (j := api.get(f"/api/jobs/{live['id']}").json())["timelapse_state"] == "found" and j,
                    message="live timelapse")
    assert done["result"] == "success"
    assert sorted(a["kind"] for a in done["attachments"]) == ["snapshot", "timelapse", "timelapse_preview"]
    assert done["filaments"][0]["spool_id"] == 3

    # -- compare settings between the two benchy prints ------------------------------------------
    cmp = api.get("/api/compare", params={"a": benchy["id"], "b": done["id"]}).json()
    changed = {r["key"]: (r["a"], r["b"]) for r in cmp["rows"] if r["changed"]}
    assert changed["layer_height"] == ("0.2", "0.16")
    assert changed["wall_loops"] == ("2", "3")
    assert changed["sparse_infill_density"] == ("15%", "25%")

    # -- inbox: originals + edited project auto-link to the prints -------------------------------
    (inbox / "Benchy" / "originals" / "3DBenchy.stl").write_bytes(samples.stl_cube(20))
    (inbox / "Benchy" / "benchy.3mf").write_bytes(samples.orca_3mf(object_name="Benchy.stl"))
    project = wait_for(lambda: next((p for p in api.get("/api/projects").json() if p["name"] == "Benchy"), None),
                       timeout=30, message="inbox project")
    detail = wait_for(lambda: (d := api.get(f"/api/projects/{project['id']}").json())["files"]
                      and len(d["jobs"]) == 2 and d, timeout=30, message="auto-link")
    roles = {f["name"]: f["role"] for f in detail["files"]}
    assert roles == {"originals/3DBenchy.stl": "original", "benchy.3mf": "edited"}
    linked = api.get(f"/api/jobs/{done['id']}").json()
    assert linked["project"]["name"] == "Benchy" and linked["link_source"] == "auto"
    assert linked["project_file"]["name"] == "benchy.3mf"

    edited = next(f for f in detail["files"] if f["name"] == "benchy.3mf")
    preview = api.get(f"/api/model-files/{edited['id']}/preview")
    assert preview.status_code == 200 and preview.headers["x-preview-format"] == "stl"
    assert len(preview.content) == 84 + 24 * 50

    # edit the project file -> new version
    time.sleep(1.1)
    (inbox / "Benchy" / "benchy.3mf").write_bytes(samples.orca_3mf(object_name="Benchy.stl", layer_height="0.12"))
    wait_for(lambda: any(f["version"] == 2 for f in api.get(f"/api/projects/{project['id']}").json()["files"]),
             timeout=30, message="new version")

    # -- user annotations ------------------------------------------------------------------------
    patched = api.patch(f"/api/jobs/{clip['id']}", json={"outcome": "failed", "failure_reason": "Spaghetti",
                                                         "rating": 2, "tags": ["functional", " clips "],
                                                         "notes": "Lost adhesion on layer 12"}).json()
    assert patched["result"] == "failed" and patched["tags"] == ["clips", "functional"]
    assert api.get("/api/jobs", params={"result": "failed"}).json()["total"] == 1
    assert api.get("/api/jobs", params={"tag": "clips"}).json()["total"] == 1
    assert api.get("/api/jobs", params={"material": "petg"}).json()["total"] == 1
    assert api.get("/api/jobs", params={"q": "Benchy"}).json()["total"] == 2
    photo = api.post(f"/api/jobs/{clip['id']}/attachments", files={"files": ("fail.png", samples.png(16, 16))}).json()
    assert photo[0]["kind"] == "photo"

    stats = api.get("/api/stats").json()
    assert stats["totals"]["jobs"] == 3 and stats["totals"]["success"] == 2 and stats["totals"]["failed"] == 1
    assert stats["failure_reasons"] == [{"reason": "Spaghetti", "count": 1}]
    assert {m["material"] for m in stats["by_material"]} == {"PLA", "PETG"}

    # -- reprint uploads the archived gcode and starts it --------------------------------------------
    result = api.post(f"/api/jobs/{benchy['id']}/reprint", json={"start": True}).json()
    assert result == {"path": "layerlog/benchy_PLA_1h2m.gcode", "print_started": True, "printer_id": pid}
    assert sim.files["layerlog/benchy_PLA_1h2m.gcode"]["data"] == gcode.content
    wait_for(lambda: api.get("/api/jobs", params={"result": "printing"}).json()["total"] == 1, message="reprint job")

    # -- deleting a job garbage-collects its unique blobs ---------------------------------------------
    before = api.get("/api/system").json()["storage"]["files"]
    assert api.delete(f"/api/jobs/{clip['id']}").status_code == 204
    after = api.get("/api/system").json()["storage"]["files"]
    assert after == before - 2  # the uploaded photo + clip's thumbnail (no other job shares them)


def test_sse_stream_sends_printer_status(env):
    api = env["api"]
    api.post("/api/printers", json={"name": "Voron", "url": env["fake_url"]})
    wait_for(lambda: api.get("/api/printers").json()[0]["status"]["connection"] == "online", message="online")
    with api.stream("GET", "/api/events") as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        lines = []
        for line in resp.iter_lines():
            lines.append(line)
            if line.startswith("data:") and "printer_status" in "".join(lines):
                break
    assert any(line == "event: printer_status" for line in lines)


def test_catches_up_on_print_that_finished_while_disconnected(tmp_path):
    """Moonraker (or the network) goes away mid-print; the result is reconciled on reconnect."""
    sim = Sim("ender")
    sim.add_file("part.gcode", samples.orca_gcode())
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=0.0, log_level="WARNING")
    with ServerThread(create_app(settings)) as app, httpx.Client(base_url=app.url, timeout=30) as api:
        fake = ServerThread(create_fake(sim))
        port = fake.port
        with fake, httpx.Client(base_url=fake.url, timeout=30) as ctl:
            api.post("/api/printers", json={"name": "Ender", "url": fake.url})
            wait_for(lambda: api.get("/api/printers").json()[0]["status"]["connection"] == "online", message="online")
            ctl.post("/_sim/start", params={"filename": "part.gcode"})
            job = wait_for(lambda: (r := api.get("/api/jobs").json())["total"] == 1 and r["items"][0], message="job")
            assert job["result"] == "printing"
        # printer is gone; the print finishes meanwhile
        wait_for(lambda: api.get("/api/printers").json()[0]["status"]["connection"] != "online", message="offline")
        sim.finish_job(sim.current, "completed", time.time())
        sim.current = None
        with ServerThread(create_fake(sim), port=port):
            # The status flips as soon as the history entry is updated; filament usage is
            # computed by the processing step right after, so wait for both.
            done = wait_for(lambda: (j := api.get(f"/api/jobs/{job['id']}").json())["result"] == "success"
                            and j["filaments"] and j["filaments"][0]["used_g"] is not None and j,
                            timeout=40, message="reconciled job with filament usage")
            assert done["print_duration"] > 0


def test_basic_auth(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username="admin", auth_password="s3cret", timelapse_wait_minutes=1.0,
                        log_level="WARNING")
    with ServerThread(create_app(settings)) as app, httpx.Client(base_url=app.url, timeout=10) as api:
        assert api.get("/api/health").status_code == 200  # healthchecks stay open
        denied = api.get("/api/jobs")
        assert denied.status_code == 401 and "Basic" in denied.headers["www-authenticate"]
        assert api.get("/api/jobs", auth=("admin", "wrong")).status_code == 401
        assert api.get("/api/jobs", auth=("admin", "s3cret")).status_code == 200
