"""Use-case: analyze a CV and store the resulting scorecard.

Parses → scores → persists, each behind its own port. Owns the whole operation
so the HTTP layer stays thin (R-ARCH-6).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest, analyze_cv
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import ScorecardId

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnalysisResult:
    scorecard_id: ScorecardId
    scorecard: Scorecard


def analyze_and_store(
    request: AnalyzeCvRequest,
    parser: DocumentParser,
    backend: InferenceBackend,
    repo: ScorecardRepository,
    *,
    entailment: EntailmentChecker | None = None,
) -> AnalysisResult:
    started = time.perf_counter()
    scorecard = analyze_cv(request, parser, backend, entailment=entailment)
    scorecard_id = repo.save(scorecard)
    # One INFO per scored CV — code-computed percent (INV-2), never a null coalesced to 0 (INV-4).
    logger.info(
        "event=scored scorecard_id=%s rubric_version=%s coverage_percent=%s "
        "needs_review=%s duration_ms=%s",
        scorecard_id,
        scorecard.provenance.rubric_version,
        scorecard.coverage.percent,
        scorecard.needs_review,
        round((time.perf_counter() - started) * 1000, 1),
    )
    return AnalysisResult(scorecard_id, scorecard)
