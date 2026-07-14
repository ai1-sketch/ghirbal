"""Use-case: analyze a CV and store the resulting scorecard.

Parses → scores → persists, each behind its own port. Owns the whole operation
so the HTTP layer stays thin (R-ARCH-6).
"""

from __future__ import annotations

from dataclasses import dataclass

from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest, analyze_cv
from ghirbal.domain.scorecard import Scorecard


@dataclass(frozen=True)
class AnalysisResult:
    scorecard_id: str
    scorecard: Scorecard


def analyze_and_store(
    request: AnalyzeCvRequest,
    parser: DocumentParser,
    backend: InferenceBackend,
    repo: ScorecardRepository,
) -> AnalysisResult:
    scorecard = analyze_cv(request, parser, backend)
    scorecard_id = repo.save(scorecard)
    return AnalysisResult(scorecard_id, scorecard)
