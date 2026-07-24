"""The single-CV routes — /analyze + /scorecard/{id} (R-ARCH-6).

Each handler validates input, invokes ONE use-case, and maps the result to HTTP. Inbound adapter:
may import application + schemas, never bootstrap.
"""
# pyright: reportUnusedFunction=false
# ^ every route below is registered via a FastAPI decorator, which pyright's unused-function
#   check cannot see.

from __future__ import annotations

import binascii
import logging

from fastapi import FastAPI, HTTPException

from ghirbal.adapters.inbound.http.routes.common import Deps, approved_rubric, cv_bytes
from ghirbal.adapters.inbound.http.schemas import AnalyzeRequest, ScorecardOut, to_response
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.domain.errors import (
    CorruptRubric,
    CorruptScorecard,
    GhirbalError,
    ResourceLimitExceeded,
)

logger = logging.getLogger(__name__)


def register_analysis_routes(api: FastAPI, deps: Deps) -> None:
    @api.post("/analyze")
    def analyze(body: AnalyzeRequest) -> ScorecardOut:
        try:
            request = AnalyzeCvRequest(
                cv_id=body.cv_id,
                data=cv_bytes(body.content, body.content_b64),
                filename=body.filename,
                rubric=approved_rubric(body.rubric_version, deps.rubric_store),
            )
            result = analyze_and_store(
                request, deps.parser, deps.backend, deps.repo, entailment=deps.entailment
            )
        except binascii.Error as exc:
            raise HTTPException(status_code=422, detail="invalid CV content") from exc
        except ResourceLimitExceeded as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except CorruptRubric as exc:
            raise HTTPException(status_code=500, detail="stored rubric is unreadable") from exc
        except GhirbalError as exc:
            raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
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
