# /// script
# [tool.orcaslicer.plugin]
# name = "Layerlog Sync"
# description = "Saves each slice's project (3MF) to your Layerlog server, so every print is kept with the exact project file it came from."
# author = "Layerlog"
# version = "1.0.0"
# ///
"""Layerlog Sync for OrcaSlicer 2.5+.

What it does
    * When you open or save a project, it keeps a private copy of the .3mf (OrcaSlicer asks
      once per project file whether the plugin may read it).
    * When you slice, it fingerprints the G-code (SHA-256) and queues a small upload: the
      G-code's name and fingerprint plus that project copy.
    * A background thread sends the queue to Layerlog and keeps retrying while Layerlog is
      unreachable, so nothing is lost. Slicing is never slowed down or failed by the plugin.

Layerlog then links the print to that exact project version when the G-code starts on a
printer. Identical projects are stored once; changed ones become the next version.

Setup: Plugins dialog -> Layerlog Sync -> Config: set "layerlog_url" (and username /
password if your Layerlog requires a login). Then run "Layerlog: test connection" once and
allow network access when asked.

Limit: OrcaSlicer plugins can't export the project, so unsaved changes aren't included.
Save (Ctrl+S) before slicing; Layerlog marks prints sliced from an unsaved project.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import shutil
import ssl
import threading
import time
import uuid
from urllib.parse import urlsplit

import orca

DEFAULT_URL = "http://layerlog.local:8000"  # filled in when downloaded from your Layerlog
PLUGIN_VERSION = "1.0.0"
RETRY_SECONDS = 60

_STATE: dict = {
    "capability": None,  # the LayerlogSync instance (owns the config)
    "storage": None,  # private data folder
    "project_path": None,
    "project_name": None,
    "project_saved_at": None,
    "project_cache": None,  # our copy of the project as last saved
    "dirty": False,
    "wake": threading.Event(),
    "stop": threading.Event(),
    "worker": None,
    "lock": threading.Lock(),
    "flush_lock": threading.Lock(),  # one sender at a time (worker thread vs. test button)
    "config_cache": None,
    "last_error": None,
}


def _log(message: str) -> None:
    print(f"[Layerlog Sync] {message}")  # OrcaSlicer writes this to data_dir()/log/python_*.log


# -- configuration ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "layerlog_url": DEFAULT_URL,
    "username": "",
    "password": "",
    "send_project_file": True,
}


def _config() -> dict:
    cap = _STATE["capability"]
    cfg = dict(DEFAULT_CONFIG)
    if cap is not None:
        try:
            cfg.update(json.loads(cap.get_config() or "{}"))
            _STATE["config_cache"] = dict(cfg)
        except (ValueError, TypeError):
            _log("config is not valid JSON; using defaults")
        except Exception:  # e.g. not callable from this thread: use the last good copy
            cfg.update(_STATE["config_cache"] or {})
    cfg["layerlog_url"] = str(cfg.get("layerlog_url") or DEFAULT_URL).strip().rstrip("/")
    if "://" not in cfg["layerlog_url"]:
        cfg["layerlog_url"] = "http://" + cfg["layerlog_url"]
    return cfg


# -- HTTP (http.client: no extra dependencies) --------------------------------------------------

def _connection(url: str, timeout: float):
    parts = urlsplit(url)
    if parts.scheme == "https":
        return http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout,
                                           context=ssl.create_default_context()), parts.path.rstrip("/")
    return http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout), parts.path.rstrip("/")


def _auth_headers(cfg: dict) -> dict:
    if cfg.get("username"):
        token = base64.b64encode(f"{cfg['username']}:{cfg.get('password', '')}".encode()).decode()
        return {"Authorization": f"Basic {token}"}
    return {}


def _get(path: str, timeout: float = 10) -> tuple[int, str]:
    cfg = _config()
    conn, prefix = _connection(cfg["layerlog_url"], timeout)
    try:
        conn.request("GET", prefix + path, headers={"User-Agent": f"LayerlogSync/{PLUGIN_VERSION}", **_auth_headers(cfg)})
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8", "replace")
    finally:
        conn.close()


def _post_slice(meta: dict, project_file: str | None) -> tuple[int, str]:
    """POST /api/slices as multipart/form-data, streaming the 3MF from disk."""
    cfg = _config()
    boundary = uuid.uuid4().hex
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"meta\"\r\n"
            f"Content-Type: application/json\r\n\r\n{json.dumps(meta)}\r\n").encode()
    file_head = b""
    size = 0
    if project_file:
        name = os.path.basename(meta.get("project_path") or project_file).replace('"', "")
        file_head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"project\"; filename=\"{name}\"\r\n"
                     f"Content-Type: application/octet-stream\r\n\r\n").encode()
        size = os.path.getsize(project_file)
    tail = (b"\r\n" if project_file else b"") + f"--{boundary}--\r\n".encode()
    conn, prefix = _connection(cfg["layerlog_url"], timeout=120)
    try:
        conn.putrequest("POST", prefix + "/api/slices")
        for key, value in {"Content-Type": f"multipart/form-data; boundary={boundary}",
                           "Content-Length": str(len(head) + len(file_head) + size + len(tail)),
                           "User-Agent": f"LayerlogSync/{PLUGIN_VERSION}", **_auth_headers(cfg)}.items():
            conn.putheader(key, value)
        conn.endheaders()
        conn.send(head)
        if project_file:
            conn.send(file_head)
            with open(project_file, "rb") as fh:
                while chunk := fh.read(1024 * 1024):
                    conn.send(chunk)
        conn.send(tail)
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8", "replace")
    finally:
        conn.close()


# -- the upload queue (plain folders in the plugin's private storage) ------------------------

def _queue_dir() -> str:
    path = os.path.join(_STATE["storage"], "queue")
    os.makedirs(path, exist_ok=True)
    return path


def _enqueue(meta: dict) -> None:
    """Write the entry in a staging folder, then move it into the queue in one step, so the
    uploader never sees (and never discards) a half-written entry."""
    name = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    staging = os.path.join(_STATE["storage"], "staging", name)
    os.makedirs(staging)
    cfg = _config()
    with _STATE["lock"]:
        cache = _STATE["project_cache"]
        if cfg.get("send_project_file") and cache and os.path.isfile(cache):
            shutil.copyfile(cache, os.path.join(staging, "project.3mf"))
    with open(os.path.join(staging, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    os.replace(staging, os.path.join(_queue_dir(), name))
    _STATE["wake"].set()


def flush_queue() -> tuple[int, int]:
    """Send everything queued. Returns (sent, still_queued)."""
    with _STATE["flush_lock"]:
        return _flush()


def _flush() -> tuple[int, int]:
    sent = 0
    items = sorted(os.listdir(_queue_dir()))
    for entry in items:
        item = os.path.join(_queue_dir(), entry)
        try:
            with open(os.path.join(item, "meta.json"), encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            shutil.rmtree(item, ignore_errors=True)
            continue
        project = os.path.join(item, "project.3mf")
        try:
            status, body = _post_slice(meta, project if os.path.isfile(project) else None)
        except OSError as exc:  # unreachable, refused, or network permission not granted yet
            _STATE["last_error"] = f"{exc.__class__.__name__}: {exc}"
            break
        if 200 <= status < 300:
            shutil.rmtree(item, ignore_errors=True)
            sent += 1
            _STATE["last_error"] = None
            _log(f"sent {meta.get('output_name')}")
        elif status in (400, 413, 422):  # Layerlog rejected it: retrying won't help
            _log(f"Layerlog rejected {meta.get('output_name')} ({status}): {body[:200]}")
            shutil.rmtree(item, ignore_errors=True)
        else:
            _STATE["last_error"] = f"HTTP {status}: {body[:200]}"
            break
    return sent, len(os.listdir(_queue_dir()))


def _worker() -> None:
    while not _STATE["stop"].is_set():
        try:
            flush_queue()
        except Exception as exc:  # never let the thread die
            _STATE["last_error"] = str(exc)
            _log(f"upload error: {exc}")
        _STATE["wake"].wait(RETRY_SECONDS)
        _STATE["wake"].clear()


# -- capabilities -------------------------------------------------------------------------------------

class LayerlogSync(orca.slicing.SlicingPipelineCapabilityBase):
    """Fingerprints every exported/uploaded G-code and queues it with the project file."""

    def get_name(self):
        return "Layerlog Sync"

    def get_default_config(self):
        return dict(DEFAULT_CONFIG)

    def on_load(self):
        _STATE["capability"] = self
        _STATE["storage"] = str(orca.host.plugin.storage())
        os.makedirs(_STATE["storage"], exist_ok=True)
        # entries half-written when OrcaSlicer last closed never reached the queue: drop them
        shutil.rmtree(os.path.join(_STATE["storage"], "staging"), ignore_errors=True)
        _STATE["stop"].clear()
        worker = threading.Thread(target=_worker, name="layerlog-sync", daemon=True)
        _STATE["worker"] = worker
        worker.start()

    def on_unload(self):
        _STATE["stop"].set()
        _STATE["wake"].set()

    def on_lifecycle_event(self, event, ctx):
        events = orca.LifecycleEvent
        try:
            if event in (events.ProjectOpened, events.ProjectAfterSave):
                self._remember_project(getattr(ctx, "name", "") or "")
            elif event == getattr(events, "ProjectDirtyChanged", object()):
                _STATE["dirty"] = bool(getattr(ctx, "dirty", False))
            elif event in tuple(getattr(events, n) for n in ("ProjectNew", "ProjectCreated", "ProjectClosed")
                                if hasattr(events, n)):
                self._forget_project()
        except Exception as exc:
            _log(f"lifecycle event error: {exc}")

    def _forget_project(self):
        with _STATE["lock"]:
            _STATE.update(project_path=None, project_name=None, project_saved_at=None, project_cache=None, dirty=False)

    def _remember_project(self, path: str):
        """Runs on the UI thread, where OrcaSlicer can ask permission to read the file."""
        if not path.lower().endswith(".3mf") or not os.path.isfile(path):
            self._forget_project()
            _STATE["project_name"] = os.path.splitext(os.path.basename(path))[0] or None
            return
        cache = os.path.join(_STATE["storage"], "current_project.3mf")
        try:
            shutil.copyfile(path, cache + ".part")
            os.replace(cache + ".part", cache)
        except (OSError, PermissionError) as exc:
            _log(f"can't read {path}: {exc}")
            self._forget_project()
            return
        with _STATE["lock"]:
            _STATE.update(project_path=path, project_name=os.path.splitext(os.path.basename(path))[0],
                          project_saved_at=os.path.getmtime(path), project_cache=cache, dirty=False)

    def execute(self, ctx):
        if ctx.step != orca.slicing.Step.psGCodePostProcess:
            return orca.ExecutionResult.success()
        try:
            digest = hashlib.sha256()
            with open(ctx.gcode_path, "rb") as fh:  # the G-code's folder is readable at this step
                while chunk := fh.read(1024 * 1024):
                    digest.update(chunk)
            with _STATE["lock"]:
                project = {k: _STATE[k] for k in ("project_path", "project_name", "project_saved_at", "dirty")}
            output_name = getattr(ctx, "output_name", "") or os.path.basename(ctx.gcode_path)
            _enqueue({
                "output_name": os.path.basename(str(output_name)),
                "gcode_sha256": digest.hexdigest(),
                "sliced_at": time.time(),
                "host": str(ctx.host) if getattr(ctx, "host", None) else None,
                "slicer_version": str(getattr(ctx, "orca_version", "") or "") or None,
                "plugin_version": PLUGIN_VERSION,
                "project_path": project["project_path"],
                "project_name": project["project_name"],
                "project_saved_at": project["project_saved_at"],
                "project_dirty": project["dirty"],
            })
        except Exception as exc:  # never fail a slice because of Layerlog
            _log(f"couldn't queue slice: {exc}")
        return orca.ExecutionResult.success()


class LayerlogTestConnection(orca.script.ScriptPluginCapabilityBase):
    """Run once after setup: checks the server, triggers OrcaSlicer's network permission
    prompt (on the UI thread, where it can be answered) and sends anything queued."""

    def get_name(self):
        return "Layerlog: test connection"

    def execute(self):
        cfg = _config()
        url = cfg["layerlog_url"]
        try:
            status, body = _get("/api/health")
            if status != 200:
                raise OSError(f"HTTP {status}")
            version = json.loads(body).get("version", "?")
            status, _ = _get("/api/slices?limit=1")
            if status == 401:
                raise OSError("Layerlog needs a login: set username and password in this plugin's config")
            sent, left = flush_queue()
        except Exception as exc:
            orca.host.ui.message(f"Couldn't reach Layerlog at {url}:\n{exc}\n\nCheck layerlog_url in the plugin's Config tab.",
                                 title="Layerlog Sync", buttons="ok", icon="error")
            return orca.ExecutionResult.skipped(f"Layerlog unreachable: {exc}")
        project = _STATE["project_name"] or "none yet (open or save a project)"
        message = (f"Connected to Layerlog {version} at {url}.\n\nCurrent project: {project}\n"
                   f"Sent {sent} queued slice(s); {left} still waiting.")
        orca.host.ui.message(message, title="Layerlog Sync", buttons="ok", icon="info")
        return orca.ExecutionResult.success(message)


@orca.plugin
class LayerlogSyncPlugin(orca.base):
    def register_capabilities(self):
        orca.request_permissions(threading=True)  # for the background uploader
        orca.register_capability(LayerlogSync)
        orca.register_capability(LayerlogTestConnection)
