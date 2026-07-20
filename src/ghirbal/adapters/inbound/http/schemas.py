"""HTTP request/response models and the mapping to/from the domain (R-ARCH-6).

The API shape is versioned independently of the domain; nothing here leaks into
the core. Inputs are bounded at the edge (R-SEC-2).
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from ghirbal.application.use_cases.batch_runner import BatchJobSnapshot
from ghirbal.application.use_cases.batch_score import classify_band
from ghirbal.domain.limits import MAX_CV_BYTES, MAX_CV_TEXT_CHARS
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import (
    GroundingRegime,
    ProvenanceTrust,
    RequirementCategory,
    RubricSource,
    Verdict,
)

# CV text budget (R-SEC-2) — the SAME ceiling the parsers apply to extracted text (domain.limits).
MAX_CONTENT_CHARS = MAX_CV_TEXT_CHARS
MAX_BATCH_CVS = 500  # per-batch CV count budget (R-SEC-2)
# Above this many uploaded CVs, the wizard offers a "quick test" (score one CV, chosen
# deterministically) before the whole batch, so the recruiter sees a real result first (ADR-0024).
# Injected as a <meta> like MAX_BATCH_CVS so the client threshold can't drift from the server's.
TEST_GATE_MIN_CVS = 5

# Binary (PDF/DOCX) upload budgets (ADR-0019). MAX_CV_BYTES is single-sourced in domain.limits (the
# parsers and Settings import the same value — no drift). MAX_CV_B64_CHARS bounds the base64 field
# before any decode is allocated (4 base64 chars per 3 bytes, rounded up). These are PER-CV budgets
# enforced in _cv_bytes (app.py), NOT pydantic field caps: a DTO cap would reject the whole /batch
# when one CV is oversize, dropping the rest (INV-5, red-team D2). The aggregate request body is
# bounded separately by BodySizeLimitMiddleware.
MAX_CV_B64_CHARS = 4 * ((MAX_CV_BYTES + 2) // 3)

# A flat resident-memory ceiling for ANY request body. Enforced by BodySizeLimitMiddleware, which
# counts bytes as they arrive, so a chunked/absent/lying Content-Length can't buffer past it (a
# Content-Length header check is a cheap fast-path on top). Flat, not a per-CV formula: bounds real
# RAM rather than "rejecting only the impossible" (ADR-0019, red-team D3).
MAX_BODY_BYTES = 512_000_000


class _CvInput(BaseModel):
    """A single CV (for /analyze) as text (.txt/.md) OR base64 bytes (PDF/DOCX) — exactly one
    (ADR-0019). Strict: a bad single CV is just a 422, so DTO-level caps are fine here. The batch
    input (BatchCvIn) is deliberately looser so one bad item can't drop the whole batch (INV-5)."""

    cv_id: str = Field(min_length=1, max_length=128)
    filename: str = Field(min_length=1, max_length=256)
    # No SIZE cap on content here: enforced per-CV in _cv_bytes (oversize -> 413), symmetric with
    # the batch path (red-team D2). The identifier caps above are fine for a single CV.
    content: str | None = None  # .txt/.md text
    content_b64: str | None = None  # PDF/DOCX bytes (base64)

    @model_validator(mode="after")
    def _exactly_one_source(self) -> _CvInput:
        if (self.content is None) == (self.content_b64 is None):
            raise ValueError("exactly one of content / content_b64 is required")
        return self


class AnalyzeRequest(_CvInput):
    # A CV is scored ONLY against a rubric the server stored and a human approved (ADR-0016/KILL-1).
    # The client cannot pass a rubric or assert its approval — that is now a server-side state.
    rubric_version: str = Field(min_length=1, max_length=128)


class CreateRubricRequest(BaseModel):
    must_have_text: str = Field(max_length=MAX_CONTENT_CHARS)
    # The human writes both boxes; the JD is judging context, not a source of requirements (0022).
    nice_to_have_text: str = Field(default="", max_length=MAX_CONTENT_CHARS)
    jd_context: str = Field(default="", max_length=MAX_CONTENT_CHARS)
    # Override for the rare misread: the human insists the boxes ARE criteria (not a pasted
    # document), so the server skips the document-check and assembles. Authorship stays sovereign
    # (INV-8) — the assist may decline to manufacture criteria, but it never blocks a real list.
    force_criteria: bool = False
    # HONEST origin (ADR-0024, Codex): the wizard sets this True when the criteria are our own
    # unedited suggestion (correct-by-construction — /suggest already classified the JD + extract
    # emits only criteria lines), so the wrong-box classify is skipped. Distinct from force_criteria
    # (a human OVERRIDE of a warning); this is a provenance fact, not an override.
    criteria_suggested: bool = False
    # The model's own JD draft (the wizard's suggestion snapshot), so the server can badge each kept
    # line JD_EXTRACTED at the approval gate (ADR-0015). PER-LINE, so a human who keeps 7 drafted
    # lines and edits 1 is honest about all 8 — unlike criteria_suggested, which is whole-box and
    # only gates the wrong-box classify. Empty when the human typed from scratch -> all TYPED.
    suggested_must_have: str = Field(default="", max_length=MAX_CONTENT_CHARS)
    suggested_nice_to_have: str = Field(default="", max_length=MAX_CONTENT_CHARS)


class SuggestRequirementsRequest(BaseModel):
    jd_text: str = Field(min_length=1, max_length=MAX_CONTENT_CHARS)

    @model_validator(mode="after")
    def _non_blank(self) -> SuggestRequirementsRequest:
        # min_length=1 lets whitespace-only through, so /suggest returned a misleading
        # not_a_job_description:false + empty draft while /rubric 422'd it (Codex GH-QA-001).
        # A JD must carry real text; reject blank at the boundary, like the empty-input path.
        if not self.jd_text.strip():
            raise ValueError("jd_text must not be blank")
        return self


class SuggestedCriteriaOut(BaseModel):
    # Draft text for the two boxes — the human edits and approves; no rubric is created here (0022).
    must_have_text: str
    nice_to_have_text: str
    truncated: bool
    not_a_job_description: bool  # the text looks like a CV/other, not a JD — wrong box (ADR-0022)


class RequirementOut(BaseModel):
    id: str
    text: str
    category: RequirementCategory
    source: RubricSource


class RubricOut(BaseModel):
    version: str
    approved: bool
    requirements: list[RequirementOut]
    # True ONLY when the model judged the criteria box to hold a whole document (a CV/JD), not a
    # list — so the server assembled NOTHING (version/requirements empty), symmetric with /suggest
    # refusing a CV in the JD box (ADR-0022). The confirm screen shows the wrong-box warning and an
    # override (force_criteria). A warning that manufactures no garbage — never a block (INV-8).
    criteria_look_like_document: bool = False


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
    model_trust: ProvenanceTrust  # verified | asserted | unverified — never claim more than proven
    grounding: GroundingRegime  # active | unavailable — whether the check RAN, not a guarantee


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
            model_trust=card.provenance.model_trust,
            grounding=card.provenance.grounding,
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
    """A CV inside a /batch — validated PER-ITEM in _batch_cv, NOT here, so one bad item can't 422
    the whole batch and drop every other candidate (INV-5, red-team F6). Deliberately looser than
    _CvInput: cv_id/filename are required but uncapped (an over-long name is a real CV, not a drop),
    and there is no source xor (a both/neither combo becomes one review row downstream). The
    aggregate request body is bounded by BodySizeLimitMiddleware; per-CV size by _cv_bytes."""

    cv_id: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    content: str | None = None
    content_b64: str | None = None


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
