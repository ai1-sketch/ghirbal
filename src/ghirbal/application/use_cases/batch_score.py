"""Use-case: score a batch of CVs against ONE approved rubric (ADR-0016, Phase 2).

Loops the single-CV analysis over many CVs. A CV that can't be read becomes a first-class result
flagged for the human, never a silent drop or a crash of the whole batch (INV-4/5). Progress is
reported so the caller can poll done/total while the batch runs unattended.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.domain.rubric import Rubric


@dataclass(frozen=True)
class AnalysisPorts:
    parser: DocumentParser
    backend: InferenceBackend
    repo: ScorecardRepository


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


def score_batch(
    cvs: tuple[BatchCv, ...],
    rubric: Rubric,
    ports: AnalysisPorts,
    on_progress: Callable[[int, int], None] | None = None,
) -> BatchResult:
    total = len(cvs)
    items: list[BatchItem] = []
    for done, cv in enumerate(cvs, start=1):
        items.append(_score_one(cv, rubric, ports))
        if on_progress is not None:
            on_progress(done, total)
    return BatchResult(tuple(items))


def _score_one(cv: BatchCv, rubric: Rubric, ports: AnalysisPorts) -> BatchItem:
    try:
        request = AnalyzeCvRequest(cv.cv_id, cv.data, cv.filename, rubric)
        result = analyze_and_store(request, ports.parser, ports.backend, ports.repo)
        card = result.scorecard  # already in hand — carry the band scalars, no re-fetch (ADR-0016)
        summary = BandSummary(card.coverage.percent, card.needs_review, card.coverage.must_have_gap)
        return BatchItem(cv.cv_id, cv.filename, result.scorecard_id, None, summary)
    except Exception as exc:  # noqa: BLE001 — batch boundary (red team HIGH)
        # ANY per-CV failure (an unreadable CV, or a non-GhirbalError like a full-disk sqlite error)
        # becomes a review row, never a silent drop or a batch-wide crash (INV-4/5). Recorded, not
        # swallowed. BaseException (KeyboardInterrupt/SystemExit) still propagates.
        return BatchItem(cv.cv_id, cv.filename, None, str(exc) or type(exc).__name__, None)
