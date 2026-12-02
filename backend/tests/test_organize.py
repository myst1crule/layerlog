"""Auto-organize: keyword rules, learning from your filing, Claude (against a fake Messages API)."""

import json
import re
import time

import httpx
import pytest
from fastapi import FastAPI, Request

from devtools import samples
from layerlog.config import Settings
from layerlog.main import create_app

from .conftest import ServerThread, wait_for


@pytest.fixture
def lib(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=0.0, log_level="WARNING")
    with ServerThread(create_app(settings)) as app, httpx.Client(base_url=app.url, timeout=30) as api:
        yield api


def folder(api, name, parent=None):
    return api.post("/api/categories", json={"name": name, "parent_id": parent}).json()["id"]


def model(api, name, category=None, file=None):
    project = api.post("/api/projects", json={"name": name}).json()
    if category is not None:
        api.patch(f"/api/projects/{project['id']}", json={"category_id": category})
    if file is not None:
        api.post(f"/api/projects/{project['id']}/files", data={"role": "edited"},
                 files={"files": (f"{name}.3mf", file, "application/octet-stream")})
    return project["id"]


def run(api, claude="no", ids=None):
    before = api.get("/api/organize/status").json()["last_run"] or 0
    assert api.post("/api/organize/run", json={"claude": claude, "project_ids": ids}).status_code == 202
    wait_for(lambda: (st := api.get("/api/organize/status").json())["last_run"] and st["last_run"] > before
             and not st["running"], message="suggestions done")
    return {sg["project"]["id"]: sg for sg in api.get("/api/organize/suggestions", params={"status": "all"}).json()}


def library(api):
    calibration = folder(api, "Calibration")
    printer = folder(api, "Printer parts")
    for name in ("Voron toolhead", "Voron skirt", "Voron belt clamp"):
        model(api, name, printer)
    for name in ("Benchy", "Calibration cube", "Temp tower"):
        model(api, name, calibration)
    return calibration, printer


def test_rules_learning_accept_and_dismiss(lib):
    api = lib
    calibration, printer = library(api)
    api.patch("/api/settings/organize", json={"rules": [
        {"keywords": ["benchy*", "temp tower"], "category_id": calibration, "tags": ["#Calibration"]}]})
    benchy = model(api, "3DBenchy_v2")
    cover = model(api, "Voron cable cover")
    stand = model(api, "Phone stand")
    got = run(api)

    assert got[benchy]["source"] == "rule" and got[benchy]["category"]["id"] == calibration
    assert got[benchy]["tags"] == ["calibration"] and got[benchy]["confidence"] == 1.0
    assert "benchy*" in got[benchy]["reason"]
    assert got[cover]["source"] == "learned" and got[cover]["category"]["path"][0]["name"] == "Printer parts"
    assert "voron" in got[cover]["reason"] and 0 < got[cover]["confidence"] < 0.85
    assert got[stand]["status"] == "none"  # nothing to go on: no guess
    assert {s["project"]["id"] for s in api.get("/api/organize/suggestions").json()} == {benchy, cover}

    # nothing moves until you accept
    assert api.get(f"/api/projects/{cover}").json()["category_id"] is None
    assert api.post(f"/api/organize/suggestions/{got[cover]['id']}/accept").status_code == 200
    assert api.get(f"/api/projects/{cover}").json()["category_id"] == printer
    # a dismissed suggestion isn't brought back by asking again
    api.post(f"/api/organize/suggestions/{got[benchy]['id']}/dismiss")
    assert api.post("/api/organize/run", json={"claude": "no"}).json()["queued"] == 1  # stand; benchy was dismissed
    assert api.get("/api/organize/suggestions", params={"project_id": benchy}).json()[0]["status"] == "dismissed"
    # accepting into a different folder than suggested
    other = model(api, "Voron door")
    sg = run(api, ids=[other])[other]
    api.post(f"/api/organize/suggestions/{sg['id']}/accept", json={"category_id": calibration})
    assert api.get(f"/api/projects/{other}").json()["category_id"] == calibration


def test_auto_mode_files_only_confident_suggestions(lib):
    api = lib
    calibration, printer = library(api)
    api.patch("/api/settings/organize", json={"mode": "auto", "auto_threshold": 0.85, "rules": [
        {"keywords": ["benchy"], "category_id": calibration}]})
    sure = model(api, "Benchy remix")
    unsure = model(api, "Voron cable cover")
    got = run(api)
    assert got[sure]["status"] == "applied" and api.get(f"/api/projects/{sure}").json()["category_id"] == calibration
    assert got[unsure]["status"] == "pending" and api.get(f"/api/projects/{unsure}").json()["category_id"] is None
    # turning rules and learning off leaves nothing to suggest
    api.patch("/api/settings/organize", json={"rules_enabled": False, "learning_enabled": False})
    late = model(api, "Benchy again")
    assert run(api, ids=[late])[late]["status"] == "none"


def test_api_key_never_leaves_the_server(lib):
    api = lib
    settings = api.patch("/api/settings/claude", json={"api_key": "sk-ant-secret", "enabled": True}).json()
    assert settings["claude"]["api_key_set"] and settings["claude"]["api_key_source"] == "settings"
    assert "sk-ant-secret" not in json.dumps(api.get("/api/settings").json())
    assert api.patch("/api/settings/claude", json={"model": "gpt-4"}).status_code == 400
    cleared = api.patch("/api/settings/claude", json={"api_key": ""}).json()
    assert not cleared["claude"]["api_key_set"]


# -- Claude, against a stand-in for the Messages API -----------------------------------------------


class FakeAnthropic:
    def __init__(self):
        self.requests: list[dict] = []
        self.answers: dict[int, dict] = {}
        self.stop_reason = "end_turn"
        app = FastAPI()

        @app.post("/v1/messages")
        async def messages(request: Request):
            body = await request.json()
            self.requests.append({"body": body, "headers": dict(request.headers), "query": dict(request.query_params)})
            last = body["messages"][0]["content"][-1]["text"]
            ids = [int(i) for i in re.search(r"model ids: ([\d, ]+)\.", last).group(1).split(",")]
            items = [{"model_id": i, "folder_id": None, "new_folder": None, "tags": [], "confidence": 0.5,
                      "reason": "", "same_as": [], "similar_to": [], **self.answers.get(i, {})} for i in ids]
            return {"id": f"msg_{len(self.requests)}", "type": "message", "role": "assistant", "model": body["model"],
                    "content": [{"type": "text", "text": json.dumps({"items": items})}],
                    "stop_reason": self.stop_reason, "stop_sequence": None,
                    "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_creation_input_tokens": 3000,
                              "cache_read_input_tokens": 0}}

        @app.get("/v1/models/{model_id}")
        def model_info(model_id: str):
            return {"id": model_id, "type": "model", "display_name": "Claude Opus 5.5",
                    "created_at": "2026-01-01T00:00:00Z"}

        self.app = app


@pytest.fixture
def claude(lib, monkeypatch):
    fake = FakeAnthropic()
    with ServerThread(fake.app) as server:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", server.url)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
        yield lib, fake


def test_claude_reviews_pictures_and_names(claude):
    api, fake = claude
    calibration, printer = library(api)
    organizers = folder(api, "Organizers")
    pictured = samples.orca_3mf(object_name="gridfinity_bin.stl", size=30)
    bin_a = model(api, "gridfinity bin 2x3", file=pictured)
    bin_b = model(api, "Gridfinity 1x1 cup")
    dup = model(api, "Voron toolhead v2")
    toolhead = next(p["id"] for p in api.get("/api/projects").json() if p["name"] == "Voron toolhead")
    fake.answers = {
        bin_a: {"new_folder": {"name": "Gridfinity", "parent_id": organizers}, "tags": ["Storage", "#gridfinity"],
                "confidence": 0.9, "reason": "A gridfinity storage bin.", "similar_to": [bin_b, 99999]},
        bin_b: {"new_folder": {"name": "gridfinity", "parent_id": organizers}, "confidence": 0.8, "reason": "Bin."},
        dup: {"folder_id": printer, "confidence": 0.95, "reason": "Voron part.", "same_as": [toolhead]},
    }
    assert api.post("/api/settings/claude/test").json() == {"ok": True, "model": "Claude Opus 5.5"}
    # off until switched on, and only new models are sent automatically
    assert run(api, claude="auto", ids=[bin_a])[bin_a]["source"] != "claude" and not fake.requests
    api.patch("/api/settings/claude", json={"enabled": True, "when": "always"})  # even when learning is sure
    got = run(api, claude="yes", ids=[bin_a, bin_b, dup])

    [req] = fake.requests
    body, headers = req["body"], req["headers"]
    assert "sk-ant-test" in (headers.get("x-api-key", "") + headers.get("authorization", ""))
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    assert body["model"] == "claude-opus-5-5" and body["fallbacks"] == "default"
    assert body["output_config"]["format"]["type"] == "json_schema" and body["output_config"]["effort"] == "medium"
    content = body["messages"][0]["content"]
    cached = [i for i, b in enumerate(content) if b.get("cache_control")]
    items_at = next(i for i, b in enumerate(content) if b.get("text") == "Models to organise:")
    assert cached == [items_at - 1]  # the library part is cached, the models aren't
    assert "Printer parts" in content[0]["text"] and f"{toolhead}: Voron toolhead" in content[0]["text"]
    images = [b for b in content[items_at:] if b["type"] == "image"]
    assert len(images) == 1 and images[0]["source"]["media_type"] == "image/png"

    a, b, d = got[bin_a], got[bin_b], got[dup]
    assert a["source"] == "claude" and a["new_folder"] == {"name": "Gridfinity", "parent_id": organizers}
    assert a["tags"] == ["storage", "gridfinity"] and a["similar"] == [{"project_id": bin_b, "name": "Gridfinity 1x1 cup", "same": False}]
    assert d["category"]["id"] == printer and d["similar"][0] == {"project_id": toolhead, "name": "Voron toolhead", "same": True}
    # accepting both creates the new folder once
    api.post("/api/organize/suggestions/accept", json={"ids": [a["id"], b["id"]]})
    folders = [c for c in api.get("/api/categories").json()["categories"] if c["name"].lower() == "gridfinity"]
    assert len(folders) == 1 and folders[0]["parent_id"] == organizers
    assert api.get(f"/api/projects/{bin_b}").json()["category_id"] == folders[0]["id"]
    assert api.get(f"/api/projects/{bin_a}").json()["tags"] == ["gridfinity", "storage"]

    usage = api.get("/api/settings").json()["claude"]["usage"]
    assert usage["requests"] == 1 and usage["models"] == 3
    assert usage["cost_usd"] == pytest.approx((1000 * 4 + 200 * 20 + 3000 * 5) / 1e6)

    # the monthly limit stops further requests
    api.patch("/api/settings/claude", json={"monthly_limit_usd": 0.01})
    status = api.get("/api/organize/status").json()
    assert not status["claude_ready"] and "limit" in status["claude_unavailable"]
    later = model(api, "Phone stand")
    run(api, claude="yes", ids=[later])
    assert len(fake.requests) == 1


def test_claude_refusal_is_reported(claude):
    api, fake = claude
    library(api)
    api.patch("/api/settings/claude", json={"enabled": True, "use_images": False})
    fake.stop_reason = "refusal"
    pid = model(api, "Mystery widget")
    run(api, claude="yes", ids=[pid])
    assert "declined" in api.get("/api/organize/status").json()["last_error"]
    assert not any(b["type"] == "image" for b in fake.requests[0]["body"]["messages"][0]["content"])


def test_new_models_are_handled_in_the_background(claude, monkeypatch):
    import layerlog.services.organize as organize

    monkeypatch.setattr(organize, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(organize, "POLL_SECONDS", 0.3)
    api, fake = claude
    calibration, _printer = library(api)
    api.patch("/api/settings/organize", json={"mode": "auto", "rules": [{"keywords": ["benchy"], "category_id": calibration}]})
    old = model(api, "Old widget")  # added before Claude was switched on: never sent automatically
    wait_for(lambda: api.get("/api/organize/suggestions", params={"project_id": old}).json(), message="old model seen")
    api.patch("/api/settings/claude", json={"enabled": True, "use_images": False})
    time.sleep(0.05)
    sure = model(api, "Benchy speed")
    new = model(api, "Desk cable tray")
    fake.answers = {new: {"new_folder": {"name": "Desk", "parent_id": None}, "confidence": 0.9, "reason": "Desk."}}
    wait_for(lambda: api.get(f"/api/projects/{sure}").json()["category_id"] == calibration, message="rule auto-filed")
    wait_for(lambda: api.get(f"/api/projects/{new}").json()["category_id"], message="claude auto-filed")
    sent = {int(i) for r in fake.requests for i in re.findall(r"Model (\d+):", json.dumps(r["body"]))}
    assert sent == {new}


def test_more_confident_learning_beats_a_less_sure_claude(claude):
    api, fake = claude
    _calibration, printer = library(api)
    api.patch("/api/settings/claude", json={"enabled": True, "when": "always", "use_images": False})
    pid = model(api, "Voron toolhead fan duct")
    toolhead = next(p["id"] for p in api.get("/api/projects").json() if p["name"] == "Voron toolhead")
    fake.answers = {pid: {"folder_id": None, "new_folder": {"name": "Fans", "parent_id": None}, "confidence": 0.3,
                          "tags": ["cooling"], "same_as": [], "similar_to": [toolhead]}}
    sg = run(api, claude="yes", ids=[pid])[pid]
    assert sg["source"] == "learned" and sg["category"]["id"] == printer and sg["new_folder"] is None
    assert sg["tags"] == ["cooling"] and sg["similar"][0]["project_id"] == toolhead
