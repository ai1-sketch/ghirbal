"""End-to-end: parse a real text CV, then score it (ingestion + scoring seam)."""

from __future__ import annotations

import json

import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest, analyze_cv
from ghirbal.domain.errors import UnsupportedFormat
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory


def _rubric() -> Rubric:
    return Rubric(
        requirements=(Requirement("r1", "python", RequirementCategory.MUST_HAVE),),
        version="v1",
        approved=True,
    )


def test_analyze_text_cv_end_to_end() -> None:
    data = b"Python developer with 6 years experience.\n\nLed a team of five."
    backend = FakeInferenceBackend(
        canned_text=json.dumps(
            {
                "requirements": [
                    {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]}
                ]
            }
        )
    )
    request = AnalyzeCvRequest("cv1", data, "cv.txt", _rubric())
    card = analyze_cv(request, TextDocumentParser(), backend)
    assert card.coverage.percent == 100.0  # B1 is the first paragraph — a valid anchor
    assert card.needs_review is False


def test_unsupported_format_is_rejected() -> None:
    with pytest.raises(UnsupportedFormat):
        TextDocumentParser().parse(b"x", "cv.pdf")
