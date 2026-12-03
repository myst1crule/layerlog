from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from .models import Base, KeyValue

log = logging.getLogger(__name__)
_ADD_COLUMN = re.compile(r"^ALTER TABLE (\w+) ADD COLUMN (\w+)", re.I)


def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}

SCHEMA_VERSION = 7

# Ordered list of (version, [sql statements]) applied to databases older than that version.
MIGRATIONS: list[tuple[int, list[str]]] = [
    (2, [
        "ALTER TABLE jobs ADD COLUMN object_bounds JSON",
        "ALTER TABLE jobs ADD COLUMN revision_key VARCHAR(100)",
        "ALTER TABLE projects ADD COLUMN auto_created BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE projects ADD COLUMN match_keys JSON",
    ]),
    (3, [  # the categories table itself is created by create_all()
        "ALTER TABLE jobs ADD COLUMN category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL",
        "ALTER TABLE projects ADD COLUMN category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_jobs_category_id ON jobs (category_id)",
        "CREATE INDEX IF NOT EXISTS ix_projects_category_id ON projects (category_id)",
    ]),
    (4, [  # parts / job_parts tables come from create_all()
        "ALTER TABLE jobs ADD COLUMN parts_locked BOOLEAN NOT NULL DEFAULT 0",
    ]),
    (5, [  # the slices table comes from create_all()
        "ALTER TABLE jobs ADD COLUMN slice_id INTEGER REFERENCES slices(id) ON DELETE SET NULL",
        "ALTER TABLE jobs ADD COLUMN slice_match VARCHAR(10)",
        "CREATE INDEX IF NOT EXISTS ix_jobs_slice_id ON jobs (slice_id)",
    ]),
    (6, []),  # the deleted_jobs table comes from create_all()
    (7, []),  # suggestions, image_hashes and not_duplicates tables come from create_all()
]


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False, "timeout": 30},
            # SQLite in WAL mode serves many readers at once; a small pool is what runs out first
            # when several slow requests overlap (the default is 5 + 10)
            pool_size=10,
            max_overflow=40,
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
                    conn = s.connection()
                    for stmt in statements:
                        match = _ADD_COLUMN.match(stmt)
                        if match and match.group(2) in _columns(conn, match.group(1)):
                            continue  # already there (e.g. a re-run after an interrupted upgrade)
                        conn.exec_driver_sql(stmt)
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
