"""The port never leaks a library exception — enumerated, not spot-checked (audit C42, R-ARCH-2).

The boundary is defined by POSITION: everything raised inside a port method becomes one of Ghirbal's
typed errors, whatever library raised it and whatever taxonomy that library uses. That rule had been
applied five times as five INSTANCES — a tuple widened here, a branch added there — and each time
the next spelling (a builtins ``ValueError`` from the driver's UTF-8 encode, an ``OSError`` from a
close, a ``sqlite_errorname`` nobody had a branch for) walked straight out of the adapter.

``test_no_fault_escapes_any_port_method_untyped`` is the closure: the MATRIX of every public port
method against every fault shape, so a new method or a new fault has to answer the same question in
CI. The tests after it pin the individual refusal branches that no test could reach before.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence import migrations as M
from ghirbal.adapters.outbound.persistence.connection import MigrationError, open_connection
from ghirbal.adapters.outbound.persistence.database import Database
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.errors import GhirbalError, PersistenceError
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import assemble_rubric
from ghirbal.domain.scorecard import Provenance, Scorecard, ScoredRequirement
from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    CvId,
    RequirementId,
    RubricVersion,
    Verdict,
)


def _card(cv_id: str = "cv1") -> Scorecard:
    return Scorecard(
        cv_id=CvId(cv_id),
        scored=(
            ScoredRequirement(RequirementId("r1"), Verdict.SUPPORTED, (BlockId("B1"),), ("q",)),
        ),
        coverage=Coverage(percent=100.0, assessed=1, unassessable=0, must_have_gap=False),
        provenance=Provenance("fake", "0" * 64, RubricVersion("v1"), "1", "1"),
        needs_review=True,
    )


def _rubric(jd: str = "") -> Rubric:
    return assemble_rubric(must_have_drafts("python"), jd)


def _coded(name: str, code: int, message: str) -> Callable[[], sqlite3.Error]:
    """A driver error carrying a real sqlite error CODE — the axis the adapter classifies on.

    A subclass, because the driver's own ``sqlite_errorname`` is a read-only descriptor; a class
    attribute shadows it, which is exactly what the classification reads.
    """

    def build() -> sqlite3.Error:
        return type(
            "Coded",
            (sqlite3.OperationalError,),
            {"sqlite_errorname": name, "sqlite_errorcode": code},
        )(message)

    return build


# Every fault shape the boundary has ever been surprised by, plus the ones it is documented to
# handle. A new adapter fault belongs here, not in a new one-off test.
_FAULTS: dict[str, Callable[[], BaseException]] = {
    "BUSY": _coded("SQLITE_BUSY", sqlite3.SQLITE_BUSY, "database is locked"),
    "READONLY": _coded(
        "SQLITE_READONLY", sqlite3.SQLITE_READONLY, "attempt to write a readonly database"
    ),
    "FULL": _coded("SQLITE_FULL", sqlite3.SQLITE_FULL, "database or disk is full"),
    "IOERR": lambda: sqlite3.OperationalError("disk I/O error"),
    "not a database": lambda: sqlite3.DatabaseError("file is not a database"),
    # A builtins ValueError, NOT a sqlite3.Error: the driver UTF-8-encodes every bound string, and
    # this walked through a `except sqlite3.Error` guard untouched (red-team).
    "encode failure": lambda: UnicodeEncodeError("utf-8", "cv-\ud800", 3, 4, "surrogates"),
}


class _Faulty:
    """The real connection with one fault waiting on ``execute`` — a driver having a bad day."""

    def __init__(self, conn: sqlite3.Connection, fault: Callable[[], BaseException]) -> None:
        self._conn = conn
        self._fault = fault

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        raise self._fault()

    def __enter__(self) -> _Faulty:
        return self

    def __exit__(self, *exc: object) -> bool:
        self._conn.__exit__(*cast(Any, exc))
        return False


@pytest.fixture
def stores(tmp_path: Path) -> Iterator[tuple[SqliteScorecardRepository, SqliteRubricStore]]:
    repo = SqliteScorecardRepository(tmp_path / "boundary.db")
    store = SqliteRubricStore(tmp_path / "boundary.db")
    yield repo, store
    repo.close()
    store.close()


_PortCall = Callable[[SqliteScorecardRepository, SqliteRubricStore], object]
# Every public method of the two ports this package implements.
_PORT_METHODS: dict[str, _PortCall] = {
    "ScorecardRepository.save": lambda repo, store: repo.save(_card()),
    "ScorecardRepository.get": lambda repo, store: repo.get("an-id"),
    "ScorecardRepository.delete": lambda repo, store: repo.delete("an-id"),
    "RubricStore.save": lambda repo, store: store.save(_rubric()),
    "RubricStore.get": lambda repo, store: store.get("a-version"),
    "RubricStore.approve": lambda repo, store: store.approve("a-version"),
}


@pytest.mark.parametrize("fault", sorted(_FAULTS))
@pytest.mark.parametrize("method", sorted(_PORT_METHODS))
def test_no_fault_escapes_any_port_method_untyped(
    stores: tuple[SqliteScorecardRepository, SqliteRubricStore], method: str, fault: str
) -> None:
    # THE class test. Every cell of (port method x fault shape) must answer with one of Ghirbal's
    # own error types. Five of these cells were fixed one at a time, and the class came back in a
    # new spelling each time because nothing enumerated the boundary itself (R-ARCH-2).
    repo, store = stores
    faulty = cast(sqlite3.Connection, _Faulty(repo._conn, _FAULTS[fault]))
    repo._conn, store._conn = faulty, faulty

    with pytest.raises(GhirbalError) as error:
        _PORT_METHODS[method](repo, store)

    assert isinstance(error.value, PersistenceError | MigrationError)
    assert error.value.__cause__ is not None  # the driver fault stays attached for a maintainer


@pytest.mark.parametrize("field", ["cv_id", "jd_context"])
def test_a_lone_surrogate_in_a_stored_string_crosses_the_port_as_persistence_error(
    tmp_path: Path, field: str
) -> None:
    # The REAL value, not an injected exception: sqlite3 UTF-8-encodes every bound str, and a lone
    # surrogate (legal in a Python str, illegal in UTF-8) raises a builtins UnicodeEncodeError that
    # a sqlite3-only guard never saw. Both stores bind free text the operator or a CV can supply, so
    # both must answer the same way — the scorecard repo had this test and its sibling did not.
    if field == "cv_id":
        repo = SqliteScorecardRepository(tmp_path / "surrogate.db")
        with pytest.raises(PersistenceError):
            repo.save(_card("cv-\ud800"))
        repo.close()
        return
    # `replace` rather than assembly: the domain's content hash encodes the JD, so a lone surrogate
    # cannot survive assemble_rubric — which is exactly why only the STORE can be reached this way,
    # and exactly why the store needs its own guard rather than trusting an upstream one.
    store = SqliteRubricStore(tmp_path / "surrogate.db")
    with pytest.raises(PersistenceError):
        store.save(replace(_rubric(), jd_context="jd-\ud800"))
    store.close()


def test_a_lone_surrogate_on_the_read_path_is_also_typed(tmp_path: Path) -> None:
    # The same rule on get(): a bound parameter is encoded there too, so the read boundary cannot be
    # narrower than the write one (R-ARCH-2).
    store = SqliteRubricStore(tmp_path / "surrogate-read.db")
    with pytest.raises(PersistenceError):
        store.get("version-\ud800")
    store.close()
    repo = SqliteScorecardRepository(tmp_path / "surrogate-read.db")
    with pytest.raises(PersistenceError):
        repo.get("id-\ud800")
    repo.close()


def test_no_path_out_of_open_connection_raises_a_raw_driver_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pragma block and the WAL switch's NON-contention failures had no test at all: deleting the
    # arm that types them left the whole suite green. Any sqlite3 error from anywhere in the open
    # body must come out as the one typed refusal with a next step (R-ARCH-2, INV-4).
    def a_real_failure(conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(C, "_switch_to_wal", a_real_failure)
    with pytest.raises(MigrationError, match="could not open the database"):
        open_connection(Database(tmp_path / "wal-fault.db"))


def test_a_path_the_driver_itself_rejects_is_a_typed_refusal(tmp_path: Path) -> None:
    # sqlite3.connect raises a builtins ValueError — not a sqlite3.Error — on a path carrying an
    # embedded NUL, so it walked out of the one entry point whose whole job is a typed refusal. The
    # guard is POSITION (except Exception), not a longer tuple of driver classes (audit C42).
    with pytest.raises(MigrationError, match="could not open the database"):
        open_connection(Database(tmp_path / "embedded\x00nul.db"))


def _freeze_before_latest(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    for migration in M._MIGRATIONS[:-1]:
        conn.executescript(migration)
    conn.execute(
        "CREATE TABLE schema_meta (id INTEGER PRIMARY KEY CHECK (id = 0),"
        " version INTEGER NOT NULL, checksums TEXT NOT NULL DEFAULT '')"
    )
    checksums = "\n".join(M._checksum(m) for m in M._MIGRATIONS[:-1])
    conn.execute(
        "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, ?)",
        (M.SCHEMA_VERSION - 1, checksums),
    )
    conn.commit()
    conn.close()


def test_a_read_only_file_with_a_pending_upgrade_names_the_read_only_problem(
    tmp_path: Path,
) -> None:
    # connection._check_writable SHADOWS this branch on the normal path — it refuses a read-only
    # database before the apply stage is ever reached — so the apply's own READONLY message could be
    # deleted with the suite green. It is reached whenever apply_migrations is driven directly, and
    # a message that only exists on an unreachable branch is a message that does not exist.
    db_path = tmp_path / "read-only-upgrade.db"
    _freeze_before_latest(db_path)
    os.chmod(db_path, stat.S_IREAD)
    conn = sqlite3.connect(db_path)
    try:
        with pytest.raises(MigrationError, match="read-only"):
            M.apply_migrations(conn)
    finally:
        conn.close()
        os.chmod(db_path, stat.S_IWRITE | stat.S_IREAD)  # or tmp_path cleanup fails on Windows


def test_a_disk_that_fills_during_the_upgrade_says_the_data_is_unchanged(tmp_path: Path) -> None:
    # Inject the CODE, not the condition: filling a real disk is not a test. The operator's next
    # step ("free space and start again") and the reassurance that matters most at that moment ("the
    # upgrade rolled back, so your data is unchanged") both live only in this branch, and nothing
    # reached it. The driver error stays attached for a maintainer (R-CODE-3).
    conn = sqlite3.connect(tmp_path / "full.db")
    faulty = cast(sqlite3.Connection, _Faulty(conn, _FAULTS["FULL"]))
    try:
        with pytest.raises(MigrationError, match="disk filled") as error:
            M.apply_migrations(faulty)
        assert isinstance(error.value.__cause__, sqlite3.OperationalError)
    finally:
        conn.close()


def test_write_lock_contention_is_never_reported_as_a_read_only_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # _check_writable proves the file can record a result by writing user_version back. Contention
    # is NOT read-only — a BUSY there proves some other writer holds the lock, i.e. that the file IS
    # writable — so deleting the BUSY arm turns any concurrent write into a startup refusal telling
    # the operator to fix permissions that were never wrong. Nothing opened under contention.
    database = Database(tmp_path / "contended.db")
    open_connection(database).close()  # already at the current version: nothing else on open writes
    rival = sqlite3.connect(database.main, isolation_level=None)
    rival.execute("BEGIN IMMEDIATE")
    rival.execute("INSERT INTO scorecards VALUES ('x','c','now',1,0,50.0,'{}','local')")
    monkeypatch.setattr(C, "_BUSY_TIMEOUT_MS", 100)  # the real budget is 5 s; same outcome

    conn = open_connection(database)  # must SUCCEED

    conn.close()
    rival.execute("ROLLBACK")
    rival.close()


def test_a_half_written_backup_is_removed_so_the_next_attempt_can_claim_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A backup that fails mid-copy leaves a junk file squatting the claimed name: the next attempt
    # finds a non-empty .bak, believes a rollback artifact exists, and migrates with none. Nothing
    # made conn.backup fail, so the unlink could be deleted with the suite green.
    database = Database(tmp_path / "backup-fault.db")
    _freeze_before_latest(database.main)

    def hand_back_a_dead_handle(conn: sqlite3.Connection) -> Any:
        conn.close()  # release the real destination handle at once, so the unlink below can run
        dead = sqlite3.connect(":memory:")
        dead.close()
        return nullcontext(dead)

    monkeypatch.setattr(C, "closing", hand_back_a_dead_handle)
    with pytest.raises(MigrationError, match="could not create the pre-migration backup"):
        open_connection(database)

    assert not database.backups(), "a failed backup left a file squatting the claimed name"
