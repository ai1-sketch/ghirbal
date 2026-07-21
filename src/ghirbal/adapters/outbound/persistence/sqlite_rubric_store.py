"""SQLite rubric store — server-side approval state (ADR-0016, R-DATA-1/3).

A sibling of the scorecard repo: the same shared-connection style
(``check_same_thread=False`` + a serializing lock) and the same forward-only migrations. A rubric
is keyed by its content-hash version; saving is idempotent (re-assembling identical content keeps
its approval, so a re-run needs no re-approval — the ADR-0016 zero-touch re-run).
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

from ghirbal.adapters.outbound.persistence.connection import LOCAL_OWNER, open_connection
from ghirbal.adapters.outbound.persistence.rubric_serde import (
    requirements_to_dict,
    rubric_from_stored,
)
from ghirbal.domain.errors import RubricNotFound
from ghirbal.domain.rubric import Rubric


class SqliteRubricStore:
    def __init__(self, db_path: Path, *, owner_key: str = LOCAL_OWNER) -> None:
        self._lock = threading.Lock()
        self._conn = open_connection(db_path)
        self._owner = owner_key

    def save(self, rubric: Rubric) -> str:
        created_at = datetime.now(tz=UTC).isoformat()
        payload = json.dumps(requirements_to_dict(rubric))
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO rubrics "
                "(version, approved, created_at, payload_json, jd_context, injection_suspected, "
                "owner_key) VALUES (?, 0, ?, ?, ?, ?, ?)",
                (
                    rubric.version,
                    created_at,
                    payload,
                    rubric.jd_context,
                    int(rubric.injection_suspected),
                    self._owner,
                ),
            )
            self._conn.commit()
        return rubric.version

    def get(self, version: str) -> Rubric | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT approved, payload_json, jd_context FROM rubrics "
                "WHERE version = ? AND owner_key = ?",
                (version, self._owner),
            ).fetchone()
        if row is None:
            return None
        # injection_suspected is intentionally NOT read here — rubric_from_stored derives it from
        # the hash-bound jd_context, so a tampered column can't silently drop the review trigger.
        return rubric_from_stored(version, bool(row[0]), str(row[1]), str(row[2]))

    def approve(self, version: str) -> None:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE rubrics SET approved = 1 WHERE version = ? AND owner_key = ?",
                (version, self._owner),
            )
            self._conn.commit()
        if cursor.rowcount == 0:
            raise RubricNotFound(version)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
