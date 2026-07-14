"""Run a scoring batch in a background thread and track its progress (ADR-0016, Phase 2).

The batch scores unattended after the single human approval; the caller polls done/total. An
in-memory tracker (jobs are minutes-long and local) guarded by a lock; reads return an immutable
snapshot so the poller never sees a half-updated job. Daemon threads — a job is not durable across
a restart (durable/resumable jobs are deferred, R-CODE-9).
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass

from ghirbal.application.use_cases.batch_score import (
    AnalysisPorts,
    BatchCv,
    BatchResult,
    score_batch,
)
from ghirbal.domain.rubric import Rubric


@dataclass
class _Job:
    total: int
    done: int
    status: str  # "running" | "done" | "failed" — always reaches a terminal state (INV-4)
    result: BatchResult | None


@dataclass(frozen=True)
class BatchJobSnapshot:
    total: int
    done: int
    status: str
    result: BatchResult | None


class BatchJobRunner:
    def __init__(self, ports: AnalysisPorts) -> None:
        self._ports = ports
        self._jobs: dict[str, _Job] = {}
        self._lock = threading.Lock()

    def start(self, cvs: tuple[BatchCv, ...], rubric: Rubric) -> str:
        job_id = uuid.uuid4().hex
        with self._lock:
            self._jobs[job_id] = _Job(total=len(cvs), done=0, status="running", result=None)
        threading.Thread(target=self._run, args=(job_id, cvs, rubric), daemon=True).start()
        return job_id

    def get(self, job_id: str) -> BatchJobSnapshot | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return BatchJobSnapshot(job.total, job.done, job.status, job.result)

    def _run(self, job_id: str, cvs: tuple[BatchCv, ...], rubric: Rubric) -> None:
        def on_progress(done: int, total: int) -> None:
            with self._lock:
                self._jobs[job_id].done = done

        try:
            result = score_batch(cvs, rubric, self._ports, on_progress=on_progress)
        except Exception:  # noqa: BLE001 — the thread MUST reach a terminal state (red team HIGH)
            # score_batch isolates per-CV failures already; this guards the loop itself so a dead
            # thread can never orphan the job at "running" forever — the poller would spin (INV-4).
            with self._lock:
                self._jobs[job_id].status = "failed"
            return
        with self._lock:
            job = self._jobs[job_id]
            job.result = result
            job.status = "done"
