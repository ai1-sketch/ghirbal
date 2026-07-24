"""A cut or unattributable generation must never become a verdict (INV-4, ADR-0022 S0).

Until now truncation was caught only by ACCIDENT: the grammar forces EOS, so a cut JSON failed to
parse. ADR-0022's free-generation phase has no such accident — so "the answer finished" must be a
fact the backend reports, and silence must read as "unknown", never "complete".
"""

from __future__ import annotations

import dataclasses

from ghirbal.application.ports.inference import (
    InferenceRequest,
    InferenceResult,
    StopReason,
)
from ghirbal.application.use_cases.rubric_inputs import must_have_drafts
from ghirbal.application.use_cases.score_cv import ParsedCv, score_cv
from ghirbal.domain.cv import segment_blocks
from ghirbal.domain.rubric_assembly import assemble_rubric
from ghirbal.domain.value_objects import Verdict

_CV = segment_blocks("Ahmad Ali\n\nSenior Python developer, 6 years.")
_RUBRIC = dataclasses.replace(assemble_rubric(must_have_drafts("خبرة في Python")), approved=True)
# A judgment that WOULD score 100% if it were trusted — the whole point is that it must not be.
_CONFIDENT = (
    '{"requirements":[{"requirement_id":"R1","verdict":"supported","support_block_ids":["B2"]}]}'
)


class _Backend:
    def __init__(self, stop_reason: StopReason) -> None:
        self._stop_reason = stop_reason

    def infer(self, request: InferenceRequest) -> InferenceResult:
        _ = request
        return InferenceResult(
            text=_CONFIDENT, model_id="fake", model_sha256="0" * 64, stop_reason=self._stop_reason
        )

    def health(self) -> bool:
        return True


def test_complete_answer_is_scored() -> None:
    # The control: the SAME text, when the backend says it finished, scores normally.
    card = score_cv(ParsedCv("cv1", _CV), _RUBRIC, _Backend(StopReason.COMPLETE))
    assert card.scored[0].verdict is Verdict.SUPPORTED
    assert card.needs_review is False


def test_truncated_answer_is_discarded_not_scored() -> None:
    # A cut generation is an UNKNOWN answer, not a cheap one. Even though the text parses into a
    # confident "supported", it must reach a human instead (INV-4) — this is the exact failure mode
    # that would otherwise resurrect a silent, confident score from garbage reasoning.
    card = score_cv(ParsedCv("cv1", _CV), _RUBRIC, _Backend(StopReason.TRUNCATED))
    assert card.scored[0].verdict is Verdict.UNASSESSABLE
    assert card.scored[0].evidence_quotes == ()
    assert card.needs_review is True
    assert card.coverage.percent is None  # never a silent number (INV-4)


def test_unknown_stop_reason_fails_closed() -> None:
    # A backend that does not say why it stopped must never be read as "this answer is whole".
    card = score_cv(ParsedCv("cv1", _CV), _RUBRIC, _Backend(StopReason.UNKNOWN))
    assert card.scored[0].verdict is Verdict.UNASSESSABLE
    assert card.needs_review is True


def test_default_stop_reason_is_unknown_not_complete() -> None:
    # Structural: silence is the least-trusting state, mirroring model_trust. A backend that never
    # sets stop_reason cannot accidentally imply a finished answer.
    result = InferenceResult(text="{}", model_id="m", model_sha256="0" * 64)
    assert result.stop_reason is StopReason.UNKNOWN
