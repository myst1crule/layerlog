"""The free duplicate finder: identical meshes, matching thumbnails, near-identical names."""

import io
import zipfile

import httpx
import pytest
from PIL import Image, ImageDraw

from devtools import samples
from layerlog.config import Settings
from layerlog.main import create_app
from layerlog.services.duplicates import dhash

from .conftest import ServerThread, wait_for


def picture(shape: str, color: str) -> bytes:
    im = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    if shape == "boat":
        draw.polygon([(10, 80), (118, 80), (100, 110), (28, 110)], fill=color)
        draw.rectangle([50, 30, 80, 80], fill=color)
    else:
        draw.ellipse([20, 20, 108, 108], outline=color, width=14)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def with_thumbnail(project_3mf: bytes, png: bytes) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(project_3mf))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for item in src.infolist():
            zf.writestr(item, png if item.filename == "Metadata/plate_1.png" else src.read(item.filename))
    return out.getvalue()


@pytest.fixture
def api(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", inbox_dir=None, inbox_scan_interval=30, static_dir=None,
                        auth_username=None, auth_password=None, timelapse_wait_minutes=0.0, log_level="WARNING")
    with ServerThread(create_app(settings)) as app, httpx.Client(base_url=app.url, timeout=30) as client:
        yield client


def model(api, name, filename, data, category=None):
    pid = api.post("/api/projects", json={"name": name}).json()["id"]
    api.post(f"/api/projects/{pid}/files", data={"role": "original"},
             files={"files": (filename, data, "application/octet-stream")})
    if category:
        api.patch(f"/api/projects/{pid}", json={"category_id": category})
    return pid


def test_thumbnail_fingerprints():
    def distance(a, b):
        return (dhash(a) ^ dhash(b)).bit_count()

    # the same picture in another filament color differs by a couple of edge bits (of 64)
    assert distance(picture("boat", "#f97316"), picture("boat", "#2563eb")) <= 4
    assert distance(picture("boat", "#f97316"), picture("ring", "#f97316")) > 12
    # a plain picture has nothing to compare (it would "match" every other plain one)
    plain = io.BytesIO()
    Image.new("RGB", (64, 64), "#dc2626").save(plain, "PNG")
    assert dhash(plain.getvalue()) is None and dhash(b"not an image") is None


def test_finds_copies_and_files_them_together(api):
    calibration = api.post("/api/categories", json={"name": "Calibration"}).json()["id"]
    bracket = model(api, "Bracket A", "bracket.stl", samples.stl_cube(30), calibration)
    mount = model(api, "Mount thing", "mount.stl", samples.stl_cube(30))  # same mesh, other name
    model(api, "Small cube", "small.stl", samples.stl_cube(20))
    boat_a = model(api, "Benchy boat", "boat.3mf",
                   with_thumbnail(samples.orca_3mf(size=20), picture("boat", "#f97316")))
    boat_b = model(api, "Benchy hull", "hull.3mf",
                   with_thumbnail(samples.orca_3mf(size=24), picture("boat", "#2563eb")))
    model(api, "Ring holder", "ring.3mf", with_thumbnail(samples.orca_3mf(size=22), picture("ring", "#f97316")))
    # two kits that only share one common part aren't copies of each other
    kit_a = model(api, "Toolhead kit", "insert_test.stl", samples.stl_cube(12))
    for n, size in enumerate((40, 45, 50)):
        api.post(f"/api/projects/{kit_a}/files", data={"role": "original"},
                 files={"files": (f"part_{n}.stl", samples.stl_cube(size), "application/octet-stream")})
    kit_b = model(api, "Extruder kit", "insert_test.stl", samples.stl_cube(12))
    for n, size in enumerate((55, 60, 65)):
        api.post(f"/api/projects/{kit_b}/files", data={"role": "original"},
                 files={"files": (f"part_{n}.stl", samples.stl_cube(size), "application/octet-stream")})

    pairs = api.get("/api/organize/duplicates").json()
    found = {(p["a"]["id"], p["b"]["id"]): p for p in pairs}
    assert set(found) == {(bracket, mount), (boat_a, boat_b)}
    mesh = found[(bracket, mount)]
    assert mesh["kind"] == "same" and mesh["reason"] == "Identical mesh (12 triangles, 30 × 30 × 30 mm)."
    assert mesh["a"]["folder"] == [{"id": calibration, "name": "Calibration"}] and mesh["b"]["folder"] == []
    assert found[(boat_a, boat_b)]["reason"] == "The thumbnails match and the names are alike."
    assert found[(boat_a, boat_b)]["a"]["thumbnail_url"]
    assert api.get("/api/organize/status").json()["duplicates"] == 2

    # an uncategorized copy of a filed model is suggested for the same folder, with a merge offer
    api.post("/api/organize/run", json={"claude": "no", "project_ids": [mount]})
    sg = wait_for(lambda: (r := api.get("/api/organize/suggestions", params={"project_id": mount}).json()) and r[0],
                  message="suggestion")
    assert sg["category"]["id"] == calibration and sg["confidence"] == 0.9 and "Bracket A" in sg["reason"]
    assert sg["similar"][0] == {"project_id": bracket, "name": "Bracket A", "same": True}

    # "not duplicates" is remembered; merging removes the pair
    assert api.post("/api/organize/duplicates/dismiss", json={"a": boat_b, "b": boat_a}).json() == {"ok": True}
    assert [(p["a"]["id"], p["b"]["id"]) for p in api.get("/api/organize/duplicates").json()] == [(bracket, mount)]
    api.post(f"/api/projects/{mount}/merge", json={"into": bracket})
    assert api.get("/api/organize/duplicates").json() == []
