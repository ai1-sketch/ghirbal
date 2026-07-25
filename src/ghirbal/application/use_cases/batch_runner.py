"""Run a scoring batch in a background thread and track its progress (ADR-0016, Phase 2).

The batch scores unattended after the single human approval; the caller polls done/total. An
in-memory tracker (jobs are minutes-long and local) guarded by a lock; reads return an immutable
snapshot so the poller never sees a half-updated job. Daemon threads — a job is not durable across
a restart (durable/resumable jobs are deferred, R-CODE-9).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import Counter, OrderedDict
from dataclasses import dataclass
from enum import Enum

from ghirbal.application.correlation import job_id_var
from ghirbal.application.use_cases.batch_score import (
    AnalysisPorts,
    Band,
    BatchCv,
    BatchOutcome,
    BatchResult,
    classify_band,
    score_batch,
)
from ghirbal.domain.errors import TooManyActiveJobs
from ghirbal.domain.rubric import Rubric

_MAX_TRACKED_JOBS = 64  # bound the in-memory tracker so a long-lived server can't grow unboundedly
# Concurrent RUNNING jobs — the real resource bound. _MAX_TRACKED_JOBS only evicts FINISHED jobs, so
# without this a caller (or abusive client) could start hundreds of live batches at once: hundreds
# of threads, retained CV byte-batches, and in-flight model requests (R-RUN-1, R-SEC-2). This is a
# RUNAWAY BACKSTOP, not a throughput knob — a single user against one sequential model realistically
# has 1-2 in flight; 8 is a generous ceiling: never false-rejects normal use, still bounds runaway.
_MAX_RUNNING_JOBS = 8

logger = logging.getLogger(__name__)


class JobStatus(Enum):
    """The states a batch job reaches — ONE definition of the wire strings the poller reads, so the
    server can't drift from itself (a JS contract test pins the browser side). Terminal (INV-4)."""

    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"  # a cooperative cancel completed — a new TERMINAL state (F001, INV-4)


class JobFailure(Enum):
    """Why a FAILED batch failed — a distinct, wire-stable cause the UI localises (F032/F036).

    Meaningful ONLY when ``status`` is FAILED; ``None`` otherwise. Separates "the model server went
    away mid-batch" (retry once it's back) from "the batch thread crashed" (an internal fault) —
    two different messages to the recruiter, not one opaque "failed".
    """

    MODEL_UNAVAILABLE = "model_unavailable"  # circuit breaker: repeated backend-transport failures
    INTERNAL = "internal"  # the batch thread crashed or could not run at all (INV-4)


@dataclass
class _Job:
    total: int
    done: int
    status: JobStatus  # the enum, not its wire string — pyright proves terminal transitions (INV-4)
    result: BatchResult | None
    cancel: threading.Event  # cooperative cancel signal, read/decided under the job lock (F001)
    failure: str | None = None  # a JobFailure value when status is FAILED; None otherwise


@dataclass(frozen=True)
class BatchJobSnapshot:
    total: int
    done: int
    status: str  # the JobStatus wire value — the runner serialises the enum at the snapshot edge
    result: BatchResult | None
    failure: str | None = None  # a JobFailure value when status is FAILED; None otherwise


class BatchJobRunner:
    def __init__(self, ports: AnalysisPorts) -> None:
        self._ports = ports
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._lock = threading.Lock()

    def start(self, cvs: tuple[BatchCv, ...], rubric: Rubric) -> str:
        job_id = uuid.uuid4().hex
        with self._lock:
            running = sum(1 for job in self._jobs.values() if job.status is JobStatus.RUNNING)
            if running >= _MAX_RUNNING_JOBS:
                raise TooManyActiveJobs(
                    f"{running} batch jobs already running (max {_MAX_RUNNING_JOBS})"
                )
            self._jobs[job_id] = _Job(
                total=len(cvs),
                done=0,
                status=JobStatus.RUNNING,
                result=None,
                cancel=threading.Event(),
            )
            self._evict_oldest_finished()
        try:
            threading.Thread(target=self._run, args=(job_id, cvs, rubric), daemon=True).start()
        except RuntimeError:
            # The OS refused a new thread (resource exhaustion). The job is registered RUNNING but
            # nothing will ever advance it -> the poller would spin on it forever (INV-4). Fail it
            # closed to a terminal state so the poller sees a clean failure, not a silent hang.
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.status = JobStatus.FAILED
                    job.failure = JobFailure.INTERNAL.value
            # Runs in the HTTP request context, where job_id_var is still "-", so the correlation
            # filter stamps job_id=- on this line: name the field failed_job_id (not job_id) so it
            # does not collide with the filter's key into a self-contradicting duplicate (F229).
            logger.error("event=batch_thread_spawn_failed failed_job_id=%s", job_id)
        return job_id

    def request_cancel(self, job_id: str) -> bool:
        """Signal a RUNNING batch to stop cooperatively AFTER the current CV (F001/F047).

        Returns True iff a RUNNING job was signalled; False (a no-op) for an unknown or already-
        terminal id, so retry/restart flows can't orphan a live run by starting a second one.
        Idempotent — re-signalling an already-cancelling job is a harmless second ``Event.set()``.
        The status read and the signal happen under the job lock, the same discipline as every job
        mutation, so the decision can't race a concurrent terminal transition in ``_run``.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status is not JobStatus.RUNNING:
                return False
            job.cancel.set()
            return True

    def _evict_oldest_finished(self) -> None:
        # Called under self._lock. Drop the oldest TERMINAL jobs once the cap is exceeded — never a
        # "running" one, whose poller still needs it. The UI only needs a job until its poll reads a
        # terminal state, so evicting old finished jobs is safe (R-DATA-3, jobs are non-durable).
        while len(self._jobs) > _MAX_TRACKED_JOBS:
            victim = next(
                (jid for jid, job in self._jobs.items() if job.status is not JobStatus.RUNNING),
                None,
            )
            if victim is None:
                break  # all live: bounded by real concurrency on a single-user local tool
            del self._jobs[victim]

    def get(self, job_id: str) -> BatchJobSnapshot | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            # Serialise the enum to its wire string HERE, the one edge where a job leaves the runner
            # (R-CODE-2): the snapshot, the HTTP DTO, and the JS poller all speak strings.
            return BatchJobSnapshot(job.total, job.done, job.status.value, job.result, job.failure)

    @staticmethod
    def _terminal_from_outcome(outcome: BatchOutcome) -> tuple[JobStatus, str | None]:
        """Map ``score_batch``'s outcome to a (status, failure) pair. TOTAL by construction — every
        branch returns, so a job that finished the loop ALWAYS lands in a terminal state (INV-4)."""
        if outcome is BatchOutcome.CANCELLED:
            return JobStatus.CANCELLED, None
        if outcome is BatchOutcome.MODEL_UNAVAILABLE:
            return JobStatus.FAILED, JobFailure.MODEL_UNAVAILABLE.value
        return JobStatus.DONE, None

    def _run(self, job_id: str, cvs: tuple[BatchCv, ...], rubric: Rubric) -> None:
        def on_progress(done: int, total: int) -> None:
            with self._lock:
                self._jobs[job_id].done = done

        with self._lock:
            cancel = self._jobs[job_id].cancel  # the job's own cancel signal (created in start())
        # contextvars do NOT cross into this manually-spawned thread — set job_id here so every
        # per-CV log line in this batch is correlated (ADR-0020). Reset in finally.
        token = job_id_var.set(job_id)
        started = time.perf_counter()
        # job_id is stamped on every line here by the correlation filter (job_id_var is set above),
        # so the messages below do NOT repeat it — a second job_id= would be a duplicate key (F229).
        logger.info("event=batch_start total=%s", len(cvs))
        try:
            try:
                result = score_batch(
                    cvs, rubric, self._ports, cancel=cancel, on_progress=on_progress
                )
            except Exception:  # noqa: BLE001 — the thread MUST reach a terminal state (red team HIGH)
                # score_batch isolates per-CV failures already; this guards the loop itself so a
                # dead thread never orphans the job at "running" (else the poller spins, INV-4).
                logger.error("event=batch_dead", exc_info=True)
                with self._lock:
                    job = self._jobs[job_id]
                    job.status = JobStatus.FAILED
                    job.failure = JobFailure.INTERNAL.value
                return
            with self._lock:
                job = self._jobs[job_id]
                job.result = result  # partial on an early stop — the scored CVs stay (INV-5)
                job.status, job.failure = self._terminal_from_outcome(result.outcome)
            tallies = Counter(classify_band(item).value for item in result.items)
            logger.info(
                "event=batch_finish outcome=%s total=%s no_gap=%s needs_review=%s "
                "must_have_gap=%s unreadable=%s duration_ms=%s",
                result.outcome.value,
                len(result.items),
                tallies.get(Band.NO_GAP.value, 0),
                tallies.get(Band.NEEDS_REVIEW.value, 0),
                tallies.get(Band.MUST_HAVE_GAP.value, 0),
                tallies.get(Band.UNREADABLE.value, 0),
                round((time.perf_counter() - started) * 1000, 1),
            )
        finally:
            job_id_var.reset(token)
