"""The single-CV routes — /analyze + GET/DELETE /scorecard/{id} (R-ARCH-6).

Each handler validates input, invokes ONE use-case, and maps the result to HTTP. Inbound adapter:
may import application + schemas, never bootstrap.
"""
# pyright: reportUnusedFunction=false
# ^ every route below is registered via a FastAPI decorator, which pyright's unused-function
#   check cannot see.

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Response

from ghirbal.adapters.inbound.http.routes.common import (
    Deps,
    InvalidCvContent,
    approved_rubric,
    cv_bytes,
    ghirbal_http_error,
)
from ghirbal.adapters.inbound.http.schemas import AnalyzeRequest, ScorecardOut, to_response
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.application.use_cases.delete_scorecard import delete_scorecard
from ghirbal.domain.errors import CorruptScorecard, GhirbalError, PersistenceError

logger = logging.getLogger(__name__)


def register_analysis_routes(api: FastAPI, deps: Deps) -> None:
    @api.post("/analyze")
    def analyze(body: AnalyzeRequest) -> ScorecardOut:
        # InvalidCvContent (malformed CV bytes) is a client 422; every domain error routes through
        # the shared mapper so an infra failure (backend down -> 503, disk -> 500, oversize -> 413)
        # is never mislabelled a 422 (F010/F034/F021). Specific before catch-all: InvalidCvContent
        # first, then the GhirbalError family via ghirbal_http_error.
        try:
            request = AnalyzeCvRequest(
                cv_id=body.cv_id,
                data=cv_bytes(body.content, body.content_b64, deps.max_cv_bytes),
                filename=body.filename,
                rubric=approved_rubric(body.rubric_version, deps.rubric_store),
            )
            result = analyze_and_store(
                request, deps.parser, deps.backend, deps.repo, entailment=deps.entailment
            )
        except InvalidCvContent as exc:
            raise HTTPException(status_code=422, detail="invalid CV content") from exc
        except GhirbalError as exc:
            raise ghirbal_http_error(exc) from exc
        return to_response(result.scorecard_id, result.scorecard)

    @api.get("/scorecard/{scorecard_id}")
    def get_scorecard(scorecard_id: str) -> ScorecardOut:
        try:
            card = deps.repo.get(scorecard_id)
        except CorruptScorecard as exc:
            logger.error(
                "event=corrupt_scorecard scorecard_id=%s exc_type=%s",
                scorecard_id,
                "CorruptScorecard",
            )
            raise HTTPException(status_code=500, detail="stored scorecard is unreadable") from exc
        if card is None:
            raise HTTPException(status_code=404, detail="scorecard not found")
        return to_response(scorecard_id, card)

    @api.delete("/scorecard/{scorecard_id}")
    def delete_scorecard_route(scorecard_id: str) -> Response:
        # Real CV-PII erasure (F004/F037): 204 when a row was removed, 404 when there was none,
        # 500 on a storage fault. scorecard_id is a uuid hex, never CV content, so logging it on a
        # failure is PII-safe (R-PII-1) and mirrors get_scorecard's corruption log.
        try:
            existed = delete_scorecard(scorecard_id, deps.repo)
        except PersistenceError as exc:
            logger.error(
                "event=scorecard_delete_failed scorecard_id=%s exc_type=%s",
                scorecard_id,
                "PersistenceError",
            )
            raise HTTPException(status_code=500, detail="scorecard could not be deleted") from exc
        if not existed:
            raise HTTPException(status_code=404, detail="scorecard not found")
        return Response(status_code=204)
