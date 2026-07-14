"""HTTP request/response models and the mapping to/from the domain (R-ARCH-6).

The API shape is versioned independently of the domain; nothing here leaks into
the core. Inputs are bounded at the edge (R-SEC-2).
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from ghirbal.domain.rubric import Requirement, Rubric
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import RequirementCategory, RubricSource, Verdict

# CV text budget (R-SEC-2). The parser also enforces a byte budget as defense-in-depth.
MAX_CONTENT_CHARS = 200_000
MAX_REQUIREMENTS = 100


class RequirementIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=2000)
    category: RequirementCategory
    weight: float = Field(default=1.0, ge=0, allow_inf_nan=False)


class RubricIn(BaseModel):
    requirements: list[RequirementIn] = Field(max_length=MAX_REQUIREMENTS)
    version: str = Field(min_length=1, max_length=64)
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
    cv_id: str = Field(min_length=1, max_length=128)
    filename: str = Field(min_length=1, max_length=256)
    content: str = Field(max_length=MAX_CONTENT_CHARS)
    # Exactly one rubric source (expand phase, ADR-0016): a server-approved version (the new,
    # secure path) or an inline rubric (the legacy path, removed in C7 once the UI has migrated).
    rubric: RubricIn | None = None
    rubric_version: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _exactly_one_rubric_source(self) -> AnalyzeRequest:
        if (self.rubric is None) == (self.rubric_version is None):
            raise ValueError("provide exactly one of 'rubric' or 'rubric_version'")
        return self


class CreateRubricRequest(BaseModel):
    must_have_text: str = Field(max_length=MAX_CONTENT_CHARS)


class RequirementOut(BaseModel):
    id: str
    text: str
    category: RequirementCategory
    source: RubricSource


class RubricOut(BaseModel):
    version: str
    approved: bool
    requirements: list[RequirementOut]


def rubric_to_out(rubric: Rubric) -> RubricOut:
    return RubricOut(
        version=rubric.version,
        approved=rubric.approved,
        requirements=[
            RequirementOut(id=r.id, text=r.text, category=r.category, source=r.source)
            for r in rubric.requirements
        ],
    )


class ScoredRequirementOut(BaseModel):
    requirement_id: str
    verdict: Verdict
    evidence: list[str]  # the anchored block TEXT — the applicant's claim (INV-3)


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
                evidence=list(s.evidence_quotes),
            )
            for s in card.scored
        ],
    )
