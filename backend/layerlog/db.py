from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from .models import Base, KeyValue

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2

# Ordered list of (version, [sql statements]) applied to databases older than that version.
MIGRATIONS: list[tuple[int, list[str]]] = [
    (2, [
        "ALTER TABLE jobs ADD COLUMN object_bounds JSON",
        "ALTER TABLE jobs ADD COLUMN revision_key VARCHAR(100)",
        "ALTER TABLE projects ADD COLUMN auto_created BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE projects ADD COLUMN match_keys JSON",
    ]),
]


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(self.engine, "connect")
        def _pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

        self.Session = sessionmaker(self.engine, expire_on_commit=False)

    def session(self) -> Session:
        return self.Session()

    def init(self) -> None:
        Base.metadata.create_all(self.engine)
        with self.session() as s:
            row = s.get(KeyValue, "schema_version")
            if row is None:
                s.add(KeyValue(key="schema_version", value=SCHEMA_VERSION))
                s.commit()
                return
            current = int(row.value)
            for version, statements in MIGRATIONS:
                if version > current:
                    log.info("Applying schema migration %s", version)
                    for stmt in statements:
                        s.connection().exec_driver_sql(stmt)
                    row.value = version
                    s.commit()

    def kv_get(self, key: str, default=None):
        with self.session() as s:
            row = s.execute(select(KeyValue).where(KeyValue.key == key)).scalar_one_or_none()
            return row.value if row else default

    def kv_set(self, key: str, value) -> None:
        with self.session() as s:
            s.merge(KeyValue(key=key, value=value))
            s.commit()
