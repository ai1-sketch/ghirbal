"""HTTP request/response models and the mapping to/from the domain (R-ARCH-6).

The API shape is versioned independently of the domain; nothing here leaks into
the core.
"""

from __future__ import annotations

from pydantic import BaseModel

from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import RequirementCategory, Verdict


class RequirementIn(BaseModel):
    id: str
    text: str
    category: RequirementCategory
    weight: float = 1.0


class RubricIn(BaseModel):
    requirements: list[RequirementIn]
    version: str
    approved: bool = False

    def to_domain(self) -> Rubric:
        return Rubric(
            requirements=tuple(
                Requirement(r.id, r.text, r.category, r.weight) for r in self.requirements
            ),
            version=self.version,
            approved=self.approved,
        )


class AnalyzeRequest(BaseModel):
    cv_id: str
    filename: str
    content: str
    rubric: RubricIn


class ScoredRequirementOut(BaseModel):
    requirement_id: str
    verdict: Verdict
    evidence_block_ids: list[str]


class CoverageOut(BaseModel):
    percent: float | None
    assessed: int
    unassessable: int
    must_have_gap: bool


class ProvenanceOut(BaseModel):
    model_id: str
    model_sha256: str
    rubric_version: str
    prompt_version: str
    schema_version: str


class ScorecardOut(BaseModel):
    scorecard_id: str
    cv_id: str
    needs_review: bool
    coverage: CoverageOut
    provenance: ProvenanceOut
    scored: list[ScoredRequirementOut]


def to_response(scorecard_id: str, card: Scorecard) -> ScorecardOut:
    return ScorecardOut(
        scorecard_id=scorecard_id,
        cv_id=card.cv_id,
        needs_review=card.needs_review,
        coverage=CoverageOut(
            percent=card.coverage.percent,
            assessed=card.coverage.assessed,
            unassessable=card.coverage.unassessable,
            must_have_gap=card.coverage.must_have_gap,
        ),
        provenance=ProvenanceOut(
            model_id=card.provenance.model_id,
            model_sha256=card.provenance.model_sha256,
            rubric_version=card.provenance.rubric_version,
            prompt_version=card.provenance.prompt_version,
            schema_version=card.provenance.schema_version,
        ),
        scored=[
            ScoredRequirementOut(
                requirement_id=s.requirement_id,
                verdict=s.verdict,
                evidence_block_ids=[str(b) for b in s.evidence_block_ids],
            )
            for s in card.scored
        ],
    )
