"""The database as the FILE SET it actually is — ONE value that owns the whole artifact set.

A SQLite database in WAL mode is never one file: ``ghirbal.db``, ``ghirbal.db-wal`` and
``ghirbal.db-shm`` are ONE database (that is why ``RECOVERY_GUIDANCE`` names all three), and this
adapter writes a fourth kind of artifact of its own — the ``.pre-vN.bak`` rollback copy an upgrade
takes. Every operation that MEASURES, COPIES, VERIFIES, NAMES or ERASES the database nevertheless
addressed a single ``Path`` (audit C17): "is this a fresh database?" stat()ed the main file, the
headroom gate measured the main file, and nothing in the package could enumerate the backups it had
itself written. Each of those was fixed as its own instance, and the class stayed open because the
NEXT operation would take a ``Path`` too.

This value is the closure, not a seventh patch: an operation that needs the database takes a
``Database``, so the set is available BY CONSTRUCTION rather than by remembering. What makes that
stick is mechanical — ``tests/contract/test_database_file_set.py`` enumerates every function in this
package and fails CI when a new one takes a bare ``db_path: Path`` outside the declared boundary.

Pure path arithmetic and ``stat``: no connection, no schema, no I/O beyond the directory listing
(R-CODE-6, one job).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

_WAL_SUFFIX = "-wal"
_SHM_SUFFIX = "-shm"
_BACKUP_INFIX = ".pre-v"
_BACKUP_SUFFIX = ".bak"


@dataclass(frozen=True, slots=True)
class Database:
    """Every file that IS, or is a copy of, one Ghirbal database."""

    main: Path

    @property
    def folder(self) -> Path:
        return self.main.parent

    @property
    def wal(self) -> Path:
        # SQLite derives the siblings by appending to the FULL file name (suffix included), so
        # ``with_suffix`` would name a different database entirely for ghirbal.db -> ghirbal-wal.
        return self.main.with_name(self.main.name + _WAL_SUFFIX)

    @property
    def shm(self) -> Path:
        return self.main.with_name(self.main.name + _SHM_SUFFIX)

    def members(self) -> tuple[Path, ...]:
        """The three files that are ONE database — the set every read/write actually spans."""
        return (self.main, self.wal, self.shm)

    def backups(self) -> tuple[Path, ...]:
        """Every rollback artifact written beside this database, oldest name first.

        Nothing in the package could list these before, which is why a stale one could be mistaken
        for this database's own (audit C17) and why an erasure could not say what it had failed to
        reach (audit C08). Matched by NAME, not by ``glob``: a data directory whose name contains a
        glob metacharacter (``[``) silently matched nothing.
        """
        prefix = self.main.name + _BACKUP_INFIX
        if not self.folder.is_dir():
            return ()
        return tuple(
            sorted(
                path
                for path in self.folder.iterdir()
                if path.name.startswith(prefix) and path.name.endswith(_BACKUP_SUFFIX)
            )
        )

    def artifacts(self) -> tuple[Path, ...]:
        """Everything on disk that holds this database's bytes — members AND rollback copies.

        This is the set an erasure claim is measured against (R-PII-1): a scrub that reaches the
        members but not the copies has erased less than it says.
        """
        return self.members() + self.backups()

    def backup_for(self, version: int, attempt: int = 0) -> Path:
        """The name a pre-v``version`` rollback copy takes; ``attempt`` disambiguates a used one."""
        stem = f"{self.main.name}{_BACKUP_INFIX}{version}"
        tail = "" if attempt == 0 else f".{attempt}"
        return self.main.with_name(f"{stem}{tail}{_BACKUP_SUFFIX}")

    def is_fresh(self) -> bool:
        """Nothing of ours on disk yet — asked of the SET, not of the main file (audit C17).

        ``sqlite3.connect`` creates a 0-byte main file, so "size 0 means fresh, skip the preflight"
        was right for the file and wrong for the database: a main file restored from an archive over
        a live ``-wal`` is 0 bytes with megabytes of scorecards beside it, and it took the fresh-DB
        branch — no integrity check, no backup, no refusal (INV-4).
        """
        return all(_size(member) == 0 for member in self.members())

    def has_orphaned_wal(self) -> bool:
        """A -wal with content beside an EMPTY main file: the set cannot be reassembled.

        The frames are addressed to a main file that is no longer there, so the scorecards they hold
        are unreachable AND about to be discarded. Serving that as "a fresh empty database" is the
        silent data loss the recovery guidance exists to prevent (R-DATA-1, INV-4).
        """
        return _size(self.main) == 0 and _size(self.wal) > 0


def _size(path: Path) -> int:
    # FileNotFoundError ONLY: an absent member is genuinely 0 bytes, while a permission or I/O
    # failure must keep travelling to the preflight's typed OSError handler rather than be laundered
    # into "empty, therefore fresh" (INV-4 — no silent fallback).
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0
