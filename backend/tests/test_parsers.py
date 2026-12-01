import io
import struct

from devtools import samples
from layerlog.parsers import gcode as gcode_mod
from layerlog.parsers.gcode import parse_gcode_bytes, parse_gcode_file, parse_gcode_stream
from layerlog.parsers.mesh import threemf_to_stl
from layerlog.parsers.settings import filaments_from_slicer, spool_to_filament, summarize
from layerlog.parsers.threemf import parse_3mf
from layerlog.services.inbox import guess_role, split_inbox_path
from layerlog.services.jobs import match_timelapse, spool_ids_from_aux
from layerlog.services.projects import job_keys
from layerlog.util import name_variants, normalize_color, normalize_key, object_key, parse_duration, split_vector


def test_orca_gcode_parsing():
    data = samples.orca_gcode(objects=["Benchy.stl_id_0_copy_0", "Clip.stl_id_1_copy_0"], layer_height=0.16,
                              infill=20, print_time=3723)
    info = parse_gcode_bytes(data)
    assert info.slicer == "OrcaSlicer"
    assert info.slicer_version == "2.2.0"
    assert info.config["layer_height"] == "0.16"
    assert info.config["sparse_infill_density"] == "20%"
    assert info.config["print_settings_id"] == '"0.20mm Standard @Voron"'
    assert info.objects == ["Benchy.stl_id_0_copy_0", "Clip.stl_id_1_copy_0"]
    assert info.estimated_time == 3723
    assert info.layer_count == 187
    best = info.best_thumbnail()
    assert best is not None and (best.width, best.height) == (160, 160)
    assert best.data.startswith(b"\x89PNG")
    assert info.header["filament used [g]"] == "13.62"
    # body comments like "; FEATURE: Outer wall" must not leak into the header
    assert "FEATURE" not in info.header


def test_prusa_gcode_parsing():
    info = parse_gcode_bytes(samples.prusa_gcode())
    assert info.slicer == "PrusaSlicer"
    assert info.slicer_version == "2.8.1"
    assert info.config["fill_density"] == "20%"
    assert info.config["perimeters"] == "3"
    assert info.objects[0] == "Shape-Box_id_0_copy_0"
    assert info.estimated_time == 31 * 60 + 2
    rows = {r["label"]: r["value"] for r in summarize(info.config)}
    assert rows["Walls"] == "3"
    assert rows["Supports"] == "Yes"
    assert rows["Nozzle"] == "250 °C"


def test_large_file_head_and_tail(monkeypatch):
    monkeypatch.setattr(gcode_mod, "HEAD_BYTES", 64 * 1024)
    monkeypatch.setattr(gcode_mod, "TAIL_BYTES", 32 * 1024)
    data = samples.orca_gcode(body_lines=20000)
    assert len(data) > 200 * 1024
    from_file = parse_gcode_file(io.BytesIO(data))
    chunks = [data[i:i + 7000] for i in range(0, len(data), 7000)]
    from_stream = parse_gcode_stream(chunks)
    for info in (from_file, from_stream):
        assert info.slicer == "OrcaSlicer"
        assert info.config["wall_loops"] == "2"
        assert info.best_thumbnail() is not None
        assert info.objects == ["Benchy.stl_id_0_copy_0"]


def test_settings_summary_orca_bed_temp():
    info = parse_gcode_bytes(samples.orca_gcode(bed_temp=65, infill=15))
    rows = {r["label"]: r for r in summarize(info.config)}
    assert rows["Bed"]["value"] == "65 °C"
    assert rows["Bed (first layer)"]["value"] == "70 °C"
    assert rows["Infill density"]["value"] == "15%"
    assert rows["Filament profile"]["value"] == "Generic PLA @System"
    assert rows["Process profile"]["value"] == "0.20mm Standard @Voron"


def test_filaments_from_slicer_multi_material():
    data = samples.orca_gcode(color="#FF0000", material="PLA", filament_mm=1000, filament_g=3.0,
                              extra_colors=[("#00FF00", "PETG", 500.0, 1.6), ("#0000FF", "PLA", 0.0, 0.0)])
    info = parse_gcode_bytes(data)
    records = filaments_from_slicer(info.config, info.header, {})
    assert [(r["slot"], r["material"], r["color_hex"]) for r in records] == [(0, "PLA", "#FF0000"), (1, "PETG", "#00FF00")]
    assert records[0]["estimated_g"] == 3.0
    assert records[1]["estimated_mm"] == 500.0
    assert records[0]["cost_per_kg"] == 24.99


def test_filaments_from_moonraker_metadata_only():
    meta = {"filament_type": "PETG", "filament_name": "Prusament PETG", "filament_colors": ["#3b82f6"],
            "filament_total": 1520.1, "filament_weight_total": 4.53}
    records = filaments_from_slicer({}, {}, meta)
    assert len(records) == 1
    assert records[0]["material"] == "PETG"
    assert records[0]["color_hex"] == "#3B82F6"
    assert records[0]["estimated_g"] == 4.53


def test_spool_mapping():
    spool = {"id": 4, "price": 20.0, "initial_weight": 800, "remaining_weight": 500,
             "filament": {"id": 2, "name": "PolyTerra", "material": "PLA", "color_hex": "ff8800",
                          "vendor": {"name": "Polymaker"}, "density": 1.31, "diameter": 1.75}}
    record = spool_to_filament(spool)
    assert record["vendor"] == "Polymaker"
    assert record["color_hex"] == "#FF8800"
    assert record["cost_per_kg"] == 25.0
    assert record["spool"]["remaining_weight"] == 500
    assert spool_ids_from_aux([{"provider": "spoolman", "name": "spool_ids", "value": [4, 4, 7]}]) == [4, 7]


def test_threemf_parsing_and_mesh(tmp_path):
    path = tmp_path / "benchy.3mf"
    path.write_bytes(samples.orca_3mf(object_name="Benchy.stl", size=10))
    info = parse_3mf(path)
    assert info.application == "OrcaSlicer-2.2.0"
    assert info.objects == ["Benchy.stl"]
    assert info.source_files == ["Benchy.stl"]
    assert info.settings["layer_height"] == "0.2"
    assert info.thumbnail.startswith(b"\x89PNG")

    out = tmp_path / "out.stl"
    stats = threemf_to_stl(path, out)
    assert stats.triangles == 24  # two cube components
    data = out.read_bytes()
    assert struct.unpack("<I", data[80:84])[0] == 24
    assert len(data) == 84 + 24 * 50
    assert stats.min == (100.0, 100.0, 0.0)
    assert stats.max == (125.0, 110.0, 10.0)


def test_name_helpers():
    assert normalize_key("My Part (v2).gcode.3mf") == "mypartv2"
    assert object_key("Benchy.stl_id_0_copy_3") == "benchy"
    assert name_variants("benchy_PLA_1h2m") == ["benchypla1h2m", "benchypla", "benchy"]
    assert parse_duration("1d 2h 3m 4s") == 93784
    assert parse_duration("45m 10s") == 2710
    assert split_vector('"Generic PLA";"Generic PETG"') == ["Generic PLA", "Generic PETG"]
    assert normalize_color("fff") == "#FFFFFF"
    assert normalize_color("not a color") is None
    weights: dict[str, int] = {}
    for key, weight in job_keys("subdir/Benchy_PLA_1h2m.gcode", ["Benchy.stl_id_0_copy_0"]):
        weights[key] = max(weights.get(key, 0), weight)
    assert weights == {"benchypla1h2m": 100, "benchypla": 90, "benchy": 80}


def test_inbox_conventions():
    assert split_inbox_path("Benchy/originals/benchy.stl") == ("Benchy", "originals/benchy.stl")
    assert split_inbox_path("benchy.gcode.3mf") == ("benchy", "benchy.gcode.3mf")
    assert guess_role(["Benchy", "originals", "benchy.3mf"], ".3mf") == "original"
    assert guess_role(["Benchy", "benchy.3mf"], ".3mf") == "edited"
    assert guess_role(["Benchy", "benchy.stl"], ".stl") == "original"
    assert guess_role(["Benchy", "benchy_remix.stl"], ".stl") == "edited"


def test_timelapse_matching():
    files = [
        {"path": "timelapse_benchy.gcode_20261201_1430.mp4", "modified": 1000.0},
        {"path": "timelapse_benchy.gcode_20261201_1430.jpg", "modified": 1000.0},
        {"path": "timelapse_benchy_v2.gcode_20261201_1500.mp4", "modified": 2000.0},
        {"path": "timelapse_benchy_20261130_0900.mp4", "modified": 100.0},  # older plugin naming
        {"path": "timelapse_other.gcode_20261201_1430.mp4", "modified": 1000.0},
    ]
    assert match_timelapse(files, "benchy.gcode", 500, 950, set())["path"] == "timelapse_benchy.gcode_20261201_1430.mp4"
    # prefix collision with benchy_v2 must not match plain benchy
    assert match_timelapse(files, "benchy.gcode", 1900, 1950, {"timelapse_benchy.gcode_20261201_1430.mp4"}) is None
    assert match_timelapse(files, "benchy_v2.gcode", 1900, 1950, set())["path"].startswith("timelapse_benchy_v2")
    assert match_timelapse(files, "benchy.gcode", 50, 90, set())["path"] == "timelapse_benchy_20261130_0900.mp4"
    assert match_timelapse(files, "subdir/other.gcode", 900, 990, set()) is not None
