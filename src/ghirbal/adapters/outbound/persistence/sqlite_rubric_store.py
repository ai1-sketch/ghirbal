"""SQLite rubric store — server-side approval state (ADR-0016, R-DATA-1/3).

A sibling of the scorecard repo: the same shared-connection style
(``check_same_thread=False`` + a serializing lock) and the same forward-only migrations. A rubric
is keyed by its content-hash version; saving is idempotent (re-assembling identical content keeps
its approval, so a re-run needs no re-approval — the ADR-0016 zero-touch re-run).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from ghirbal.adapters.outbound.persistence.migrations import apply_migrations
from ghirbal.adapters.outbound.persistence.rubric_serde import (
    requirements_to_dict,
    rubric_from_stored,
)
from ghirbal.domain.errors import RubricNotFound
from ghirbal.domain.rubric import Rubric


class SqliteRubricStore:
    def __init__(self, db_path: Path) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA journal_mode = WAL")
        apply_migrations(self._conn)

    def save(self, rubric: Rubric) -> str:
        created_at = datetime.now(tz=UTC).isoformat()
        payload = json.dumps(requirements_to_dict(rubric))
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO rubrics (version, approved, created_at, payload_json) "
                "VALUES (?, 0, ?, ?)",  # OR IGNORE: identical content keeps its prior approval
                (rubric.version, created_at, payload),
            )
            self._conn.commit()
        return rubric.version

    def get(self, version: str) -> Rubric | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT approved, payload_json FROM rubrics WHERE version = ?", (version,)
            ).fetchone()
        if row is None:
            return None
        return rubric_from_stored(version, bool(row[0]), cast(list[Any], json.loads(row[1])))

    def approve(self, version: str) -> None:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE rubrics SET approved = 1 WHERE version = ?", (version,)
            )
            self._conn.commit()
        if cursor.rowcount == 0:
            raise RubricNotFound(version)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
