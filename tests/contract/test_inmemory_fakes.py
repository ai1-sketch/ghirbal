"""The in-memory fakes are the REFERENCE the port contract is defined against (R-ARCH-4, audit C25).

Anything they accept that a real store rejects is a hole the contract suite structurally cannot see,
and anything they do unsafely is a hazard the suite cannot see either — because every other test
that uses them is single-threaded, while the batch API drives them from a thread pool.

Two properties, neither of which any existing test could observe:
* CONCURRENCY — a counter-based id generator passes every single-threaded test and silently collides
  under interleaving (measured: 2384 of 3600 scorecards lost), and Python 3.14 ships a free-threaded
  build where the GIL no longer hides it.
* LSP — the fake must refuse what its sibling refuses, which means it has to go through the same
  encode and the same read-time invariants rather than handing the stored object back.
"""

from __future__ import annotations

import inspect
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.domain.errors import PersistenceError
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

_THREADS = 8
_SAVES_PER_THREAD = 60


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


@pytest.fixture
def forced_interleaving() -> object:
    """Switch threads as often as the interpreter will, so a read-modify-write cannot hide."""
    original = sys.getswitchinterval()
    sys.setswitchinterval(1e-9)
    yield None
    sys.setswitchinterval(original)


def test_concurrent_saves_never_collide_on_an_id(forced_interleaving: object) -> None:
    # `self._counter += 1` followed by a SECOND read of the same attribute is a read-modify-RE-READ
    # two threads interleave into ONE id, and the loser's scorecard is overwritten in silence. A
    # counter passes every single-threaded test in the suite, which is why this one has to force the
    # interleave rather than hope for it (INV-4 — a lost scorecard is never acceptable).
    repo = InMemoryScorecardRepository()
    ids: list[str] = []
    guard = threading.Lock()

    def save_many() -> None:
        mine = [repo.save(_card()) for _ in range(_SAVES_PER_THREAD)]
        with guard:
            ids.extend(mine)

    threads = [threading.Thread(target=save_many) for _ in range(_THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(ids) == _THREADS * _SAVES_PER_THREAD
    assert len(set(ids)) == len(ids), "two concurrent saves were given the same id"
    assert all(repo.get(scorecard_id) is not None for scorecard_id in ids)


def test_interleaved_save_delete_and_get_leave_the_store_consistent(
    forced_interleaving: object,
) -> None:
    # The store must survive three operations racing on it: no KeyError from a pop overtaking a get,
    # no lost row, no id resolving to the wrong card. This is the BEHAVIOURAL half; what it cannot
    # observe is the lock itself (see the structural test below for why).
    repo = InMemoryScorecardRepository()
    survivors: list[str] = []
    guard = threading.Lock()

    def churn() -> None:
        kept: list[str] = []
        for index in range(_SAVES_PER_THREAD):
            scorecard_id = repo.save(_card())
            if index % 2:
                assert repo.delete(scorecard_id) is True
            else:
                repo.get(scorecard_id)
                kept.append(scorecard_id)
        with guard:
            survivors.extend(kept)

    threads = [threading.Thread(target=churn) for _ in range(_THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(repo._store) == len(survivors)
    assert all(repo.get(scorecard_id) is not None for scorecard_id in survivors)


def test_the_rubric_fake_survives_interleaved_save_and_approve(forced_interleaving: object) -> None:
    # The sibling fake, same posture: setdefault + a later replace() are two operations, and the
    # store must not lose an approval to an interleaved re-save (ADR-0016's zero-touch re-run).
    store = InMemoryRubricStore()
    rubric = assemble_rubric(must_have_drafts("python"))

    def save_and_approve() -> None:
        for _ in range(_SAVES_PER_THREAD):
            store.save(rubric)
            store.approve(rubric.version)

    threads = [threading.Thread(target=save_and_approve) for _ in range(_THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    fetched = store.get(rubric.version)
    assert fetched is not None and fetched.approved is True


_FAKES = {
    "InMemoryScorecardRepository": InMemoryScorecardRepository,
    "InMemoryRubricStore": InMemoryRubricStore,
}


@pytest.mark.parametrize("fake", sorted(_FAKES))
def test_every_fake_serializes_every_public_method_on_a_real_lock(fake: str) -> None:
    """The lock is pinned STRUCTURALLY, and that is a deliberate, stated limit.

    Swapping ``threading.Lock()`` for a ``nullcontext`` changes no observable behaviour, and no
    honest behavioural test can be written for it: every operation these fakes perform is a SINGLE
    dict mutation, which CPython makes atomic — under the GIL and, via per-object locks, in the
    free-threaded build too. Writing a concurrency test that "proves" the lock would mean writing
    one that passes for the wrong reason, which is worse than none.

    What the lock is FOR is stated in memory.py: these fakes are the reference implementation the
    port contract is checked against (R-ARCH-4), so they must mirror the sibling stores' concurrency
    POSTURE — otherwise the first fake operation that stops being a single dict mutation (a
    read-modify-write, a two-key update) inherits no protection and nothing notices. That is a
    structural property, so this is a structural test: every public method acquires the lock, and
    the lock is a real one. It is enumerated over the methods, so a NEW method that forgets fails
    the day it is written.
    """
    klass = _FAKES[fake]
    assert isinstance(klass()._lock, type(threading.Lock()))  # not a nullcontext, not a stub
    for name, method in vars(klass).items():
        if name.startswith("_") or not inspect.isfunction(method):
            continue
        assert "with self._lock" in inspect.getsource(method), f"{fake}.{name} skips the lock"


@pytest.fixture(params=["memory", "sqlite"])
def repo(request: pytest.FixtureRequest, tmp_path: Path) -> ScorecardRepository:
    if request.param == "memory":
        return InMemoryScorecardRepository()
    return SqliteScorecardRepository(tmp_path / "lsp.db")


def test_no_store_accepts_an_identifier_the_encoding_cannot_carry(
    repo: ScorecardRepository,
) -> None:
    # LSP: the fake used to hold the OBJECT, so it accepted a cv_id carrying a lone surrogate that
    # sqlite refuses — the driver UTF-8-encodes every bound string. The property belongs to the
    # PORT, so the reference implementation has to prove it too or the contract suite is checking
    # every adapter against a store with no boundary at all (R-ARCH-4).
    with pytest.raises(PersistenceError):
        repo.save(replace(_card(), cv_id=CvId("cv-\ud800")))


def test_no_store_serves_a_percent_its_own_verdicts_cannot_reach(repo: ScorecardRepository) -> None:
    # The other half of the same hole: the fake performed ZERO derivations on read, so the
    # reachability bound (INV-2) — the one check standing between a tampered row and an
    # authoritative "100%, no gap" — was exercised on one adapter only.
    unreachable = replace(
        _card(),
        scored=(ScoredRequirement(RequirementId("r1"), Verdict.UNSUPPORTED, (), ()),),
        coverage=Coverage(percent=100.0, assessed=1, unassessable=0, must_have_gap=False),
    )
    scorecard_id = repo.save(unreachable)
    with pytest.raises(Exception, match="unreachable"):
        repo.get(scorecard_id)
