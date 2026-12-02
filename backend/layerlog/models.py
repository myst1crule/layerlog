"""Database schema.

Timestamps are stored as Unix epoch seconds (floats), matching what Moonraker reports.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, deferred, mapped_column, relationship

from .util import now


class Base(DeclarativeBase):
    type_annotation_map = {
        dict[str, Any]: JSON,
        list[str]: JSON,
        list[Any]: JSON,
    }


class StoredFile(Base):
    """A content-addressed blob on disk (deduplicated by SHA-256 of the raw content)."""

    __tablename__ = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size: Mapped[int]
    stored_size: Mapped[int]
    compressed: Mapped[bool] = mapped_column(default=False)
    mime: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    created_at: Mapped[float] = mapped_column(default=now)


class Printer(Base):
    __tablename__ = "printers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    url: Mapped[str] = mapped_column(String(500))
    api_key: Mapped[str | None] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(default=True)
    archive_gcode: Mapped[bool] = mapped_column(default=True)
    capture_timelapse: Mapped[bool] = mapped_column(default=True)
    snapshot_on_finish: Mapped[bool] = mapped_column(default=True)
    snapshot_url: Mapped[str | None] = mapped_column(String(500))
    import_history: Mapped[bool] = mapped_column(default=True)
    history_imported: Mapped[bool] = mapped_column(default=False)
    sync_cursor: Mapped[float | None]
    info: Mapped[dict[str, Any] | None]
    created_at: Mapped[float] = mapped_column(default=now)


class Category(Base):
    """A folder in the library. Categories nest: ``parent_id`` points at the containing one."""

    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="CASCADE"), index=True)
    color: Mapped[str | None] = mapped_column(String(9))
    created_at: Mapped[float] = mapped_column(default=now)


class Project(Base):
    """Groups the model files (originals + edited versions) and the prints made from them."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(String(1000))
    tags: Mapped[list[str]] = mapped_column(default=list)
    inbox_key: Mapped[str | None] = mapped_column(String(200), index=True)
    # created automatically to group prints of a model that had no project yet
    auto_created: Mapped[bool] = mapped_column(default=False)
    # library folder for the model; its prints inherit it unless they set their own
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"), index=True)
    # extra normalised names that identify this project (kept across renames and merges)
    match_keys: Mapped[list[str] | None] = mapped_column(default=list)
    created_at: Mapped[float] = mapped_column(default=now)
    updated_at: Mapped[float] = mapped_column(default=now, onupdate=now)

    files: Mapped[list[ModelFile]] = relationship(
        back_populates="project", cascade="all, delete-orphan", order_by="ModelFile.id"
    )


class ModelFile(Base):
    __tablename__ = "model_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id"))
    name: Mapped[str] = mapped_column(String(500))
    role: Mapped[str] = mapped_column(String(20), default="original")  # original | edited
    version: Mapped[int] = mapped_column(default=1)
    source: Mapped[str] = mapped_column(String(20), default="upload")  # upload | inbox
    source_path: Mapped[str | None] = mapped_column(String(1000))
    source_mtime: Mapped[float | None]
    thumbnail_file_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"))
    preview_file_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"))
    preview_error: Mapped[str | None] = mapped_column(String(500))
    info: Mapped[dict[str, Any] | None]
    settings: Mapped[dict[str, Any] | None] = deferred(mapped_column(JSON))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[float] = mapped_column(default=now)

    project: Mapped[Project] = relationship(back_populates="files")
    file: Mapped[StoredFile] = relationship(foreign_keys=[file_id])


class Part(Base):
    """One part of a multi-part model, e.g. "belt clamp", needed 4 times."""

    __tablename__ = "parts"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(default=1)
    group: Mapped[str | None] = mapped_column(String(200))
    color: Mapped[str | None] = mapped_column(String(50))  # e.g. Primary / Accent
    file_name: Mapped[str | None] = mapped_column(String(500))  # ModelFile.name of its model
    notes: Mapped[str | None] = mapped_column(Text)
    extra_count: Mapped[int] = mapped_column(default=0)  # printed outside Layerlog
    done: Mapped[bool] = mapped_column(default=False)  # marked complete by hand
    match_keys: Mapped[list[str] | None] = mapped_column(default=list)
    sort_order: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[float] = mapped_column(default=now)


class JobPart(Base):
    """How many of a part a print produced (auto-detected from object labels, or set by hand)."""

    __tablename__ = "job_parts"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("parts.id", ondelete="CASCADE"), primary_key=True, index=True)
    quantity: Mapped[int] = mapped_column(default=1)
    source: Mapped[str] = mapped_column(String(10), default="auto")


class SliceRecord(Base):
    """A slice reported by the OrcaSlicer plugin: which project file produced which G-code."""

    __tablename__ = "slices"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(40), default="orcaslicer")
    sliced_at: Mapped[float] = mapped_column(default=now, index=True)
    received_at: Mapped[float] = mapped_column(default=now)
    gcode_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    output_name: Mapped[str] = mapped_column(String(500), index=True)
    host: Mapped[str | None] = mapped_column(String(500))
    slicer_version: Mapped[str | None] = mapped_column(String(100))
    project_name: Mapped[str | None] = mapped_column(String(300))
    project_path: Mapped[str | None] = mapped_column(String(1000))
    project_dirty: Mapped[bool] = mapped_column(default=False)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), index=True)
    model_file_id: Mapped[int | None] = mapped_column(ForeignKey("model_files.id", ondelete="SET NULL"))
    objects: Mapped[list[str] | None] = mapped_column(default=list)
    status: Mapped[str] = mapped_column(String(20), default="waiting")  # waiting | linked | mismatch | no_project
    note: Mapped[str | None] = mapped_column(String(500))

    project: Mapped[Project | None] = relationship()
    model_file: Mapped[ModelFile | None] = relationship()


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("printer_id", "remote_uid", name="uq_job_remote"),
        Index("ix_jobs_start", "start_time"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), index=True)
    remote_uid: Mapped[str] = mapped_column(String(100))
    remote_job_id: Mapped[str | None] = mapped_column(String(50))
    filename: Mapped[str] = mapped_column(String(1000))
    title: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(30), default="in_progress")
    outcome: Mapped[str | None] = mapped_column(String(20))  # user override: success | failed
    failure_reason: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    rating: Mapped[int | None]
    tags: Mapped[list[str]] = mapped_column(default=list)

    start_time: Mapped[float]
    end_time: Mapped[float | None]
    print_duration: Mapped[float | None]
    total_duration: Mapped[float | None]
    estimated_time: Mapped[float | None]
    filament_used_mm: Mapped[float | None]
    filament_estimated_mm: Mapped[float | None]
    filament_estimated_g: Mapped[float | None]

    slicer: Mapped[str | None] = mapped_column(String(100))
    slicer_version: Mapped[str | None] = mapped_column(String(100))
    layer_height: Mapped[float | None]
    first_layer_height: Mapped[float | None]
    nozzle_diameter: Mapped[float | None]
    object_height: Mapped[float | None]
    layer_count: Mapped[int | None]
    first_layer_extruder_temp: Mapped[float | None]
    first_layer_bed_temp: Mapped[float | None]
    print_profile: Mapped[str | None] = mapped_column(String(300))
    filament_profile: Mapped[str | None] = mapped_column(String(300))
    printer_profile: Mapped[str | None] = mapped_column(String(300))
    objects: Mapped[list[str]] = mapped_column(default=list)
    object_bounds: Mapped[list[Any] | None]
    # identifies one sliced revision of a model: prints sharing it used identical settings + geometry
    revision_key: Mapped[str | None] = mapped_column(String(100))
    # overrides the project's category for this one print (NULL = inherit)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"), index=True)
    # True once the user set this print's parts by hand (auto-detection then leaves it alone)
    parts_locked: Mapped[bool] = mapped_column(default=False)
    # the OrcaSlicer slice this print came from (links it to the exact project file version)
    slice_id: Mapped[int | None] = mapped_column(ForeignKey("slices.id", ondelete="SET NULL"), index=True)
    slice_match: Mapped[str | None] = mapped_column(String(10))  # hash | name
    remote_metadata: Mapped[dict[str, Any] | None] = deferred(mapped_column(JSON))
    auxiliary_data: Mapped[list[Any] | None] = deferred(mapped_column(JSON))

    gcode_file_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"))
    thumbnail_file_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"))
    archive_state: Mapped[str] = mapped_column(String(20), default="pending")
    archive_error: Mapped[str | None] = mapped_column(String(500))
    timelapse_state: Mapped[str] = mapped_column(String(20), default="none")
    spool_ids: Mapped[list[Any]] = mapped_column(default=list)

    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), index=True)
    project_file_id: Mapped[int | None] = mapped_column(ForeignKey("model_files.id", ondelete="SET NULL"))
    link_source: Mapped[str | None] = mapped_column(String(20))  # auto | manual

    created_at: Mapped[float] = mapped_column(default=now)
    updated_at: Mapped[float] = mapped_column(default=now, onupdate=now)

    printer: Mapped[Printer | None] = relationship()
    project: Mapped[Project | None] = relationship()
    project_file: Mapped[ModelFile | None] = relationship()
    filaments: Mapped[list[JobFilament]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="JobFilament.slot"
    )
    attachments: Mapped[list[Attachment]] = relationship(
        back_populates="job", cascade="all, delete-orphan", order_by="Attachment.id"
    )
    gcode_file: Mapped[StoredFile | None] = relationship(foreign_keys=[gcode_file_id])


class JobSettings(Base):
    """Full slicer configuration extracted from the job's G-code (kept apart from jobs: it's big)."""

    __tablename__ = "job_settings"

    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    config: Mapped[dict[str, Any]]
    header: Mapped[dict[str, Any] | None]


class JobFilament(Base):
    __tablename__ = "job_filaments"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    slot: Mapped[int] = mapped_column(default=0)
    source: Mapped[str] = mapped_column(String(20), default="slicer")  # slicer | spoolman | manual
    material: Mapped[str | None] = mapped_column(String(50))
    name: Mapped[str | None] = mapped_column(String(200))
    vendor: Mapped[str | None] = mapped_column(String(100))
    color_hex: Mapped[str | None] = mapped_column(String(9))
    spool_id: Mapped[int | None]
    diameter: Mapped[float | None]
    density: Mapped[float | None]
    cost_per_kg: Mapped[float | None]
    estimated_mm: Mapped[float | None]
    estimated_g: Mapped[float | None]
    used_mm: Mapped[float | None]
    used_g: Mapped[float | None]
    spool: Mapped[dict[str, Any] | None]

    job: Mapped[Job] = relationship(back_populates="filaments")

    @property
    def cost(self) -> float | None:
        grams = self.used_g if self.used_g is not None else self.estimated_g
        if grams is None or self.cost_per_kg is None:
            return None
        return round(grams * self.cost_per_kg / 1000.0, 2)


class Attachment(Base):
    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id"))
    kind: Mapped[str] = mapped_column(String(30))  # timelapse | timelapse_preview | snapshot | photo | other
    name: Mapped[str] = mapped_column(String(500))
    remote_path: Mapped[str | None] = mapped_column(String(1000))
    created_at: Mapped[float] = mapped_column(default=now)

    job: Mapped[Job] = relationship(back_populates="attachments")
    file: Mapped[StoredFile] = relationship()


class RemoteFileCache(Base):
    """Remembers which blob a printer file (path + size + mtime) maps to, to avoid re-downloads."""

    __tablename__ = "remote_files"

    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), primary_key=True)
    path: Mapped[str] = mapped_column(String(1000), primary_key=True)
    size: Mapped[int] = mapped_column(primary_key=True)
    modified: Mapped[float] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id"))


class InboxEntry(Base):
    __tablename__ = "inbox_entries"

    path: Mapped[str] = mapped_column(String(1000), primary_key=True)
    size: Mapped[int]
    mtime: Mapped[float]
    file_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"))
    model_file_id: Mapped[int | None] = mapped_column(ForeignKey("model_files.id", ondelete="SET NULL"))


class DeletedJob(Base):
    """A print you deleted: history sync and Moonraker events must not bring it back."""

    __tablename__ = "deleted_jobs"

    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), primary_key=True)
    remote_uid: Mapped[str] = mapped_column(String(100), primary_key=True)
    filename: Mapped[str | None] = mapped_column(String(500))
    deleted_at: Mapped[float] = mapped_column(default=now)


class Suggestion(Base):
    """Where auto-organize thinks a model belongs (one row per model)."""

    __tablename__ = "suggestions"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), unique=True)
    source: Mapped[str] = mapped_column(String(10))  # rule | learned | claude | none
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"))
    new_folder: Mapped[dict[str, Any] | None]  # {"name", "parent_id"}: a folder Claude proposes
    tags: Mapped[list[str]] = mapped_column(default=list)
    confidence: Mapped[float] = mapped_column(default=0.0)
    reason: Mapped[str | None] = mapped_column(Text)
    similar: Mapped[list[Any] | None] = mapped_column(default=list)  # [{"project_id", "name", "same"}]
    # pending: waiting for you | applied: filed automatically | accepted | dismissed | none: no idea
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    applied_category_id: Mapped[int | None]  # where auto-filing put it (to tell if you moved it since)
    claude_at: Mapped[float | None]  # when Claude last looked at it (never sent twice automatically)
    created_at: Mapped[float] = mapped_column(default=now)
    decided_at: Mapped[float | None]


class ImageHash(Base):
    """Perceptual hash of a stored image (blobs never change, so it's computed once)."""

    __tablename__ = "image_hashes"

    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"), primary_key=True)
    dhash: Mapped[int | None]  # 64-bit difference hash, stored signed; None = too plain to compare


class NotDuplicate(Base):
    """Two models you said are different, so they're never offered as duplicates again."""

    __tablename__ = "not_duplicates"

    a: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    b: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[float] = mapped_column(default=now)


class KeyValue(Base):
    __tablename__ = "kv"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


# Columns that reference blobs; used by garbage collection.
FILE_REFERENCES: list[tuple[type[Base], str]] = [
    (Job, "gcode_file_id"),
    (Job, "thumbnail_file_id"),
    (Attachment, "file_id"),
    (ModelFile, "file_id"),
    (ModelFile, "thumbnail_file_id"),
    (ModelFile, "preview_file_id"),
    (RemoteFileCache, "file_id"),
    (InboxEntry, "file_id"),
]
