"""HTTP request/response models and the mapping to/from the domain (R-ARCH-6).

The API shape is versioned independently of the domain; nothing here leaks into
the core. Inputs are bounded at the edge (R-SEC-2).
"""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator

from ghirbal.application.use_cases.batch_runner import BatchJobSnapshot
from ghirbal.application.use_cases.batch_score import Band, classify_band
from ghirbal.domain.limits import (
    MAX_BATCH_DECODED_BYTES,
    MAX_CV_BYTES,
    MAX_CV_TEXT_CHARS,
)
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.untrusted_text import strip_invisible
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

# Binary (PDF/DOCX) upload budgets (ADR-0019). The AUTHORITATIVE per-CV byte budget is the operator
# knob GHIRBAL_MAX_CV_BYTES (settings.max_cv_bytes): create_app threads it into admission (cv_bytes)
# AND the parsers so ONE limit governs both (F033). MAX_CV_BYTES here is only the DEFAULT the domain
# publishes, used when no override is threaded. These are PER-CV budgets, NOT pydantic field caps: a
# DTO cap would reject the whole /batch when one CV is oversize, dropping the rest (INV-5, red-team
# D2). The aggregate request body is bounded separately by BodySizeLimitMiddleware.
_BASE64_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")


def b64_char_cap(max_cv_bytes: int) -> int:
    """The base64-char ceiling for a byte budget — 4 chars per 3 bytes, rounded up.

    Bounds the ``content_b64`` field BEFORE any decode is allocated. The ONE authority for the
    formula so the admission decoder (cv_bytes) and the batch pre-decode sizing can never diverge on
    the per-CV budget (F042/F033).
    """
    return 4 * ((max_cv_bytes + 2) // 3)


# The base64-char cap for the DEFAULT byte budget — the value admission uses when create_app is left
# on its default (no operator override). The per-request cap is recomputed from the threaded budget.
MAX_CV_B64_CHARS = b64_char_cap(MAX_CV_BYTES)

# An aggregate in-flight WIRE-byte ceiling, not a resident-memory guarantee. BodySizeLimitMiddleware
# counts bytes across concurrent requests as they arrive; JSON strings, pydantic objects, and up to
# MAX_BATCH_DECODED_BYTES per admitted batch add resident overhead (ADR-0019). Streaming multipart
# ingestion is required to avoid those simultaneous representations entirely.
MAX_BODY_BYTES = 512_000_000


def has_exactly_one_source(content: str | None, content_b64: str | None) -> bool:
    """True when exactly one of the two CV payload fields is set — the ONE definition of the
    'text XOR base64' rule (ADR-0019) shared by the /analyze DTO, the admission decoder (cv_bytes),
    and the batch pre-decode sizing, so a fourth path can't restate it subtly differently."""
    return (content is None) != (content_b64 is None)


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
        if not has_exactly_one_source(self.content, self.content_b64):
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
        # Normalize-then-validate like every sibling admission path (rubric_inputs strips invisibles
        # BEFORE counting): an invisible-only JD (U+200B/U+200F are Cf, not whitespace, so a bare
        # .strip() misses them) sanitizes to nothing downstream and would burn two model calls.
        if not strip_invisible(self.jd_text).strip():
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
    model_quantization: str
    llama_cpp_build: str
    extractor: str
    input_hash: str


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
            model_quantization=card.provenance.model_quantization,
            llama_cpp_build=card.provenance.llama_cpp_build,
            extractor=card.provenance.extractor,
            input_hash=card.provenance.input_hash,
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


def _declared_cv_decoded_bytes(item: BatchCvIn, max_cv_bytes: int) -> int:
    """Decoded-size upper bound without allocating a base64 result; invalid items stay per-item."""
    if not has_exactly_one_source(item.content, item.content_b64):
        return 0
    if item.content is not None:
        if len(item.content) > MAX_CONTENT_CHARS:
            return 0  # _cv_bytes turns this one item into a review row before encoding
        try:
            return len(item.content.encode("utf-8"))
        except UnicodeEncodeError:
            return 0  # same per-item failure path as _cv_bytes (INV-4/5)
    return _declared_base64_decoded_bytes(item.content_b64 or "", max_cv_bytes)


def _declared_base64_decoded_bytes(encoded: str, max_cv_bytes: int) -> int:
    """Exact for valid base64; a safe allocation upper bound for malformed input."""
    b64_chars = len(encoded)
    if b64_chars > b64_char_cap(max_cv_bytes):
        return 0  # _cv_bytes rejects before decode; it consumes no decoded-byte budget
    upper_bound = 3 * ((b64_chars + 3) // 4)
    if b64_chars % 4:
        return upper_bound  # malformed input still gets a safe allocation upper bound
    padding = 2 if encoded.endswith("==") else int(encoded.endswith("="))
    content_end = b64_chars - padding
    if encoded.find("=") not in {-1, content_end}:
        return upper_bound
    if any(encoded[index] not in _BASE64_ALPHABET for index in range(content_end)):
        return upper_bound
    return max(0, (b64_chars // 4) * 3 - padding)


def declared_batch_decoded_bytes(cvs: list[BatchCvIn], max_cv_bytes: int) -> int:
    """Sum the bytes a valid batch could decode before any base64 decode is attempted.

    Uses the SAME per-CV byte budget the admission decoder (cv_bytes) enforces, so an item this
    preflight ignores (over the per-CV cap -> a downstream review row) is exactly the one cv_bytes
    would reject — no drift between the aggregate-413 estimate and reality (F033/F042).
    """
    total = 0
    for cv in cvs:
        total += _declared_cv_decoded_bytes(cv, max_cv_bytes)
        if total > MAX_BATCH_DECODED_BYTES:
            return total  # enough for the HTTP 413 decision; do no more hostile-input work
    return total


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
    band: Band  # review section, computed once server-side via classify_band (ADR-0017, one source)


class BatchStatusOut(BaseModel):
    status: str
    done: int
    total: int
    # A JobFailure value ("model_unavailable" | "internal") when status is "failed", else None — so
    # the client can tell the model server going away (retry once it's back) from an internal crash
    # (F032/F036). Server-only for now: the poller branches on status, not this field (JS-contract).
    failure: str | None
    items: list[BatchItemOut]


def batch_status_to_out(snap: BatchJobSnapshot) -> BatchStatusOut:
    items = snap.result.items if snap.result is not None else ()
    return BatchStatusOut(
        status=snap.status,
        done=snap.done,
        total=snap.total,
        failure=snap.failure,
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
                band=classify_band(i),
            )
            for i in items
        ],
    )
