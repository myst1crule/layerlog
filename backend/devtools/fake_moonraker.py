"""A simulated Moonraker server for tests and UI demos.

Implements the slice of the Moonraker API Layerlog uses (websocket JSON-RPC, history, files,
metadata, upload, webcams, Spoolman proxy, moonraker-timelapse notifications) plus a few
``/_sim/*`` control endpoints to drive a fake print.

    python -m devtools.fake_moonraker --port 7125 --name "Voron 2.4" --seed 12
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from email.utils import formatdate
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

from layerlog.parsers.gcode import parse_gcode_bytes
from layerlog.util import split_vector, to_float

from . import samples


class Sim:
    def __init__(self, name: str = "sim", components: list[str] | None = None) -> None:
        self.name = name
        self.components = components or ["history", "file_manager", "spoolman", "timelapse", "webcam"]
        self.files: dict[str, dict[str, Any]] = {}
        self.timelapse: dict[str, dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []
        self.next_job = 1
        self.clients: set[WebSocket] = set()
        self.spool_id: int | None = None
        self.spools: dict[int, dict[str, Any]] = {}
        self.print_stats: dict[str, Any] = {"state": "standby", "filename": "", "print_duration": 0.0,
                                            "total_duration": 0.0, "filament_used": 0.0, "message": "",
                                            "info": {"current_layer": None, "total_layer": None}}
        self.progress = 0.0
        self.current: dict[str, Any] | None = None
        self.video_bytes: bytes | None = None
        # behaviour of other Moonraker builds and broken setups, for tests
        self.clock_offset = 0.0  # seconds the printer's clock is ahead (negative: behind)
        self.history_page_cap: int | None = None  # server returns at most this many per page
        self.history_ignores_order = False  # always oldest first
        self.download_delay = 0.0  # seconds per G-code download (a slow printer)
        self.downloads: list[str] = []  # G-code files downloaded, in order

    # -- files ------------------------------------------------------------------------
    def add_file(self, path: str, data: bytes, modified: float | None = None) -> dict[str, Any]:
        modified = modified or time.time()
        info = parse_gcode_bytes(data)
        meta = self._metadata(path, data, modified, info)
        self.files[path] = {"data": data, "modified": modified, "metadata": meta}
        thumb = info.best_thumbnail()
        if thumb:
            directory = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
            stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            rel = f".thumbs/{stem}-{thumb.width}x{thumb.height}.png"
            self.files[directory + rel] = {"data": thumb.data, "modified": modified, "metadata": None}
            meta["thumbnails"] = [{"width": thumb.width, "height": thumb.height, "size": len(thumb.data),
                                   "relative_path": rel}]
        return meta

    @staticmethod
    def _metadata(path: str, data: bytes, modified: float, info) -> dict[str, Any]:
        cfg = info.config
        lengths = [to_float(v) or 0 for v in split_vector(info.header.get("filament used [mm]"))]
        grams = [to_float(v) or 0 for v in split_vector(info.header.get("filament used [g]"))]
        return {
            "size": len(data),
            "modified": modified,
            "uuid": f"{abs(hash(path)) % 10**8:08d}-0000-0000-0000-000000000000",
            "slicer": info.slicer,
            "slicer_version": info.slicer_version,
            "estimated_time": info.estimated_time,
            "layer_height": to_float(cfg.get("layer_height")),
            "first_layer_height": to_float(cfg.get("initial_layer_print_height") or cfg.get("first_layer_height")),
            "object_height": info.max_z,
            "filament_total": sum(lengths) or None,
            "filament_weight_total": sum(grams) or None,
            "filament_type": cfg.get("filament_type"),
            "filament_name": cfg.get("filament_settings_id"),
            "filament_colors": split_vector(cfg.get("filament_colour")),
            "nozzle_diameter": 0.4,
            "first_layer_extr_temp": to_float(split_vector(cfg.get("nozzle_temperature_initial_layer") or "0")[0]),
            "first_layer_bed_temp": to_float(split_vector(cfg.get("textured_plate_temp_initial_layer") or "0")[0]),
            "filename": path,
            "thumbnails": [],
        }

    def file_list(self, root: str) -> list[dict[str, Any]]:
        store = self.files if root == "gcodes" else self.timelapse
        return [{"path": p, "modified": f["modified"], "size": len(f["data"]), "permissions": "rw"}
                for p, f in store.items() if root != "gcodes" or not p.split("/")[-2:-1] == [".thumbs"]]

    # -- notifications -------------------------------------------------------------------
    async def notify(self, method: str, params: list[Any]) -> None:
        message = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
        for ws in list(self.clients):
            try:
                await ws.send_text(message)
            except Exception:
                self.clients.discard(ws)

    async def status_update(self, diff: dict[str, Any]) -> None:
        await self.notify("notify_status_update", [diff, time.time()])

    # -- print lifecycle -------------------------------------------------------------------
    def new_job(self, filename: str, start_time: float) -> dict[str, Any]:
        meta = dict(self.files[filename]["metadata"])
        job = {
            "job_id": f"{self.next_job:06X}",
            "user": "_TRUSTED_USER_",
            "filename": filename,
            "exists": True,
            "status": "in_progress",
            "start_time": start_time,
            "end_time": None,
            "print_duration": 0.0,
            "total_duration": 0.0,
            "filament_used": 0.0,
            "metadata": meta,
            "auxiliary_data": [],
        }
        self.next_job += 1
        self.history.append(job)
        return job

    def finish_job(self, job: dict[str, Any], status: str, end_time: float, fraction: float = 1.0) -> None:
        total = job["metadata"].get("filament_total") or 1000.0
        est = job["metadata"].get("estimated_time") or 600.0
        job.update({
            "status": status,
            "end_time": end_time,
            "print_duration": est * fraction,
            "total_duration": est * fraction + 95,
            "filament_used": total * fraction,
        })
        if self.spool_id is not None:
            job["auxiliary_data"] = [{"provider": "spoolman", "name": "spool_ids", "value": [self.spool_id],
                                      "description": "Spool IDs used", "units": None}]

    def add_timelapse(self, job: dict[str, Any], rendered_at: float) -> str:
        base = job["filename"].rsplit("/", 1)[-1]
        stamp = datetime.fromtimestamp(rendered_at).strftime("%Y%m%d_%H%M")
        name = f"timelapse_{base}_{stamp}.mp4"
        self.timelapse[name] = {"data": self.video(), "modified": rendered_at}
        color = (job["metadata"].get("filament_colors") or ["#F97316"])[0]
        self.timelapse[name[:-4] + ".jpg"] = {"data": samples.png(320, 240, color), "modified": rendered_at}
        return name

    def video(self) -> bytes:
        if self.video_bytes is None:
            self.video_bytes = _make_video()
        return self.video_bytes


def _make_video() -> bytes:
    if shutil.which("ffmpeg"):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "t.mp4"
            cmd = ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                   "testsrc2=duration=4:size=480x360:rate=12", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                   str(out)]
            if subprocess.run(cmd, check=False).returncode == 0:
                return out.read_bytes()
    return b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024


def create_app(sim: Sim) -> FastAPI:
    app = FastAPI()
    app.state.sim = sim

    @app.middleware("http")
    async def date_header(request, call_next):
        response = await call_next(request)
        response.headers["date"] = formatdate(time.time() + sim.clock_offset, usegmt=True)
        return response

    def ok(result: Any) -> JSONResponse:
        return JSONResponse({"result": result})

    def err(code: int, message: str) -> JSONResponse:
        return JSONResponse({"error": {"code": code, "message": message}}, status_code=code)

    def server_info() -> dict[str, Any]:
        return {"klippy_connected": True, "klippy_state": "ready", "components": sim.components,
                "moonraker_version": "v0.9.3-sim", "api_version": [1, 5, 0]}

    def printer_info() -> dict[str, Any]:
        return {"state": "ready", "state_message": "Printer is ready", "hostname": sim.name,
                "software_version": "v0.12.0-sim"}

    def status() -> dict[str, Any]:
        return {
            "print_stats": dict(sim.print_stats),
            "virtual_sdcard": {"progress": sim.progress, "is_active": sim.print_stats["state"] == "printing"},
            "display_status": {"progress": sim.progress, "message": None},
            "extruder": {"temperature": 219.6 if sim.print_stats["state"] == "printing" else 24.1,
                         "target": 220.0 if sim.print_stats["state"] == "printing" else 0.0},
            "heater_bed": {"temperature": 59.8 if sim.print_stats["state"] == "printing" else 23.5,
                           "target": 60.0 if sim.print_stats["state"] == "printing" else 0.0},
            "webhooks": {"state": "ready", "state_message": "Printer is ready"},
        }

    @app.websocket("/websocket")
    async def websocket(ws: WebSocket):
        await ws.accept()
        sim.clients.add(ws)
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                method, mid = msg.get("method"), msg.get("id")
                if method == "server.connection.identify":
                    result: Any = {"connection_id": id(ws)}
                elif method == "server.info":
                    result = server_info()
                elif method == "printer.info":
                    result = printer_info()
                elif method == "printer.objects.subscribe":
                    result = {"eventtime": time.time(), "status": status()}
                else:
                    await ws.send_text(json.dumps({"jsonrpc": "2.0", "id": mid,
                                                   "error": {"code": -32601, "message": "Method not found"}}))
                    continue
                await ws.send_text(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}))
        except WebSocketDisconnect:
            pass
        finally:
            sim.clients.discard(ws)

    @app.get("/server/info")
    def http_server_info():
        return ok(server_info())

    @app.get("/printer/info")
    def http_printer_info():
        return ok(printer_info())

    @app.get("/server/history/list")
    def history_list(limit: int = 50, start: int = 0, since: float | None = None, order: str = "desc"):
        jobs = [j for j in sim.history if since is None or j["start_time"] > since]
        jobs.sort(key=lambda j: j["start_time"], reverse=(order == "desc" and not sim.history_ignores_order))
        if sim.history_page_cap:
            limit = min(limit, sim.history_page_cap)
        return ok({"count": len(jobs), "jobs": jobs[start:start + limit]})

    @app.get("/server/history/job")
    def history_job(uid: str):
        for job in sim.history:
            if job["job_id"] == uid:
                return ok({"job": job})
        return err(404, f"Invalid job uid: {uid}")

    @app.get("/server/files/metadata")
    def metadata(filename: str):
        entry = sim.files.get(filename)
        if entry is None or entry["metadata"] is None:
            return err(404, f"Metadata not available for <{filename}>")
        return ok(entry["metadata"])

    @app.get("/server/files/list")
    def list_files(root: str = "gcodes"):
        if root == "timelapse" and "timelapse" not in sim.components:
            return err(400, "Invalid root: timelapse")
        return ok(sim.file_list(root))

    @app.get("/server/files/{root}/{path:path}")
    async def get_file(root: str, path: str):
        store = sim.files if root == "gcodes" else sim.timelapse if root == "timelapse" else {}
        entry = store.get(path)
        if entry is None:
            return err(404, f"File {path} not found")
        if root == "gcodes" and not path.startswith(".thumbs/") and "/.thumbs/" not in path:
            sim.downloads.append(path)
            if sim.download_delay:
                await asyncio.sleep(sim.download_delay)
        return Response(entry["data"], media_type="application/octet-stream")

    @app.post("/server/files/upload", status_code=201)
    async def upload(file: UploadFile = File(...), root: str = Form("gcodes"), path: str = Form(""),
                     print: str = Form("false"), checksum: str | None = Form(None)):
        data = await file.read()
        full = f"{path.strip('/')}/{file.filename}" if path else file.filename
        sim.add_file(full, data)
        started = False
        if print == "true" and sim.print_stats["state"] not in ("printing", "paused"):
            await start_print(full)
            started = True
        item = {"path": full, "root": root, "modified": sim.files[full]["modified"], "size": len(data),
                "permissions": "rw"}
        return {"result": {"item": item, "print_started": started, "print_queued": False, "action": "create_file"}}

    @app.post("/printer/print/start")
    async def http_print_start(filename: str):
        await start_print(filename)
        return ok("ok")

    @app.get("/server/webcams/list")
    def webcams():
        return ok({"webcams": [{"name": "cam", "enabled": True, "service": "mjpegstreamer",
                                "snapshot_url": "/_sim/snapshot", "stream_url": "/_sim/stream"}]})

    @app.get("/_sim/snapshot")
    def snapshot():
        return Response(samples.png(320, 240, "#22C55E"), media_type="image/png")

    @app.get("/server/spoolman/spool_id")
    def spool_id():
        if "spoolman" not in sim.components:
            return err(404, "Not found")
        return ok({"spool_id": sim.spool_id})

    @app.post("/server/spoolman/proxy")
    async def spoolman_proxy(request: Request):
        body = await request.json()
        path = body.get("path", "")
        if path.startswith("/v1/spool/"):
            spool = sim.spools.get(int(path.rsplit("/", 1)[-1]))
            if spool:
                return ok({"response": spool, "error": None})
            return ok({"response": None, "error": {"status_code": 404, "message": "No spool"}})
        return ok({"response": None, "error": {"status_code": 404, "message": "unsupported"}})

    # -- simulation controls ------------------------------------------------------------
    async def start_print(filename: str) -> dict[str, Any]:
        job = sim.new_job(filename, time.time())
        sim.current = job
        sim.progress = 0.0
        layers = parse_gcode_bytes(sim.files[filename]["data"]).layer_count
        sim.print_stats.update({"state": "printing", "filename": filename, "print_duration": 0.0,
                                "total_duration": 0.0, "filament_used": 0.0,
                                "info": {"current_layer": 1, "total_layer": layers}})
        await sim.notify("notify_history_changed", [{"action": "added", "job": job}])
        await sim.status_update({"print_stats": dict(sim.print_stats),
                                 "virtual_sdcard": {"progress": 0.0, "is_active": True}})
        return job

    @app.post("/_sim/files")
    async def sim_add_file(request: Request, path: str):
        sim.add_file(path, await request.body())
        await sim.notify("notify_filelist_changed", [{"action": "create_file", "item": {"path": path, "root": "gcodes"}}])
        return {"ok": True}

    @app.post("/_sim/start")
    async def sim_start(filename: str):
        return await start_print(filename)

    @app.post("/_sim/progress")
    async def sim_progress(progress: float):
        sim.progress = progress
        est = (sim.current or {}).get("metadata", {}).get("estimated_time") or 600
        sim.print_stats["print_duration"] = est * progress
        sim.print_stats["total_duration"] = est * progress + 60
        total_layers = sim.print_stats["info"].get("total_layer") or 100
        sim.print_stats["info"] = {"current_layer": max(1, int(total_layers * progress)), "total_layer": total_layers}
        await sim.status_update({"print_stats": dict(sim.print_stats),
                                 "display_status": {"progress": progress},
                                 "virtual_sdcard": {"progress": progress}})
        return {"ok": True}

    @app.post("/_sim/finish")
    async def sim_finish(status: str = "completed", timelapse: bool = True):
        job = sim.current
        if job is None:
            return err(400, "not printing")
        fraction = 1.0 if status == "completed" else max(sim.progress, 0.35)
        sim.finish_job(job, status, time.time(), fraction)
        sim.current = None
        sim.print_stats.update({"state": "complete" if status == "completed" else status,
                                "print_duration": job["print_duration"]})
        await sim.notify("notify_history_changed", [{"action": "finished", "job": job}])
        await sim.status_update({"print_stats": dict(sim.print_stats)})
        if timelapse and "timelapse" in sim.components:
            name = sim.add_timelapse(job, time.time())
            await sim.notify("notify_timelapse_event", [{
                "action": "render", "status": "success", "msg": f"Rendering Video successful: {name}",
                "filename": name, "printfile": job["filename"].rsplit("/", 1)[-1], "previewimage": name[:-4] + ".jpg",
            }])
        return job

    @app.post("/_sim/spool")
    async def sim_spool(spool_id: int | None = None):
        sim.spool_id = spool_id
        await sim.notify("notify_active_spool_set", [{"spool_id": spool_id}])
        return {"ok": True}

    @app.get("/_sim/state")
    def sim_state():
        return {"history": sim.history, "files": list(sim.files), "timelapse": list(sim.timelapse)}

    return app


# -- demo seeding -------------------------------------------------------------------------------

DEMO_MODELS = [
    ("3DBenchy", "cube", ["3DBenchy.stl_id_0_copy_0"]),
    ("Voron_Cube", "cube", ["Voron_Design_Cube_v7.stl_id_0_copy_0"]),
    ("cable_clip_x8", "cylinder", [f"cable_clip.stl_id_0_copy_{i}" for i in range(8)]),
    ("filament_spool_holder", "cylinder", ["spool_holder.stl_id_0_copy_0"]),
    ("gridfinity_bin_2x3", "cube", ["gridfinity_bin_2x3.step_id_0_copy_0"]),
    ("raspberry_pi_case", "cube", ["pi_case_bottom.stl_id_0_copy_0", "pi_case_top.stl_id_1_copy_0"]),
    ("headphone_stand", "cylinder", ["headphone_stand.stl_id_0_copy_0"]),
    ("planter_low_poly", "cylinder", ["planter.stl_id_0_copy_0"]),
]
DEMO_FILAMENTS = [
    ("PLA", "#F97316", "Polymaker PolyTerra PLA"), ("PLA", "#111827", "Bambu PLA Matte"),
    ("PETG", "#3B82F6", "Prusament PETG"), ("PLA", "#E5E7EB", "Elegoo PLA+"),
    ("ASA", "#DC2626", "Polymaker ASA"), ("PETG", "#16A34A", "Overture PETG"),
    ("TPU", "#A855F7", "Sunlu TPU 95A"),
]


def seed_demo(sim: Sim, count: int, seed: int = 7) -> None:
    rng = random.Random(seed)
    now = time.time()
    sim.spools = {}
    for i, (material, color, name) in enumerate(DEMO_FILAMENTS, start=1):
        vendor, _, fname = name.partition(" ")
        sim.spools[i] = {"id": i, "remaining_weight": rng.randint(80, 950), "used_weight": rng.randint(50, 900),
                         "price": 24.99, "initial_weight": 1000,
                         "filament": {"id": i, "name": fname, "material": material, "color_hex": color.lstrip("#"),
                                      "vendor": {"id": i, "name": vendor}, "density": 1.24, "diameter": 1.75,
                                      "weight": 1000, "price": 24.99}}
    t = now - count * 2.6 * 86400
    revisions: dict[str, dict] = {}  # model -> current slice; prints mostly reuse it, sometimes edit it
    for n in range(count):
        model, shape, objects = rng.choice(DEMO_MODELS)
        rev = revisions.get(model)
        if rev is None or rng.random() < 0.3:
            if rev is None:
                material, color, fname = rng.choice(DEMO_FILAMENTS)
                rev = {"material": material, "color": color, "fname": fname, "layer": 0.2, "infill": 15, "walls": 2,
                       "scale": 1.0, "base": rng.uniform(25, 60), "height": rng.uniform(15, 60), "n": 0}
            else:
                rev = dict(rev)
                edit = rng.choice(["layer", "infill", "walls", "scale", "filament", "layer+walls"])
                if edit in ("layer", "layer+walls"):
                    rev["layer"] = rng.choice([x for x in (0.12, 0.16, 0.2, 0.28) if x != rev["layer"]])
                if edit in ("walls", "layer+walls"):
                    rev["walls"] = rng.choice([x for x in (2, 3, 4) if x != rev["walls"]])
                if edit == "infill":
                    rev["infill"] = rng.choice([x for x in (10, 15, 20, 25, 40) if x != rev["infill"]])
                if edit == "scale":
                    rev["scale"] = round(rev["scale"] * rng.choice([0.9, 1.1, 1.2]), 2)
                if edit == "filament":
                    rev["material"], rev["color"], rev["fname"] = rng.choice(DEMO_FILAMENTS)
            rev["n"] += 1
            volume = rev["scale"] ** 3 * (0.6 + rev["infill"] / 50 + rev["walls"] / 8)
            rev["print_time"] = int(rev["base"] * 120 * volume * (0.2 / rev["layer"]))
            rev["mm"] = rev["base"] * 90 * volume
            pt = rev["print_time"]
            rev["filename"] = f"{model}_{rev['material']}_{pt // 3600}h{(pt % 3600) // 60}m.gcode"
            while rev["filename"] in sim.files:  # never overwrite an older revision's file
                pt += 60
                rev["filename"] = f"{model}_{rev['material']}_{pt // 3600}h{(pt % 3600) // 60}m.gcode"
            size = round(rev["base"] * rev["scale"], 2)
            rev["data"] = samples.orca_gcode(
                objects=objects, color=rev["color"], material=rev["material"], filament_profile=rev["fname"],
                layer_height=rev["layer"], infill=rev["infill"], walls=rev["walls"], print_time=rev["print_time"],
                filament_mm=rev["mm"], filament_g=rev["mm"] * 0.00298, shape=shape, body_lines=40,
                footprint=(size, round(size * 0.8, 2)), height=round(rev["height"] * rev["scale"], 2),
                generated=f"rev {rev['n']}")
            rev["new"] = True
            revisions[model] = rev
        print_time = rev["print_time"]
        t += rng.uniform(0.6, 4.5) * 86400
        start = min(t, now - print_time - 3600)
        if rev.pop("new", False):
            sim.add_file(rev["filename"], rev["data"], modified=start - rng.randint(120, 7200))
        filename = rev["filename"]
        status = rng.choices(["completed", "cancelled", "error"], weights=[82, 12, 6])[0]
        color = rev["color"] if rng.random() < 0.8 else rng.choice(DEMO_FILAMENTS)[1]
        sim.spool_id = next(i for i, f in sim.spools.items() if f["filament"]["color_hex"] == color.lstrip("#"))
        job = sim.new_job(filename, start)
        fraction = 1.0 if status == "completed" else rng.uniform(0.05, 0.8)
        end = start + print_time * fraction + 95
        sim.finish_job(job, status, end, fraction)
        if status == "completed" and rng.random() < 0.8:
            sim.add_timelapse(job, end + 40)
    sim.spool_id = 1


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7125)
    parser.add_argument("--name", default="sim-printer")
    parser.add_argument("--seed", type=int, default=0, help="number of historical demo prints to create")
    parser.add_argument("--random-seed", type=int, default=7)
    parser.add_argument("--no-timelapse", action="store_true")
    args = parser.parse_args()
    components = ["history", "file_manager", "spoolman", "webcam"] + ([] if args.no_timelapse else ["timelapse"])
    sim = Sim(args.name, components)
    if args.seed:
        seed_demo(sim, args.seed, args.random_seed)
    uvicorn.run(create_app(sim), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
