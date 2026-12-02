"""Flatten a 3MF (including OrcaSlicer/Bambu production-extension files) into a binary STL.

The browser previewer only needs triangles, and three.js' 3MF loader does not follow
``p:path`` component references, so we resolve the build here once and cache the result.
"""

from __future__ import annotations

import math
import re
import struct
import zipfile
from array import array
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from .threemf import root_model_path

PROD_NS = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
MAX_TRIANGLES = 6_000_000

Matrix = tuple[float, ...]  # 12 values, 3MF row-vector order: m00 m01 m02 m10 ... m32
IDENTITY: Matrix = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)


class MeshError(Exception):
    pass


@dataclass
class _Mesh:
    vertices: array  # flat xyz
    triangles: array  # flat v1 v2 v3


@dataclass
class _Components:
    items: list[tuple[str, str, Matrix]]  # (model path, object id, transform)


def _parse_matrix(text: str | None) -> Matrix:
    if not text:
        return IDENTITY
    try:
        values = tuple(float(v) for v in text.split())
    except ValueError:
        return IDENTITY
    return values if len(values) == 12 else IDENTITY


def _compose(inner: Matrix, outer: Matrix) -> Matrix:
    """Matrix for applying ``inner`` first, then ``outer`` (row-vector convention)."""
    a, b = inner, outer
    out = []
    for r in range(4):
        row = (a[r * 3], a[r * 3 + 1], a[r * 3 + 2], 1.0 if r == 3 else 0.0)
        for c in range(3):
            out.append(row[0] * b[c] + row[1] * b[3 + c] + row[2] * b[6 + c] + row[3] * b[9 + c])
    return tuple(out)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _ModelReader:
    def __init__(self, zf: zipfile.ZipFile) -> None:
        self.zf = zf
        self.names = {n.lstrip("/"): n for n in zf.namelist()}
        self.objects: dict[tuple[str, str], _Mesh | _Components] = {}
        self.loaded: set[str] = set()
        self.build: list[tuple[str, str, Matrix]] = []
        self.object_names: dict[tuple[str, str], str] = {}

    def load(self, path: str, collect_build: bool = False) -> None:
        path = path.lstrip("/")
        if path in self.loaded:
            return
        self.loaded.add(path)
        real = self.names.get(path)
        if real is None:
            raise MeshError(f"3MF references missing part {path}")
        current_id: str | None = None
        verts: array | None = None
        tris: array | None = None
        comps: list[tuple[str, str, Matrix]] | None = None
        container = None  # current <vertices>/<triangles> element; children are dropped as read
        with self.zf.open(real) as fh:
            for event, elem in ET.iterparse(fh, events=("start", "end")):
                tag = _local(elem.tag)
                if event == "start":
                    if tag == "object":
                        current_id = elem.get("id")
                        verts, tris, comps = None, None, None
                        if current_id and elem.get("name"):
                            self.object_names[(path, current_id)] = elem.get("name", "")
                    elif tag == "mesh":
                        verts, tris = array("d"), array("l")
                    elif tag == "components":
                        comps = []
                    elif tag in ("vertices", "triangles"):
                        container = elem
                    continue
                if tag == "vertex" and verts is not None:
                    verts.extend((float(elem.get("x", 0)), float(elem.get("y", 0)), float(elem.get("z", 0))))
                    if container is not None and len(container):
                        del container[-1]
                elif tag == "triangle" and tris is not None:
                    tris.extend((int(elem.get("v1", 0)), int(elem.get("v2", 0)), int(elem.get("v3", 0))))
                    if container is not None and len(container):
                        del container[-1]
                elif tag in ("vertices", "triangles"):
                    container = None
                elif tag == "component" and comps is not None:
                    ref_path = elem.get(f"{{{PROD_NS}}}path") or path
                    comps.append((ref_path.lstrip("/"), elem.get("objectid", ""), _parse_matrix(elem.get("transform"))))
                elif tag == "object" and current_id is not None:
                    if verts is not None and tris is not None:
                        self.objects[(path, current_id)] = _Mesh(verts, tris)
                    elif comps is not None:
                        self.objects[(path, current_id)] = _Components(comps)
                    current_id = None
                    elem.clear()
                elif tag == "item" and collect_build:
                    ref_path = elem.get(f"{{{PROD_NS}}}path") or path
                    if elem.get("printable", "1") != "0":
                        self.build.append((ref_path.lstrip("/"), elem.get("objectid", ""), _parse_matrix(elem.get("transform"))))

    def resolve(self, path: str, object_id: str, transform: Matrix, depth: int = 0):
        if depth > 16:
            raise MeshError("component nesting too deep")
        self.load(path)
        obj = self.objects.get((path, object_id))
        if obj is None:
            return
        if isinstance(obj, _Mesh):
            yield obj, transform
        else:
            for sub_path, sub_id, sub_transform in obj.items:
                yield from self.resolve(sub_path, sub_id, _compose(sub_transform, transform), depth + 1)


@dataclass
class MeshStats:
    triangles: int
    min: tuple[float, float, float]
    max: tuple[float, float, float]


def threemf_to_stl(src: Path, dest: Path) -> MeshStats:
    with zipfile.ZipFile(src) as zf:
        reader = _ModelReader(zf)
        root = root_model_path(zf)
        reader.load(root, collect_build=True)
        instances = list(_iter_instances(reader))
        total = sum(len(mesh.triangles) // 3 for mesh, _ in instances)
        if total == 0:
            raise MeshError("no printable geometry found")
        if total > MAX_TRIANGLES:
            raise MeshError(f"model too large to preview ({total:,} triangles)")
        return _write_stl(dest, instances, total)


def _iter_instances(reader: _ModelReader):
    if reader.build:
        for path, object_id, transform in reader.build:
            yield from reader.resolve(path, object_id, transform)
    else:  # no build section: show every mesh object untransformed
        for (path, object_id), obj in list(reader.objects.items()):
            if isinstance(obj, _Mesh):
                yield obj, IDENTITY


def _write_stl(dest: Path, instances, total: int) -> MeshStats:
    pack = struct.Struct("<12fH").pack
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    with open(dest, "wb") as out:
        out.write(b"Layerlog preview".ljust(80, b"\0"))
        out.write(struct.pack("<I", total))
        buf = bytearray()
        written = 0
        for mesh, m in instances:
            v = mesh.vertices
            count = len(v) // 3
            # transform all vertices once
            tv = array("d", bytes(8 * len(v)))
            for i in range(count):
                x, y, z = v[i * 3], v[i * 3 + 1], v[i * 3 + 2]
                tx = x * m[0] + y * m[3] + z * m[6] + m[9]
                ty = x * m[1] + y * m[4] + z * m[7] + m[10]
                tz = x * m[2] + y * m[5] + z * m[8] + m[11]
                tv[i * 3], tv[i * 3 + 1], tv[i * 3 + 2] = tx, ty, tz
                if tx < lo[0]: lo[0] = tx
                if ty < lo[1]: lo[1] = ty
                if tz < lo[2]: lo[2] = tz
                if tx > hi[0]: hi[0] = tx
                if ty > hi[1]: hi[1] = ty
                if tz > hi[2]: hi[2] = tz
            t = mesh.triangles
            for j in range(0, len(t), 3):
                a, b, c = t[j] * 3, t[j + 1] * 3, t[j + 2] * 3
                if max(a, b, c) + 2 >= len(tv):
                    continue
                ax, ay, az = tv[a], tv[a + 1], tv[a + 2]
                bx, by, bz = tv[b], tv[b + 1], tv[b + 2]
                cx, cy, cz = tv[c], tv[c + 1], tv[c + 2]
                ux, uy, uz = bx - ax, by - ay, bz - az
                wx, wy, wz = cx - ax, cy - ay, cz - az
                nx, ny, nz = uy * wz - uz * wy, uz * wx - ux * wz, ux * wy - uy * wx
                length = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
                buf += pack(nx / length, ny / length, nz / length, ax, ay, az, bx, by, bz, cx, cy, cz, 0)
                written += 1
                if len(buf) > 4 * 1024 * 1024:
                    out.write(buf)
                    buf.clear()
        out.write(buf)
        if written != total:
            out.seek(80)
            out.write(struct.pack("<I", written))
    if lo[0] is math.inf:
        lo = hi = [0.0, 0.0, 0.0]
    return MeshStats(written, tuple(lo), tuple(hi))  # type: ignore[arg-type]


_ASCII_VERTEX = re.compile(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)")


def stl_stats(path: Path) -> MeshStats:
    """Triangle count and bounding box of a binary or ASCII STL."""
    size = path.stat().st_size
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    with open(path, "rb") as fh:
        head = fh.read(84)
        count = struct.unpack("<I", head[80:84])[0] if len(head) == 84 else -1
        if count >= 0 and 84 + count * 50 == size:
            record = struct.Struct("<12fH")
            remaining = count
            while remaining:
                n = min(remaining, 20000)
                for values in record.iter_unpack(fh.read(n * 50)):
                    for i in (3, 6, 9):
                        for axis in range(3):
                            v = values[i + axis]
                            if v < lo[axis]:
                                lo[axis] = v
                            if v > hi[axis]:
                                hi[axis] = v
                remaining -= n
            triangles = count
        else:
            fh.seek(0)
            vertices = 0
            for match in _ASCII_VERTEX.finditer(fh.read()):
                vertices += 1
                for axis in range(3):
                    v = float(match.group(axis + 1))
                    lo[axis] = min(lo[axis], v)
                    hi[axis] = max(hi[axis], v)
            if vertices == 0:
                raise MeshError("not a valid STL file")
            triangles = vertices // 3
    if lo[0] is math.inf:
        lo = hi = [0.0, 0.0, 0.0]
    return MeshStats(triangles, tuple(lo), tuple(hi))  # type: ignore[arg-type]


# -- single objects ------------------------------------------------------------------------------

@dataclass
class ObjectEntry:
    """One object of a 3MF plate (all its copies share an index)."""

    index: int
    name: str
    instances: int
    triangles: int
    size: tuple[float, float, float]


def _settings_names(zf: zipfile.ZipFile) -> dict[str, str]:
    """Object names from OrcaSlicer/Bambu ``model_settings.config``, keyed by 3MF object id."""
    try:
        root = ET.fromstring(zf.read("Metadata/model_settings.config"))
    except (KeyError, ET.ParseError):
        return {}
    names: dict[str, str] = {}
    for obj in root.iter("object"):
        for meta in obj.findall("metadata"):
            if meta.get("key") == "name" and meta.get("value") and obj.get("id"):
                names.setdefault(obj.get("id", ""), meta.get("value", ""))
    return names


def _object_groups(reader: _ModelReader) -> list[tuple[str, str, list[Matrix]]]:
    groups: dict[tuple[str, str], list[Matrix]] = {}
    if reader.build:
        for path, object_id, transform in reader.build:
            groups.setdefault((path, object_id), []).append(transform)
    else:
        for (path, object_id), obj in reader.objects.items():
            if isinstance(obj, _Mesh):
                groups[(path, object_id)] = [IDENTITY]
    return [(path, oid, transforms) for (path, oid), transforms in groups.items()]


def _bounds(instances) -> tuple[int, list[float], list[float]]:
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    triangles = 0
    for mesh, m in instances:
        triangles += len(mesh.triangles) // 3
        v = mesh.vertices
        for i in range(0, len(v), 3):
            x, y, z = v[i], v[i + 1], v[i + 2]
            point = (x * m[0] + y * m[3] + z * m[6] + m[9], x * m[1] + y * m[4] + z * m[7] + m[10],
                     x * m[2] + y * m[5] + z * m[8] + m[11])
            for axis in range(3):
                if point[axis] < lo[axis]:
                    lo[axis] = point[axis]
                if point[axis] > hi[axis]:
                    hi[axis] = point[axis]
    return triangles, lo, hi


def _open_objects(zf: zipfile.ZipFile) -> tuple[_ModelReader, list[tuple[str, str, list[Matrix]]], dict[str, str]]:
    reader = _ModelReader(zf)
    reader.load(root_model_path(zf), collect_build=True)
    return reader, _object_groups(reader), _settings_names(zf)


def list_objects(src: Path) -> list[ObjectEntry]:
    """The objects on a 3MF's plate, with copies counted, triangle count and size as placed."""
    out: list[ObjectEntry] = []
    with zipfile.ZipFile(src) as zf:
        reader, groups, names = _open_objects(zf)
        for index, (path, object_id, transforms) in enumerate(groups):
            parts = list(reader.resolve(path, object_id, transforms[0]))
            triangles, lo, hi = _bounds(parts)
            if not triangles:
                continue
            name = names.get(object_id) or reader.object_names.get((path, object_id)) or f"Object {index + 1}"
            size = tuple(round(h - l, 2) for l, h in zip(lo, hi))
            out.append(ObjectEntry(index, name, len(transforms), triangles, size))  # type: ignore[arg-type]
    return out


def object_to_stl(src: Path, index: int, dest: Path) -> MeshStats:
    """Write one object (its first copy, as rotated/scaled in the project) as a binary STL,
    centred on X/Y and resting on Z=0. Nothing is stored: the 3MF stays the only copy."""
    with zipfile.ZipFile(src) as zf:
        reader, groups, _names = _open_objects(zf)
        if not 0 <= index < len(groups):
            raise MeshError(f"no object #{index} in this file")
        path, object_id, transforms = groups[index]
        parts = list(reader.resolve(path, object_id, transforms[0]))
        triangles, lo, hi = _bounds(parts)
        if not triangles:
            raise MeshError("this object has no geometry")
        if triangles > MAX_TRIANGLES:
            raise MeshError(f"object too large to export ({triangles:,} triangles)")
        to_origin: Matrix = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0,
                             -(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2])
        return _write_stl(dest, [(mesh, _compose(m, to_origin)) for mesh, m in parts], triangles)
