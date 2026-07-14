"""SQLite scorecard repository (R-DATA-1/2/3).

Append-only rows, forward-only migrations on open, and safe operational pragmas
(foreign keys on, a busy timeout, WAL). All CV data stays on disk (INV-1).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from ghirbal.adapters.outbound.persistence.migrations import SCHEMA_VERSION, apply_migrations
from ghirbal.adapters.outbound.persistence.serde import scorecard_from_dict, scorecard_to_dict
from ghirbal.domain.scorecard import Scorecard

_INSERT = (
    "INSERT INTO scorecards "
    "(id, cv_id, created_at, schema_version, needs_review, coverage_percent, payload_json) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)


class SqliteScorecardRepository:
    def __init__(self, db_path: Path) -> None:
        self._conn = sqlite3.connect(db_path)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA journal_mode = WAL")
        apply_migrations(self._conn)

    def save(self, scorecard: Scorecard) -> str:
        scorecard_id = uuid.uuid4().hex
        created_at = datetime.now(tz=UTC).isoformat()
        payload = json.dumps(scorecard_to_dict(scorecard))
        self._conn.execute(
            _INSERT,
            (
                scorecard_id,
                scorecard.cv_id,
                created_at,
                SCHEMA_VERSION,
                int(scorecard.needs_review),
                scorecard.coverage.percent,
                payload,
            ),
        )
        self._conn.commit()
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        row = self._conn.execute(
            "SELECT payload_json FROM scorecards WHERE id = ?", (scorecard_id,)
        ).fetchone()
        if row is None:
            return None
        return scorecard_from_dict(cast(dict[str, Any], json.loads(row[0])))

    def close(self) -> None:
        self._conn.close()
