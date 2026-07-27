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

from ghirbal.adapters.outbound.persistence.connection import (
    LOCAL_OWNER,
    close_connection,
    open_connection,
)
from ghirbal.adapters.outbound.persistence.database import Database
from ghirbal.adapters.outbound.persistence.rubric_serde import (
    requirements_to_dict,
    rubric_from_stored,
)
from ghirbal.domain.errors import CorruptRubric, PersistenceError, RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.value_objects import RubricVersion


class SqliteRubricStore:
    def __init__(self, db_path: Path, *, owner_key: str = LOCAL_OWNER) -> None:
        # The sibling of SqliteScorecardRepository.__init__: the SECOND and last declared place a
        # bare path becomes the file set it names (audit C17).
        self._lock = threading.Lock()
        self._conn = open_connection(Database(db_path))
        self._owner = owner_key

    def save(self, rubric: Rubric) -> RubricVersion:
        created_at = datetime.now(tz=UTC).isoformat()
        payload = json.dumps(requirements_to_dict(rubric))
        with self._lock:
            try:
                with self._conn:
                    self._insert_pending(rubric, created_at, payload)
            except (sqlite3.Error, ValueError) as exc:
                # R-ARCH-2: the port never leaks a library exception. ValueError is in the net
                # because the driver ENCODES bound strings — a jd_context carrying a lone surrogate
                # raised a raw builtins UnicodeEncodeError (a ValueError) straight through a
                # sqlite3-only guard (red-team). The boundary is defined by POSITION, not by one
                # library's exception taxonomy; the sibling scorecard repo catches the same pair.
                raise PersistenceError("rubric could not be stored") from exc
        return rubric.version

    def _insert_pending(self, rubric: Rubric, created_at: str, payload: str) -> None:
        self._conn.execute(
            "INSERT INTO rubrics "
            "(version, approved, created_at, payload_json, jd_context, injection_suspected, "
            "owner_key) VALUES (?, 0, ?, ?, ?, ?, ?) "
            "ON CONFLICT(owner_key, version) DO NOTHING",
            (
                rubric.version,
                created_at,
                payload,
                rubric.jd_context,
                int(rubric.injection_suspected),
                self._owner,
            ),
        )
        row = self._conn.execute(
            "SELECT 1 FROM rubrics WHERE version = ? AND owner_key = ?",
            (rubric.version, self._owner),
        ).fetchone()
        if row is None:
            raise PersistenceError("rubric save postcondition failed")

    def get(self, version: str) -> Rubric | None:
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT approved, payload_json, jd_context FROM rubrics "
                    "WHERE version = ? AND owner_key = ?",
                    (version, self._owner),
                ).fetchone()
            except (sqlite3.Error, ValueError) as exc:
                # R-ARCH-2: a storage fault on read is a typed PersistenceError, never a raw leak.
                raise PersistenceError("rubric could not be read") from exc
        if row is None:
            return None
        # injection_suspected is intentionally NOT read here — rubric_from_stored derives it from
        # the hash-bound jd_context, so a tampered column can't silently drop the review trigger.
        return rubric_from_stored(
            version,
            _stored_approval(row[0]),
            _stored_text(row[1], "payload_json"),
            _stored_text(row[2], "jd_context"),
        )

    def approve(self, version: str) -> None:
        with self._lock:
            try:
                # commit-or-rollback (R-DATA-3), matching save(): a failed UPDATE never leaves an
                # open write transaction holding the write lock against the scorecard connection.
                with self._conn:
                    cursor = self._conn.execute(
                        "UPDATE rubrics SET approved = 1 WHERE version = ? AND owner_key = ?",
                        (version, self._owner),
                    )
            except (sqlite3.Error, ValueError) as exc:
                # R-ARCH-2: the port never leaks a library exception.
                raise PersistenceError("rubric approval could not be stored") from exc
        if cursor.rowcount == 0:
            raise RubricNotFound(version)  # not-found is a domain outcome, not a persistence fault

    def close(self) -> None:
        # Through the shared policy, exactly like the sibling repo: this connection is usually the
        # LAST one open, so it is the one whose checkpoint decides whether the database at rest is
        # one file or three (audit C17), and jd_context — the operator's pasted JD — is in those
        # frames (R-PII-1).
        with self._lock:
            close_connection(self._conn)


def _stored_approval(raw: object) -> bool:
    # bool is an int subclass, but SQLite must return its durable flag as the integer 0 or 1.
    if isinstance(raw, bool) or not isinstance(raw, int) or raw not in (0, 1):
        raise CorruptRubric("stored approved flag must be the integer 0 or 1 (INV-8)")
    return raw == 1


def _stored_text(raw: object, field: str) -> str:
    if not isinstance(raw, str):
        raise CorruptRubric(f"stored rubric {field} must be text")
    return raw
