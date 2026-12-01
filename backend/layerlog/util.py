"""Small helpers shared across parsers and services."""

from __future__ import annotations

import math
import re
import time
from typing import Any, Iterable

MODEL_EXTENSIONS = (".3mf", ".stl", ".obj", ".step", ".stp")
_STRIP_EXTENSIONS = (".gcode", ".gco", ".g", ".bgcode") + MODEL_EXTENSIONS
_OBJECT_SUFFIX = re.compile(r"_id_\d+_copy_\d+$")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_DURATION = re.compile(r"(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?!m))?\s*(?:(\d+)\s*s)?", re.I)


def now() -> float:
    return time.time()


def basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def strip_extensions(name: str) -> str:
    """Strip known print/model extensions, repeatedly (``part.gcode.3mf`` -> ``part``)."""
    changed = True
    while changed:
        changed = False
        lower = name.lower()
        for ext in _STRIP_EXTENSIONS:
            if lower.endswith(ext) and len(name) > len(ext):
                name = name[: -len(ext)]
                changed = True
                break
    return name


def display_stem(path: str) -> str:
    return strip_extensions(basename(path))


def normalize_key(name: str) -> str:
    """Normalise a file/object name to a comparison key: lowercase alphanumerics only."""
    return _NON_ALNUM.sub("", strip_extensions(basename(name)).lower())


def object_key(name: str) -> str:
    """Key for a slicer object label such as ``Benchy.stl_id_0_copy_0``."""
    return normalize_key(_OBJECT_SUFFIX.sub("", name.strip().strip("'\"")))


def object_stem(name: str) -> str:
    """Readable model name from an object label: ``Benchy.stl_id_0_copy_0`` -> ``Benchy``."""
    return strip_extensions(_OBJECT_SUFFIX.sub("", name.strip().strip("'\"")))


MATERIAL_TOKENS = {
    "pla", "pla+", "plaplus", "petg", "pet", "pctg", "abs", "abs+", "asa", "tpu", "tpe", "pa", "pa6", "pa12",
    "nylon", "pc", "pva", "bvoh", "hips", "pp", "pla-cf", "petg-cf", "pa-cf", "pa6-cf", "asa-cf", "abs-gf",
    "pa-gf", "pet-cf", "pps", "pei", "peek",
}
GENERIC_STEMS = {"plate", "untitled", "print", "output", "model", "export", "project", "gcode", "newproject", "file"}
_DURATION_TOKEN = re.compile(r"^(?=.*\d)(\d+d)?(\d+h)?(\d+m)?(\d+s)?$", re.I)
_LAYER_TOKEN = re.compile(r"^0?\.\d+mm$", re.I)
_NOZZLE_TOKEN = re.compile(r"^0?\.\d+n(ozzle)?$", re.I)
_COPY_SUFFIX = re.compile(r"\s*\(\d+\)$")
_TOKEN_SPLIT = re.compile(r"([_\- ]+)")


def model_stem(filename: str, extra_noise: Iterable[str] = ()) -> str:
    """The model's name with slicer-added suffixes removed.

    Output names are usually ``{model}_{material}_{time}`` (OrcaSlicer) or
    ``{model}_{layer}mm_{material}_{printer}_{time}`` (PrusaSlicer), so ``Benchy_PLA_1h2m``,
    ``Benchy_PETG_58m`` and ``Benchy_0.2mm_PLA_MK4_1h2m`` all become ``Benchy``. Pass the
    print's filament types / printer model as ``extra_noise`` to strip those too.
    """
    stem = _COPY_SUFFIX.sub("", display_stem(filename))
    noise = {n.lower() for n in extra_noise if n}
    tokens = _TOKEN_SPLIT.split(stem)
    while len(tokens) > 1:
        last = tokens[-1].lower()
        if last == "" or _TOKEN_SPLIT.fullmatch(tokens[-1]):
            tokens.pop()
        elif (last in MATERIAL_TOKENS or last in noise or _DURATION_TOKEN.match(last)
              or _LAYER_TOKEN.match(last) or _NOZZLE_TOKEN.match(last)):
            tokens.pop()
        elif last.isdigit() and len(tokens) >= 3 and tokens[-3].lower() == "plate":
            del tokens[-3:]  # "..._plate_1"
        else:
            break
    return "".join(tokens).strip("_- ") or stem


def is_generic_stem(stem: str) -> bool:
    key = normalize_key(stem)
    return len(key) < 3 or key in GENERIC_STEMS or bool(re.fullmatch(r"(plate|untitled|print)\d*", key))


def pretty_name(stem: str) -> str:
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip()


def name_variants(stem: str, max_trim: int = 3) -> list[str]:
    """Keys for a gcode stem with trailing ``_segments`` trimmed off.

    Slicers commonly name output ``{input}_{material}_{time}``, so ``benchy_PLA_1h2m``
    yields keys for ``benchy_PLA_1h2m``, ``benchy_PLA`` and ``benchy``.
    """
    variants: list[str] = []
    current = stem
    for _ in range(max_trim + 1):
        key = normalize_key(current)
        if len(key) >= 3 and key not in variants:
            variants.append(key)
        idx = max(current.rfind("_"), current.rfind(" "), current.rfind("-"))
        if idx <= 0:
            break
        current = current[:idx]
    return variants


def split_vector(value: Any) -> list[str]:
    """Split a slicer vector setting (``PLA;PETG`` / ``"A";"B"`` / ``210,215``) into items."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items: Iterable[Any] = value
    else:
        text = str(value).strip()
        if text == "":
            return []
        sep = ";" if ";" in text else ","
        items = text.split(sep)
    out = []
    for item in items:
        s = str(item).strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
            s = s[1:-1]
        out.append(s)
    return out


def to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    text = str(value).strip().rstrip("%").strip()
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    try:
        result = float(text)
    except ValueError:
        return None
    return result if math.isfinite(result) else None


def float_vector(value: Any) -> list[float | None]:
    return [to_float(v) for v in split_vector(value)]


def parse_duration(text: str | None) -> float | None:
    """Parse slicer durations like ``1d 2h 3m 4s`` or ``45m 10s`` into seconds."""
    if not text:
        return None
    text = text.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    match = _DURATION.fullmatch(text)
    if not match or not any(match.groups()):
        return None
    d, h, m, s = (int(g) if g else 0 for g in match.groups())
    return float(d * 86400 + h * 3600 + m * 60 + s)


def clean_setting(value: Any) -> str:
    """Human-friendly rendering of a raw slicer setting value."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts = [clean_setting(v) for v in value]
        return parts[0] if parts and all(p == parts[0] for p in parts) else ", ".join(parts)
    text = str(value)
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"' and '";"' not in text:
        text = text[1:-1]
    return text.replace("\\n", "\n")


def filament_grams(length_mm: float | None, diameter_mm: float | None, density: float | None) -> float | None:
    if not length_mm or not density:
        return None
    d = diameter_mm or 1.75
    volume_cm3 = math.pi * (d / 2) ** 2 * length_mm / 1000.0
    return volume_cm3 * density


def normalize_color(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip().strip('"')
    if not text:
        return None
    if not text.startswith("#"):
        text = "#" + text
    if re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", text):
        return text[:7].upper()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", text):
        return ("#" + "".join(c * 2 for c in text[1:])).upper()
    return None
