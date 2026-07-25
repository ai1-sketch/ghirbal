"""BatchJobRunner: a job ALWAYS reaches a terminal state, even if scoring itself crashes (INV-4).

The per-CV catch lives in score_batch; this guards the thread around it so a non-GhirbalError can
never orphan a job at "running" forever — which would spin the poller (a silent hang, red team).
"""

from __future__ import annotations

import threading
import time

import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.application.use_cases import batch_runner as runner_mod
from ghirbal.application.use_cases.batch_runner import (
    _MAX_RUNNING_JOBS,
    _MAX_TRACKED_JOBS,
    BatchJobRunner,
)
from ghirbal.application.use_cases.batch_score import (
    AnalysisPorts,
    BatchCv,
    BatchOutcome,
    BatchResult,
)
from ghirbal.domain.errors import TooManyActiveJobs
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory, RequirementId, RubricVersion


def _ports() -> AnalysisPorts:  # never exercised — score_batch is patched out below
    return AnalysisPorts(
        TextDocumentParser(), FakeInferenceBackend(canned_text="{}"), InMemoryScorecardRepository()
    )


def _rubric() -> Rubric:
    return Rubric(
        (Requirement(RequirementId("R1"), "python", RequirementCategory.MUST_HAVE),),
        RubricVersion("v1"),
        approved=True,
    )


def _wait_terminal(runner: BatchJobRunner, job_id: str) -> str:
    for _ in range(250):
        snap = runner.get(job_id)
        assert snap is not None
        if snap.status != "running":
            return snap.status
        time.sleep(0.02)
    raise AssertionError("job never reached a terminal state — orphaned at 'running'")


def test_a_crash_in_scoring_fails_the_job_never_orphans_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("disk I/O error")  # a non-GhirbalError escaping the whole loop

    monkeypatch.setattr(runner_mod, "score_batch", _boom)
    runner = BatchJobRunner(_ports())
    job_id = runner.start((BatchCv("a", "cv.txt", b"x"),), _rubric())
    assert _wait_terminal(runner, job_id) == "failed"  # terminal, not stuck "running" (INV-4)
    snap = runner.get(job_id)
    assert snap is not None and snap.failure == "internal"  # a crash is INTERNAL, not model


def test_finished_jobs_are_evicted_so_the_tracker_stays_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner_mod, "score_batch", lambda *_a, **_k: BatchResult(()))
    runner = BatchJobRunner(_ports())
    ids: list[str] = []
    for _ in range(_MAX_TRACKED_JOBS + 10):
        job_id = runner.start((BatchCv("a", "cv.txt", b"x"),), _rubric())
        ids.append(job_id)
        _wait_terminal(runner, job_id)  # finished before the next start -> deterministic eviction

    survivors = [jid for jid in ids if runner.get(jid) is not None]
    assert len(survivors) == _MAX_TRACKED_JOBS  # bounded, never unbounded growth
    assert runner.get(ids[0]) is None  # oldest evicted
    assert runner.get(ids[-1]) is not None  # most-recent kept


def test_too_many_running_jobs_are_shed_not_grown_unbounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The tracker cap only evicts FINISHED jobs; without a running cap a caller could start hundreds
    # of live batches — hundreds of threads + retained CV batches (R-RUN-1). Fill the running slots
    # with jobs blocked in scoring, then the next start must be refused, not accepted unboundedly.
    release = threading.Event()

    def _block(*_a: object, **_k: object) -> BatchResult:
        release.wait(timeout=5)  # hold the job "running" until the test releases it
        return BatchResult(())

    monkeypatch.setattr(runner_mod, "score_batch", _block)
    runner = BatchJobRunner(_ports())
    try:
        for _ in range(_MAX_RUNNING_JOBS):
            runner.start((BatchCv("a", "cv.txt", b"x"),), _rubric())  # status is RUNNING at once
        with pytest.raises(TooManyActiveJobs):
            runner.start((BatchCv("b", "cv.txt", b"x"),), _rubric())
    finally:
        release.set()  # let the blocked daemon threads finish cleanly


def test_a_thread_that_cannot_spawn_fails_the_job_never_orphans_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # If the OS refuses a new thread, the job is registered RUNNING but nothing will advance it —
    # the poller would spin forever (INV-4). It must fail closed to a terminal state instead.
    class _NoThread:
        def __init__(self, *_a: object, **_k: object) -> None: ...

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(runner_mod.threading, "Thread", _NoThread)
    runner = BatchJobRunner(_ports())
    job_id = runner.start((BatchCv("a", "cv.txt", b"x"),), _rubric())
    snap = runner.get(job_id)
    assert snap is not None
    assert snap.status == "failed"  # terminal, not stuck "running"
    assert snap.failure == "internal"  # the OS refusing a thread is an INTERNAL cause


def test_request_cancel_drives_a_running_job_to_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    # A batch (up to hundreds of CVs on a slow model) must be stoppable without killing the app. The
    # runner signals its per-job Event; a score_batch that honours it returns a CANCELLED outcome,
    # which the runner maps to the terminal CANCELLED state (F001/F047, INV-4).
    def _honours_cancel(
        *_a: object, cancel: threading.Event, on_progress: object = None, **_k: object
    ) -> BatchResult:
        for _ in range(500):
            if cancel.is_set():
                return BatchResult((), BatchOutcome.CANCELLED)
            time.sleep(0.01)
        return BatchResult((), BatchOutcome.COMPLETED)

    monkeypatch.setattr(runner_mod, "score_batch", _honours_cancel)
    runner = BatchJobRunner(_ports())
    job_id = runner.start((BatchCv("a", "cv.txt", b"x"),), _rubric())
    assert runner.request_cancel(job_id) is True  # a RUNNING job was signalled
    assert _wait_terminal(runner, job_id) == "cancelled"  # terminal, partial results kept (INV-5)


def test_request_cancel_is_a_safe_noop_for_unknown_and_finished_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        runner_mod, "score_batch", lambda *_a, **_k: BatchResult(())
    )  # completes at once
    runner = BatchJobRunner(_ports())
    assert runner.request_cancel("does-not-exist") is False  # unknown id -> no-op
    job_id = runner.start((BatchCv("a", "cv.txt", b"x"),), _rubric())
    _wait_terminal(runner, job_id)  # let it reach DONE
    assert runner.request_cancel(job_id) is False  # already terminal -> nothing to signal


def test_model_unavailable_outcome_fails_the_job_with_a_distinct_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # When the breaker trips inside score_batch, the runner marks the job FAILED with a DISTINCT
    # "model server unavailable" cause — not the opaque INTERNAL of a crash (F032/F036).
    monkeypatch.setattr(
        runner_mod,
        "score_batch",
        lambda *_a, **_k: BatchResult((), BatchOutcome.MODEL_UNAVAILABLE),
    )
    runner = BatchJobRunner(_ports())
    job_id = runner.start((BatchCv("a", "cv.txt", b"x"),), _rubric())
    assert _wait_terminal(runner, job_id) == "failed"
    snap = runner.get(job_id)
    assert snap is not None and snap.failure == "model_unavailable"
