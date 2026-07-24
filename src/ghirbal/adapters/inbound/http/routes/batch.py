"""The batch routes — POST /batch (start) + GET /batch/{id} (status) (R-ARCH-6).

Each handler validates input, invokes ONE use-case, and maps the result to HTTP. Inbound adapter:
may import application + schemas, never bootstrap.
"""
# pyright: reportUnusedFunction=false
# ^ every route below is registered via a FastAPI decorator, which pyright's unused-function
#   check cannot see.

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from ghirbal.adapters.inbound.http.routes.common import Deps, approved_rubric, batch_cv
from ghirbal.adapters.inbound.http.schemas import (
    MAX_BATCH_DECODED_BYTES,
    BatchRequest,
    BatchStartOut,
    BatchStatusOut,
    batch_status_to_out,
    declared_batch_decoded_bytes,
)
from ghirbal.domain.errors import CorruptRubric, GhirbalError, TooManyActiveJobs


def register_batch_routes(api: FastAPI, deps: Deps) -> None:
    @api.post("/batch")
    def start_batch(body: BatchRequest) -> BatchStartOut:
        declared_bytes = declared_batch_decoded_bytes(body.cvs)
        if declared_bytes > MAX_BATCH_DECODED_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"batch decoded payload exceeds {MAX_BATCH_DECODED_BYTES} bytes",
            )
        try:
            rubric = approved_rubric(body.rubric_version, deps.rubric_store)
        except CorruptRubric as exc:
            raise HTTPException(status_code=500, detail="stored rubric is unreadable") from exc
        except GhirbalError as exc:
            raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
        with deps.batch_decode_gate:
            cvs = tuple(batch_cv(c) for c in body.cvs)
            try:
                job_id = deps.batch_runner.start(cvs, rubric)
            except TooManyActiveJobs as exc:
                raise HTTPException(status_code=429, detail=str(exc)) from exc
        return BatchStartOut(job_id=job_id, total=len(cvs))

    @api.get("/batch/{job_id}")
    def get_batch(job_id: str) -> BatchStatusOut:
        snapshot = deps.batch_runner.get(job_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="batch not found")
        return batch_status_to_out(snapshot)
