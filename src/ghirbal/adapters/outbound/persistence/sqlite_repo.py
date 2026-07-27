"""SQLite scorecard repository (R-DATA-1/2/3).

Rows are immutable once stored and never updated; DELETION is the one mutation exception — real
CV-PII erasure (F004/F037), mirroring the port's own wording. Forward-only migrations on open and
the shared operational pragmas come from ``connection`` (INV-1: all CV data stays on disk).

The connection is shared across the web server's worker threads (``check_same_thread=False``) and
this store's own access is serialized with a lock. Note what that lock is NOT: the rubric store
holds a SECOND connection to the same file, so the real one-writer-at-a-time arbiter is SQLite's
own file lock, not this lock (R-DATA-3).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

from ghirbal.adapters.outbound.persistence.connection import (
    LOCAL_OWNER,
    close_connection,
    open_connection,
)
from ghirbal.adapters.outbound.persistence.database import Database
from ghirbal.adapters.outbound.persistence.serde import (
    SERDE_SCHEMA_VERSION,
    scorecard_reader,
    scorecard_to_dict,
)
from ghirbal.domain.errors import CorruptScorecard, PersistenceError
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import ScorecardId

logger = logging.getLogger(__name__)

_INSERT = (
    "INSERT INTO scorecards "
    "(id, cv_id, created_at, schema_version, needs_review, coverage_percent, payload_json, "
    "owner_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
# Owner-scoped like get: a session can only erase what it owns (R-ARCH-12), so a shared store stays
# isolated. rowcount>0 tells the caller a row actually existed (True) vs. nothing to delete (False).
_DELETE = "DELETE FROM scorecards WHERE id = ? AND owner_key = ?"
_CV_OF = "SELECT cv_id FROM scorecards WHERE id = ? AND owner_key = ?"
# The reader idx_scorecards_cv_id was created for and had never had: how much of this candidate the
# erasure did NOT reach. Owner-scoped like the DELETE it reports on — the port erases within one
# owner, so it may only speak for that owner (R-ARCH-12).
_SIBLINGS_OF = "SELECT COUNT(*) FROM scorecards WHERE cv_id = ? AND owner_key = ?"
# How long the post-delete PII scrub may wait on a lock. Deliberately far below the connection's
# write budget: a contended scrub is already an accepted, reported no-op (see _checkpoint_truncate).
_SCRUB_TIMEOUT_MS = 250


class SqliteScorecardRepository:
    def __init__(self, db_path: Path, *, owner_key: str = LOCAL_OWNER) -> None:
        # One of the two DECLARED places a bare path becomes the file set it names (audit C17).
        # Every operation below addresses ``self._database``, so an erasure or a measurement gets
        # the -wal,
        # the -shm and the rollback copies by construction rather than by remembering.
        self._lock = threading.Lock()
        self._database = Database(db_path)
        self._conn = open_connection(self._database)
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
                            SERDE_SCHEMA_VERSION,
                            int(scorecard.needs_review),
                            scorecard.coverage.percent,
                            payload,
                            self._owner,
                        ),
                    )
            except (sqlite3.Error, ValueError) as exc:
                # R-ARCH-2: the port never leaks a library exception — same typed category the
                # sibling store maps to. ValueError is in the net because the driver ENCODES bound
                # strings: a cv_id carrying a lone surrogate raised a raw UnicodeEncodeError
                # (a ValueError, not a sqlite3.Error) straight through this guard (red-team). The
                # boundary is defined by POSITION, not by one library's exception taxonomy.
                raise PersistenceError("scorecard could not be stored") from exc
        return scorecard_id

    def get(self, scorecard_id: str) -> Scorecard | None:
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT schema_version, payload_json, needs_review, coverage_percent "
                    "FROM scorecards WHERE id = ? AND owner_key = ?",
                    (scorecard_id, self._owner),
                ).fetchone()
            except (sqlite3.Error, ValueError) as exc:
                # R-ARCH-2: a storage fault on read is a typed PersistenceError, never a raw leak.
                raise PersistenceError("scorecard could not be read") from exc
        if row is None:
            return None
        schema_version, payload_json = row[0], row[1]
        # DISPATCH on the stored version, never an equality gate: the column exists to select the
        # rules a payload is read under, and "the number is not mine" was answered with the same
        # word ("corrupt") the product uses for damage — so a row written by a NEWER build, or read
        # after a rollback, was reported to the operator as a destroyed record when it was merely
        # from another era (audit C22, R-DATA-2, R-ARCH-9, INV-4/9).
        card = scorecard_reader(schema_version)(payload_json)
        _check_promoted_columns(card, needs_review=row[2], coverage_percent=row[3])
        return card

    def delete(self, scorecard_id: str) -> bool:
        # Real PII erasure (F004/F037, R-PII-1): the row's payload holds the evidence quotes lifted
        # from the CV, so this physically removes them — the row AND its bytes (see _erase_freed
        # below). commit-or-rollback like save — a failed delete never leaves an open write
        # transaction (R-DATA-3). rowcount>0 iff a row existed.
        with self._lock:
            try:
                # Read the CV this row belongs to BEFORE erasing it: afterwards nothing can say what
                # else on disk holds the same candidate, and an erasure that cannot say what it
                # missed can only claim more than it did (audit C08, INV-4).
                owned = self._conn.execute(_CV_OF, (scorecard_id, self._owner)).fetchone()
                with self._conn:
                    cursor = self._conn.execute(_DELETE, (scorecard_id, self._owner))
                deleted = cursor.rowcount > 0
            except (sqlite3.Error, ValueError) as exc:
                # R-ARCH-2: the port never leaks a library exception — same typed category as save.
                raise PersistenceError("scorecard could not be deleted") from exc
            if deleted:
                # OUTSIDE the net above ON PURPOSE. The erasure is already COMMITTED here, so a
                # fault in the post-commit scrub must never re-label a COMPLETED deletion as a
                # failure: inside the net, an I/O error or a full disk during the checkpoint turned
                # the product's one right-to-erasure action into HTTP 500 "scorecard could not be
                # deleted", and the operator's retry then answered 404 (red-team). _erase_freed
                # reports its own faults instead of raising them (INV-4).
                self._erase_freed()
                self._report_residue(str(owned[0]) if owned else "")
        return deleted

    def _report_residue(self, cv_id: str) -> None:
        """Say what the erasure did NOT reach — the claim may never exceed the bytes (audit C08).

        A DELETE erases ONE row from ONE database. Two kinds of the same candidate's data survive it
        and both used to survive SILENTLY. (1) The OTHER scorecards for that CV: every /analyze run
        stores a new row, the port can only address the one id the operator happens to hold, and
        there is no list-by-candidate endpoint — so the survivors were unreachable AND undeletable
        (audit C08 / R524). (2) The ``.pre-vN.bak`` rollback copies this adapter itself wrote: live,
        queryable databases holding the payload verbatim, which nothing in the product listed, aged
        or removed. Neither can be erased from here — deleting rows this session does not own would
        break the owner seam (R-ARCH-12), and deleting a rollback artifact would destroy the only
        way back from a failed upgrade — so they are REPORTED, which is the honest half the code can
        keep. Counts only ever reach the log: never an id, never a path (R-PII-1).
        """
        siblings = int(self._conn.execute(_SIBLINGS_OF, (cv_id, self._owner)).fetchone()[0])
        if siblings:
            logger.warning("event=erasure_left_sibling_rows count=%d", siblings)
        copies = len(self._database.backups())
        if copies:
            logger.warning("event=erasure_left_rollback_copies count=%d", copies)

    def _erase_freed(self) -> None:
        """Finish the erasure the DELETE only started — best-effort, never silent (R-PII-1, INV-1).

        ``secure_delete`` zero-fills the freed row, but in WAL mode that zeroed page reaches
        ghirbal.db only at a CHECKPOINT: until then the main file still holds the ORIGINAL page —
        evidence quotes and all — and the pre-delete WAL frames hold their own verbatim copy.
        Measured on this build: delete alone left the candidate's quotes recoverable from the raw
        bytes; delete + TRUNCATE checkpoint left zero occurrences in ghirbal.db, its -wal and its
        -shm, both mid-session and after shutdown. The SCOPE of that claim: ``secure_delete`` only
        zeroes pages freed while it is enabled, so this zero-fills every page THIS build frees —
        a page freed by a pre-secure_delete build is reclaimed but not zeroed until a VACUUM, which
        nothing here runs. An upgraded database is therefore not retroactively scrubbed.

        A checkpoint can be BUSY (a reader still holds an older snapshot) or fail outright. Neither
        abandons the scrub: the zeroed pages land at the next checkpoint, and SQLite checkpoints
        again on the last connection close — so both are reported, not silently swallowed (INV-4).
        """
        try:
            busy = self._checkpoint_truncate()
        except (sqlite3.Error, ValueError):
            # The same pair save/delete use, for the same reason: the boundary is defined by
            # POSITION — everything here runs AFTER the commit — not by one library's taxonomy.
            logger.warning("event=erasure_checkpoint_failed")
            return
        if busy:
            logger.warning("event=erasure_checkpoint_deferred")

    def _checkpoint_truncate(self) -> int:
        """Checkpoint on a SHORT lock budget — the scrub's wait is not the write path's (R-DATA-3).

        ``wal_checkpoint(TRUNCATE)`` invokes the busy handler, so on the connection's 5 s WRITE
        budget a single parked read snapshot — an operator with DB Browser open on ghirbal.db, a
        backup tool, the sibling rubric store's own connection — froze the delete, and through this
        store's lock every scorecard READ behind it, for 5.5 s (measured, vs 1.8 ms uncontended) to
        reach the very same deferred outcome it reaches in a quarter second.
        """
        # int() before it is interpolated: a PRAGMA takes no bind parameters, so the only value safe
        # to splice into one is a PROVEN number (INV-9, "parameterized SQL only" — the coercion is
        # what stands in for the missing bind). It is read BEFORE the budget is narrowed, so a
        # non-numeric answer can never latch the short budget onto the connection.
        budget = int(self._conn.execute("PRAGMA busy_timeout").fetchone()[0])
        self._conn.execute(f"PRAGMA busy_timeout = {_SCRUB_TIMEOUT_MS}")
        try:
            return int(self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])
        finally:
            # Read back and restored rather than re-declared, so the write path keeps ITS budget
            # (connection.open_connection owns that number) whatever happened above.
            self._conn.execute(f"PRAGMA busy_timeout = {budget}")

    def close(self) -> None:
        # Through the shared policy, not a bare conn.close(): a clean stop must TRUNCATE the WAL, or
        # a deferred erasure stays deferred on disk forever and the database at rest is still a
        # multi-file set (audit C08/C17). It is also where a raw driver failure on close stops being
        # a leak out of the port (audit C42, R-ARCH-2).
        with self._lock:
            close_connection(self._conn)


def _check_promoted_columns(
    card: Scorecard, *, needs_review: object, coverage_percent: object
) -> None:
    """Cross-check the row's own columns against the payload they were written from (INV-9).

    ``needs_review`` and ``coverage_percent`` are written by save() from the SAME card as the
    payload, so on any honest row the two agree by construction. That makes them a free integrity
    check on the read boundary — and gives the promoted columns their first reader: a payload edited
    on disk (the tamper the whole read boundary exists for) now has to be edited in two places
    consistently, and a writer bug that let the columns and the payload drift can never be served as
    an authoritative scorecard. It does NOT prove authenticity — nothing unkeyed can — it proves the
    row is internally consistent (see also _parse_coverage's verdict bound, INV-2/4/5).
    """
    # Compared without coercion (a stored "0" or 2 is corrupt, not falsey — the same posture the
    # sibling store's _stored_approval takes on its own INV-8 flag).
    if needs_review != int(card.needs_review) or coverage_percent != card.coverage.percent:
        raise CorruptScorecard("stored scorecard columns disagree with its payload")
