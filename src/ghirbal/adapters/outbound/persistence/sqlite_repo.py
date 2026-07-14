"""SQLite scorecard repository (R-DATA-1/2/3).

Append-only rows, forward-only migrations on open, and safe operational pragmas
(foreign keys on, a busy timeout, WAL). All CV data stays on disk (INV-1).

The connection is shared across the web server's worker threads
(``check_same_thread=False``) and access is serialized with a lock — one writer
at a time (R-DATA-3), which suits a single-user local tool.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from ghirbal.adapters.outbound.persistence.migrations import apply_migrations
from ghirbal.adapters.outbound.persistence.serde import (
    SERDE_SCHEMA_VERSION,
    scorecard_from_dict,
    scorecard_to_dict,
)
from ghirbal.domain.scorecard import Scorecard

_INSERT = (
    "INSERT INTO scorecards "
    "(id, cv_id, created_at, schema_version, needs_review, coverage_percent, payload_json) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)


class SqliteScorecardRepository:
    def __init__(self, db_path: Path) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA journal_mode = WAL")
        apply_migrations(self._conn)

    def save(self, scorecard: Scorecard) -> str:
        scorecard_id = uuid.uuid4().hex
        created_at = datetime.now(tz=UTC).isoformat()
        payload = json.dumps(scorecard_to_dict(scorecard))
        with self._lock:
            self._conn.execute(
                _INSERT,
                (
                    scorecard_id,
                    scorecard.cv_id,
                    created_at,
                    int(SERDE_SCHEMA_VERSION),  # payload schema version, not the DB migration count
                    int(scorecard.needs_review),
                    scorecard.coverage.percent,
                    payload,
                ),
            )
            self._conn.commit()
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM scorecards WHERE id = ?", (scorecard_id,)
            ).fetchone()
        if row is None:
            return None
        return scorecard_from_dict(cast(dict[str, Any], json.loads(row[0])))

    def close(self) -> None:
        with self._lock:
            self._conn.close()
