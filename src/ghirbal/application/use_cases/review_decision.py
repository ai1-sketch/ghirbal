"""Turn the grounding findings into a scored card's review status (F091, ADR-0027).

Split out of score_cv so the use-case ORCHESTRATES — think, resolve, compute coverage — and
delegates the cause-by-cause detail here (R-CODE-5). Two pure derivations of already-computed
facts, both reading the same GroundingFindings: the DISTINCT causes that route the card to a human,
and the REGIME recording whether the grounding check was running when the card was produced.
Neither ever changes a verdict or the number (INV-2) — they only characterize the card.
"""

from __future__ import annotations

from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.use_cases.grounding import GroundingFindings
from ghirbal.domain.scorecard import ScoredRequirement
from ghirbal.domain.value_objects import Coverage, GroundingRegime, ReviewReason, Verdict


def grounding_regime(
    checker: EntailmentChecker | None, findings: GroundingFindings
) -> GroundingRegime:
    if checker is None:
        return GroundingRegime.UNAVAILABLE
    if findings.errored_requirement_ids:
        return GroundingRegime.DEGRADED
    return GroundingRegime.ACTIVE


def review_reasons(
    injection_suspected: bool,
    grounding: GroundingFindings,
    coverage: Coverage,
    scored: list[ScoredRequirement],
) -> frozenset[ReviewReason]:
    """Every DISTINCT fail-closed cause that routes this card to a human (F053).

    The single source of the review decision: score_cv derives ``needs_review = bool(...)`` of this
    set, so the durable per-card record and the flag can never disagree (INV-4). Kept as its own
    unit so score_cv orchestrates rather than also doing the cause-by-cause detail work (R-CODE-5).
    Each branch mirrors exactly one condition that used to be OR'd inline — behaviour is identical.
    """
    reasons: set[ReviewReason] = set()
    if injection_suspected:  # a DETECTED prompt attack → review (best-effort; evadable, ADR-0025)
        reasons.add(ReviewReason.INJECTION_SUSPECTED)
    if grounding.ungrounded_requirement_ids:  # a claim its own evidence does not support (ADR-0027)
        reasons.add(ReviewReason.UNGROUNDED_EVIDENCE)
    if grounding.errored_requirement_ids:  # a claiming verdict the checker could not verify (INV-4)
        reasons.add(ReviewReason.GROUNDING_ERROR)
    if coverage.percent is None:  # nothing assessable — never a silent zero (INV-4)
        reasons.add(ReviewReason.COVERAGE_UNKNOWN)
    if coverage.must_have_gap:  # a mandatory requirement not clearly met (ADR-0015)
        reasons.add(ReviewReason.MUST_HAVE_GAP)
    if any(s.verdict is Verdict.UNASSESSABLE for s in scored):
        reasons.add(ReviewReason.UNASSESSABLE_VERDICT)
    return frozenset(reasons)
