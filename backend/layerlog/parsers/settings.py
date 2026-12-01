"""Turn a raw slicer config into a curated summary and per-filament records.

Keys differ between slicer families, so each summary row lists aliases in priority order:
OrcaSlicer / Bambu Studio first, then PrusaSlicer / SuperSlicer, then Cura-style headers.
"""

from __future__ import annotations

from typing import Any

from ..util import clean_setting, filament_grams, float_vector, normalize_color, split_vector, to_float

# (group, label, [keys], unit)
SUMMARY_FIELDS: list[tuple[str, str, list[str], str]] = [
    ("Profiles", "Printer profile", ["printer_settings_id"], ""),
    ("Profiles", "Process profile", ["print_settings_id"], ""),
    ("Profiles", "Filament profile", ["filament_settings_id"], ""),
    ("Quality", "Layer height", ["layer_height"], "mm"),
    ("Quality", "First layer height", ["initial_layer_print_height", "first_layer_height"], "mm"),
    ("Quality", "Line width", ["line_width", "extrusion_width"], "mm"),
    ("Quality", "Seam position", ["seam_position"], ""),
    ("Quality", "Ironing", ["ironing_type", "ironing"], ""),
    ("Quality", "Arc fitting", ["enable_arc_fitting", "arc_fitting"], ""),
    ("Quality", "Fuzzy skin", ["fuzzy_skin"], ""),
    ("Strength", "Walls", ["wall_loops", "perimeters"], ""),
    ("Strength", "Top layers", ["top_shell_layers", "top_solid_layers"], ""),
    ("Strength", "Bottom layers", ["bottom_shell_layers", "bottom_solid_layers"], ""),
    ("Strength", "Infill density", ["sparse_infill_density", "fill_density"], ""),
    ("Strength", "Infill pattern", ["sparse_infill_pattern", "fill_pattern"], ""),
    ("Strength", "Wall generator", ["wall_generator", "perimeter_generator"], ""),
    ("Speed", "Outer wall", ["outer_wall_speed", "external_perimeter_speed"], "mm/s"),
    ("Speed", "Inner wall", ["inner_wall_speed", "perimeter_speed"], "mm/s"),
    ("Speed", "Sparse infill", ["sparse_infill_speed", "infill_speed"], "mm/s"),
    ("Speed", "First layer", ["initial_layer_speed", "first_layer_speed"], "mm/s"),
    ("Speed", "Travel", ["travel_speed"], "mm/s"),
    ("Speed", "Default acceleration", ["default_acceleration"], "mm/s²"),
    ("Temperature", "Nozzle", ["nozzle_temperature", "temperature"], "°C"),
    ("Temperature", "Nozzle (first layer)", ["nozzle_temperature_initial_layer", "first_layer_temperature"], "°C"),
    ("Temperature", "Bed", ["bed_temperature"], "°C"),
    ("Temperature", "Bed (first layer)", ["first_layer_bed_temperature", "bed_temperature_initial_layer_single"], "°C"),
    ("Temperature", "Plate type", ["curr_bed_type"], ""),
    ("Cooling", "Fan min", ["fan_min_speed", "min_fan_speed"], "%"),
    ("Cooling", "Fan max", ["fan_max_speed", "max_fan_speed"], "%"),
    ("Support", "Supports", ["enable_support", "support_material"], ""),
    ("Support", "Support type", ["support_type", "support_material_style"], ""),
    ("Support", "Threshold angle", ["support_threshold_angle", "support_material_threshold"], "°"),
    ("Support", "On build plate only", ["support_on_build_plate_only", "support_material_buildplate_only"], ""),
    ("Adhesion", "Brim type", ["brim_type"], ""),
    ("Adhesion", "Brim width", ["brim_width"], "mm"),
    ("Adhesion", "Skirt loops", ["skirt_loops", "skirts"], ""),
    ("Adhesion", "Raft layers", ["raft_layers"], ""),
    ("Machine", "Nozzle diameter", ["nozzle_diameter"], "mm"),
    ("Machine", "Retraction length", ["retraction_length", "retract_length"], "mm"),
    ("Machine", "Retraction speed", ["retraction_speed", "retract_speed"], "mm/s"),
    ("Machine", "Pressure advance", ["pressure_advance"], ""),
    ("Machine", "Z hop", ["z_hop", "retract_lift"], "mm"),
]

# OrcaSlicer stores bed temperature per plate type.
_ORCA_PLATE_KEYS = {
    "cool plate": "cool_plate_temp",
    "engineering plate": "eng_plate_temp",
    "high temp plate": "hot_plate_temp",
    "textured pei plate": "textured_plate_temp",
    "smooth pei plate": "hot_plate_temp",
    "supertack plate": "supertack_plate_temp",
    "textured cool plate": "textured_cool_plate_temp",
}

GROUP_ORDER = ["Profiles", "Quality", "Strength", "Speed", "Temperature", "Cooling", "Support", "Adhesion", "Machine"]


def _first(config: dict[str, Any], keys: list[str]) -> tuple[str | None, Any]:
    for key in keys:
        if key in config and str(config[key]).strip() not in ("", '""'):
            return key, config[key]
    return None, None


def _orca_bed_temp(config: dict[str, Any], initial: bool) -> tuple[str | None, Any]:
    plate = clean_setting(config.get("curr_bed_type")).lower()
    key = _ORCA_PLATE_KEYS.get(plate)
    if not key:
        return None, None
    if initial:
        key = key + "_initial_layer"
    return (key, config[key]) if key in config else (None, None)


def _bool_text(value: str) -> str:
    return {"0": "No", "1": "Yes", "false": "No", "true": "Yes"}.get(value.lower(), value)


_BOOL_KEYS = {"enable_support", "support_material", "support_on_build_plate_only",
              "support_material_buildplate_only", "enable_arc_fitting", "arc_fitting"}
# key -> (group, label, unit) for every key the summary knows about
SETTING_META: dict[str, tuple[str, str, str]] = {
    key: (group, label, unit) for group, label, keys, unit in SUMMARY_FIELDS for key in keys
}
for _plate_key in _ORCA_PLATE_KEYS.values():
    SETTING_META.setdefault(_plate_key, ("Temperature", "Bed", "°C"))
    SETTING_META.setdefault(_plate_key + "_initial_layer", ("Temperature", "Bed (first layer)", "°C"))
SUMMARY_ORDER = {key: i for i, key in enumerate(SETTING_META)}


def format_setting(key: str, raw: Any) -> str:
    """Display a raw setting value: collapse identical per-extruder values, add units."""
    value = clean_setting(raw)
    items = split_vector(raw)
    if len(items) > 1 and len(set(items)) == 1:
        value = clean_setting(items[0])
    unit = SETTING_META.get(key, ("", "", ""))[2]
    if key in _BOOL_KEYS:
        value = _bool_text(value)
    if unit and value and unit != "%" and value[-1:].isdigit():
        value = f"{value} {unit}"
    elif unit == "%" and value and value[-1:].isdigit():
        value = f"{value}%"
    return value


def summarize(config: dict[str, Any]) -> list[dict[str, Any]]:
    if not config:
        return []
    rows: list[dict[str, Any]] = []
    for group, label, keys, _unit in SUMMARY_FIELDS:
        key, raw = _first(config, keys)
        if key is None and label == "Bed":
            key, raw = _orca_bed_temp(config, initial=False)
        if key is None and label == "Bed (first layer)":
            key, raw = _orca_bed_temp(config, initial=True)
        if key is None:
            continue
        rows.append({"group": group, "label": label, "key": key, "value": format_setting(key, raw)})
    return rows


def _pick(values: list, index: int):
    if not values:
        return None
    if index < len(values):
        return values[index]
    return values[0] if len(values) == 1 else None


def filaments_from_slicer(config: dict[str, Any], header: dict[str, Any], meta: dict[str, Any]) -> list[dict[str, Any]]:
    """Build per-extruder filament records from slicer config / Moonraker metadata."""
    types = split_vector(config.get("filament_type") or meta.get("filament_type"))
    names = split_vector(config.get("filament_settings_id") or meta.get("filament_name"))
    colors = split_vector(config.get("filament_colour") or config.get("extruder_colour")) or list(meta.get("filament_colors") or [])
    vendors = split_vector(config.get("filament_vendor"))
    densities = float_vector(config.get("filament_density") or header.get("filament_density"))
    diameters = float_vector(config.get("filament_diameter") or header.get("filament_diameter"))
    costs = float_vector(config.get("filament_cost"))
    used_mm = float_vector(header.get("filament used [mm]"))
    used_g = float_vector(header.get("filament used [g]")) or [to_float(w) for w in (meta.get("filament_weights") or [])]

    count = max(len(types), len(names), len(used_mm), len(used_g))
    if count <= 1:
        # single filament: fall back to Moonraker's totals when the G-code didn't list usage
        if not used_mm and meta.get("filament_total") is not None:
            used_mm = [to_float(meta.get("filament_total"))]
        if not used_g and meta.get("filament_weight_total") is not None:
            used_g = [to_float(meta.get("filament_weight_total"))]
    if count == 0:
        if not used_mm and not used_g and not colors:
            return []
        count = 1

    out = []
    multi = count > 1
    for i in range(count):
        mm = _pick(used_mm, i) if (len(used_mm) > i or len(used_mm) == 1) else None
        grams = _pick(used_g, i) if (len(used_g) > i or len(used_g) == 1) else None
        if multi and used_mm and (mm is None or mm <= 0) and (grams is None or grams <= 0):
            continue  # slot defined in the project but not used by this print
        density = _pick(densities, i)
        diameter = _pick(diameters, i)
        if grams is None and mm:
            grams = filament_grams(mm, diameter, density)
        cost = _pick(costs, i)
        out.append({
            "slot": i,
            "source": "slicer",
            "material": (_pick(types, i) or None),
            "name": (_pick(names, i) or None),
            "vendor": (_pick(vendors, i) or None),
            "color_hex": normalize_color(_pick(colors, i)),
            "density": density,
            "diameter": diameter,
            "cost_per_kg": cost if cost else None,
            "estimated_mm": mm,
            "estimated_g": round(grams, 2) if grams is not None else None,
        })
    return out


def spool_to_filament(spool: dict[str, Any]) -> dict[str, Any]:
    """Map a Spoolman spool object onto filament record fields."""
    filament = spool.get("filament") or {}
    vendor = filament.get("vendor") or {}
    price = to_float(spool.get("price")) or to_float(filament.get("price"))
    net_weight = to_float(spool.get("initial_weight")) or to_float(filament.get("weight"))
    color = filament.get("color_hex")
    if not color and filament.get("multi_color_hexes"):
        color = str(filament["multi_color_hexes"]).split(",")[0]
    return {
        "material": filament.get("material"),
        "name": filament.get("name"),
        "vendor": vendor.get("name") if isinstance(vendor, dict) else None,
        "color_hex": normalize_color(color),
        "density": to_float(filament.get("density")),
        "diameter": to_float(filament.get("diameter")),
        "cost_per_kg": round(price / net_weight * 1000, 2) if price and net_weight else None,
        "spool_id": spool.get("id"),
        "spool": {
            "id": spool.get("id"),
            "filament_id": filament.get("id"),
            "remaining_weight": spool.get("remaining_weight"),
            "used_weight": spool.get("used_weight"),
            "lot_nr": spool.get("lot_nr"),
            "location": spool.get("location"),
        },
    }
