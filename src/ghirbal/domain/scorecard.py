"""The immutable, evidence-anchored result of one analysis (ADR-0004, R-DATA-2)."""

from __future__ import annotations

from dataclasses import dataclass

from ghirbal.domain.value_objects import (
    UNKNOWN_PROVENANCE,
    BlockId,
    Coverage,
    CvId,
    GroundingRegime,
    ProvenanceTrust,
    RequirementId,
    ReviewReason,
    RubricVersion,
    Verdict,
    requires_evidence,
)


@dataclass(frozen=True)
class Provenance:
    """Stamped on every scorecard so results are comparable only when it matches (INV-6).

    ``model_trust`` says whether ``model_sha256`` was VERIFIED against the served bytes or merely
    asserted — so an unverifiable hash can never masquerade as a proven one (structural, not a doc).
    ``grounding`` records whether the ADR-0027 evidence check was unavailable, active without an
    execution error, or degraded by one. A scorecard the checker never saw cannot be mistaken for
    one it examined cleanly. Both provenance fields record a regime, not a guarantee. The remaining
    strings identify the exact inference, extraction, and input configuration named by INV-6.
    """

    model_id: str
    model_sha256: str
    rubric_version: RubricVersion  # real domain id (Rubric.version), typed across the boundary
    prompt_version: str
    schema_version: str
    model_trust: ProvenanceTrust = ProvenanceTrust.UNVERIFIED
    grounding: GroundingRegime = GroundingRegime.UNAVAILABLE
    model_quantization: str = UNKNOWN_PROVENANCE
    llama_cpp_build: str = UNKNOWN_PROVENANCE
    extractor: str = UNKNOWN_PROVENANCE
    input_hash: str = UNKNOWN_PROVENANCE


@dataclass(frozen=True)
class ScoredRequirement:
    requirement_id: RequirementId
    verdict: Verdict
    evidence_block_ids: tuple[BlockId, ...]  # validated anchors only (INV-3)
    evidence_quotes: tuple[str, ...]  # the anchored block TEXTS — the applicant's claim (INV-3)

    def __post_init__(self) -> None:
        # The verdict<->evidence coupling, made unrepresentable (R-CODE-2): a "no evidence" verdict
        # carrying a fabricated quote, a claim with nothing behind it, or quotes that don't match
        # their anchors are all impossible states. score_cv._resolve already guarantees this for a
        # freshly-scored card; here it becomes a type-level fact, so a tampered stored row fails
        # closed to CorruptScorecard at the read boundary instead of being served (INV-3/4/9).
        if len(self.evidence_quotes) != len(self.evidence_block_ids):
            raise ValueError("each evidence block id must resolve to exactly one quote (INV-3)")
        if requires_evidence(self.verdict) and not self.evidence_block_ids:
            raise ValueError(f"{self.verdict.value} must cite at least one evidence block (INV-3)")
        if not requires_evidence(self.verdict) and self.evidence_block_ids:
            raise ValueError(f"{self.verdict.value} claims nothing, so carries no evidence (INV-3)")


@dataclass(frozen=True)
class Scorecard:
    cv_id: CvId
    scored: tuple[ScoredRequirement, ...]
    coverage: Coverage
    provenance: Provenance
    needs_review: bool
    # WHY the card was flagged (F053). Additive + optional: a row written before this field existed
    # reads back EMPTY (its causes are unknowable, but needs_review is untouched) — never a crash.
    # So the guard below is an IMPLICATION (reasons -> review), not equality: an empty set
    # constrains nothing, keeping old rows readable, while a fresh card sets needs_review=bool(...).
    review_reasons: frozenset[ReviewReason] = frozenset()

    def __post_init__(self) -> None:
        # A card a coverage gap forces to review MUST carry needs_review (INV-4/5): a tampered row
        # with needs_review=False while a must-have is unmet, coverage is unscored, or a verdict is
        # unassessable would be a SILENT clean-pass — the exact auto-pass INV-5 forbids. injection /
        # ungrounded only ever ADD a review, so this implication (not equality) holds for every
        # freshly-scored card; here it becomes a type-level fact, so a tampered stored row fails
        # closed to CorruptScorecard at the read boundary (R-CODE-2, INV-9) — the highest-severity
        # sibling of the Coverage / ScoredRequirement guards, not an odd omission.
        coverage_forces_review = (
            self.coverage.must_have_gap
            or self.coverage.percent is None
            or any(s.verdict is Verdict.UNASSESSABLE for s in self.scored)
        )
        if coverage_forces_review and not self.needs_review:
            raise ValueError("a coverage gap or unassessable verdict must set needs_review (INV-5)")
        # Symmetric guard for the durable reasons (F053): a stored row carrying review CAUSES while
        # claiming needs_review=False would hide a flagged candidate as a clean pass — the same
        # auto-pass tamper the coverage guard blocks, now for the causes injection/ungrounded add
        # (which the coverage guard cannot see). An empty set (an old row) never triggers it.
        if self.review_reasons and not self.needs_review:
            raise ValueError("recorded review reasons require needs_review (INV-4/5)")
