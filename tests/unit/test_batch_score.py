"""Batch scoring: N CVs vs one rubric; an unreadable CV is a review row, not a drop (Phase 2)."""

from __future__ import annotations

import json
import threading

from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import InMemoryScorecardRepository
from ghirbal.application.ports.inference import InferenceRequest, InferenceResult
from ghirbal.application.use_cases.batch_score import (
    AnalysisPorts,
    Band,
    BandSummary,
    BatchCv,
    BatchItem,
    BatchItemError,
    BatchOutcome,
    _categorize,
    classify_band,
    score_batch,
)
from ghirbal.domain.cv import Block, ParseResult
from ghirbal.domain.errors import (
    BackendTimeout,
    BackendUnavailable,
    InvalidBackendResponse,
    PersistenceError,
    ResourceLimitExceeded,
    UnsupportedFormat,
)
from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.value_objects import (
    BlockId,
    RequirementCategory,
    RequirementId,
    RubricVersion,
)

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
        (Requirement(RequirementId("R1"), "python", RequirementCategory.MUST_HAVE),),
        RubricVersion("v1"),
        approved=True,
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
    # a review row carrying the CATEGORY (UnsupportedFormat -> unreadable), not raw str(exc)
    assert by_id["bad"].scorecard_id is None
    assert by_id["bad"].error == BatchItemError.UNREADABLE.value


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
    assert all(i.scorecard_id is None for i in result.items)  # both are review rows
    # a non-GhirbalError maps to OTHER — the raw "database or disk is full" text is NOT user-facing
    assert all(i.error == BatchItemError.OTHER.value for i in result.items)


def _item(summary: BandSummary | None, error: str | None = None) -> BatchItem:
    return BatchItem("id", "cv.txt", None if error else "sc", error, summary)


def test_classify_band_priority_ladder() -> None:
    assert classify_band(_item(BandSummary(90.0, False, False))) is Band.NO_GAP
    assert classify_band(_item(BandSummary(None, True, False))) is Band.NEEDS_REVIEW
    # must_have_gap implies needs_review, so a gap is checked FIRST or its band is always empty:
    assert classify_band(_item(BandSummary(40.0, True, True))) is Band.MUST_HAVE_GAP
    assert classify_band(_item(None, error="unreadable")) is Band.UNREADABLE
    assert classify_band(_item(None)) is Band.NEEDS_REVIEW  # defensive: never NO_GAP (INV-4)


def test_zero_coverage_is_never_no_gap() -> None:
    # A nice-only rubric has no must_have_gap to catch a zero-fit candidate, so a 0%-coverage
    # candidate (met NOTHING, no review flag) must NOT land in the no-gap band (red-team).
    assert classify_band(_item(BandSummary(0.0, False, False))) is Band.NEEDS_REVIEW
    assert classify_band(_item(BandSummary(0.1, False, False))) is Band.NO_GAP  # any real fit is OK


def test_classify_band_is_total_over_every_combination() -> None:
    # Every candidate lands in exactly one band — no None, so nobody is ever dropped (INV-5).
    for gap in (True, False):
        for rev in (True, False):
            assert classify_band(_item(BandSummary(None, rev, gap))) in Band


# ---- failure CATEGORY (F032/F036): a typed, PII-safe category, never raw str(exc) ----


def test_categorize_maps_each_error_family_to_its_category() -> None:
    assert _categorize(BackendTimeout("x")) is BatchItemError.TIMEOUT
    assert _categorize(BackendUnavailable("x")) is BatchItemError.MODEL_UNAVAILABLE
    assert _categorize(PersistenceError("x")) is BatchItemError.STORAGE
    assert _categorize(UnsupportedFormat("x")) is BatchItemError.UNREADABLE
    assert _categorize(ResourceLimitExceeded("x")) is BatchItemError.UNREADABLE
    # A model that ANSWERS with garbage is not a dead server — OTHER, so it never trips the breaker.
    assert _categorize(InvalidBackendResponse("x")) is BatchItemError.OTHER
    assert _categorize(RuntimeError("x")) is BatchItemError.OTHER  # any non-GhirbalError


def test_error_field_is_a_category_never_raw_exception_text() -> None:
    # The recruiter-facing field must carry the category, not str(exc), which can leak CV text.
    ports = AnalysisPorts(
        _DiskFullParser(), FakeInferenceBackend(canned_text=_CANNED), InMemoryScorecardRepository()
    )
    (item,) = score_batch((_cv("a"),), _rubric(), ports).items
    assert item.error == BatchItemError.OTHER.value
    assert "disk" not in (item.error or "")  # the raw "database or disk is full" message is gone


# ---- cooperative cancel (F001/F047): stop BETWEEN CVs, keep the partial roster ----


def test_cancel_between_cvs_stops_early_and_keeps_partial_results() -> None:
    # The cancel is set the moment the first CV finishes (via on_progress); the loop must check it
    # BEFORE starting the second CV and stop — the already-scored CV stays in the roster (INV-5).
    cancel = threading.Event()
    result = score_batch(
        (_cv("a"), _cv("b"), _cv("c")),
        _rubric(),
        _ports(),
        cancel=cancel,
        on_progress=lambda _d, _t: cancel.set(),
    )
    assert result.outcome is BatchOutcome.CANCELLED
    assert len(result.items) == 1  # only "a" was scored; "b"/"c" never started
    assert result.items[0].cv_id == "a" and result.items[0].scorecard_id is not None


def test_no_cancel_signal_completes_normally() -> None:
    result = score_batch((_cv("a"), _cv("b")), _rubric(), _ports(), cancel=threading.Event())
    assert result.outcome is BatchOutcome.COMPLETED and len(result.items) == 2


# ---- circuit breaker (F008/F032): a dead model stops the batch, it does not fake 200 rows ----


class _DeadBackend:
    """Every inference fails as if the model server has gone away (a transport error)."""

    def infer(self, request: InferenceRequest) -> InferenceResult:
        _ = request
        raise BackendUnavailable("connection refused")

    def health(self) -> bool:
        return False


class _FlakyBackend:
    """Fails on the given call indices (a transient blip), scores normally otherwise."""

    def __init__(self, fail_on: set[int]) -> None:
        self._fail_on = fail_on
        self._calls = 0
        self._ok = FakeInferenceBackend(canned_text=_CANNED)

    def infer(self, request: InferenceRequest) -> InferenceResult:
        index = self._calls
        self._calls += 1
        if index in self._fail_on:
            raise BackendTimeout("slow")
        return self._ok.infer(request)

    def health(self) -> bool:
        return True


def test_circuit_breaker_stops_after_consecutive_backend_failures() -> None:
    # A 10-CV batch against a dead server must STOP at the threshold, not burn all 10 into fake rows
    # (F008/F032). The scored-so-far (none here) stay; the outcome tells the runner to FAIL the job.
    ports = AnalysisPorts(TextDocumentParser(), _DeadBackend(), InMemoryScorecardRepository())
    result = score_batch(tuple(_cv(str(i)) for i in range(10)), _rubric(), ports)
    assert result.outcome is BatchOutcome.MODEL_UNAVAILABLE
    assert len(result.items) == 3  # exactly the threshold, not 10 (the rest never ran)
    assert all(i.error == BatchItemError.MODEL_UNAVAILABLE.value for i in result.items)


def test_a_single_transient_failure_never_trips_the_breaker() -> None:
    # One blip resets the consecutive counter, so the batch completes normally — a slow/flaky model
    # is NOT a dead one (F032). The blip is still an honest review row with its TIMEOUT category.
    ports = AnalysisPorts(TextDocumentParser(), _FlakyBackend({0}), InMemoryScorecardRepository())
    result = score_batch(tuple(_cv(str(i)) for i in range(5)), _rubric(), ports)
    assert result.outcome is BatchOutcome.COMPLETED
    assert len(result.items) == 5  # nothing dropped (INV-5)
    assert result.items[0].error == BatchItemError.TIMEOUT.value
    assert all(i.scorecard_id is not None for i in result.items[1:])
