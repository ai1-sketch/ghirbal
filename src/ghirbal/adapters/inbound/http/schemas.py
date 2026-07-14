"""HTTP request/response models and the mapping to/from the domain (R-ARCH-6).

The API shape is versioned independently of the domain; nothing here leaks into
the core. Inputs are bounded at the edge (R-SEC-2).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ghirbal.application.use_cases.batch_runner import BatchJobSnapshot
from ghirbal.application.use_cases.batch_score import classify_band
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import RequirementCategory, RubricSource, Verdict

# CV text budget (R-SEC-2). The parser also enforces a byte budget as defense-in-depth.
MAX_CONTENT_CHARS = 200_000
MAX_BATCH_CVS = 500  # per-batch CV count budget (R-SEC-2)

# The largest a VALID request body can be: every batch CV at the char cap, worst-case 4-byte UTF-8,
# plus JSON overhead per item (braces, field names, cv_id/filename). Bodies above this are rejected
# by Content-Length BEFORE buffering + parsing, so an oversized body can't be read into memory first
# (R-SEC-2, defense-in-depth over the per-field caps which only apply after the body is parsed).
MAX_BODY_BYTES = MAX_BATCH_CVS * (MAX_CONTENT_CHARS * 4 + 512)


class AnalyzeRequest(BaseModel):
    cv_id: str = Field(min_length=1, max_length=128)
    filename: str = Field(min_length=1, max_length=256)
    content: str = Field(max_length=MAX_CONTENT_CHARS)
    # A CV is scored ONLY against a rubric the server stored and a human approved (ADR-0016/KILL-1).
    # The client cannot pass a rubric or assert its approval — that is now a server-side state.
    rubric_version: str = Field(min_length=1, max_length=128)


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


class BatchCvIn(BaseModel):
    cv_id: str = Field(min_length=1, max_length=128)
    filename: str = Field(min_length=1, max_length=256)
    content: str = Field(max_length=MAX_CONTENT_CHARS)


class BatchRequest(BaseModel):
    rubric_version: str = Field(min_length=1, max_length=128)
    cvs: list[BatchCvIn] = Field(min_length=1, max_length=MAX_BATCH_CVS)


class BatchStartOut(BaseModel):
    job_id: str
    total: int


class BandSummaryOut(BaseModel):
    percent: float | None  # code-computed coverage (INV-2/3); None = fail-closed, never 0 (INV-4)
    needs_review: bool
    must_have_gap: bool


class BatchItemOut(BaseModel):
    cv_id: str
    filename: str
    scorecard_id: str | None  # set when scored
    error: str | None  # set when the CV could not be read — a visible review row (INV-5)
    summary: BandSummaryOut | None = None  # set when scored; lets the roster band with no re-fetch
    band: str  # review section, computed once server-side via classify_band (ADR-0017, one source)


class BatchStatusOut(BaseModel):
    status: str
    done: int
    total: int
    items: list[BatchItemOut]


def batch_status_to_out(snap: BatchJobSnapshot) -> BatchStatusOut:
    items = snap.result.items if snap.result is not None else ()
    return BatchStatusOut(
        status=snap.status,
        done=snap.done,
        total=snap.total,
        items=[
            BatchItemOut(
                cv_id=i.cv_id,
                filename=i.filename,
                scorecard_id=i.scorecard_id,
                error=i.error,
                summary=(
                    BandSummaryOut(
                        percent=i.summary.percent,
                        needs_review=i.summary.needs_review,
                        must_have_gap=i.summary.must_have_gap,
                    )
                    if i.summary is not None
                    else None
                ),
                band=classify_band(i).value,
            )
            for i in items
        ],
    )
