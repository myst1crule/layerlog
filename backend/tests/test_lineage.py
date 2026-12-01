"""Print history across edits: grouping, revisions and change detection."""

import sqlite3

import httpx

from devtools import samples
from devtools.fake_moonraker import Sim, create_app as create_fake
from layerlog.config import Settings
from layerlog.db import SCHEMA_VERSION, Database
from layerlog.main import create_app
from layerlog.models import Job, JobFilament, ModelFile
from layerlog.parsers.gcode import parse_gcode_bytes
from layerlog.services.lineage import diff_jobs, revision_key_from_gcode, settings_changes, track_token
from layerlog.util import is_generic_stem, model_stem

from .conftest import ServerThread, wait_for


# -- unit ----------------------------------------------------------------------------------------

def test_model_stem_strips_slicer_suffixes():
    assert model_stem("Benchy_PLA_1h2m.gcode") == "Benchy"
    assert model_stem("subdir/Benchy_PETG_58m30s.gcode") == "Benchy"
    assert model_stem("Benchy_0.2mm_PLA_MK4_1h2m.gcode", ["MK4"]) == "Benchy"
    assert model_stem("cable_clip_x8_PETG_3h0m.gcode") == "cable_clip_x8"
    assert model_stem("Voron_plate_2.gcode") == "Voron"
    assert model_stem("bracket_left_2.gcode") == "bracket_left_2"  # a trailing number alone is kept
    assert model_stem("cube_20mm.gcode") == "cube_20mm"  # sizes aren't layer heights
    assert model_stem("benchy (1).gcode") == "benchy"
    assert is_generic_stem("plate_1") and is_generic_stem("Untitled") and not is_generic_stem("Benchy")
    assert track_token("bracket_v2.stl_id_0_copy_0") == track_token("bracket.stl") == "bracket"


def test_object_footprints_are_parsed():
    info = parse_gcode_bytes(samples.orca_gcode(objects=["A.stl_id_0_copy_0", "B.stl_id_1_copy_0"],
                                                footprint=(40, 31), height=48))
    assert [b["size"] for b in info.object_bounds] == [[40.0, 31.0], [40.0, 31.0]]
    assert info.object_bounds[0]["center"] == [100.0, 100.0]
    assert info.max_z == 48.0


def test_revision_key_ignores_timestamp_but_not_edits():
    base = parse_gcode_bytes(samples.orca_gcode(generated="2026-11-20 at 10:00:00"))
    later = parse_gcode_bytes(samples.orca_gcode(generated="2026-12-01 at 18:30:00"))
    edited = parse_gcode_bytes(samples.orca_gcode(infill=25))
    resized = parse_gcode_bytes(samples.orca_gcode(footprint=(22, 22)))
    key = revision_key_from_gcode(base)
    assert revision_key_from_gcode(later) == key
    assert revision_key_from_gcode(edited) != key
    assert revision_key_from_gcode(resized) != key


def test_settings_changes_are_labelled_and_ordered():
    a = parse_gcode_bytes(samples.orca_gcode(layer_height=0.2, infill=15, walls=2)).config
    b = parse_gcode_bytes(samples.orca_gcode(layer_height=0.16, infill=25, walls=3)).config
    rows = settings_changes(a, b)
    assert [(r["label"], r["before"], r["after"]) for r in rows] == [
        ("Layer height", "0.2 mm", "0.16 mm"),
        ("Walls", "2", "3"),
        ("Infill density", "15%", "25%"),
    ]


def _job(**kw) -> Job:
    defaults = dict(filename="x.gcode", objects=["Boat.stl_id_0_copy_0"], object_bounds=[], start_time=0.0,
                    status="completed", printer_id=1)
    defaults.update(kw)
    job = Job(**defaults)
    job.filaments = kw.get("filaments", [])
    return job


def test_diff_detects_scaling_objects_and_project_versions():
    v1 = ModelFile(id=1, name="boat.3mf", version=1, info={"mesh": {"triangles": 1000, "size": [40, 31, 48]}})
    v2 = ModelFile(id=2, name="boat.3mf", version=2, info={"mesh": {"triangles": 1200, "size": [44, 34.1, 52.8]}})
    a = _job(revision_key="cfg:a", object_height=48.0, filament_estimated_g=10.0, project_file_id=1, project_file=v1,
             object_bounds=[{"name": "Boat.stl_id_0_copy_0", "size": [40.0, 31.0]}])
    b = _job(revision_key="cfg:b", object_height=52.8, filament_estimated_g=13.3, project_file_id=2, project_file=v2,
             objects=["Boat.stl_id_0_copy_0", "Flag.stl_id_1_copy_0"],
             object_bounds=[{"name": "Boat.stl_id_0_copy_0", "size": [44.0, 34.1]}])
    diff = diff_jobs(a, b, {"layer_height": "0.2"}, {"layer_height": "0.2"})
    texts = [m["text"] for m in diff["model"]]
    assert "Added Flag" in texts
    assert "Scaled to 110%" in texts
    assert "Height 48 → 52.8 mm" in texts
    assert "boat.3mf: v1 → v2" in texts
    assert any(t.startswith("Mesh 40 × 31 × 48 mm → 44 × 34.1 × 52.8 mm") for t in texts)
    assert diff["settings"] == []
    assert diff["estimates"]["filament_g"] == [10.0, 13.3]

    same = diff_jobs(a, _job(revision_key="cfg:a", printer_id=2,
                             filaments=[JobFilament(material="PETG", color_hex="#00FF00")]), {}, {})
    assert same["same_slice"] and same["model"] == []
    assert same["summary"].startswith("Same slice reprinted")


def test_geometry_change_inferred_from_filament_when_nothing_else_differs():
    a = _job(revision_key="cfg:a", filament_estimated_g=10.0)
    b = _job(revision_key="cfg:b", filament_estimated_g=12.0)
    diff = diff_jobs(a, b, {"k": "1"}, {"k": "1"})
    assert diff["model"][0]["kind"] == "geometry"


def test_schema_upgrade_from_v1(tmp_path):
    path = tmp_path / "old.db"
    db = Database(path)
    db.init()
    db.engine.dispose()
    con = sqlite3.connect(path)
    for table, column in (("jobs", "object_bounds"), ("jobs", "revision_key"), ("projects", "auto_created"),
                          ("projects", "match_keys")):
        con.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    con.execute("UPDATE kv SET value = '1' WHERE key = 'schema_version'")
    con.commit()
    con.close()
    db = Database(path)
    db.init()
    with db.engine.connect() as conn:
        job_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(jobs)")}
        project_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(projects)")}
    assert {"object_bounds", "revision_key"} <= job_cols
    assert {"auto_created", "match_keys"} <= project_cols
    assert db.kv_get("schema_version") == SCHEMA_VERSION


# -- end to end --------------------------------------------------------------------------------------

def _print(ctl: httpx.Client, api: httpx.Client, path: str, data: bytes, *, spool: int | None = None) -> dict:
    ctl.post("/_sim/files", params={"path": path}, content=data)
    ctl.post("/_sim/spool", params={"spool_id": spool})
    before = api.get("/api/jobs").json()["total"]
    ctl.post("/_sim/start", params={"filename": path})
    job = wait_for(lambda: (r := api.get("/api/jobs").json())["total"] == before + 1 and r["items"][0], message="start")
    ctl.post("/_sim/finish", params={"status": "completed", "timelapse": False})
    return wait_for(lambda: (j := api.get(f"/api/jobs/{job['id']}").json())["result"] == "success"
                    and j["archive_state"] == "archived" and j["project"] and j, message="finished + filed")


def test_history_of_a_model_across_edits(tmp_path):
    sim = Sim("voron")
    sim.spools = {1: {"id": 1, "filament": {"name": "PolyTerra", "material": "PLA", "color_hex": "f97316",
                                             "vendor": {"name": "Polymaker"}}},
                  2: {"id": 2, "filament": {"name": "PETG HF", "material": "PETG", "color_hex": "16a34a",
                                             "vendor": {"name": "Bambu"}}}}
    boat = ["Boat.stl_id_0_copy_0"]
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=0.0, log_level="WARNING")
    with ServerThread(create_fake(sim)) as fake, ServerThread(create_app(settings)) as app, \
            httpx.Client(base_url=app.url, timeout=30) as api, httpx.Client(base_url=fake.url, timeout=30) as ctl:
        api.post("/api/printers", json={"name": "Voron", "url": fake.url})
        wait_for(lambda: api.get("/api/printers").json()[0]["status"]["connection"] == "online", message="online")

        # rev 1, printed twice; the second is the same file re-sliced later (new timestamp only)
        r1 = _print(ctl, api, "Boat_PLA_1h2m.gcode", samples.orca_gcode(objects=boat, footprint=(40, 31), height=48), spool=1)
        r1b = _print(ctl, api, "Boat_PLA_1h2m.gcode",
                     samples.orca_gcode(objects=boat, footprint=(40, 31), height=48, generated="2026-11-25 at 09:00:00"), spool=1)
        # a different plate of the same project: separate track
        _print(ctl, api, "Boat_plate_2.gcode", samples.orca_gcode(objects=["Mast.stl_id_0_copy_0"]), spool=1)
        # rev 2: settings edited
        r2 = _print(ctl, api, "Boat_PLA_1h20m.gcode",
                    samples.orca_gcode(objects=boat, footprint=(40, 31), height=48, infill=25, walls=3), spool=1)
        # rev 3: model scaled 110% in the slicer, then reprinted in another filament
        scaled = samples.orca_gcode(objects=boat, footprint=(44, 34.1), height=52.8, infill=25, walls=3,
                                    filament_mm=6000, filament_g=17.9)
        r3 = _print(ctl, api, "Boat_PLA_1h31m.gcode", scaled, spool=1)
        r3b = _print(ctl, api, "Boat_PLA_1h31m.gcode", scaled, spool=2)

        assert {r1["project"]["id"], r1b["project"]["id"], r2["project"]["id"], r3b["project"]["id"]} == {r1["project"]["id"]}
        project_id = r1["project"]["id"]
        project = api.get(f"/api/projects/{project_id}").json()
        assert project["name"] == "Boat" and project["auto_created"] is True
        assert project["job_count"] == 6

        history = api.get(f"/api/projects/{project_id}/history").json()
        assert history["print_count"] == 6
        boat_track, mast_track = history["tracks"]
        assert mast_track["name"] == "Mast" and mast_track["revision_count"] == 1
        assert boat_track["name"] == "Boat" and boat_track["revision_count"] == 3
        rev3, rev2, rev1 = boat_track["revisions"]
        assert [rev1["number"], rev2["number"], rev3["number"]] == [1, 2, 3]
        assert [p["id"] for p in rev1["prints"]] == [r1["id"], r1b["id"]]
        assert rev1["changes"] is None
        assert [(c["label"], c["before"], c["after"]) for c in rev2["changes"]["settings"]] == [
            ("Walls", "2", "3"), ("Infill density", "15%", "25%")]
        rev3_model = [m["text"] for m in rev3["changes"]["model"]]
        assert "Scaled to 110%" in rev3_model and "Height 48 → 52.8 mm" in rev3_model
        assert rev3["changes"]["settings"] == []
        assert rev3["counts"]["success"] == 2
        assert rev3["prints"][1]["context"][0]["text"] == "Filament Polymaker PLA → Bambu PETG"

        lineage = api.get(f"/api/jobs/{r3b['id']}/lineage").json()
        assert (lineage["print_number"], lineage["print_count"]) == (5, 5)
        assert (lineage["revision_number"], lineage["revision_count"]) == (3, 3)
        assert lineage["previous"]["id"] == r3["id"] and lineage["next"] is None
        assert lineage["changes"]["same_slice"] is True
        assert lineage["previous_revision_job_id"] == r2["id"]
        first = api.get(f"/api/jobs/{r1['id']}/lineage").json()
        assert first["changes"] is None and first["next"]["id"] == r1b["id"]

        # renaming keeps future prints in the project; merging folds another project in
        api.patch(f"/api/projects/{project_id}", json={"name": "Sailing boat"})
        other = api.post("/api/projects", json={"name": "Boat accessories"}).json()
        api.post(f"/api/projects/{other['id']}/files", files={"files": ("flag.stl", samples.stl_cube(5))},
                 data={"role": "original"})
        merged = api.post(f"/api/projects/{other['id']}/merge", json={"into": project_id}).json()
        assert merged["ok"]
        assert api.get(f"/api/projects/{other['id']}").status_code == 404
        r4 = _print(ctl, api, "Boat_PLA_1h31m.gcode", scaled, spool=1)
        assert (r4["project"]["id"], r4["project"]["name"]) == (project_id, "Sailing boat")
        files = api.get(f"/api/projects/{project_id}").json()["files"]
        assert [f["name"] for f in files] == ["flag.stl"] and files[0]["info"]["mesh"]["size"] == [5.0, 5.0, 5.0]
        names = {p["name"] for p in api.get("/api/projects").json()}
        assert names == {"Sailing boat"}
