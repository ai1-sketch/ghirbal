"""Contract suite for the RubricStore port — every store must pass it (R-ARCH-4, ADR-0016)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from ghirbal.adapters.outbound.persistence.memory import InMemoryRubricStore
from ghirbal.adapters.outbound.persistence.rubric_serde import requirements_to_dict
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import (
    SqliteRubricStore,
    _stored_approval,
)
from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.create_rubric import create_rubric
from ghirbal.domain.errors import CorruptRubric, PersistenceError, RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import RequirementDraft, assemble_rubric
from ghirbal.domain.value_objects import RequirementCategory, RubricSource, RubricVersion


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[RubricStore]:
    if request.param == "memory":
        yield InMemoryRubricStore()  # no lifecycle — close() is not on the port
        return
    sqlite_store = SqliteRubricStore(tmp_path / "ghirbal.db")
    yield sqlite_store
    sqlite_store.close()


def _rubric(*texts: str, jd: str = "") -> Rubric:
    drafts = tuple(
        RequirementDraft(t, RequirementCategory.MUST_HAVE, RubricSource.TYPED) for t in texts
    )
    return assemble_rubric(drafts, jd)


class _DroppingRubricStore:
    def save(self, rubric: Rubric) -> RubricVersion:
        return rubric.version

    def get(self, version: str) -> Rubric | None:
        return None

    def approve(self, version: str) -> None:
        raise RubricNotFound(version)


def test_jd_context_round_trips_through_the_store(store: RubricStore) -> None:
    # Both stores must carry the JD the version promises (ADR-0022): the SQLite guard recomputes the
    # version on read, so a store that dropped it would fail closed rather than score without it.
    rubric = _rubric("python", jd="نبحث عن مطور ذكاء اصطناعي يتقن Python")
    fetched = store.get(store.save(rubric))
    assert fetched is not None
    assert fetched.jd_context == "نبحث عن مطور ذكاء اصطناعي يتقن Python"


def test_save_returns_version_and_get_round_trips(store: RubricStore) -> None:
    rubric = _rubric("python", "sql")
    version = store.save(rubric)
    assert version == rubric.version
    fetched = store.get(version)
    assert fetched is not None
    assert [r.text for r in fetched.requirements] == ["python", "sql"]
    assert fetched.approved is False  # stored pending — only the human approves (INV-8)


def test_approve_flips_then_get_shows_approved(store: RubricStore) -> None:
    version = store.save(_rubric("python"))
    store.approve(version)
    fetched = store.get(version)
    assert fetched is not None
    assert fetched.approved is True


def test_get_unknown_is_none(store: RubricStore) -> None:
    assert store.get("nope") is None


def test_approve_unknown_raises(store: RubricStore) -> None:
    with pytest.raises(RubricNotFound):
        store.approve("nope")


def test_resave_keeps_prior_approval(store: RubricStore) -> None:
    rubric = _rubric("python")
    store.save(rubric)
    store.approve(rubric.version)
    store.save(rubric)  # re-assembling identical content must not reset approval
    fetched = store.get(rubric.version)
    assert fetched is not None
    assert fetched.approved is True  # zero-touch re-run (ADR-0016)


def test_no_store_returns_a_rubric_that_does_not_hash_to_its_own_content(
    store: RubricStore,
) -> None:
    # INV-8's real content: "human-approved, VERSIONED" only means something if the version still
    # binds the content a human approved. SQLite recomputed the hash on read; the in-memory store
    # handed the object back verbatim, so the reference implementation the contract suite checks
    # every other adapter against accepted a rubric its sibling refuses (LSP red-team). The property
    # belongs to the PORT, so a future store must prove it too (R-ARCH-4, R-ARCH-5).
    rubric = _rubric("python")
    version = store.save(rubric)
    _tamper(store, version, replace(rubric, requirements=_rubric("python", "sql").requirements))

    with pytest.raises(CorruptRubric, match="does not hash"):
        store.get(version)


def test_every_store_derives_injection_suspected_rather_than_trusting_it(
    store: RubricStore,
) -> None:
    # injection_suspected is a pure function of the hash-bound jd_context, so it is DERIVED on read
    # by SQLite — and was taken on faith by the in-memory store, which would silently drop the
    # roster-wide JD-injection review trigger the moment any store returned a stale flag (INV-4/9).
    rubric = _rubric("python", jd="senior developer \u202e injected override")
    assert rubric.injection_suspected is True  # the JD carries a Trojan-Source (RLO) override
    version = store.save(rubric)
    _tamper(store, version, replace(rubric, injection_suspected=False))

    fetched = store.get(version)
    assert fetched is not None
    assert fetched.injection_suspected is True  # re-derived from jd_context, tamper defeated


def _tamper(store: RubricStore, version: str, forged: Rubric) -> None:
    """Rewrite a stored row IN PLACE, keeping its version — the local-edit threat both stores face.

    White-box by necessity: the port has no way to write an invalid row, which is exactly why these
    two properties could only ever be tested per-adapter before.
    """
    if isinstance(store, SqliteRubricStore):
        store._conn.execute(
            "UPDATE rubrics SET payload_json = ?, jd_context = ?, injection_suspected = ? "
            "WHERE version = ?",
            (
                json.dumps(requirements_to_dict(forged)),
                forged.jd_context,
                int(forged.injection_suspected),
                version,
            ),
        )
        store._conn.commit()
        return
    cast(InMemoryRubricStore, store)._store[version] = forged


def test_create_fails_if_save_does_not_leave_a_durable_row() -> None:
    with pytest.raises(PersistenceError, match="without a durable row"):
        create_rubric("python", _DroppingRubricStore())


def test_sqlite_save_surfaces_an_unexpected_integrity_failure(tmp_path: Path) -> None:
    store = SqliteRubricStore(tmp_path / "failed-save.db")
    store._conn.executescript(
        "CREATE TRIGGER reject_rubric BEFORE INSERT ON rubrics "
        "BEGIN SELECT RAISE(ABORT, 'forced persistence failure'); END;"
    )
    rubric = _rubric("python")

    with pytest.raises(PersistenceError) as error:
        store.save(rubric)
    assert isinstance(error.value.__cause__, sqlite3.IntegrityError)
    assert store.get(rubric.version) is None
    store.close()


def test_sqlite_save_verifies_that_a_row_really_exists(tmp_path: Path) -> None:
    store = SqliteRubricStore(tmp_path / "ignored-save.db")
    store._conn.executescript(
        "CREATE TRIGGER ignore_rubric BEFORE INSERT ON rubrics BEGIN SELECT RAISE(IGNORE); END;"
    )
    rubric = _rubric("python")

    with pytest.raises(PersistenceError, match="postcondition"):
        store.save(rubric)
    assert store.get(rubric.version) is None
    store.close()


def test_sqlite_get_wraps_an_unexpected_sqlite_error(tmp_path: Path) -> None:
    # get() must surface a storage fault as the typed PersistenceError, not a raw sqlite3 leak —
    # the same port contract save() already honours (R-ARCH-2). Dropping the table forces the fault.
    store = SqliteRubricStore(tmp_path / "gone.db")
    version = store.save(_rubric("python"))
    store._conn.execute("DROP TABLE rubrics")

    with pytest.raises(PersistenceError) as error:
        store.get(version)
    assert isinstance(error.value.__cause__, sqlite3.OperationalError)
    store.close()


def test_sqlite_approve_rolls_back_and_wraps_an_unexpected_sqlite_error(tmp_path: Path) -> None:
    # approve() must not leak a raw sqlite3 exception (R-ARCH-2) and, like save(), must ROLL BACK a
    # failed UPDATE so no open write transaction lingers (F059, R-DATA-3). RubricNotFound (the
    # no-rows case) stays a domain outcome, not a persistence fault — it is unaffected.
    store = SqliteRubricStore(tmp_path / "failed-approve.db")
    version = store.save(_rubric("python"))
    store._conn.executescript(
        "CREATE TRIGGER reject_approve BEFORE UPDATE ON rubrics "
        "BEGIN SELECT RAISE(ABORT, 'forced approval failure'); END;"
    )

    with pytest.raises(PersistenceError) as error:
        store.approve(version)
    assert isinstance(error.value.__cause__, sqlite3.IntegrityError)
    assert store._conn.in_transaction is False  # rolled back — no dangling write transaction
    store.close()


def test_distinct_rubrics_get_distinct_versions(store: RubricStore) -> None:
    assert store.save(_rubric("python")) != store.save(_rubric("python", "sql"))


def test_stored_approval_accepts_only_exact_sqlite_integers() -> None:
    assert _stored_approval(0) is False
    assert _stored_approval(1) is True
    for corrupt in (2, -1, "0", "1", False, None):
        with pytest.raises(CorruptRubric):
            _stored_approval(corrupt)


@pytest.mark.parametrize("corrupt", [2, -1, "not-an-integer"])
def test_sqlite_get_rejects_a_corrupt_approval_value(tmp_path: Path, corrupt: object) -> None:
    store = SqliteRubricStore(tmp_path / "corrupt-approval.db")
    rubric = _rubric("python")
    version = store.save(rubric)
    store._conn.execute("PRAGMA ignore_check_constraints = ON")
    store._conn.execute("UPDATE rubrics SET approved = ? WHERE version = ?", (corrupt, version))
    store._conn.commit()

    with pytest.raises(CorruptRubric, match="approved flag"):
        store.get(version)
    store.close()


def test_tampered_injection_suspected_column_is_re_derived_on_read(tmp_path: Path) -> None:
    # injection_suspected is a pure function of the hash-bound jd_context, so it is DERIVED on read,
    # never trusted from its own (un-hashed) column. A tampered/corrupt row that flips it 1->0 —
    # silently dropping the roster-wide JD-injection review trigger — must be defeated (INV-4/9).
    store = SqliteRubricStore(tmp_path / "tamper.db")
    rubric = _rubric("python", jd="senior developer \u202e injected override")
    assert rubric.injection_suspected is True  # the JD carries a Trojan-Source (RLO) override
    version = store.save(rubric)
    store._conn.execute(  # white-box: flip the un-hashed column to clear the review trigger
        "UPDATE rubrics SET injection_suspected = 0 WHERE version = ?", (version,)
    )
    store._conn.commit()
    fetched = store.get(version)
    assert fetched is not None
    assert fetched.injection_suspected is True  # re-derived from jd_context, tamper defeated
