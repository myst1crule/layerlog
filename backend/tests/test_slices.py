"""Slices from the OrcaSlicer plugin: 3MF stored once, linked to the prints it produced."""

import hashlib
import json
import struct

import httpx
import pytest

from devtools import samples
from devtools.fake_moonraker import Sim, create_app as create_fake
from layerlog.config import Settings
from layerlog.main import create_app

from .conftest import ServerThread, wait_for

PLATE = [("[a]_belt_clamp_x4.stl", 2, 10), ("x_carriage.stl", 1, 30)]
OBJECTS = ["[a]_belt_clamp_x4.stl_id_0_copy_0", "[a]_belt_clamp_x4.stl_id_0_copy_1", "x_carriage.stl_id_1_copy_0"]


def _gcode(**kw) -> bytes:
    return samples.orca_gcode(objects=OBJECTS, **kw)


def _send(api, output_name, gcode=None, project=None, project_name="Voron toolhead", **meta):
    data = {"output_name": output_name, "project_name": project_name, "project_path": f"/home/me/{project_name}.3mf",
            "slicer_version": "2.5.1", **meta}
    if gcode is not None:
        data["gcode_sha256"] = hashlib.sha256(gcode).hexdigest()
    files = {"project": (f"{project_name}.3mf", project, "application/octet-stream")} if project else None
    resp = api.post("/api/slices", data={"meta": json.dumps(data)}, files=files)
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.fixture
def env(tmp_path):
    sim = Sim("voron")
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=0.0, log_level="WARNING")
    with ServerThread(create_fake(sim)) as fake, ServerThread(create_app(settings)) as app, \
            httpx.Client(base_url=app.url, timeout=30) as api, httpx.Client(base_url=fake.url, timeout=30) as ctl:
        api.post("/api/printers", json={"name": "Voron", "url": fake.url})
        wait_for(lambda: api.get("/api/printers").json()[0]["status"]["connection"] == "online", message="online")
        yield api, ctl, sim, app


def _print(api, ctl, path, data):
    ctl.post("/_sim/files", params={"path": path}, content=data)
    before = api.get("/api/jobs").json()["total"]
    ctl.post("/_sim/start", params={"filename": path})
    job = wait_for(lambda: (r := api.get("/api/jobs").json())["total"] == before + 1 and r["items"][0], message="start")
    ctl.post("/_sim/finish", params={"status": "completed", "timelapse": False})
    return wait_for(lambda: (j := api.get(f"/api/jobs/{job['id']}").json())["archive_state"] == "archived"
                    and j["result"] == "success" and j["project"] and j, message="processed")


def test_slice_links_print_by_hash_and_stores_3mf_once(env):
    api, ctl, _sim, _app = env
    plate = samples.orca_3mf_plate(PLATE)
    gcode = _gcode(layer_height=0.2)
    sent = _send(api, "Voron_toolhead_plate_1.gcode", gcode, plate)
    assert sent["status"] == "waiting" and sent["project_name"] == "Voron toolhead"
    assert sent["project_file"]["version"] == 1
    assert sent["objects"] == ["[a]_belt_clamp_x4.stl", "x_carriage.stl"]

    job = _print(api, ctl, "Voron_toolhead_plate_1.gcode", gcode)
    assert job["project"]["name"] == "Voron toolhead" and job["link_source"] == "slicer"
    assert job["project_file"]["id"] == sent["project_file"]["id"]
    assert job["slice"]["match"] == "hash" and job["slice"]["project_dirty"] is False
    assert api.get("/api/slices").json()[0]["status"] == "linked"

    # slicing the same project again (another plate) doesn't store the 3MF a second time
    again = _send(api, "Voron_toolhead_plate_2.gcode", _gcode(layer_height=0.16), plate)
    assert again["project_file"]["id"] == sent["project_file"]["id"]
    files = api.get(f"/api/projects/{sent['project_id']}").json()["files"]
    assert [(f["name"], f["version"]) for f in files] == [("Voron toolhead.3mf", 1)]
    # an edited project becomes version 2
    edited = _send(api, "Voron_toolhead_plate_1.gcode", _gcode(layer_height=0.12),
                   samples.orca_3mf_plate(PLATE + [("guidler.stl", 1, 15)]))
    assert edited["project_file"]["version"] == 2

    # objects inside the 3MF, each downloadable as STL generated from the single stored file
    objects = api.get(f"/api/model-files/{sent['project_file']['id']}/objects").json()
    assert [(o["name"], o["instances"]) for o in objects] == [("[a]_belt_clamp_x4.stl", 2), ("x_carriage.stl", 1)]
    stl = api.get(f"/api/model-files/{sent['project_file']['id']}/objects/1/stl", params={"download": 1})
    assert stl.status_code == 200 and struct.unpack("<I", stl.content[80:84])[0] == 12
    assert 'filename*=UTF-8\'\'x_carriage.stl' in stl.headers["content-disposition"]
    assert api.get(f"/api/model-files/{sent['project_file']['id']}/objects/9/stl").status_code == 422


def test_name_fallback_retroactive_link_and_guards(env):
    api, ctl, _sim, _app = env
    plate = samples.orca_3mf_plate(PLATE)
    # print starts before the plugin's upload arrives, and the file was modified on the way
    # (e.g. by Moonraker's object processing), so only the name matches
    job = _print(api, ctl, "toolhead_v2.gcode", _gcode(infill=30))
    assert job["link_source"] != "slicer"
    sent = _send(api, "toolhead_v2.gcode", b"different content", plate, project_dirty=True,
                 sliced_at=job["start_time"] - 60)
    assert sent["linked_now"] == 1 and sent["status"] == "linked"
    job = api.get(f"/api/jobs/{job['id']}").json()
    assert job["slice"]["match"] == "name" and job["slice"]["project_dirty"] is True
    assert job["project_file"]["id"] == sent["project_file"]["id"]

    # a project file whose objects aren't on the plate is not attached
    other = _print(api, ctl, "benchy_PLA.gcode", samples.orca_gcode(objects=["Benchy.stl_id_0_copy_0"]))
    wrong = _send(api, "benchy_PLA.gcode", b"x", plate, project_name="Toolhead", sliced_at=other["start_time"] - 30)
    assert wrong["status"] == "mismatch" and wrong["linked_now"] == 0
    assert api.get(f"/api/jobs/{other['id']}").json()["link_source"] != "slicer"

    # no saved project: recorded, nothing attached; double reports are merged
    bare = _send(api, "untitled.gcode", b"abc", None, project_name=None)
    assert bare["status"] == "no_project"
    twice = _send(api, "untitled.gcode", b"abc", None, project_name=None, host="http://voron.local")
    assert twice["id"] == bare["id"] and twice["host"] == "http://voron.local"

    assert api.post("/api/slices", data={"meta": "{}"}).status_code == 400
    assert api.post("/api/slices", data={"meta": json.dumps({"output_name": "x.gcode", "gcode_sha256": "nope"})}).status_code == 400


def test_identical_gcode_under_two_names(env):
    """A failed plate re-exported unchanged under a new name: each print keeps its own slice."""
    api, ctl, _sim, _app = env
    plate = samples.orca_3mf_plate(PLATE)
    gcode = _gcode(infill=25)
    first = _send(api, "plate_3_try1.gcode", gcode, plate)
    second = _send(api, "plate_3_try2.gcode", gcode, plate)
    job1 = _print(api, ctl, "plate_3_try1.gcode", gcode)
    job2 = _print(api, ctl, "plate_3_try2.gcode", gcode)
    assert (job1["slice"]["id"], job1["slice"]["match"]) == (first["id"], "hash")
    assert (job2["slice"]["id"], job2["slice"]["match"]) == (second["id"], "hash")
    assert {s["id"]: s["job_ids"] for s in api.get("/api/slices").json()} == {first["id"]: [job1["id"]], second["id"]: [job2["id"]]}


def test_plugin_download_is_preconfigured(env):
    api, _ctl, _sim, app = env
    resp = api.get("/api/plugins/orcaslicer")
    assert resp.status_code == 200 and "layerlog_sync.py" in resp.headers["content-disposition"]
    assert f'DEFAULT_URL = "{app.url}"' in resp.text
    assert "# /// script" in resp.text and "@orca.plugin" in resp.text
    # the web UI passes the address the browser used (e.g. behind a reverse proxy)
    proxied = api.get("/api/plugins/orcaslicer", params={"url": "https://prints.example.net/"})
    assert 'DEFAULT_URL = "https://prints.example.net"' in proxied.text
    compile(proxied.text, "layerlog_sync.py", "exec")
    assert api.get("/api/plugins/orcaslicer", params={"url": 'http://x"; import os'}).status_code == 400
    assert api.get("/api/plugins/orcaslicer", params={"url": 'http://x";import(os)'}).status_code == 400
    assert api.get("/api/plugins/orcaslicer", params={"url": "file:///etc/passwd"}).status_code == 400
