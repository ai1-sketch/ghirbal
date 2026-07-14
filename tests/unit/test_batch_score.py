"""Batch scoring: N CVs vs one rubric; an unreadable CV is a review row, not a drop (Phase 2)."""

from __future__ import annotations

import json

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.application.use_cases.batch_score import AnalysisPorts, BatchCv, score_batch
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import RequirementCategory

_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)


def _ports() -> AnalysisPorts:
    return AnalysisPorts(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_CANNED),
        InMemoryScorecardRepository(),
    )


def _rubric() -> Rubric:
    return Rubric(
        (Requirement("R1", "python", RequirementCategory.MUST_HAVE),), "v1", approved=True
    )


def _cv(cv_id: str, filename: str = "cv.txt") -> BatchCv:
    return BatchCv(cv_id, filename, b"Python developer.\n\nLed a team.")


def test_scores_every_cv() -> None:
    result = score_batch((_cv("a"), _cv("b"), _cv("c")), _rubric(), _ports())
    assert len(result.items) == 3
    assert all(i.scorecard_id is not None and i.error is None for i in result.items)


def test_unreadable_cv_is_a_review_row_not_a_drop() -> None:
    # .pdf is unsupported by the text parser -> UnsupportedFormat, caught per-CV.
    result = score_batch((_cv("ok"), _cv("bad", filename="cv.pdf")), _rubric(), _ports())
    assert len(result.items) == 2  # nothing dropped (INV-5)
    by_id = {i.cv_id: i for i in result.items}
    assert by_id["ok"].scorecard_id is not None and by_id["ok"].error is None
    assert by_id["bad"].scorecard_id is None and by_id["bad"].error is not None  # a review row


def test_progress_is_reported() -> None:
    seen: list[tuple[int, int]] = []
    score_batch(
        (_cv("a"), _cv("b")), _rubric(), _ports(), on_progress=lambda d, t: seen.append((d, t))
    )
    assert seen == [(1, 2), (2, 2)]


def test_empty_batch() -> None:
    assert score_batch((), _rubric(), _ports()).items == ()
