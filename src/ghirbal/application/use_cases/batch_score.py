"""Use-case: score a batch of CVs against ONE approved rubric (ADR-0016, Phase 2).

Loops the single-CV analysis over many CVs. A CV that can't be read becomes a first-class result
flagged for the human, never a silent drop or a crash of the whole batch (INV-4/5). Progress is
reported so the caller can poll done/total while the batch runs unattended.
"""

from __future__ import annotations

import logging
import threading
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
from ghirbal.domain.errors import (
    BackendTimeout,
    BackendUnavailable,
    ExtractionError,
    InvalidBlockIds,
    PersistenceError,
    ResourceLimitExceeded,
    UnsupportedFormat,
)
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
    """Code-computed scalars the roster needs to band a candidate without re-fetching the scorecard.

    `percent` is `Coverage.percent` — computed in code, never a model number (INV-2/3); stays `None`
    when nothing was assessable, never coalesced to 0 (INV-4). Carried on the item so the roster and
    export can band every candidate from one query (ADR-0016).
    """

    percent: float | None
    needs_review: bool
    must_have_gap: bool


class BatchItemError(Enum):
    """Why a CV became a review row instead of a scorecard — a coarse, PII-SAFE category the UI can
    localise, NEVER the raw ``str(exc)`` shown as "could not read the CV" (F032/F036).

    The category is what the item carries (as its wire value, like ``JobStatus`` on a job); the raw
    exception text can hold CV content and stays out of the user-facing field (R-PII-1). One wire
    string per cause so the browser can branch without re-deriving it (JS-contract style).
    """

    UNREADABLE = "unreadable"  # the CV file couldn't be parsed into blocks — look at the file
    MODEL_UNAVAILABLE = "model_unavailable"  # the local model server could not be reached
    TIMEOUT = "timeout"  # the model server did not answer in time
    STORAGE = "storage"  # the scorecard could not be persisted
    OTHER = "other"  # an unexpected failure — the exc_type is in the logs (PII-safe), not here


@dataclass(frozen=True)
class BatchItem:
    cv_id: str
    filename: str
    scorecard_id: str | None  # set when scored
    # A BatchItemError value (not raw str(exc), R-PII-1) when the CV couldn't be scored — a
    # first-class review row (INV-5). Carried as the wire string, the sibling of JobStatus on a job.
    error: str | None
    summary: BandSummary | None  # set when scored; None on an error row (pairs with scorecard_id)


class BatchOutcome(Enum):
    """How a batch run ended — the runner maps this to a TERMINAL job state (INV-4). Decided in
    ``score_batch``, where the loop lives; a projection of what happened, not a new judgment.

    Every early stop is honest and bounded: the partial items already scored are kept (INV-5), and
    the caller learns WHY the loop stopped instead of silently finishing DONE with fake rows.
    """

    COMPLETED = "completed"  # every CV was attempted (review rows included)
    CANCELLED = "cancelled"  # a cooperative cancel was signalled between CVs (F001/F047)
    MODEL_UNAVAILABLE = "model_unavailable"  # circuit breaker: repeated transport failures (F032)


@dataclass(frozen=True)
class BatchResult:
    items: tuple[BatchItem, ...]
    # Why the loop ended. Defaults to COMPLETED so every existing caller/constructor is unchanged;
    # the runner reads it to pick the terminal job state (done | cancelled | failed).
    outcome: BatchOutcome = BatchOutcome.COMPLETED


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


# The exceptions that mean "the CV file itself couldn't be turned into a scorecard" — a review row
# the recruiter resolves by looking at the file, not a system fault (F036). ResourceLimitExceeded
# is here too: an over-budget input is rejected per-CV, the same input-side outcome as a parse fail.
_UNREADABLE_ERRORS = (ExtractionError, UnsupportedFormat, InvalidBlockIds, ResourceLimitExceeded)

# The per-CV categories that mean the model server itself is failing (not this CV). Only THESE feed
# the circuit breaker — a garbage response (InvalidBackendResponse -> OTHER) is the model answering,
# not a dead server, so it never counts.
_TRANSPORT_ERRORS = frozenset(
    {BatchItemError.MODEL_UNAVAILABLE.value, BatchItemError.TIMEOUT.value}
)
# Stop after this many CONSECUTIVE transport failures: past this the server is DOWN, not flaky, and
# every remaining CV would only parse-then-fail-infer into a fake row (F008/F032). Small on purpose
# — a single blip resets the counter (see the loop), so one transient failure never trips it.
_CIRCUIT_BREAKER_THRESHOLD = 3


def _categorize(exc: Exception) -> BatchItemError:
    """Map a per-CV failure to a coarse, PII-safe category — never the raw ``str(exc)`` (R-PII-1).

    Order matters only for subclasses; these families are disjoint. An unrecognised error (a
    non-GhirbalError, or a garbage backend response) is OTHER, never mis-labelled as unreadable.
    """
    if isinstance(exc, BackendTimeout):
        return BatchItemError.TIMEOUT
    if isinstance(exc, BackendUnavailable):
        return BatchItemError.MODEL_UNAVAILABLE
    if isinstance(exc, PersistenceError):
        return BatchItemError.STORAGE
    if isinstance(exc, _UNREADABLE_ERRORS):
        return BatchItemError.UNREADABLE
    return BatchItemError.OTHER


def score_batch(
    cvs: tuple[BatchCv, ...],
    rubric: Rubric,
    ports: AnalysisPorts,
    *,
    cancel: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> BatchResult:
    total = len(cvs)
    items: list[BatchItem] = []
    consecutive_transport_failures = 0
    for index, cv in enumerate(cvs):
        # Check the cooperative cancel BETWEEN CVs (never mid-inference): the CVs already scored
        # stay in the roster (INV-5) and the loop stops before starting the next one (F001/F047).
        if cancel is not None and cancel.is_set():
            logger.info("event=batch_cancelled done=%s total=%s", len(items), total)
            return BatchResult(tuple(items), BatchOutcome.CANCELLED)
        item = _score_one(cv, rubric, ports, index)
        items.append(item)
        if on_progress is not None:
            on_progress(index + 1, total)
        if item.error in _TRANSPORT_ERRORS:
            consecutive_transport_failures += 1
            if consecutive_transport_failures >= _CIRCUIT_BREAKER_THRESHOLD:
                logger.error("event=batch_circuit_open done=%s total=%s", len(items), total)
                return BatchResult(tuple(items), BatchOutcome.MODEL_UNAVAILABLE)
        else:
            consecutive_transport_failures = 0  # a success (or a non-transport row) resets the run
    return BatchResult(tuple(items), BatchOutcome.COMPLETED)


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
        category = _categorize(exc)
        ext = Path(cv.filename).suffix.lstrip(".").lower() or "other"  # PII-safe: no filename/cv_id
        # Event name kept ("batch_item_unreadable", pinned by the log canary); `category` carries
        # the precise cause and `exc_type` the detail — both PII-safe, so raw str(exc) never logs.
        logger.warning(
            "event=batch_item_unreadable cv_index=%s ext=%s exc_type=%s category=%s",
            cv_index,
            ext,
            type(exc).__name__,
            category.value,
        )
        return BatchItem(cv.cv_id, cv.filename, None, category.value, None)
