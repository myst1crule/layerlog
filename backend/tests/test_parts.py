"""Multi-part models: parts checklist, automatic crediting from print objects, progress."""

import httpx
import pytest

from devtools import samples
from layerlog.config import Settings
from layerlog.main import create_app
from layerlog.models import Job, Project
from layerlog.services.parts import part_color, part_key, part_name, part_quantity

from .conftest import ServerThread


def test_part_name_conventions():
    assert part_key("[a]_belt_clamp_x4.stl") == part_key("[a]_belt_clamp_x4.stl_id_3_copy_1") == "beltclamp"
    assert part_name("Gantry/[a]_belt_clamp_x4.stl") == "belt clamp"
    assert part_quantity("[a]_belt_clamp_x4.stl") == 4 and part_quantity("x_carriage.stl") == 1
    assert part_color("[a]_belt_clamp_x4.stl") == "Accent" and part_color("x_carriage.stl") is None
    assert part_key("pi_case_top_v2.stl") == part_key("pi_case_top.stl") == "picasetop"


def _objects(name: str, copies: int, start: int = 0) -> list[str]:
    return [f"{name}_id_{start}_copy_{i}" for i in range(copies)]


@pytest.fixture
def build(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=1.0, log_level="WARNING")
    app = create_app(settings)
    db = app.state.ctx.db
    db.init()
    ids = {}
    with db.session() as s:
        project = Project(name="Voron toolhead")
        other = Project(name="Spare parts")
        s.add_all([project, other])
        s.flush()
        ids["project"], ids["other"] = project.id, other.id
        plates = [
            ("j1", "completed", _objects("[a]_belt_clamp_x4.stl", 3) + _objects("x_carriage.stl", 1, 1)),
            ("j2", "cancelled", _objects("[a]_belt_clamp_x4.stl", 1)),
            ("j3", "completed", _objects("[a]_belt_clamp_x4.stl", 1)),
            ("j4", "in_progress", _objects("[a]_fan_duct.stl", 1)),
        ]
        for i, (name, status, objects) in enumerate(plates):
            job = Job(remote_uid=name, filename=f"toolhead_{name}.gcode", start_time=100 + i, status=status,
                      objects=objects, project_id=project.id, link_source="manual")
            s.add(job)
            s.flush()
            ids[name] = job.id
        s.commit()
    with ServerThread(app) as server, httpx.Client(base_url=server.url + "/api", timeout=20) as api:
        for path in ("Gantry/[a]_belt_clamp_x4.stl", "Gantry/x_carriage.stl", "Toolhead/[a]_fan_duct.stl"):
            name = path.rsplit("/", 1)[-1]
            api.post(f"/projects/{ids['project']}/files", data={"role": "original"},
                     files={"files": (name, samples.stl_cube(10))})
        yield api, ids


def test_parts_progress_from_prints(build):
    api, ids = build
    pid = ids["project"]
    assert api.get(f"/projects/{pid}/parts").json()["suggestions"] == {"files": 3, "objects": 0}
    data = api.post(f"/projects/{pid}/parts/generate", json={"source": "files"}).json()
    assert data["created"] == 3
    parts = {p["name"]: p for p in data["parts"]}
    clamp, carriage, duct = parts["belt clamp"], parts["x carriage"], parts["fan duct"]
    assert (clamp["quantity"], clamp["color"], clamp["file"]["name"]) == (4, "Accent", "[a]_belt_clamp_x4.stl")
    # three copies on j1 + one on j3; the cancelled j2 doesn't count
    assert clamp["printed"] == 4 and clamp["status"] == "done"
    assert [(p["job_id"], p["quantity"], p["counted"]) for p in clamp["prints"]] == [
        (ids["j3"], 1, True), (ids["j2"], 1, False), (ids["j1"], 3, True)]
    assert carriage["status"] == "done" and duct["status"] == "printing"
    assert data["progress"] == {"parts_total": 3, "parts_done": 2, "units_needed": 6, "units_printed": 5}

    brief = next(p for p in api.get("/projects").json() if p["id"] == pid)
    assert (brief["parts_done"], brief["parts_total"]) == (2, 3)
    assert [b["name"] for b in api.get("/builds").json()] == ["Voron toolhead"]

    # a part printed elsewhere finishes the build
    data = api.patch(f"/parts/{duct['id']}", json={"extra_count": 1}).json()
    assert data["progress"]["parts_done"] == 3
    assert api.get("/builds").json() == []

    # need more clamps: progress drops again
    data = api.patch(f"/parts/{clamp['id']}", json={"quantity": 6}).json()
    assert next(p for p in data["parts"] if p["id"] == clamp["id"])["status"] == "partial"


def test_manual_part_assignment(build):
    api, ids = build
    pid = ids["project"]
    parts = {p["name"]: p for p in api.post(f"/projects/{pid}/parts/generate", json={"source": "files"}).json()["parts"]}
    clamp = parts["belt clamp"]
    # the cancelled print actually finished two good clamps: record that by hand
    api.patch(f"/jobs/{ids['j2']}", json={"outcome": "success"})
    manual = api.put(f"/jobs/{ids['j2']}/parts", json={"items": [{"part_id": clamp["id"], "quantity": 2}]}).json()
    assert manual["locked"] and manual["items"][0]["quantity"] == 2 and manual["items"][0]["source"] == "manual"
    clamp = next(p for p in api.get(f"/projects/{pid}/parts").json()["parts"] if p["id"] == clamp["id"])
    assert clamp["printed"] == 6
    # regenerating keeps manual assignments
    api.patch(f"/parts/{clamp['id']}", json={"notes": "use ASA"})
    assert api.get(f"/jobs/{ids['j2']}/parts").json()["items"][0]["quantity"] == 2
    # back to automatic
    auto = api.put(f"/jobs/{ids['j2']}/parts", json={"reset": True}).json()
    assert not auto["locked"] and auto["items"][0]["quantity"] == 1 and auto["items"][0]["source"] == "auto"
    # moving a print to another project clears its parts
    api.patch(f"/jobs/{ids['j1']}", json={"project_id": ids["other"]})
    assert api.get(f"/jobs/{ids['j1']}/parts").json()["items"] == []
    # parts can also come from what was printed
    other = api.get(f"/projects/{ids['other']}/parts/suggestions").json()
    assert {(o["name"], o["quantity"]) for o in other["objects"]} == {("belt clamp", 3), ("x carriage", 1)}
