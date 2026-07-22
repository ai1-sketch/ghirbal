"""Use-case: score a batch of CVs against ONE approved rubric (ADR-0016, Phase 2).

Loops the single-CV analysis over many CVs. A CV that can't be read becomes a first-class result
flagged for the human, never a silent drop or a crash of the whole batch (INV-4/5). Progress is
reported so the caller can poll done/total while the batch runs unattended.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.domain.rubric import Rubric

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AnalysisPorts:
    parser: DocumentParser
    backend: InferenceBackend
    repo: ScorecardRepository
    # Optional (ADR-0027): absent -> the grounding check is a no-op, never a silent pass.
    entailment: EntailmentChecker | None = None


@dataclass(frozen=True)
class BatchCv:
    cv_id: str
    filename: str
    data: bytes


@dataclass(frozen=True)
class BandSummary:
    """The few code-computed scalars the roster needs to band a candidate WITHOUT re-fetching the

    whole scorecard (ADR-0016). `percent` is `Coverage.percent` — computed in code, never a model
    number (INV-2/3); stays `None` when nothing was assessable, never coalesced to 0 (INV-4).
    """

    percent: float | None
    needs_review: bool
    must_have_gap: bool


@dataclass(frozen=True)
class BatchItem:
    cv_id: str
    filename: str
    scorecard_id: str | None  # set when scored
    error: str | None  # set when the CV couldn't be read — a first-class review row (INV-5)
    summary: BandSummary | None  # set when scored; None on an error row (pairs with scorecard_id)


@dataclass(frozen=True)
class BatchResult:
    items: tuple[BatchItem, ...]


class Band(Enum):
    """Which review section a candidate belongs to (ADR-0017). A projection, not a new judgment."""

    UNREADABLE = "unreadable"  # the CV couldn't be read — a fail-closed review row (INV-4)
    MUST_HAVE_GAP = "must_have_gap"  # a mandatory requirement not clearly met — look here first
    NEEDS_REVIEW = "needs_review"  # injection-suspected / percent None / an unassessable
    # A neutral, FACTUAL band, not a quality verdict (013): scored with positive coverage, no
    # mandatory gap, and nothing flagged. It never asserts "strong" — 0.1% would read as a "strong
    # match" and editorialise the human's decision. The label states what IS true, not how good it
    # is (ADR-0017, evidence-first: القرار لك).
    NO_GAP = "no_gap"


def classify_band(item: BatchItem) -> Band:
    """Place a candidate in exactly one band via a priority ladder — first match wins (ADR-0017).

    ``must_have_gap`` implies ``needs_review`` in the domain, so it is checked FIRST or its band
    would always be empty. Total by construction: every item maps to one band, so no candidate is
    dropped from the roster or the export (INV-5). Fail-closed: an unscored/summary-less item (which
    should not occur — a scored item always carries a summary) lands in needs-review, never no-gap.
    """
    if item.error is not None:
        return Band.UNREADABLE
    if item.summary is None:
        return Band.NEEDS_REVIEW  # defensive: never silently promote an unknown to NO_GAP (INV-4)
    if item.summary.must_have_gap:
        return Band.MUST_HAVE_GAP
    if item.summary.needs_review:
        return Band.NEEDS_REVIEW
    # A 0%-coverage candidate met NOTHING — it must not land in the no-gap band. This only bites a
    # nice-only rubric (no must-haves, so must_have_gap can't catch a zero-fit candidate); the value
    # 0.0 is a genuine computed coverage (not an INV-4 silent zero), but the no-gap band must not
    # imply a clean fit for a candidate the number shows meeting nothing (ADR-0017 x ADR-0022).
    if item.summary.percent is None or item.summary.percent <= 0.0:
        return Band.NEEDS_REVIEW
    return Band.NO_GAP


def score_batch(
    cvs: tuple[BatchCv, ...],
    rubric: Rubric,
    ports: AnalysisPorts,
    on_progress: Callable[[int, int], None] | None = None,
) -> BatchResult:
    total = len(cvs)
    items: list[BatchItem] = []
    for index, cv in enumerate(cvs):
        items.append(_score_one(cv, rubric, ports, index))
        if on_progress is not None:
            on_progress(index + 1, total)
    return BatchResult(tuple(items))


def _score_one(cv: BatchCv, rubric: Rubric, ports: AnalysisPorts, cv_index: int) -> BatchItem:
    try:
        request = AnalyzeCvRequest(cv.cv_id, cv.data, cv.filename, rubric)
        result = analyze_and_store(
            request, ports.parser, ports.backend, ports.repo, entailment=ports.entailment
        )
        card = result.scorecard  # already in hand — carry the band scalars, no re-fetch (ADR-0016)
        summary = BandSummary(card.coverage.percent, card.needs_review, card.coverage.must_have_gap)
        return BatchItem(cv.cv_id, cv.filename, result.scorecard_id, None, summary)
    except Exception as exc:  # noqa: BLE001 — batch boundary (red team HIGH)
        # ANY per-CV failure (an unreadable CV, or a non-GhirbalError like a full-disk sqlite error)
        # becomes a review row, never a silent drop or a batch-wide crash (INV-4/5). Recorded, not
        # swallowed. BaseException (KeyboardInterrupt/SystemExit) still propagates.
        ext = Path(cv.filename).suffix.lstrip(".").lower() or "other"  # PII-safe: no filename/cv_id
        logger.warning(
            "event=batch_item_unreadable cv_index=%s ext=%s exc_type=%s",
            cv_index,
            ext,
            type(exc).__name__,
        )
        return BatchItem(cv.cv_id, cv.filename, None, str(exc) or type(exc).__name__, None)
