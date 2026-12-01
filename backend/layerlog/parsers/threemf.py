"""Read project metadata from 3MF files (OrcaSlicer, Bambu Studio, PrusaSlicer, generic)."""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
MODEL_REL_TYPE = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"

_THUMBNAIL_CANDIDATES = [
    "Metadata/plate_1.png",
    "Metadata/thumbnail.png",
    "Auxiliaries/.thumbnails/thumbnail_middle.png",
    "Auxiliaries/.thumbnails/thumbnail_3mf.png",
    "Metadata/top_1.png",
]
_INI_LINE = re.compile(r"^;\s*([A-Za-z0-9_]+)\s*=\s?(.*)$")


@dataclass
class ThreeMFInfo:
    application: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    objects: list[str] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    plates: int = 0
    has_gcode: bool = False
    settings: dict[str, Any] = field(default_factory=dict)
    settings_source: str | None = None
    thumbnail: bytes | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "application": self.application,
            "metadata": self.metadata,
            "objects": self.objects,
            "source_files": self.source_files,
            "plates": self.plates,
            "has_gcode": self.has_gcode,
            "settings_source": self.settings_source,
            "setting_count": len(self.settings),
        }


def root_model_path(zf: zipfile.ZipFile) -> str:
    try:
        rels = ET.fromstring(zf.read("_rels/.rels"))
        for rel in rels.iter(f"{{{REL_NS}}}Relationship"):
            if rel.get("Type") == MODEL_REL_TYPE and rel.get("Target"):
                return rel.get("Target", "").lstrip("/")
    except (KeyError, ET.ParseError):
        pass
    for name in zf.namelist():
        if name.lower().endswith(".model") and name.lower().startswith("3d/"):
            return name
    return "3D/3dmodel.model"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_3mf(path: Path) -> ThreeMFInfo:
    info = ThreeMFInfo()
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        root = root_model_path(zf)

        # Root model: metadata + object names. Streamed because meshes can be huge.
        if root in names:
            with zf.open(root) as fh:
                for _event, elem in ET.iterparse(fh, events=("end",)):
                    tag = _local(elem.tag)
                    if tag == "metadata" and elem.get("name"):
                        info.metadata[elem.get("name", "")] = (elem.text or "").strip()
                    elif tag == "object":
                        name = elem.get("name")
                        if name and name not in info.objects:
                            info.objects.append(name)
                        elem.clear()
                    elif tag in ("vertices", "triangles"):
                        elem.clear()
        info.application = info.metadata.get("Application") or info.metadata.get("application")

        # OrcaSlicer / Bambu Studio
        if "Metadata/model_settings.config" in names:
            _read_orca_model_settings(zf.read("Metadata/model_settings.config"), info)
        if "Metadata/project_settings.config" in names:
            try:
                data = json.loads(zf.read("Metadata/project_settings.config"))
                if isinstance(data, dict):
                    info.settings = data
                    info.settings_source = "orca"
            except (ValueError, UnicodeDecodeError):
                pass

        # PrusaSlicer / SuperSlicer
        if "Metadata/Slic3r_PE_model.config" in names:
            _read_prusa_model_settings(zf.read("Metadata/Slic3r_PE_model.config"), info)
        if not info.settings and "Metadata/Slic3r_PE.config" in names:
            text = zf.read("Metadata/Slic3r_PE.config").decode("utf-8", errors="replace")
            for line in text.splitlines():
                m = _INI_LINE.match(line.strip())
                if m:
                    info.settings[m.group(1)] = m.group(2).strip()
            info.settings_source = "prusa"

        info.has_gcode = any(re.fullmatch(r"Metadata/plate_\d+\.gcode", n) for n in names)
        if not info.plates:
            info.plates = len({n for n in names if re.fullmatch(r"Metadata/plate_\d+\.png", n)})

        for candidate in _THUMBNAIL_CANDIDATES:
            if candidate in names:
                info.thumbnail = zf.read(candidate)
                break
        else:
            pngs = sorted(n for n in names if n.lower().startswith("metadata/") and n.lower().endswith(".png"))
            if pngs:
                info.thumbnail = zf.read(pngs[0])
    return info


def _read_orca_model_settings(data: bytes, info: ThreeMFInfo) -> None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return
    names: list[str] = []
    for obj in root.iter("object"):
        for meta in obj.findall("metadata"):
            if meta.get("key") == "name" and meta.get("value"):
                names.append(meta.get("value", ""))
        for part in obj.iter("part"):
            for meta in part.findall("metadata"):
                if meta.get("key") == "source_file" and meta.get("value"):
                    src = meta.get("value", "")
                    if src not in info.source_files:
                        info.source_files.append(src)
    if names:
        info.objects = list(dict.fromkeys(names))
    info.plates = len(root.findall("plate")) or info.plates


def _read_prusa_model_settings(data: bytes, info: ThreeMFInfo) -> None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return
    names: list[str] = []
    for obj in root.iter("object"):
        for meta in obj.findall("metadata"):
            if meta.get("type") == "object" and meta.get("key") == "name" and meta.get("value"):
                names.append(meta.get("value", ""))
        for volume in obj.iter("volume"):
            for meta in volume.findall("metadata"):
                if meta.get("key") == "source_file" and meta.get("value"):
                    src = meta.get("value", "")
                    if src not in info.source_files:
                        info.source_files.append(src)
    if names:
        info.objects = list(dict.fromkeys(names))
