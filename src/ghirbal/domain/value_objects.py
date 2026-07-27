"""Pure domain value objects and the coverage computation (INV-2, INV-4, INV-5)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import NewType

BlockId = NewType("BlockId", str)
# The other domain identifiers, each its own zero-cost typing alias (R-CODE-2, banned-smells:
# primitive obsession -> NewType). requirement_id ("R1") and block_id ("B1") flow through the SAME
# score_cv functions as near-identical short strings, so a swapped id is exactly what pyright could
# not catch while all were bare str. A NewType(str) IS the str at runtime, so nothing changes.
RequirementId = NewType("RequirementId", str)  # a rubric requirement's id ("R1")
CvId = NewType("CvId", str)  # the candidate/CV identity a scorecard is for
RubricVersion = NewType("RubricVersion", str)  # a rubric's content-hash version (INV-6)
ScorecardId = NewType("ScorecardId", str)  # the stored scorecard's row id

# The "no hash" sentinel: a model file's SHA-256 is 64 hex chars, so all-zeros can never collide
# with a real digest. Single-sourced here (settings default, the supervisor's mismatch-skip, the
# composition trust decision, and the fake backend all refer to THIS, not a re-typed literal).
ZERO_SHA256 = "0" * 64

# The provenance "not known" sentinel: a scorecard field whose source the app could not identify
# (no model wired, an old row, the fake backend). Single-sourced here like ZERO_SHA256 so every
# layer that stamps or reads provenance compares the SAME token — a casing drift ("Unknown") would
# split INV-6 comparability silently.
UNKNOWN_PROVENANCE = "unknown"


class ProvenanceTrust(Enum):
    """How far the model_sha256 on a scorecard can be TRUSTED (INV-6). The distinction is
    structural, not documentary: a consumer reads the level, never infers it from a comment."""

    VERIFIED = "verified"  # the app hashed the exact bytes it served (the supervisor path)
    ASSERTED = "asserted"  # an operator-configured SHA we could NOT verify (bring-your-own-server)
    UNVERIFIED = "unverified"  # no usable model hash — no model, the fake backend, or unset


class GroundingRegime(Enum):
    """Whether the ADR-0027 grounding check was RUNNING when this scorecard was produced.

    It records the REGIME, never a guarantee — the distinction is the whole point. ``ACTIVE`` says a
    checker was wired, every claiming verdict was put to it, and none of those checks errored; it
    does NOT say every claim was verified. A requirement asking for an amount ("5+ years",
    "خمس سنوات") is deliberately declined as UNKNOWN. ``DEGRADED`` says at least one claiming
    verdict could not be checked. Reading ACTIVE as "this claim was proven" would be exactly the
    over-claim ``ProvenanceTrust`` exists to prevent, so it must not be read that way.

    Its purpose is narrow and real: without it, a scorecard from an install that never had the
    checker is indistinguishable from one the checker examined and passed (INV-6 comparability).
    """

    ACTIVE = "active"  # checker wired; no claiming check errored (UNKNOWN abstentions are allowed)
    DEGRADED = "degraded"  # checker wired; at least one claiming check could not run (INV-4/6)
    UNAVAILABLE = "unavailable"  # no checker configured — the check never ran


class Verdict(Enum):
    """How a single job requirement is judged against a CV (ADR-0004)."""

    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"
    UNASSESSABLE = "unassessable"


# A verdict that CLAIMS the CV shows something must point at WHERE; one that says the CV shows
# nothing must point at nothing. "No evidence" plus 84 quotes is not a judgment, it is a
# contradiction — and the model did exactly that once nothing enforced it (ADR-0022). This is a rule
# about what a verdict MEANS, so it lives beside the enum, not in the grammar that renders it. It
# constrains the SHAPE of an answer, never the judgment: all five verdicts stay freely available.
CITING_VERDICTS: frozenset[Verdict] = frozenset(
    {Verdict.SUPPORTED, Verdict.PARTIAL, Verdict.CONTRADICTED}
)
# Derived, never re-typed: the two sets are total and disjoint BY CONSTRUCTION, so a verdict added
# to the enum tomorrow can never silently become unrepresentable — it lands here and cites nothing.
NON_CITING_VERDICTS: frozenset[Verdict] = frozenset(Verdict) - CITING_VERDICTS


def requires_evidence(verdict: Verdict) -> bool:
    """Whether this verdict must be anchored to at least one block (INV-3)."""
    return verdict in CITING_VERDICTS


class ReviewReason(Enum):
    """WHY a scorecard was routed to a human — the durable, per-card record of which fail-closed
    cause fired (F053). ``needs_review`` is the OR of these; keeping the causes turns the tool's own
    detection into evidence the reviewer can act on, because they demand DIFFERENT human action: an
    injection attempt means inspect the file for hidden instructions, an unassessable requirement
    means a different follow-up entirely. Folding them into one bit discards decision-relevant
    evidence the append-only record (R-DATA-2) could never recover. Each value maps to exactly one
    branch of score_cv's needs_review computation, so the set being non-empty EQUALS needs_review
    for a freshly-scored card — one source, never a re-derivation that can drift (INV-4)."""

    INJECTION_SUSPECTED = "injection_suspected"  # a DETECTED prompt attack (best-effort, ADR-0025)
    UNGROUNDED_EVIDENCE = "ungrounded_evidence"  # a claim its own cited text does not entail (0027)
    GROUNDING_ERROR = "grounding_error"  # a claiming verdict the checker could not run on (INV-4)
    COVERAGE_UNKNOWN = "coverage_unknown"  # nothing assessable — percent is None, never 0 (INV-4)
    MUST_HAVE_GAP = "must_have_gap"  # a mandatory requirement not clearly met (ADR-0015)
    UNASSESSABLE_VERDICT = "unassessable_verdict"  # a requirement the model could not judge


class RequirementCategory(Enum):
    MUST_HAVE = "must_have"
    NICE_TO_HAVE = "nice_to_have"


class RubricSource(Enum):
    """Where a requirement came from (ADR-0015). Shown at the approval gate; scoring ignores it."""

    TYPED = "typed"  # human-authored — authorship counts as approval (INV-8)
    JD_EXTRACTED = "jd_extracted"  # model-proposed from a JD — the human must approve it


# Points each verdict contributes. UNASSESSABLE is intentionally absent: it is
# excluded from the denominator entirely, never treated as zero (INV-4).
# POLICY AXIS (INV-6): these values, the round() in compute_coverage, and the must_have_gap rule ARE
# the coverage semantics — changing any of them makes old and new scorecards disagree on percent for
# IDENTICAL verdicts, so bump Provenance.schema_version alongside any change here to keep matching-
# provenance comparability honest (ADR-0015 tightened must_have_gap once already).
_POINTS: dict[Verdict, float] = {
    Verdict.SUPPORTED: 1.0,
    Verdict.PARTIAL: 0.5,
    Verdict.UNSUPPORTED: 0.0,
    Verdict.CONTRADICTED: 0.0,
}

# Coverage is a percentage: the scale factor AND the upper bound, single-sourced (INV-2).
_MAX_PERCENT = 100.0


@dataclass(frozen=True)
class RequirementResult:
    requirement_id: RequirementId
    category: RequirementCategory
    verdict: Verdict
    weight: float = 1.0

    def __post_init__(self) -> None:
        # Make illegal states unrepresentable at the boundary (R-CODE-2). A NaN
        # weight would otherwise slip past a `< 0` check and poison coverage (INV-4).
        if not math.isfinite(self.weight) or self.weight < 0:
            raise ValueError(f"weight must be a finite, non-negative number, got {self.weight}")


@dataclass(frozen=True)
class Coverage:
    """Computed-in-code coverage — never emitted by the model (INV-2)."""

    percent: float | None  # None when nothing was assessable (fail-closed, INV-4)
    assessed: int
    unassessable: int
    must_have_gap: bool

    def __post_init__(self) -> None:
        # Make an IMPOSSIBLE coverage unrepresentable (R-CODE-2): a tampered/stored row with
        # negative counts or a percent outside 0..100 must fail closed to CorruptScorecard at the
        # read boundary (INV-4/9), never be served as an authoritative number. compute_coverage
        # already only produces valid values; here it becomes a type-level guarantee.
        if self.assessed < 0 or self.unassessable < 0:
            raise ValueError(f"coverage counts must be >= 0: {self.assessed}, {self.unassessable}")
        if self.percent is not None and (
            not math.isfinite(self.percent) or not 0.0 <= self.percent <= _MAX_PERCENT
        ):
            raise ValueError(f"coverage percent must be None or in 0..100, got {self.percent}")


def compute_coverage(results: list[RequirementResult]) -> Coverage:
    """Aggregate per-requirement verdicts into a coverage figure, in code.

    UNASSESSABLE requirements are excluded from the score (INV-4). If nothing is
    assessable — or the assessable weights sum to zero — ``percent`` is ``None``
    (fail-closed, never a silent zero or a crash). A missing MUST_HAVE is flagged,
    never auto-rejected (INV-5).
    """
    assessable = [r for r in results if r.verdict is not Verdict.UNASSESSABLE]
    unassessable = len(results) - len(assessable)
    # A hard gate that is not CLEARLY met is a gap: anything other than SUPPORTED on a must-have
    # (incl. PARTIAL and UNASSESSABLE) must reach the human — a partly-met mandatory requirement
    # is not met, an unjudgeable one is not confirmed (ADR-0015; was silently passing on PARTIAL).
    must_have_gap = any(
        r.category is RequirementCategory.MUST_HAVE and r.verdict is not Verdict.SUPPORTED
        for r in results
    )

    total = sum(r.weight for r in assessable)
    if not assessable or total <= 0:
        return Coverage(None, len(assessable), unassessable, must_have_gap)

    earned = sum(_POINTS[r.verdict] * r.weight for r in assessable)
    percent = round(_MAX_PERCENT * earned / total, 1)
    return Coverage(percent, len(assessable), unassessable, must_have_gap)
