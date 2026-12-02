"""Runs the OrcaSlicer plugin against a stand-in for OrcaSlicer's `orca` module (built from the
OrcaSlicer 2.5 plugin docs) and a real Layerlog server."""

import enum
import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import httpx
import pytest

from devtools import samples
from layerlog.config import Settings
from layerlog.main import create_app

from .conftest import ServerThread, free_port, wait_for

PLUGIN = Path(__file__).resolve().parents[1] / "layerlog" / "plugin_files" / "layerlog_sync.py"


def fake_orca(storage: Path) -> types.ModuleType:
    orca = types.ModuleType("orca")
    orca.registered = []
    orca.permissions = {}
    orca.messages = []

    class Result:
        def __init__(self, kind, message=""):
            self.kind, self.message = kind, message

    class ExecutionResult:
        success = staticmethod(lambda message="", data="": Result("success", message))
        skipped = staticmethod(lambda message="": Result("skipped", message))

    class PythonPluginBase:
        _config = "{}"

        def get_config(self):
            return self._config

    class LifecycleEvent(enum.Enum):
        ProjectOpened = 1
        ProjectAfterSave = 2
        ProjectDirtyChanged = 3
        GCodeExportFinished = 4

    slicing = types.SimpleNamespace(SlicingPipelineCapabilityBase=type("SPB", (PythonPluginBase,), {}),
                                    Step=enum.Enum("Step", "posSlice psGCodePostProcess"))
    orca.slicing = slicing
    orca.script = types.SimpleNamespace(ScriptPluginCapabilityBase=type("SB", (PythonPluginBase,), {}))
    orca.base = type("base", (), {})
    orca.plugin = lambda cls: cls
    orca.ExecutionResult = ExecutionResult
    orca.LifecycleEvent = LifecycleEvent
    orca.register_capability = orca.registered.append
    orca.request_permissions = lambda **kw: orca.permissions.update(kw)
    orca.host = types.SimpleNamespace(
        plugin=types.SimpleNamespace(storage=lambda: str(storage)),
        ui=types.SimpleNamespace(message=lambda text, **kw: orca.messages.append((text, kw)) or "ok"))
    return orca


@pytest.fixture
def layerlog(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username="me", auth_password="pw", timelapse_wait_minutes=1.0, log_level="WARNING")
    with ServerThread(create_app(settings)) as app, httpx.Client(base_url=app.url, auth=("me", "pw"), timeout=20) as api:
        yield app, api


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    orca = fake_orca(tmp_path / "plugin-storage")
    monkeypatch.setitem(sys.modules, "orca", orca)
    spec = importlib.util.spec_from_file_location("layerlog_sync_under_test", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.RETRY_SECONDS = 0.5
    module.LayerlogSyncPlugin().register_capabilities()
    sync_cls, test_cls = orca.registered
    sync, test = sync_cls(), test_cls()
    sync.on_load()
    yield orca, module, sync, test
    sync.on_unload()


def _ctx(**kw):
    return types.SimpleNamespace(**kw)


def test_plugin_sends_project_and_fingerprint(layerlog, plugin, tmp_path):
    (app, api), (orca, module, sync, test) = layerlog, plugin
    assert orca.permissions == {"threading": True}
    assert sync.get_name() == "Layerlog Sync" and test.get_name() == "Layerlog: test connection"

    # Layerlog is down at first: the slice is queued, not lost, and slicing still succeeds
    sync._config = json.dumps({"layerlog_url": f"http://127.0.0.1:{free_port()}", "username": "me", "password": "pw"})
    project = tmp_path / "Voron toolhead.3mf"
    project.write_bytes(samples.orca_3mf_plate([("[a]_belt_clamp_x4.stl", 2, 10), ("x_carriage.stl", 1, 30)]))
    sync.on_lifecycle_event(orca.LifecycleEvent.ProjectAfterSave, _ctx(name=str(project)))
    gcode = tmp_path / "out.gcode"
    gcode.write_bytes(samples.orca_gcode(objects=["x_carriage.stl_id_1_copy_0"]))
    assert sync.execute(_ctx(step=orca.slicing.Step.posSlice)).kind == "success"  # other steps are ignored
    result = sync.execute(_ctx(step=orca.slicing.Step.psGCodePostProcess, gcode_path=str(gcode),
                               output_name="Voron_toolhead_plate_1.gcode", host="http://voron.local:7125",
                               orca_version="2.5.1"))
    assert result.kind == "success"
    queue = Path(module._STATE["storage"]) / "queue"
    wait_for(lambda: module._STATE["last_error"], message="failed delivery attempt")
    assert len(list(queue.iterdir())) == 1

    # test connection against a bad address explains the problem
    assert test.execute().kind == "skipped" and "Couldn't reach Layerlog" in orca.messages[-1][0]

    # the user fixes the address: the queued slice goes out, with the project as saved
    project.write_bytes(b"edited after slicing - must not be sent")
    sync._config = json.dumps({"layerlog_url": app.url, "username": "me", "password": "pw"})
    result = test.execute()
    assert result.kind == "success" and "Sent 1 queued slice(s); 0 still waiting" in result.message
    slices = api.get("/api/slices").json()
    assert len(slices) == 1
    received = slices[0]
    assert received["output_name"] == "Voron_toolhead_plate_1.gcode"
    assert received["gcode_sha256"] == hashlib.sha256(gcode.read_bytes()).hexdigest()
    assert received["host"] == "http://voron.local:7125" and received["slicer_version"] == "2.5.1"
    assert received["project_name"] == "Voron toolhead" and received["project_file"]["version"] == 1
    assert received["objects"] == ["[a]_belt_clamp_x4.stl", "x_carriage.stl"]

    # unsaved changes are flagged; the background thread sends without any button press
    sync.on_lifecycle_event(orca.LifecycleEvent.ProjectDirtyChanged, _ctx(dirty=True))
    sync.execute(_ctx(step=orca.slicing.Step.psGCodePostProcess, gcode_path=str(gcode),
                      output_name="Voron_toolhead_plate_2.gcode", host=None, orca_version="2.5.1"))
    newest = wait_for(lambda: next((s for s in api.get("/api/slices").json()
                                    if s["output_name"] == "Voron_toolhead_plate_2.gcode"), None), message="auto send")
    assert newest["project_dirty"] is True and newest["project_file"]["id"] == received["project_file"]["id"]
    assert list(queue.iterdir()) == []


def test_plugin_without_saved_project(layerlog, plugin, tmp_path):
    (app, api), (orca, module, sync, _test) = layerlog, plugin
    sync._config = json.dumps({"layerlog_url": app.url, "username": "me", "password": "pw"})
    sync.on_lifecycle_event(orca.LifecycleEvent.ProjectOpened, _ctx(name="Untitled"))
    gcode = tmp_path / "plate.gcode"
    gcode.write_bytes(b"G28\n")
    sync.execute(_ctx(step=orca.slicing.Step.psGCodePostProcess, gcode_path=str(gcode), output_name="plate.gcode",
                      host=None, orca_version="2.5.1"))
    record = wait_for(lambda: (r := api.get("/api/slices").json()) and r[0], message="slice received")
    assert record["status"] == "no_project" and record["project_file"] is None

    # a broken G-code path must never fail the slice
    assert sync.execute(_ctx(step=orca.slicing.Step.psGCodePostProcess, gcode_path=str(tmp_path / "missing"),
                             output_name="x.gcode", host=None, orca_version="2.5.1")).kind == "success"


def test_no_slice_lost_while_uploader_runs(layerlog, plugin, tmp_path):
    """Slices queued while the uploader is scanning the queue must all arrive (regression:
    the uploader used to delete a half-written queue entry)."""
    (app, api), (orca, module, sync, _test) = layerlog, plugin
    module.RETRY_SECONDS = 0  # the uploader rescans the queue continuously
    sync._config = json.dumps({"layerlog_url": app.url, "username": "me", "password": "pw"})
    gcode = tmp_path / "plate.gcode"
    for n in range(40):
        gcode.write_bytes(f"G28 ; {n}\n".encode())
        sync.execute(_ctx(step=orca.slicing.Step.psGCodePostProcess, gcode_path=str(gcode),
                          output_name=f"part_{n}.gcode", host=None, orca_version="2.5.1"))
    names = wait_for(lambda: (r := {s["output_name"] for s in api.get("/api/slices", params={"limit": 200}).json()})
                     and len(r) == 40 and r, timeout=30, message="all 40 slices")
    assert names == {f"part_{n}.gcode" for n in range(40)}
