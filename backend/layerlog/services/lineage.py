"""Print lineage: how the prints of one model relate to each other over time.

Vocabulary used here and in the UI:

* **project** - one model (or set of models) you print; prints are filed under it
  automatically, or by hand.
* **track** - inside a project, prints whose plates share objects. A multi-plate project
  (say, a printer build) has one track per plate; a single model has one track.
* **revision** - one distinct slice of a track: identical settings and geometry. Reprinting
  the same file stays in the same revision; editing the model or any setting and slicing
  again starts a new one. Each revision records what changed since the one before it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..models import Job, JobSettings, StoredFile
from ..parsers.gcode import GcodeInfo, parse_gcode_stream
from ..parsers.settings import SETTING_META, SUMMARY_ORDER, format_setting
from ..util import clean_setting, float_vector, model_stem, normalize_key, object_key, object_stem, split_vector, to_float

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

# Settings that change without the user editing anything meaningful, or that just restate
# other settings; left out of change lists (but they still count for revision identity).
IGNORED_SETTINGS = {
    "different_settings_to_system", "inherits_group", "upward_compatible_machine", "compatible_printers",
    "compatible_prints", "filament_ids", "thumbnails", "thumbnails_format", "bed_custom_model",
    "bed_custom_texture", "print_compatible_printers", "filament_settings_id_hidden",
}
# Labels for frequently edited settings that aren't in the summary.
EXTRA_LABELS: dict[str, tuple[str, str, str]] = {
    "filament_colour": ("Filament", "Filament color", ""),
    "filament_type": ("Filament", "Filament type", ""),
    "filament_vendor": ("Filament", "Filament brand", ""),
    "filament_cost": ("Filament", "Filament cost", ""),
    "filament_density": ("Filament", "Filament density", ""),
    "filament_flow_ratio": ("Filament", "Flow ratio", ""),
    "filament_max_volumetric_speed": ("Filament", "Max volumetric speed", "mm³/s"),
    "extrusion_multiplier": ("Filament", "Extrusion multiplier", ""),
    "print_sequence": ("Quality", "Print sequence", ""),
    "wall_sequence": ("Quality", "Wall order", ""),
    "top_surface_pattern": ("Quality", "Top surface pattern", ""),
    "bottom_surface_pattern": ("Quality", "Bottom surface pattern", ""),
    "support_interface_top_layers": ("Support", "Support interface layers", ""),
    "tree_support_branch_angle": ("Support", "Tree branch angle", "°"),
    "enable_prime_tower": ("Support", "Prime tower", ""),
    "slow_down_layer_time": ("Cooling", "Min layer time", "s"),
    "overhang_fan_speed": ("Cooling", "Overhang fan", "%"),
}
_EXTRA_ORDER = {key: 5_000 + i for i, key in enumerate(EXTRA_LABELS)}
# Version-ish suffixes people add when they re-export an edited model.
_VERSION_TOKEN = re.compile(r"(?:^|[_\- ])(v\d+|rev\d+|r\d+|final|fixed|edit|edited|new|mod|modified|remix)$", re.I)
_RESULTS = ("success", "failed", "cancelled", "printing")


# -- identities ----------------------------------------------------------------------------------

def revision_key_from_gcode(info: GcodeInfo) -> str:
    """Fingerprint of a slice that ignores the timestamp and where objects sit on the plate."""
    sizes = sorted([object_key(b.get("name", "")), b.get("size")] for b in info.object_bounds)
    filament = [round(v, 1) for v in float_vector(info.header.get("filament used [mm]")) if v is not None]
    if info.config:
        payload: dict[str, Any] = {"c": info.config, "o": sizes, "f": filament}
    else:
        header = {k: v for k, v in info.header.items() if "generated" not in k.lower() and "date" not in k.lower()}
        payload = {"h": header, "o": sizes, "f": filament}
    digest = hashlib.sha1(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    return "cfg:" + digest[:24]


def revision_key_from_meta(meta: dict[str, Any]) -> str | None:
    """Weaker fingerprint from Moonraker's metadata, for prints whose G-code wasn't archived."""
    fields = [meta.get("slicer"), meta.get("layer_height"), meta.get("first_layer_height"),
              round(to_float(meta.get("filament_total")) or 0, 1), round(to_float(meta.get("estimated_time")) or 0),
              meta.get("object_height"), meta.get("filament_type"), meta.get("nozzle_diameter")]
    if not any(fields[2:6]):
        return None
    return "meta:" + hashlib.sha1(json.dumps(fields, default=str).encode()).hexdigest()[:24]


def track_token(name: str) -> str:
    """Object identity for grouping, ignoring version suffixes (``bracket_v2.stl`` ~ ``bracket.stl``)."""
    stem = object_stem(name)
    previous = None
    while stem != previous:
        previous = stem
        stem = _VERSION_TOKEN.sub("", stem)
    stem = re.sub(r"\s*\(\d+\)$", "", stem)
    return normalize_key(stem) or normalize_key(name)


def job_track_tokens(job: Job) -> set[str]:
    tokens = {track_token(o) for o in job.objects or [] if track_token(o)}
    if tokens:
        return tokens
    return {"stem:" + normalize_key(model_stem(job.filename))}


def job_model_stem(job: Job, config: dict[str, Any] | None = None) -> str:
    noise = list(split_vector((config or {}).get("filament_type")))
    noise += [clean_setting((config or {}).get("printer_model"))]
    return model_stem(job.filename, noise)


# -- change detection ------------------------------------------------------------------------------

def _fmt(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "?"
    text = f"{value:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _size_text(size: list[float]) -> str:
    return " × ".join(_fmt(v) for v in size) + " mm"


def settings_changes(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for key in set(before) | set(after):
        if key in IGNORED_SETTINGS:
            continue
        a, b = before.get(key), after.get(key)
        if a == b or clean_setting(a) == clean_setting(b):
            continue
        group, label, _unit = SETTING_META.get(key) or EXTRA_LABELS.get(key) or ("Other", key, "")
        rows.append({
            "key": key,
            "label": label,
            "group": group,
            "before": format_setting(key, a) if a is not None else None,
            "after": format_setting(key, b) if b is not None else None,
        })
    rows.sort(key=lambda r: (SUMMARY_ORDER.get(r["key"], _EXTRA_ORDER.get(r["key"], 10_000)), r["key"]))
    return rows


def _object_sizes(job: Job) -> dict[str, list[float]]:
    sizes: dict[str, list[float]] = {}
    for bound in job.object_bounds or []:
        key = track_token(bound.get("name", ""))
        if key and bound.get("size") and key not in sizes:
            sizes[key] = bound["size"]
    return sizes


def model_changes(a: Job, b: Job, settings_changed: bool) -> list[dict[str, str]]:
    """Describe geometry / plate / project-file differences between two prints."""
    out: list[dict[str, str]] = []
    names: dict[str, str] = {}
    for obj in (a.objects or []) + (b.objects or []):
        names.setdefault(track_token(obj), object_stem(obj))
    count_a = Counter(track_token(o) for o in a.objects or [])
    count_b = Counter(track_token(o) for o in b.objects or [])
    added = [names[k] for k in count_b if k not in count_a]
    removed = [names[k] for k in count_a if k not in count_b]
    if added:
        out.append({"kind": "objects_added", "text": "Added " + ", ".join(added)})
    if removed:
        out.append({"kind": "objects_removed", "text": "Removed " + ", ".join(removed)})
    for key in count_a.keys() & count_b.keys():
        if count_a[key] != count_b[key]:
            out.append({"kind": "copies", "text": f"{names[key]}: {count_a[key]} → {count_b[key]} copies"})
    stems_a = {track_token(o): object_stem(o) for o in a.objects or []}
    stems_b = {track_token(o): object_stem(o) for o in b.objects or []}
    for key in stems_a.keys() & stems_b.keys():
        if stems_a[key] != stems_b[key]:  # e.g. bracket.stl re-exported as bracket_v2.stl
            out.append({"kind": "model_file", "text": f"Model {stems_a[key]} → {stems_b[key]}"})

    sizes_a, sizes_b = _object_sizes(a), _object_sizes(b)
    resized = []
    ratios = []
    for key in sizes_a.keys() & sizes_b.keys():
        sa, sb = sizes_a[key], sizes_b[key]
        if max(abs(x - y) for x, y in zip(sa, sb)) > 0.3:
            resized.append((names.get(key, key), sa, sb))
            ratios += [y / x for x, y in zip(sa, sb) if x > 1]
    ha, hb = a.object_height, b.object_height
    height_changed = ha is not None and hb is not None and abs(ha - hb) > 0.05
    if height_changed and ha:
        ratios.append(hb / ha)  # type: ignore[operator]
    uniform = bool(resized) and len(ratios) >= 2 and max(ratios) - min(ratios) < 0.02 and abs(ratios[0] - 1) > 0.01
    if uniform:
        out.append({"kind": "scaled", "text": f"Scaled to {round(sum(ratios) / len(ratios) * 100)}%"})
    for name, sa, sb in resized:
        out.append({"kind": "resized", "text": f"{name}: footprint {_size_text(sa)} → {_size_text(sb)}"})
    if height_changed:
        out.append({"kind": "height", "text": f"Height {_fmt(ha)} → {_fmt(hb)} mm"})

    if a.project_file_id and b.project_file_id and a.project_file_id != b.project_file_id:
        fa, fb = a.project_file, b.project_file
        if fa is not None and fb is not None:
            if fa.name == fb.name:
                text = f"{fb.name}: v{fa.version} → v{fb.version}"
            else:
                text = f"Project file {fa.name} v{fa.version} → {fb.name} v{fb.version}"
            out.append({"kind": "project_file", "text": text})
            mesh_a, mesh_b = (fa.info or {}).get("mesh"), (fb.info or {}).get("mesh")
            if mesh_a and mesh_b and mesh_a != mesh_b:
                detail = []
                if mesh_a.get("size") != mesh_b.get("size") and mesh_a.get("size") and mesh_b.get("size"):
                    detail.append(f"{_size_text(mesh_a['size'])} → {_size_text(mesh_b['size'])}")
                if mesh_a.get("triangles") != mesh_b.get("triangles"):
                    detail.append(f"{mesh_a.get('triangles', 0):,} → {mesh_b.get('triangles', 0):,} triangles")
                if detail:
                    out.append({"kind": "mesh", "text": "Mesh " + ", ".join(detail)})

    geometric = {"objects_added", "objects_removed", "copies", "scaled", "resized", "height", "mesh", "model_file"}
    if not settings_changed and not any(c["kind"] in geometric for c in out):
        ga, gb = _estimated_grams(a), _estimated_grams(b)
        if ga and gb and abs(gb - ga) / ga > 0.015:
            out.append({"kind": "geometry",
                        "text": f"Model geometry changed (same settings, filament {_fmt(ga)} g → {_fmt(gb)} g)"})
    return out


def _estimated_grams(job: Job) -> float | None:
    if job.filament_estimated_g:
        return job.filament_estimated_g
    grams = [f.estimated_g for f in job.filaments if f.estimated_g]
    return sum(grams) if grams else None


def context_changes(a: Job, b: Job) -> list[dict[str, str]]:
    """Differences in *how* a print was run (not what was sliced): printer and filament."""
    out = []
    if a.printer_id != b.printer_id:
        before = a.printer.name if a.printer else "a deleted printer"
        after = b.printer.name if b.printer else "a deleted printer"
        out.append({"kind": "printer", "text": f"Printer {before} → {after}"})

    def describe(job: Job) -> list[tuple]:
        return [((f.material or "").upper(), (f.color_hex or "").upper(), f.vendor or "", f.spool_id) for f in job.filaments]

    da, db = describe(a), describe(b)
    if da and db and da != db:
        fa, fb = a.filaments[0], b.filaments[0]
        if len(da) == 1 and len(db) == 1:
            label_a = " ".join(x for x in [fa.vendor, fa.material] if x) or "unknown"
            label_b = " ".join(x for x in [fb.vendor, fb.material] if x) or "unknown"
            if fa.spool_id and fb.spool_id and fa.spool_id != fb.spool_id and label_a == label_b:
                text = f"Spool #{fa.spool_id} → #{fb.spool_id}"
            else:
                text = f"Filament {label_a} → {label_b}"
            out.append({"kind": "filament", "text": text, "before": fa.color_hex or "", "after": fb.color_hex or ""})
        else:
            out.append({"kind": "filament", "text": f"Filaments changed ({len(da)} → {len(db)} slots)"})
    return out


def diff_jobs(a: Job, b: Job, cfg_a: dict[str, Any] | None, cfg_b: dict[str, Any] | None) -> dict[str, Any]:
    same_slice = bool(a.revision_key) and a.revision_key == b.revision_key
    settings = None
    if cfg_a is not None and cfg_b is not None:
        settings = [] if same_slice else settings_changes(cfg_a, cfg_b)
    model = [] if same_slice else model_changes(a, b, bool(settings))
    estimates: dict[str, Any] = {}
    if not same_slice:
        if a.estimated_time and b.estimated_time and abs(a.estimated_time - b.estimated_time) >= 30:
            estimates["time"] = [a.estimated_time, b.estimated_time]
        ga, gb = _estimated_grams(a), _estimated_grams(b)
        if ga and gb and abs(ga - gb) >= 0.1:
            estimates["filament_g"] = [round(ga, 2), round(gb, 2)]
    slicer = None
    sa = f"{a.slicer or ''} {a.slicer_version or ''}".strip()
    sb = f"{b.slicer or ''} {b.slicer_version or ''}".strip()
    if sa and sb and sa != sb:
        slicer = [sa, sb]
    context = context_changes(a, b)

    parts = []
    if same_slice:
        parts.append("Same slice reprinted")
    else:
        if settings:
            parts.append(f"{len(settings)} setting{'s' if len(settings) != 1 else ''} changed")
        if model:
            parts.append("model edited" if any(m["kind"] != "project_file" for m in model) else "new project version")
        if slicer and not settings and not model:
            parts.append("re-sliced with a new slicer version")
        if not parts:
            parts.append("Re-sliced, no changes detected" if settings is not None else "Re-sliced (settings unknown)")
    for change in context:
        parts.append(change["kind"] + " changed")
    summary = ", ".join(parts)
    return {
        "same_slice": same_slice,
        "settings": settings,
        "model": model,
        "estimates": estimates,
        "slicer": slicer,
        "context": context,
        "summary": summary[:1].upper() + summary[1:],
    }


# -- history queries ------------------------------------------------------------------------------------

def _load_project_jobs(s: Session, project_id: int) -> list[Job]:
    return list(s.execute(
        select(Job).where(Job.project_id == project_id)
        .options(selectinload(Job.filaments), joinedload(Job.printer), joinedload(Job.project),
                 joinedload(Job.project_file))
        .order_by(Job.start_time.asc(), Job.id.asc())
    ).unique().scalars())


def _configs(s: Session, job_ids: list[int]) -> dict[int, dict[str, Any]]:
    if not job_ids:
        return {}
    return {row.job_id: row.config for row in s.execute(select(JobSettings).where(JobSettings.job_id.in_(job_ids))).scalars()}


def split_tracks(jobs: list[Job]) -> list[list[Job]]:
    """Group a project's prints into tracks: prints connected by shared objects."""
    parent = list(range(len(jobs)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, job in enumerate(jobs):
        for token in job_track_tokens(job):
            if token in owner:
                parent[find(i)] = find(owner[token])
            else:
                owner[token] = i
    groups: dict[int, list[Job]] = {}
    for i, job in enumerate(jobs):
        groups.setdefault(find(i), []).append(job)
    return sorted(groups.values(), key=lambda g: g[-1].start_time, reverse=True)


def _revision_id(job: Job) -> str:
    return job.revision_key or f"job:{job.id}"


def _track_name(jobs: list[Job]) -> str:
    from .parts import part_name  # display names without [a]_ prefixes / _x4 suffixes

    counter: Counter[str] = Counter()
    for job in jobs:
        for obj in dict.fromkeys(part_name(o) for o in job.objects or []):
            counter[obj] += 1
    if counter:
        names = [n for n, _ in counter.most_common(3)]
        more = len(counter) - len(names)
        return ", ".join(names) + (f" +{more}" if more > 0 else "")
    return model_stem(jobs[-1].filename)


def project_history(s: Session, project_id: int) -> dict[str, Any]:
    jobs = _load_project_jobs(s, project_id)
    configs = _configs(s, [j.id for j in jobs])
    tracks_out = []
    for track in split_tracks(jobs):
        order: list[str] = []
        groups: dict[str, list[Job]] = {}
        for job in track:
            rid = _revision_id(job)
            if rid not in groups:
                order.append(rid)
                groups[rid] = []
            groups[rid].append(job)
        revisions = []
        previous: Job | None = None
        for number, rid in enumerate(order, start=1):
            prints = groups[rid]
            first = prints[0]
            counts = Counter(_result(j) for j in prints)
            prints_out = []
            for i, job in enumerate(prints):
                context = context_changes(prints[i - 1], job) if i > 0 else []
                prints_out.append({"job": job, "context": context})
            revisions.append({
                "number": number,
                "key": rid,
                "first_print": first.start_time,
                "last_print": prints[-1].start_time,
                "counts": {r: counts.get(r, 0) for r in _RESULTS},
                "prints": prints_out,
                "job_id": first.id,
                "previous_job_id": previous.id if previous else None,
                "project_file": first.project_file,
                "slicer": f"{first.slicer or ''} {first.slicer_version or ''}".strip() or None,
                "settings_known": first.id in configs,
                "changes": diff_jobs(previous, first, configs.get(previous.id), configs.get(first.id)) if previous else None,
            })
            previous = first
        revisions.reverse()  # newest first
        tracks_out.append({
            "name": _track_name(track),
            "revision_count": len(order),
            "print_count": len(track),
            "revisions": revisions,
        })
    return {"tracks": tracks_out, "print_count": len(jobs),
            "revision_count": sum(t["revision_count"] for t in tracks_out)}


def _result(job: Job) -> str:
    if job.outcome in ("success", "failed"):
        return job.outcome
    if job.status == "in_progress":
        return "printing"
    if job.status == "completed":
        return "success"
    if job.status == "cancelled":
        return "cancelled"
    return "failed"


def job_lineage(s: Session, job_id: int) -> dict[str, Any]:
    job = s.get(Job, job_id)
    if job is None:
        raise LookupError("job not found")
    if job.project_id is None:
        return {"project": None}
    jobs = _load_project_jobs(s, job.project_id)
    track = next((t for t in split_tracks(jobs) if any(j.id == job_id for j in t)), [job])
    track.sort(key=lambda j: (j.start_time, j.id))
    index = next(i for i, j in enumerate(track) if j.id == job_id)
    current = track[index]
    order = list(dict.fromkeys(_revision_id(j) for j in track))
    previous = track[index - 1] if index > 0 else None
    configs = _configs(s, [j.id for j in (previous, current) if j is not None])
    # the last print of the previous revision, for "compare with the previous revision"
    my_rev = _revision_id(current)
    rev_index = order.index(my_rev)
    prev_rev_job = None
    if rev_index > 0:
        target = order[rev_index - 1]
        prev_rev_job = next((j for j in reversed(track[:index]) if _revision_id(j) == target), None)
    project = current.project
    return {
        "project": {"id": project.id, "name": project.name, "auto_created": project.auto_created} if project else None,
        "track_name": _track_name(track),
        "print_number": index + 1,
        "print_count": len(track),
        "revision_number": rev_index + 1,
        "revision_count": len(order),
        "revision_print_count": sum(1 for j in track if _revision_id(j) == my_rev),
        "previous": previous,
        "next": track[index + 1] if index + 1 < len(track) else None,
        "previous_revision_job_id": prev_rev_job.id if prev_rev_job else None,
        "changes": diff_jobs(previous, current, configs.get(previous.id), configs.get(current.id)) if previous else None,
    }


# -- upgrades ---------------------------------------------------------------------------------------------

def backfill(ctx: "AppContext") -> None:
    """Fill lineage data for prints recorded before it existed (runs once per upgrade, in a thread)."""
    db = ctx.db
    with db.session() as s:
        todo = s.execute(select(Job.id).where(Job.gcode_file_id.is_not(None), Job.object_bounds.is_(None))).scalars().all()
    for job_id in todo:
        try:
            with db.session() as s:
                job = s.get(Job, job_id)
                blob = s.get(StoredFile, job.gcode_file_id)
                info = parse_gcode_stream(ctx.store.iter_chunks(blob))
                job.object_bounds = info.object_bounds
                job.revision_key = revision_key_from_gcode(info)
                if info.objects and not job.objects:
                    job.objects = info.objects
                s.commit()
        except Exception:
            log.exception("lineage backfill failed for job %s", job_id)
    with db.session() as s:
        for job in s.execute(select(Job).where(Job.revision_key.is_(None))).scalars():
            job.revision_key = revision_key_from_meta(job.remote_metadata or {})
            if job.object_bounds is None:
                job.object_bounds = []
        s.commit()
    if todo:
        log.info("lineage backfill: re-read %d archived G-code files", len(todo))
    ctx.projects.relink_recent(limit=1_000_000)
