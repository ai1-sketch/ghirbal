"""Use-case: parse one CV file and score it against an approved rubric.

Ties ingestion (DocumentParser → Blocks) to scoring (score_cv). Each step lives
behind its own port, so the parser or the model can be swapped independently.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.use_cases.score_cv import ParsedCv, score_cv
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import Scorecard


@dataclass(frozen=True)
class AnalyzeCvRequest:
    cv_id: str
    data: bytes
    filename: str
    rubric: Rubric


def analyze_cv(
    request: AnalyzeCvRequest,
    parser: DocumentParser,
    backend: InferenceBackend,
    *,
    entailment: EntailmentChecker | None = None,
) -> Scorecard:
    result = parser.parse(request.data, request.filename)
    parsed = ParsedCv(
        cv_id=request.cv_id,
        blocks=result.blocks,
        injection_suspected=result.injection_suspected,
        extractor=result.extractor,
        input_hash=hashlib.sha256(request.data).hexdigest(),
    )
    return score_cv(parsed, request.rubric, backend, entailment=entailment)
