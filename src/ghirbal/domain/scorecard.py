"""The immutable, evidence-anchored result of one analysis (ADR-0004, R-DATA-2)."""

from __future__ import annotations

from dataclasses import dataclass

from ghirbal.domain.value_objects import (
    BlockId,
    Coverage,
    GroundingRegime,
    ProvenanceTrust,
    Verdict,
)


@dataclass(frozen=True)
class Provenance:
    """Stamped on every scorecard so results are comparable only when it matches (INV-6).

    ``model_trust`` says whether ``model_sha256`` was VERIFIED against the served bytes or merely
    asserted — so an unverifiable hash can never masquerade as a proven one (structural, not a doc).
    ``grounding`` says whether the ADR-0027 evidence check was RUNNING — so a scorecard the checker
    never saw can never be mistaken for one it examined and passed. Both record a regime, not a
    guarantee.
    """

    model_id: str
    model_sha256: str
    rubric_version: str
    prompt_version: str
    schema_version: str
    model_trust: ProvenanceTrust = ProvenanceTrust.UNVERIFIED
    grounding: GroundingRegime = GroundingRegime.UNAVAILABLE


@dataclass(frozen=True)
class ScoredRequirement:
    requirement_id: str
    verdict: Verdict
    evidence_block_ids: tuple[BlockId, ...]  # validated anchors only (INV-3)
    evidence_quotes: tuple[str, ...]  # the anchored block TEXTS — the applicant's claim (INV-3)


@dataclass(frozen=True)
class Scorecard:
    cv_id: str
    scored: tuple[ScoredRequirement, ...]
    coverage: Coverage
    provenance: Provenance
    needs_review: bool
