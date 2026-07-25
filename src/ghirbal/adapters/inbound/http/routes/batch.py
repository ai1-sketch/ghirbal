"""The batch routes — POST /batch (start), GET /batch/{id} (status), POST /batch/{id}/cancel
(R-ARCH-6).

Each handler validates input, invokes ONE use-case, and maps the result to HTTP. Inbound adapter:
may import application + schemas, never bootstrap.
"""
# pyright: reportUnusedFunction=false
# ^ every route below is registered via a FastAPI decorator, which pyright's unused-function
#   check cannot see.

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from ghirbal.adapters.inbound.http.routes.common import (
    Deps,
    approved_rubric,
    batch_cv,
    ghirbal_http_error,
)
from ghirbal.adapters.inbound.http.schemas import (
    MAX_BATCH_DECODED_BYTES,
    BatchRequest,
    BatchStartOut,
    BatchStatusOut,
    batch_status_to_out,
    declared_batch_decoded_bytes,
)
from ghirbal.domain.errors import GhirbalError


def register_batch_routes(api: FastAPI, deps: Deps) -> None:
    @api.post("/batch")
    def start_batch(body: BatchRequest) -> BatchStartOut:
        declared_bytes = declared_batch_decoded_bytes(body.cvs, deps.max_cv_bytes)
        if declared_bytes > MAX_BATCH_DECODED_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"batch decoded payload exceeds {MAX_BATCH_DECODED_BYTES} bytes",
            )
        # ONE catch delegating to the shared mapper (F010/F021): approved_rubric can raise a rubric
        # error (422), CorruptRubric (500), or a storage fault reading it (PersistenceError -> 500);
        # start() can raise TooManyActiveJobs (429). No backend/503 here — scoring is asynchronous.
        try:
            rubric = approved_rubric(body.rubric_version, deps.rubric_store)
            with deps.batch_decode_gate:
                cvs = tuple(batch_cv(c, deps.max_cv_bytes) for c in body.cvs)
                job_id = deps.batch_runner.start(cvs, rubric)
        except GhirbalError as exc:
            raise ghirbal_http_error(exc) from exc
        return BatchStartOut(job_id=job_id, total=len(cvs))

    @api.get("/batch/{job_id}")
    def get_batch(job_id: str) -> BatchStatusOut:
        snapshot = deps.batch_runner.get(job_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="batch not found")
        return batch_status_to_out(snapshot)

    @api.post("/batch/{job_id}/cancel")
    def cancel_batch(job_id: str) -> BatchStatusOut:
        # Honest cancel (F001): an unknown job is a 404; a known one is signalled and answered 200
        # with its CURRENT status. Cancellation is COOPERATIVE — request_cancel only sets the flag,
        # the runner transitions to "cancelled" AFTER the in-flight CV (score_batch checks it
        # between CVs), so the snapshot here may still read "running"; the client polls it to
        # terminal. An already-terminal job is an idempotent 200 (request_cancel is a no-op).
        if deps.batch_runner.get(job_id) is None:
            raise HTTPException(status_code=404, detail="batch not found")
        deps.batch_runner.request_cancel(job_id)
        snapshot = deps.batch_runner.get(job_id)
        if snapshot is None:  # evicted between the two reads — treat as gone, not a 500
            raise HTTPException(status_code=404, detail="batch not found")
        return batch_status_to_out(snapshot)
