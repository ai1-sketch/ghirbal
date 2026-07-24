"""Application.close() really releases what build_application constructed (R-ARCH-3).

Only bootstrap knows the concrete adapters, so only it can close them — close() is deliberately
NOT on the ports, and the fakes carry no lifecycle. This proves the shutdown path is real: after
close(), the sqlite connections are genuinely closed — a store call on a closed connection raises
``sqlite3.ProgrammingError`` internally, which the port correctly wraps as a typed
``PersistenceError`` (never leaking the library exception, R-ARCH-2), not merely dereferenced.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.bootstrap.composition import build_application
from ghirbal.bootstrap.settings import Settings
from ghirbal.domain.errors import PersistenceError


def test_close_really_closes_both_sqlite_stores(tmp_path: Path) -> None:
    # No inference_url -> the fake backend, which holds no resources: the closables are exactly
    # the two stores, in construction order (repo first — serialized opens, migration safety).
    application = build_application(Settings(data_dir=tmp_path))
    repo, rubric_store = application.closables
    assert isinstance(repo, SqliteScorecardRepository)
    assert isinstance(rubric_store, SqliteRubricStore)

    application.close()

    # A get() on the closed connection raises sqlite3.ProgrammingError internally; the port wraps it
    # as a typed PersistenceError (R-ARCH-2) — proof the connection is closed for real, not dropped.
    with pytest.raises(PersistenceError):
        repo.get("any-id")
    with pytest.raises(PersistenceError):
        rubric_store.get("any-version")


def test_one_failing_close_neither_abandons_siblings_nor_is_silenced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Red-team: close() walks in reverse, so a raising FIRST-closed closable (the rubric store)
    # once aborted the walk and left the repo open. Best-effort now: every closable is attempted,
    # and the first failure re-raises AFTER the walk — attempted-everything, silenced-nothing
    # (INV-4).
    application = build_application(Settings(data_dir=tmp_path))
    repo, rubric_store = application.closables
    assert isinstance(repo, SqliteScorecardRepository)  # narrow the _Closable union
    assert isinstance(rubric_store, SqliteRubricStore)

    boom = sqlite3.OperationalError("disk I/O error")

    def raising_close() -> None:
        raise boom

    monkeypatch.setattr(rubric_store, "close", raising_close)
    with pytest.raises(sqlite3.OperationalError):
        application.close()  # the failure is re-raised, never swallowed

    with pytest.raises(PersistenceError):  # ...but the sibling repo STILL got closed (port-wrapped)
        repo.get("any-id")
