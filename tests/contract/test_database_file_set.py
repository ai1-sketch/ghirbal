"""The database is a FILE SET, and every operation must address the set (audit C17).

Six separate bugs had one shape: an operation took a ``db_path: Path`` and could therefore only ever
measure, verify, copy or name ONE member of a set of four. Fixing them one at a time left the class
open, because the seventh operation would take a ``Path`` too. Two tests below close it rather than
its instances:

* ``test_no_persistence_function_addresses_the_database_as_a_bare_path`` enumerates every function
  in the package and fails on a NEW ``Path`` parameter — the day it is written, in CI.
* ``test_every_file_set_operation_answers_the_same_...`` is the property, enumerated over the
  operations rather than asserted on one of them: a checkpointed database and an un-checkpointed one
  hold the SAME database, so every operation must answer identically. Under the old code one cell
  disagreed (the headroom gate), and that cell was the reported bug.
"""

from __future__ import annotations

import inspect
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

import pytest

from ghirbal.adapters.outbound.persistence import connection as C
from ghirbal.adapters.outbound.persistence import database as D
from ghirbal.adapters.outbound.persistence import (
    memory,
    migrations,
    rubric_serde,
    serde,
    sqlite_repo,
    sqlite_rubric_store,
)
from ghirbal.adapters.outbound.persistence.connection import MigrationError, open_connection
from ghirbal.adapters.outbound.persistence.database import Database

# The ONLY places a bare filesystem path may appear in this package, each with the reason it is not
# an instance of the class. The test asserts this set EXACTLY — an entry that stops being needed
# fails just as loudly as one that is missing — so a new Path parameter cannot arrive unreviewed.
_DECLARED_PATH_BOUNDARY = {
    # The two composition seams: a bare path arrives from settings and becomes the file set here.
    "sqlite_repo.SqliteScorecardRepository.__init__",
    "sqlite_rubric_store.SqliteRubricStore.__init__",
    # database.py IS the path arithmetic — the module the class was closed into.
    "database.Database.__init__",
    "database.Database.folder",
    "database.Database.wal",
    "database.Database.shm",
    "database.Database.members",
    "database.Database.backups",
    "database.Database.artifacts",
    "database.Database.backup_for",
    "database._size",
    # A rollback copy is a single file opened READ-ONLY, so it never grows a -wal of its own; it is
    # one file by construction rather than by oversight. ``_claim_backup_path`` takes the Database
    # and RETURNS one such name, which is the direction the closure wants.
    "connection._is_a_copy_of",
    "connection._claim_backup_path",
}
_MODULES = {
    "connection": C,
    "database": D,
    "memory": memory,
    "migrations": migrations,
    "rubric_serde": rubric_serde,
    "serde": serde,
    "sqlite_repo": sqlite_repo,
    "sqlite_rubric_store": sqlite_rubric_store,
}


def _functions() -> list[tuple[str, Any]]:
    """Every function and method the package defines, as ``module.qualname`` pairs."""
    found: list[tuple[str, Any]] = []
    for module_name, module in _MODULES.items():
        for name, member in vars(module).items():
            if getattr(member, "__module__", None) != module.__name__:
                continue
            if inspect.isfunction(member):
                found.append((f"{module_name}.{name}", member))
            elif inspect.isclass(member):
                found.extend(_class_functions(module_name, name, member))
    return found


def _class_functions(module_name: str, class_name: str, klass: type) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for name, member in vars(klass).items():
        target = member.fget if isinstance(member, property) else member
        if inspect.isfunction(target):
            out.append((f"{module_name}.{class_name}.{name}", target))
    return out


def _takes_or_returns_a_path(function: Any) -> bool:
    # Annotations are strings under `from __future__ import annotations`, so this reads the SPELLING
    # — which is what a reviewer reads too, and what a new function will be written with.
    signature = inspect.signature(function)
    annotations = [str(p.annotation) for p in signature.parameters.values()]
    annotations.append(str(signature.return_annotation))
    return any("Path" in annotation for annotation in annotations)


def test_no_persistence_function_addresses_the_database_as_a_bare_path() -> None:
    # THE class gate (audit C17). ghirbal.db, its -wal, its -shm and its .pre-vN.bak copies are one
    # database; a function handed one of them can only ever answer for that one. Every operation
    # therefore takes the ``Database`` value, and the exceptions are enumerated above rather than
    # discovered later by an auditor.
    offenders = {name for name, function in _functions() if _takes_or_returns_a_path(function)}
    assert offenders == _DECLARED_PATH_BOUNDARY, (
        "a persistence function gained or lost a bare filesystem path: "
        f"unexpected={sorted(offenders - _DECLARED_PATH_BOUNDARY)} "
        f"stale={sorted(_DECLARED_PATH_BOUNDARY - offenders)}"
    )


def _fill(database: Database, rows: int) -> sqlite3.Connection:
    """Store ``rows`` scorecards and RETURN the connection, deliberately still open.

    Closing the last connection checkpoints and unlinks the -wal, which is exactly the state under
    test — so the caller holds this handle for as long as it needs a three-file database.
    """
    conn = open_connection(database)
    for index in range(rows):
        conn.execute(
            "INSERT INTO scorecards VALUES (?, ?, 'now', 1, 0, 50.0, ?, 'local')",
            (f"id{index}", f"cv{index}", '{"payload": "' + "y" * 400 + '"}'),
        )
    conn.commit()
    return conn


@pytest.fixture
def one_database_two_ways(tmp_path: Path) -> Iterator[tuple[Database, Database]]:
    """The same database twice: all its bytes in the main file, and all of them in the -wal.

    Byte-for-byte different on disk, logically identical — which is the whole point. The pair is
    built through the real open path, then one member is checkpointed.
    """
    checkpointed = Database(tmp_path / "checkpointed.db")
    in_the_wal = Database(tmp_path / "in-the-wal.db")
    holders = [_fill(database, 120) for database in (checkpointed, in_the_wal)]
    holders[0].execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert checkpointed.wal.stat().st_size == 0 < in_the_wal.wal.stat().st_size
    assert checkpointed.main.stat().st_size > in_the_wal.main.stat().st_size
    yield checkpointed, in_the_wal
    for holder in holders:
        holder.close()


def _headroom(conn: sqlite3.Connection, database: Database, free: int) -> str:
    real = shutil.disk_usage(database.folder)
    original = shutil.disk_usage
    shutil.disk_usage = lambda _p: real._replace(free=free)  # type: ignore[assignment]
    try:
        C._check_backup_headroom(conn, database)
        return "accepted"
    except MigrationError:
        return "refused"
    finally:
        shutil.disk_usage = original  # type: ignore[assignment]


def _backup_row_count(conn: sqlite3.Connection, database: Database) -> int:
    copy_path = database.backup_for(999)
    with closing(sqlite3.connect(copy_path)) as destination:
        conn.backup(destination)
    with closing(sqlite3.connect(copy_path)) as reader:
        return int(reader.execute("SELECT COUNT(*) FROM scorecards").fetchone()[0])


def _clean_stop_leaves(conn: sqlite3.Connection, database: Database) -> int:
    C.close_connection(conn)
    return database.wal.stat().st_size if database.wal.exists() else 0


# Every operation in this adapter that MEASURES, VERIFIES, COPIES, NAMES or CLOSES the database.
# Adding one here is how a future operation joins the property instead of becoming instance N+1.
_FILE_SET_OPERATIONS: dict[str, Callable[[sqlite3.Connection, Database], object]] = {
    "fresh-database detection": lambda conn, db: db.is_fresh(),
    "orphaned-wal detection": lambda conn, db: db.has_orphaned_wal(),
    "logical size": lambda conn, db: C._logical_size(conn),
    "integrity": lambda conn, db: conn.execute("PRAGMA quick_check(1)").fetchall(),
    "row count served": lambda conn, db: conn.execute("SELECT COUNT(*) FROM scorecards").fetchone(),
    "backup contents": _backup_row_count,
    # Free space set to exactly what the LOGICAL database needs: the disk is the same, so the answer
    # must be the same. Measuring the main file instead makes the un-checkpointed database look 30x
    # smaller and this cell disagree — that disagreement WAS the reported bug (R285).
    "headroom, disk exactly big enough": lambda conn, db: _headroom(
        conn, db, C._logical_size(conn) * C._UPGRADE_SIZE_FACTOR + C._BACKUP_MARGIN_BYTES
    ),
    "headroom, disk one byte short": lambda conn, db: _headroom(
        conn, db, C._logical_size(conn) * C._UPGRADE_SIZE_FACTOR + C._BACKUP_MARGIN_BYTES - 1
    ),
    "clean stop": _clean_stop_leaves,
}


@pytest.mark.parametrize("operation", sorted(_FILE_SET_OPERATIONS))
def test_every_file_set_operation_answers_the_same_checkpointed_or_not(
    one_database_two_ways: tuple[Database, Database], operation: str
) -> None:
    # THE property, enumerated over the operations instead of asserted on the one that was reported:
    # a checkpointed database and an un-checkpointed one ARE the same database, so no operation may
    # tell them apart. `clean stop` closes the loop — after close_connection the two are also the
    # same ON DISK, which is what makes "move the .db aside" survivable at rest (audit C17/C08).
    answers: list[object] = []
    for database in one_database_two_ways:
        conn = open_connection(database)
        try:
            answers.append(_FILE_SET_OPERATIONS[operation](conn, database))
        finally:
            with suppress(sqlite3.Error):  # 'clean stop' already closed it; a second close is fine
                conn.close()
    assert answers[0] == answers[1], f"{operation} told the two apart: {answers}"


def test_the_database_value_names_every_artifact_the_package_writes(tmp_path: Path) -> None:
    # The set is only closed if it is COMPLETE: an artifact this adapter writes but cannot name is
    # an artifact no erasure, backup or recovery message can account for (audit C08). Drive a real
    # upgrade — the one path that writes a fourth kind of file — and require the value to name every
    # byte on disk. A future artifact (a temp copy, an export) fails here until it joins the set.
    database = Database(tmp_path / "named.db")
    _freeze_before_latest(database.main)
    conn = open_connection(database)
    conn.execute("INSERT INTO scorecards VALUES ('i', 'c', 'now', 1, 0, 50.0, '{}', 'local')")
    conn.commit()
    C.close_connection(conn)

    on_disk = {path.name for path in tmp_path.iterdir()}
    named = {path.name for path in database.artifacts()}
    assert on_disk and on_disk <= named, f"unnamed artifacts: {sorted(on_disk - named)}"


def _freeze_before_latest(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    for migration in migrations._MIGRATIONS[:-1]:
        conn.executescript(migration)
    conn.execute(
        "CREATE TABLE schema_meta (id INTEGER PRIMARY KEY CHECK (id = 0),"
        " version INTEGER NOT NULL, checksums TEXT NOT NULL DEFAULT '')"
    )
    checksums = "\n".join(migrations._checksum(m) for m in migrations._MIGRATIONS[:-1])
    conn.execute(
        "INSERT INTO schema_meta (id, version, checksums) VALUES (0, ?, ?)",
        (migrations.SCHEMA_VERSION - 1, checksums),
    )
    conn.commit()
    conn.close()


def test_a_main_file_restored_over_a_live_wal_is_refused_not_served_as_fresh(
    tmp_path: Path,
) -> None:
    # "size 0 means fresh" was right about the FILE and wrong about the database: an operator who
    # restores ghirbal.db alone (the mistake RECOVERY_GUIDANCE exists to prevent) leaves a 0-byte
    # main file beside megabytes of scorecards in the -wal — and that took the fresh-database
    # branch, with no integrity check, no backup and no refusal, discarding the lot (INV-4).
    database = Database(tmp_path / "restored.db")
    holder = _fill(database, 40)
    live_frames = database.wal.read_bytes()
    assert live_frames
    holder.close()
    # The restore itself: ghirbal.db replaced from an archive, its siblings left where they were.
    database.main.write_bytes(b"")
    database.wal.write_bytes(live_frames)

    with pytest.raises(MigrationError, match="'-wal' sibling still holds data"):
        open_connection(database)


def test_a_clean_stop_leaves_the_database_as_one_file(tmp_path: Path) -> None:
    # The other half of the same closure: if a clean stop truncates the WAL, then a database at rest
    # IS one file, so restoring/copying the .db alone can no longer discard anything — and a
    # deferred erasure cannot outlive the session (audit C08).
    database = Database(tmp_path / "resting.db")
    conn = open_connection(database)
    conn.execute("INSERT INTO scorecards VALUES ('i', 'c', 'now', 1, 0, 50.0, '{}', 'local')")
    conn.commit()
    assert database.wal.stat().st_size > 0  # mid-session the set is genuinely three files

    C.close_connection(conn)

    assert not database.wal.exists() or database.wal.stat().st_size == 0
    assert sqlite3.connect(database.main).execute("SELECT COUNT(*) FROM scorecards").fetchone() == (
        1,
    )
