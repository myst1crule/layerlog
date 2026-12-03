"""Linking separately printed pieces (a jewelry box, its lid, hinge pins) into one project."""

import httpx
import pytest

from layerlog.config import Settings
from layerlog.main import create_app
from layerlog.models import Category, Job, Project

from .conftest import ServerThread


def _job(s, uid, filename, status, objects, project, start):
    job = Job(remote_uid=uid, filename=filename, start_time=start, status=status, objects=objects,
              project_id=project.id, link_source="auto")
    s.add(job)
    s.flush()
    return job.id


@pytest.fixture
def lib(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=1.0, log_level="WARNING")
    app = create_app(settings)
    ctx = app.state.ctx
    ctx.db.init()
    ids = {}
    with ctx.db.session() as s:
        decor = Category(name="Decor")
        s.add(decor)
        s.flush()
        box = Project(name="Jewelry box", auto_created=True, category_id=decor.id, match_keys=["jewelrybox"])
        lid = Project(name="Box lid", auto_created=True, category_id=decor.id, match_keys=["boxlid"])
        spare = Project(name="Spare bits", auto_created=True)
        s.add_all([box, lid, spare])
        s.flush()
        ids.update(decor=decor.id, box=box.id, lid=lid.id, spare=spare.id)
        ids["box_print"] = _job(s, "j1", "jewelry_box_PLA_2h.gcode", "completed", ["jewelry_box.stl_id_0_copy_0"], box, 100)
        ids["lid_print"] = _job(s, "j2", "box_lid_PLA_1h.gcode", "completed", ["box_lid.stl_id_0_copy_0"], lid, 200)
        ids["pin_print"] = _job(s, "j3", "hinge_pin_x2_PLA_20m.gcode", "error",
                                ["hinge_pin.stl_id_0_copy_0", "hinge_pin.stl_id_0_copy_1"], spare, 300)
        ids["other_print"] = _job(s, "j4", "other_thing_PLA.gcode", "completed", ["other_thing.stl_id_0_copy_0"], spare, 400)
        s.commit()
    with ServerThread(app) as server, httpx.Client(base_url=server.url + "/api", timeout=20) as api:
        yield api, ctx, ids


def test_combine_prints_and_models_into_one_project(lib):
    api, ctx, ids = lib
    assert api.post("/library/combine", json={"projects": []}).status_code == 400
    assert api.post("/library/combine", json={"projects": [ids["box"]]}).status_code == 400  # no name
    resp = api.post("/library/combine", json={"projects": [ids["box"], ids["lid"]], "jobs": [ids["pin_print"]],
                                              "name": "Jewelry box set"})
    assert resp.status_code == 200, resp.text
    pid = resp.json()["project_id"]

    project = api.get(f"/projects/{pid}").json()
    assert project["name"] == "Jewelry box set" and project["category_id"] == ids["decor"]
    assert sorted(j["id"] for j in project["jobs"]) == sorted([ids["box_print"], ids["lid_print"], ids["pin_print"]])
    # the two automatic models were folded in; the third keeps its other print
    assert api.get(f"/projects/{ids['box']}").status_code == 404 and api.get(f"/projects/{ids['lid']}").status_code == 404
    assert [j["id"] for j in api.get(f"/projects/{ids['spare']}").json()["jobs"]] == [ids["other_print"]]

    parts = api.get(f"/projects/{pid}/parts").json()
    by_name = {p["name"]: p for p in parts["parts"]}
    assert set(by_name) == {"Jewelry box", "Box lid", "hinge pin"}
    assert by_name["Jewelry box"]["status"] == "done" and by_name["Box lid"]["status"] == "done"
    assert by_name["hinge pin"]["quantity"] == 2 and by_name["hinge pin"]["status"] == "todo"  # the print failed
    assert [p["job_id"] for p in by_name["hinge pin"]["prints"]] == [ids["pin_print"]]
    assert parts["progress"]["parts_total"] == 3 and parts["progress"]["parts_done"] == 2

    # a part that hasn't been printed yet
    api.post(f"/projects/{pid}/parts", json={"name": "Felt insert"})
    assert api.get(f"/projects/{pid}/parts").json()["progress"] == {
        "parts_total": 4, "parts_done": 2, "units_needed": 5, "units_printed": 2}

    # a reprint of the pins finds the project and its part
    with ctx.db.session() as s:
        reprint = Job(remote_uid="j5", filename="hinge_pin_x2_PLA_20m.gcode", start_time=500, status="completed",
                      objects=["hinge_pin.stl_id_0_copy_0", "hinge_pin.stl_id_0_copy_1"])
        s.add(reprint)
        s.commit()
        reprint_id = reprint.id
    ctx.projects.auto_link_job(reprint_id)
    ctx.parts.assign_job(reprint_id)
    assert api.get(f"/jobs/{reprint_id}").json()["project"]["id"] == pid
    pins = next(p for p in api.get(f"/projects/{pid}/parts").json()["parts"] if p["name"] == "hinge pin")
    assert pins["status"] == "done" and pins["printed"] == 2

    # adding to an existing project; an automatic model left empty goes away
    resp = api.post("/library/combine", json={"into": pid, "jobs": [ids["other_print"]]})
    assert resp.json()["project_id"] == pid
    assert {p["name"] for p in api.get(f"/projects/{pid}/parts").json()["parts"]} >= {"other thing"}
    assert api.get(f"/projects/{ids['spare']}").status_code == 404


def test_combine_folder_choice(lib):
    api, _, ids = lib
    # chosen explicitly: Uncategorized wins over the folder both models share
    pid = api.post("/library/combine", json={"projects": [ids["box"], ids["lid"]], "name": "Loose",
                                             "category_id": None}).json()["project_id"]
    assert api.get(f"/projects/{pid}").json()["category_id"] is None
    # chosen explicitly: a folder none of the items are in
    resp = api.post("/library/combine", json={"jobs": [ids["other_print"]], "name": "Filed", "category_id": ids["decor"]})
    assert api.get(f"/projects/{resp.json()['project_id']}").json()["category_id"] == ids["decor"]
    # unknown target project
    assert api.post("/library/combine", json={"into": 9999, "jobs": [ids["pin_print"]]}).status_code == 404
