"""Run Layerlog against simulated printers with months of fake history.

    python -m devtools.demo               # http://127.0.0.1:8000
    python -m devtools.demo --port 8080 --static ../frontend/dist

Nothing here talks to real hardware. Data goes to ./demo-data (wiped on each start).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import threading
import time
from pathlib import Path

import httpx
import uvicorn

from layerlog.config import Settings
from layerlog.main import create_app

from . import samples
from .fake_moonraker import Sim, create_app as create_fake, seed_demo

PRINTERS = [("Voron 2.4", 7125, 34, 11), ("Prusa MK4", 7126, 22, 5), ("Ender 3 V3", 7127, 14, 3)]


def _serve(app, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server


def _make_inbox(inbox: Path) -> None:
    projects = {
        "3DBenchy": [("originals/3DBenchy.stl", samples.stl_cube(30)),
                     ("3DBenchy.3mf", samples.orca_3mf(object_name="3DBenchy.stl", size=24))],
        "Voron_Cube": [("originals/Voron_Design_Cube_v7.stl", samples.stl_cube(30)),
                       ("Voron_Cube.3mf", samples.orca_3mf(object_name="Voron_Design_Cube_v7.stl", size=30,
                                                           color="#DC2626"))],
        "raspberry_pi_case": [("originals/pi_case_bottom.stl", samples.stl_cube(60)),
                              ("originals/pi_case_top.stl", samples.stl_cube(60)),
                              ("raspberry_pi_case.3mf", samples.orca_3mf(object_name="pi_case_bottom.stl", size=40,
                                                                         color="#111827"))],
        "gridfinity_bin_2x3": [("gridfinity_bin_2x3.3mf", samples.orca_3mf(object_name="gridfinity_bin_2x3.step",
                                                                           size=35, color="#3B82F6"))],
    }
    projects["Voron toolhead"] = [
        (f"originals/{group}/{name}", samples.stl_cube(25)) for group, name in TOOLHEAD_FILES
    ]
    old = time.time() - 120 * 86400
    for project, files in projects.items():
        for rel, data in files:
            path = inbox / project / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            import os
            os.utime(path, (old, old))


TOOLHEAD_FILES = [
    ("Stealthburner", "[a]_main_body.stl"), ("Stealthburner", "[a]_front_cover.stl"),
    ("Stealthburner", "rear_cover.stl"), ("Stealthburner", "[o]_led_carrier.stl"),
    ("Clockwork2", "[a]_cw2_main_body.stl"), ("Clockwork2", "latch_x2.stl"), ("Clockwork2", "guidler.stl"),
]


def _objects(*names: tuple[str, int]) -> list[str]:
    out = []
    for index, (name, copies) in enumerate(names):
        out += [f"{name}_id_{index}_copy_{c}" for c in range(copies)]
    return out


SLICED: dict[str, tuple[str, float]] = {}  # G-code name -> (sha256, sliced at), as the plugin would report


def _seed_build(sim: Sim) -> None:
    """A multi-part print in progress: some plates done, one failed, parts still to go."""
    now = time.time()
    plates = [
        ("Voron_toolhead_plate_1_ABS_2h10m.gcode", _objects(("[a]_main_body.stl", 1), ("rear_cover.stl", 1)), "completed", 5),
        ("Voron_toolhead_plate_2_ABS_1h40m.gcode", _objects(("[a]_cw2_main_body.stl", 1), ("latch_x2.stl", 2)), "completed", 4),
        ("Voron_toolhead_plate_3_ABS_55m.gcode", _objects(("[a]_front_cover.stl", 1)), "error", 3),
        ("Voron_toolhead_plate_3_ABS_58m.gcode", _objects(("[a]_front_cover.stl", 1)), "completed", 2.8),
    ]
    for filename, objects, status, days_ago in plates:
        start = now - days_ago * 86400
        data = samples.orca_gcode(objects=objects, color="#DC2626", material="ABS", filament_profile="Polymaker ABS",
                                  print_time=7200, filament_mm=9000, filament_g=27, footprint=(60, 45), height=40,
                                  body_lines=40)
        sim.add_file(filename, data, modified=start - 600)
        SLICED[filename] = (hashlib.sha256(data).hexdigest(), start - 600)
        job = sim.new_job(filename, start)
        sim.finish_job(job, status, start + 7000, 1.0 if status == "completed" else 0.3)


def _live_print_loop(sim: Sim, port: int) -> None:
    """Keep one printer busy so the dashboard shows a print in progress."""
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10)
    name = "headphone_stand_PETG_3h12m.gcode"
    sim.add_file(name, samples.orca_gcode(objects=["headphone_stand.stl_id_0_copy_0"], color="#16A34A",
                                          material="PETG", filament_profile="Overture PETG", print_time=11520,
                                          filament_mm=21000, filament_g=62.5, shape="cylinder", body_lines=60))
    time.sleep(4)
    client.post("/_sim/spool", params={"spool_id": 6})
    while True:
        client.post("/_sim/start", params={"filename": name})
        for step in range(1, 200):
            time.sleep(3)
            client.post("/_sim/progress", params={"progress": min(0.999, 0.42 + step * 0.003)})
        client.post("/_sim/finish", params={"status": "completed"})
        time.sleep(20)


def _send_slices(api: httpx.Client) -> None:
    """What the OrcaSlicer plugin would have sent for the toolhead plates: one project file
    (stored once) holding every object, plus a slice from an unsaved project."""
    plate = samples.orca_3mf_plate([("[a]_main_body.stl", 1, 40), ("rear_cover.stl", 1, 30), ("[a]_front_cover.stl", 1, 35),
                                    ("[a]_cw2_main_body.stl", 1, 30), ("latch_x2.stl", 2, 12)], title="Voron toolhead")
    for filename, (sha, sliced_at) in sorted(SLICED.items(), key=lambda kv: kv[1][1]):
        meta = {"output_name": filename, "gcode_sha256": sha, "sliced_at": sliced_at, "host": "http://127.0.0.1:7125",
                "slicer_version": "2.5.1", "project_name": "Voron toolhead", "project_path": "/home/maker/projects/Voron toolhead.3mf"}
        api.post("/slices", data={"meta": json.dumps(meta)},
                 files={"project": ("Voron toolhead.3mf", plate, "application/octet-stream")})
    api.post("/slices", data={"meta": json.dumps({"output_name": "Plate_1.gcode", "sliced_at": time.time() - 3600,
                                                  "slicer_version": "2.5.1", "project_name": "Untitled"})})


def _organize(api: httpx.Client) -> None:
    """Put the demo models into folders and add a few tags, once the history import has run."""
    deadline = time.time() + 30
    projects: dict[str, int] = {}
    while time.time() < deadline and len(projects) < 9:
        time.sleep(1)
        projects = {p["name"]: p["id"] for p in api.get("/projects").json()}

    def folder(name: str, parent: int | None = None, color: str | None = None) -> int:
        return api.post("/categories", json={"name": name, "parent_id": parent, "color": color}).json()["id"]

    calibration = folder("Calibration", color="#eab308")
    functional = folder("Functional", color="#3b82f6")
    electronics = folder("Electronics", functional)
    organizers = folder("Organizers", functional)
    clips = folder("Clips & hooks", functional)
    printer_parts = folder("Printer parts", color="#f97316")
    decor = folder("Decor", color="#ec4899")
    placement = {
        "3DBenchy": calibration, "Voron_Cube": calibration, "raspberry_pi_case": electronics,
        "gridfinity_bin_2x3": organizers, "cable clip x8": clips, "filament spool holder": printer_parts,
        "planter low poly": decor, "Voron toolhead": printer_parts,
    }
    for name, category in placement.items():
        if name in projects:
            api.post("/library/move", json={"projects": [projects[name]], "category_id": category})
    tags = {"planter low poly": ["gift"], "gridfinity_bin_2x3": ["workshop"], "cable clip x8": ["workshop", "desk"]}
    for name, values in tags.items():
        if name in projects:
            api.post("/library/tags", json={"projects": [projects[name]], "add": values})
    if "Voron toolhead" in projects:
        api.post(f"/projects/{projects['Voron toolhead']}/parts/generate", json={"source": "files"})
    best = [j["id"] for j in api.get("/jobs", params={"result": "success", "limit": 6}).json()["items"]]
    api.post("/library/tags", json={"jobs": best[:3], "add": ["favorite"]})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data", default="demo-data")
    parser.add_argument("--static", default=str(Path(__file__).resolve().parents[2] / "frontend" / "dist"))
    args = parser.parse_args()

    data = Path(args.data).resolve()
    shutil.rmtree(data, ignore_errors=True)
    inbox = data / "inbox"
    inbox.mkdir(parents=True)
    _make_inbox(inbox)

    sims = []
    for i, (name, port, count, seed) in enumerate(PRINTERS):
        sim = Sim(name, None if i < 2 else ["history", "file_manager", "webcam"])
        seed_demo(sim, count, seed)
        if i == 0:
            _seed_build(sim)
        _serve(create_fake(sim), port)
        sims.append((sim, port))

    static = Path(args.static)
    settings = Settings(data_dir=data / "app", inbox_dir=inbox, inbox_scan_interval=5, auth_username=None,
                        auth_password=None, static_dir=static if (static / "index.html").exists() else None,
                        timelapse_wait_minutes=2, log_level="INFO")
    server = _serve(create_app(settings), args.port)
    api = httpx.Client(base_url=f"http://127.0.0.1:{args.port}/api", timeout=30)
    for name, port, *_ in PRINTERS:
        api.post("/printers", json={"name": name, "url": f"http://127.0.0.1:{port}"})
    threading.Thread(target=_live_print_loop, args=sims[0], daemon=True).start()
    _organize(api)
    _send_slices(api)
    print(f"Layerlog demo running at http://127.0.0.1:{args.port}  (Ctrl+C to stop)")
    try:
        while not server.should_exit:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
