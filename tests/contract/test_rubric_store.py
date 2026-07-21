"""Contract suite for the RubricStore port — every store must pass it (R-ARCH-4, ADR-0016)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence.memory import InMemoryRubricStore
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.domain.errors import RubricNotFound
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.rubric_assembly import RequirementDraft, assemble_rubric
from ghirbal.domain.value_objects import RequirementCategory, RubricSource


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> RubricStore:
    if request.param == "memory":
        return InMemoryRubricStore()
    return SqliteRubricStore(tmp_path / "ghirbal.db")


def _rubric(*texts: str, jd: str = "") -> Rubric:
    drafts = tuple(
        RequirementDraft(t, RequirementCategory.MUST_HAVE, RubricSource.TYPED) for t in texts
    )
    return assemble_rubric(drafts, jd)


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


def test_distinct_rubrics_get_distinct_versions(store: RubricStore) -> None:
    assert store.save(_rubric("python")) != store.save(_rubric("python", "sql"))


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
