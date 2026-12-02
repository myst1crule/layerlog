"""Categories, tags and the library browser."""

import httpx
import pytest
from sqlalchemy import MetaData, Table, create_engine, text

from layerlog.config import Settings
from layerlog.db import SCHEMA_VERSION, Database
from layerlog.main import create_app
from layerlog.models import Base, Job, Project

from .conftest import ServerThread


@pytest.fixture
def lib(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=1.0, log_level="WARNING")
    app = create_app(settings)
    db = app.state.ctx.db
    db.init()
    ids = {}
    with db.session() as s:
        for name in ("Benchy", "Bracket", "Vase"):
            project = Project(name=name)
            s.add(project)
            s.flush()
            ids[name] = project.id
        jobs = [("j1", "Benchy", 100), ("j2", "Benchy", 200), ("j3", "Bracket", 300), ("j4", "Vase", 400),
                ("j5", None, 500)]
        for name, project, start in jobs:
            job = Job(remote_uid=name, filename=f"{name}.gcode", start_time=start, status="completed",
                      project_id=ids.get(project), link_source="manual")
            s.add(job)
            s.flush()
            ids[name] = job.id
        s.commit()
    with ServerThread(app) as server, httpx.Client(base_url=server.url + "/api", timeout=20) as api:
        yield api, ids


def _names(items):
    return [i.get("name") or i.get("title") for i in items]


def test_categories_inheritance_and_browsing(lib):
    api, ids = lib
    functional = api.post("/categories", json={"name": "Functional"}).json()
    brackets = api.post("/categories", json={"name": "Brackets", "parent_id": functional["id"]}).json()
    calibration = api.post("/categories", json={"name": "Calibration"}).json()
    decor = api.post("/categories", json={"name": "Decor"}).json()
    assert brackets["path"] == [{"id": functional["id"], "name": "Functional"}, {"id": brackets["id"], "name": "Brackets"}]
    assert api.post("/categories", json={"name": "functional"}).status_code == 409  # sibling names are unique
    assert api.post("/categories", json={"name": "Brackets", "parent_id": decor["id"]}).status_code == 201

    # file models (their prints follow) and single prints
    api.post("/library/move", json={"projects": [ids["Bracket"]], "category_id": brackets["id"]})
    api.post("/library/move", json={"projects": [ids["Benchy"]], "category_id": calibration["id"]})
    api.post("/library/move", json={"jobs": [ids["j5"], ids["j2"]], "category_id": decor["id"]})

    tree = api.get("/categories").json()
    by_name = {c["name"] + str(c["parent_id"]): c for c in tree["categories"]}
    assert by_name[f"Functional{None}"]["model_count"] == 1 and by_name[f"Functional{None}"]["print_count"] == 1
    assert by_name[f"Calibration{None}"]["print_count"] == 1  # j2 was moved out of its model's category
    assert by_name[f"Decor{None}"]["print_count"] == 2 and by_name[f"Decor{None}"]["model_count"] == 0
    assert tree["uncategorized"] == {"model_count": 1, "print_count": 1}

    root = api.get("/library").json()
    assert _names(root["folders"]) == ["Calibration", "Decor", "Functional", "Uncategorized"]
    functional_view = api.get("/library", params={"category": functional["id"]}).json()
    assert _names(functional_view["folders"]) == ["Brackets"] and functional_view["models"] == []
    brackets_view = api.get("/library", params={"category": brackets["id"]}).json()
    assert _names(brackets_view["models"]) == ["Bracket"] and brackets_view["prints"] == []
    assert [p["name"] for p in brackets_view["path"]] == ["Functional", "Brackets"]
    decor_view = api.get("/library", params={"category": decor["id"]}).json()
    assert {p["id"] for p in decor_view["prints"]} == {ids["j2"], ids["j5"]}
    calib_prints = api.get("/library", params={"category": calibration["id"], "mode": "prints"}).json()
    assert [p["id"] for p in calib_prints["prints"]] == [ids["j1"]]
    model_view = api.get("/library", params={"model": ids["Benchy"]}).json()
    assert [p["id"] for p in model_view["prints"]] == [ids["j2"], ids["j1"]]
    assert [p["name"] for p in model_view["path"]] == ["Calibration"]
    unc = api.get("/library", params={"category": "uncategorized"}).json()
    assert _names(unc["models"]) == ["Vase"] and unc["prints"] == []
    everything = api.get("/library", params={"view": "all", "mode": "prints"}).json()
    assert everything["total_prints"] == 5

    # print history filters use the effective category, including sub-categories
    assert {j["id"] for j in api.get("/jobs", params={"category": functional["id"]}).json()["items"]} == {ids["j3"]}
    assert {j["id"] for j in api.get("/jobs", params={"category": "none"}).json()["items"]} == {ids["j4"]}
    detail = api.get(f"/jobs/{ids['j3']}").json()
    assert detail["category_source"] == "model" and [c["name"] for c in detail["category"]["path"]] == ["Functional", "Brackets"]

    # moving a print back to its model's category just clears its override
    api.post("/library/move", json={"jobs": [ids["j2"]], "category_id": calibration["id"]})
    assert api.get(f"/jobs/{ids['j2']}").json()["category_id"] is None
    patched = api.patch(f"/jobs/{ids['j1']}", json={"category_id": decor["id"]}).json()
    assert patched["category_source"] == "print"

    # re-parenting, cycle protection, deletion moves contents up
    assert api.patch(f"/categories/{functional['id']}", json={"parent_id": brackets["id"]}).status_code == 400
    assert api.patch(f"/categories/{functional['id']}", json={"parent_id": calibration["id"]}).status_code == 200
    assert api.delete(f"/categories/{functional['id']}").status_code == 204
    moved = next(c for c in api.get("/categories").json()["categories"] if c["id"] == brackets["id"])
    assert moved["parent_id"] == calibration["id"]
    api.delete(f"/categories/{brackets['id']}")
    assert api.get(f"/projects/{ids['Bracket']}").json()["category_id"] == calibration["id"]


def test_tags_on_models_and_prints(lib):
    api, ids = lib
    api.post("/library/tags", json={"projects": [ids["Vase"]], "jobs": [ids["j5"]], "add": ["gift", " wip "]})
    tags = {t["name"]: t for t in api.get("/tags").json()}
    assert tags["gift"] == {"name": "gift", "print_count": 1, "model_count": 1} and "wip" in tags
    view = api.get("/library", params={"tag": "gift"}).json()
    assert _names(view["models"]) == ["Vase"] and [p["id"] for p in view["prints"]] == [ids["j5"]]
    # prints count as tagged through their model
    assert {j["id"] for j in api.get("/jobs", params={"tag": "gift"}).json()["items"]} == {ids["j4"], ids["j5"]}
    assert {f["value"]: f["count"] for f in api.get("/jobs/facets").json()["tags"]}["gift"] == 2

    api.post("/tags/rename", json={"old": "wip", "new": "gift"})  # merge
    assert {t["name"] for t in api.get("/tags").json()} == {"gift"}
    assert api.get(f"/jobs/{ids['j5']}").json()["tags"] == ["gift"]
    api.post("/library/tags", json={"jobs": [ids["j5"]], "remove": ["gift"]})
    api.delete("/tags/gift")
    assert api.get("/tags").json() == []


def test_schema_upgrade_from_v2(tmp_path):
    """A database from before categories existed gains them on startup."""
    path = tmp_path / "v2.db"
    old = MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name not in ("categories", "parts", "job_parts", "slices"):
            Table(table.name, old, *[c._copy() for c in table.columns
                                     if c.name not in ("category_id", "parts_locked", "slice_id", "slice_match")])
    engine = create_engine(f"sqlite:///{path}")
    old.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO kv (key, value) VALUES ('schema_version', '2')"))
        conn.execute(text("INSERT INTO projects (name, tags, auto_created, created_at, updated_at) "
                          "VALUES ('Old', '[]', 0, 0, 0)"))
    engine.dispose()
    db = Database(path)
    db.init()
    with db.engine.connect() as conn:
        assert "category_id" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(jobs)")}
        assert "category_id" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(projects)")}
        assert conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE name = 'categories'").first()
        assert conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE name = 'job_parts'").first()
        job_columns = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(jobs)")}
        assert {"parts_locked", "slice_id", "slice_match"} <= job_columns
        assert conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE name = 'slices'").first()
    assert db.kv_get("schema_version") == SCHEMA_VERSION
    with db.session() as s:
        assert s.query(Project).one().category_id is None
