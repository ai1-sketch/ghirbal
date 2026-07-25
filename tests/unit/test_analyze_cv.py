"""End-to-end: parse a real text CV, then score it (ingestion + scoring seam)."""

from __future__ import annotations

import hashlib
import json

import pytest

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest, analyze_cv
from ghirbal.domain.cv import segment_blocks
from ghirbal.domain.errors import ResourceLimitExceeded, UnsupportedFormat
from ghirbal.domain.limits import MAX_CV_BLOCKS
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory, RequirementId, RubricVersion


def test_single_newline_lines_become_separate_blocks() -> None:
    # PDF/plain-text CVs use single newlines, not blank lines — each line must be its own
    # addressable block, or every requirement anchors to one giant block (core review, INV-3).
    blocks = segment_blocks("Python developer\nLed a team\nBuilt pipelines")
    assert [b.text for b in blocks] == ["Python developer", "Led a team", "Built pipelines"]


def test_blank_line_separated_input_is_unchanged() -> None:
    assert len(segment_blocks("Python developer\n\nLed a team")) == 2


def test_an_absurd_block_count_fails_closed_not_a_pathological_grammar() -> None:
    # The byte/char caps bound SIZE, not the block COUNT; a many-tiny-lines CV would blow up the
    # per-CV grammar + worst-case sizing and could stall the shared llama-server for a whole run
    # (re-audit). Over the cap is a review row, like the other budgets (INV-4), not a silent hang.
    ok = "\n".join("x" for _ in range(MAX_CV_BLOCKS))
    assert len(segment_blocks(ok)) == MAX_CV_BLOCKS  # exactly at the cap is fine
    with pytest.raises(ResourceLimitExceeded):
        segment_blocks("\n".join("x" for _ in range(MAX_CV_BLOCKS + 1)))


def _rubric() -> Rubric:
    return Rubric(
        requirements=(Requirement(RequirementId("r1"), "python", RequirementCategory.MUST_HAVE),),
        version=RubricVersion("v1"),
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
    assert card.provenance.extractor == "text/1"
    expected_hash = hashlib.sha256(data).hexdigest()
    assert card.provenance.input_hash == expected_hash
    assert analyze_cv(request, TextDocumentParser(), backend).provenance.input_hash == expected_hash


def test_unsupported_format_is_rejected() -> None:
    with pytest.raises(UnsupportedFormat):
        TextDocumentParser().parse(b"x", "cv.pdf")
