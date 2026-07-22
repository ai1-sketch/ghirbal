"""Batch scoring: N CVs vs one rubric; an unreadable CV is a review row, not a drop (Phase 2)."""

from __future__ import annotations

import json

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.application.use_cases.batch_score import (
    AnalysisPorts,
    Band,
    BandSummary,
    BatchCv,
    BatchItem,
    classify_band,
    score_batch,
)
from ghirbal.domain.cv import Block, ParseResult
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import BlockId, RequirementCategory

_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)
_UNASSESSABLE = json.dumps(
    {"requirements": [{"requirement_id": "R1", "verdict": "unassessable", "support_block_ids": []}]}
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


def test_scored_item_carries_a_band_summary() -> None:
    (item,) = score_batch((_cv("a"),), _rubric(), _ports()).items
    assert item.summary is not None
    assert item.summary.percent == 100.0  # code-computed (one supported must-have), INV-2/3
    assert item.summary.needs_review is False
    assert item.summary.must_have_gap is False


def test_error_item_has_no_summary() -> None:
    # .pdf is unsupported by the text parser -> a review row with no scorecard and no summary.
    (item,) = score_batch((_cv("bad", filename="cv.pdf"),), _rubric(), _ports()).items
    assert item.error is not None and item.scorecard_id is None
    assert item.summary is None  # summary pairs with scorecard_id (INV-4/5)


def test_fail_closed_summary_carries_null_percent_never_zero() -> None:
    ports = AnalysisPorts(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_UNASSESSABLE),
        InMemoryScorecardRepository(),
    )
    (item,) = score_batch((_cv("a"),), _rubric(), ports).items
    assert item.summary is not None
    assert item.summary.percent is None  # fail-closed — NOT 0 (INV-4)
    assert item.summary.needs_review is True
    assert item.summary.must_have_gap is True  # an unjudged must-have is not met (ADR-0015)


def test_progress_is_reported() -> None:
    seen: list[tuple[int, int]] = []
    score_batch(
        (_cv("a"), _cv("b")), _rubric(), _ports(), on_progress=lambda d, t: seen.append((d, t))
    )
    assert seen == [(1, 2), (2, 2)]


def test_empty_batch() -> None:
    assert score_batch((), _rubric(), _ports()).items == ()


class _DiskFullParser:
    """Stands in for a full-disk sqlite error / OOM — a non-GhirbalError from the pipeline."""

    def parse(self, data: bytes, filename: str) -> ParseResult:
        raise RuntimeError("database or disk is full")


class _DuplicateBlockParser:
    def parse(self, data: bytes, filename: str) -> ParseResult:
        _ = data, filename
        return ParseResult(
            (
                Block(BlockId("B1"), "first source block"),
                Block(BlockId("B1"), "second source block"),
            )
        )


def test_ambiguous_parser_block_ids_become_a_visible_review_row() -> None:
    ports = AnalysisPorts(
        _DuplicateBlockParser(),
        FakeInferenceBackend(canned_text=_CANNED),
        InMemoryScorecardRepository(),
    )
    (item,) = score_batch((_cv("ambiguous"),), _rubric(), ports).items
    assert item.error is not None
    assert item.scorecard_id is None
    assert item.summary is None


def test_non_ghirbal_error_is_a_review_row_not_a_batch_wide_crash() -> None:
    # A non-GhirbalError on one CV must not abort the loop or vanish later candidates (INV-4/5).
    ports = AnalysisPorts(
        _DiskFullParser(), FakeInferenceBackend(canned_text=_CANNED), InMemoryScorecardRepository()
    )
    result = score_batch((_cv("a"), _cv("b")), _rubric(), ports)
    assert len(result.items) == 2  # loop completed, nothing dropped
    assert all(i.scorecard_id is None and i.error for i in result.items)  # both are review rows


def _item(summary: BandSummary | None, error: str | None = None) -> BatchItem:
    return BatchItem("id", "cv.txt", None if error else "sc", error, summary)


def test_classify_band_priority_ladder() -> None:
    assert classify_band(_item(BandSummary(90.0, False, False))) is Band.STRONG
    assert classify_band(_item(BandSummary(None, True, False))) is Band.NEEDS_REVIEW
    # must_have_gap implies needs_review, so a gap is checked FIRST or its band is always empty:
    assert classify_band(_item(BandSummary(40.0, True, True))) is Band.MUST_HAVE_GAP
    assert classify_band(_item(None, error="unreadable")) is Band.UNREADABLE
    assert classify_band(_item(None)) is Band.NEEDS_REVIEW  # defensive: never STRONG (INV-4)


def test_zero_coverage_is_never_strong() -> None:
    # A nice-only rubric has no must_have_gap to catch a zero-fit candidate, so a 0%-coverage
    # candidate (met NOTHING, no review flag) must NOT be labeled a "strong match" (red-team).
    assert classify_band(_item(BandSummary(0.0, False, False))) is Band.NEEDS_REVIEW
    assert classify_band(_item(BandSummary(0.1, False, False))) is Band.STRONG  # any real fit is OK


def test_classify_band_is_total_over_every_combination() -> None:
    # Every candidate lands in exactly one band — no None, so nobody is ever dropped (INV-5).
    for gap in (True, False):
        for rev in (True, False):
            assert classify_band(_item(BandSummary(None, rev, gap))) in Band
