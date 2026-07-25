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

from ghirbal.adapters.outbound.persistence.connection import LOCAL_OWNER, open_connection
from ghirbal.adapters.outbound.persistence.serde import (
    SERDE_SCHEMA_VERSION,
    scorecard_from_json,
    scorecard_to_dict,
)
from ghirbal.domain.errors import CorruptScorecard, PersistenceError
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import ScorecardId

_INSERT = (
    "INSERT INTO scorecards "
    "(id, cv_id, created_at, schema_version, needs_review, coverage_percent, payload_json, "
    "owner_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
# Owner-scoped like get: a session can only erase what it owns (R-ARCH-12), so a shared store stays
# isolated. rowcount>0 tells the caller a row actually existed (True) vs. nothing to delete (False).
_DELETE = "DELETE FROM scorecards WHERE id = ? AND owner_key = ?"


class SqliteScorecardRepository:
    def __init__(self, db_path: Path, *, owner_key: str = LOCAL_OWNER) -> None:
        self._lock = threading.Lock()
        self._conn = open_connection(db_path)
        self._owner = owner_key

    def save(self, scorecard: Scorecard) -> ScorecardId:
        scorecard_id = ScorecardId(uuid.uuid4().hex)  # a fresh row id is born here (str -> id)
        created_at = datetime.now(tz=UTC).isoformat()
        payload = json.dumps(scorecard_to_dict(scorecard))
        with self._lock:
            try:
                # commit-or-rollback: a failed write never leaves an open transaction (R-DATA-3),
                # matching the sibling SqliteRubricStore.save.
                with self._conn:
                    self._conn.execute(
                        _INSERT,
                        (
                            scorecard_id,
                            scorecard.cv_id,
                            created_at,
                            # payload schema version, not the DB migration count
                            int(SERDE_SCHEMA_VERSION),
                            int(scorecard.needs_review),
                            scorecard.coverage.percent,
                            payload,
                            self._owner,
                        ),
                    )
            except sqlite3.Error as exc:
                # R-ARCH-2: the port never leaks a library exception — same typed category the
                # sibling store maps to.
                raise PersistenceError("scorecard could not be stored") from exc
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT schema_version, payload_json FROM scorecards "
                    "WHERE id = ? AND owner_key = ?",
                    (scorecard_id, self._owner),
                ).fetchone()
            except sqlite3.Error as exc:
                # R-ARCH-2: a storage fault on read is a typed PersistenceError, never a raw leak.
                raise PersistenceError("scorecard could not be read") from exc
        if row is None:
            return None
        schema_version, payload_json = row[0], row[1]
        # The version column exists to GATE payload semantics; the old code selected only the
        # payload and read it under v1 rules regardless. A future/tampered version must fail closed
        # to a typed corruption, not be silently misinterpreted (R-DATA-2, R-ARCH-9, INV-9).
        if schema_version != int(SERDE_SCHEMA_VERSION):
            raise CorruptScorecard(f"unsupported scorecard schema_version {schema_version!r}")
        return scorecard_from_json(payload_json)

    def delete(self, scorecard_id: str) -> bool:
        # Real PII erasure (F004/F037, R-PII-1): the row's payload holds the evidence quotes lifted
        # from the CV, so this physically removes them. commit-or-rollback like save — a failed
        # delete never leaves an open write transaction (R-DATA-3). rowcount>0 iff a row existed.
        with self._lock:
            try:
                with self._conn:
                    cursor = self._conn.execute(_DELETE, (scorecard_id, self._owner))
            except sqlite3.Error as exc:
                # R-ARCH-2: the port never leaks a library exception — same typed category as save.
                raise PersistenceError("scorecard could not be deleted") from exc
        return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()
