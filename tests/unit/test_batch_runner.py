"""BatchJobRunner: a job ALWAYS reaches a terminal state, even if scoring itself crashes (INV-4).

The per-CV catch lives in score_batch; this guards the thread around it so a non-GhirbalError can
never orphan a job at "running" forever — which would spin the poller (a silent hang, red team).
"""

from __future__ import annotations

import time

import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.application.use_cases import batch_runner as runner_mod
from ghirbal.application.use_cases.batch_runner import _MAX_TRACKED_JOBS, BatchJobRunner
from ghirbal.application.use_cases.batch_score import AnalysisPorts, BatchCv, BatchResult
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory


def _ports() -> AnalysisPorts:  # never exercised — score_batch is patched out below
    return AnalysisPorts(
        TextDocumentParser(), FakeInferenceBackend(canned_text="{}"), InMemoryScorecardRepository()
    )


def _rubric() -> Rubric:
    return Rubric(
        (Requirement("R1", "python", RequirementCategory.MUST_HAVE),), "v1", approved=True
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
