from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(f"LAYERLOG_{name}")
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    try:
        return float(raw) if raw is not None else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    inbox_dir: Path | None
    inbox_scan_interval: float
    static_dir: Path | None
    auth_username: str | None
    auth_password: str | None
    timelapse_wait_minutes: float
    log_level: str
    auto_projects: bool = True

    @property
    def db_path(self) -> Path:
        return self.data_dir / "layerlog.db"

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def auth_enabled(self) -> bool:
        return bool(self.auth_username and self.auth_password)


def load_settings() -> Settings:
    data_dir = Path(_env("DATA_DIR", "./data")).resolve()  # type: ignore[arg-type]
    inbox = _env("INBOX_DIR")
    static = _env("STATIC_DIR")
    return Settings(
        data_dir=data_dir,
        inbox_dir=Path(inbox).resolve() if inbox else None,
        inbox_scan_interval=_env_float("INBOX_SCAN_INTERVAL", 30.0),
        static_dir=Path(static).resolve() if static else None,
        auth_username=_env("USERNAME"),
        auth_password=_env("PASSWORD"),
        timelapse_wait_minutes=_env_float("TIMELAPSE_WAIT_MINUTES", 30.0),
        log_level=(_env("LOG_LEVEL", "INFO") or "INFO").upper(),
        auto_projects=(_env("AUTO_PROJECTS", "true") or "true").lower() not in ("0", "false", "no", "off"),
    )
