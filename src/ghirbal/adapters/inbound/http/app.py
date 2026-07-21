"""FastAPI inbound adapter — thin HTTP + the local UI (R-ARCH-6).

Endpoints validate input, invoke one use-case, and map the result — no business
logic or SQL. The server is locked to localhost as a real attack surface
(R-SEC-1): a trusted-host allow-list (from settings, single source), an Origin
check on state-changing requests, a strict CSP, no dev docs. UI assets are served
locally — no CDN (INV-1). Ports are injected; this adapter never imports bootstrap.
"""
# pyright: reportUnusedFunction=false
# ^ every route/middleware below is registered via a FastAPI decorator, which
#   pyright's unused-function check cannot see.

from __future__ import annotations

import base64
import binascii
import logging
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ghirbal.adapters.inbound.http.body_limit import BodySizeLimitMiddleware
from ghirbal.adapters.inbound.http.middleware import (
    SECURITY_HEADERS,
    install_guards,
    install_request_logging,
)
from ghirbal.adapters.inbound.http.schemas import (
    MAX_BATCH_CVS,
    MAX_BATCH_DECODED_BYTES,
    MAX_BODY_BYTES,
    MAX_CONTENT_CHARS,
    MAX_CV_B64_CHARS,
    MAX_CV_BYTES,
    TEST_GATE_MIN_CVS,
    AnalyzeRequest,
    BatchCvIn,
    BatchRequest,
    BatchStartOut,
    BatchStatusOut,
    CreateRubricRequest,
    RubricOut,
    ScorecardOut,
    SuggestedCriteriaOut,
    SuggestRequirementsRequest,
    batch_status_to_out,
    declared_batch_decoded_bytes,
    rubric_to_out,
    to_response,
)
from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.application.use_cases.batch_runner import BatchJobRunner
from ghirbal.application.use_cases.batch_score import AnalysisPorts, Band, BatchCv
from ghirbal.application.use_cases.classify_criteria import criteria_look_like_document
from ghirbal.application.use_cases.create_rubric import create_rubric
from ghirbal.application.use_cases.rubric_inputs import enforce_requirement_budget
from ghirbal.application.use_cases.suggest_requirements import suggest_requirements
from ghirbal.domain.errors import (
    CorruptRubric,
    CorruptScorecard,
    GhirbalError,
    PersistenceError,
    ResourceLimitExceeded,
    RubricNotApproved,
    RubricNotFound,
    TooManyActiveJobs,
)
from ghirbal.domain.limits import LOOPBACK_HOSTS
from ghirbal.domain.rubric import Rubric
from ghirbal.domain.value_objects import RequirementCategory, RubricSource, Verdict

_DEFAULT_HOSTS = list(LOOPBACK_HOSTS)  # single-sourced from domain.limits (SSOT audit)
_STATIC_DIR = Path(__file__).parent / "static"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Deps:
    parser: DocumentParser
    backend: InferenceBackend
    repo: ScorecardRepository
    rubric_store: RubricStore
    batch_runner: BatchJobRunner
    entailment: EntailmentChecker | None = None
    batch_decode_gate: threading.Lock = field(default_factory=threading.Lock)


def _register_routes(api: FastAPI, deps: _Deps, csrf_token: str) -> None:
    # Inject the enum vocabularies + the batch cap so the client reads them from ONE source, never
    # hardcodes them (ADR-0018). Values are enum members / an int — no untrusted content, safe to
    # inject. MAX_BATCH_CVS lets the UI refuse an over-cap selection BEFORE reading any file into
    # memory, so the server cap and the client cap can never drift.
    index_html = (
        (_STATIC_DIR / "index.html")
        .read_text(encoding="utf-8")
        .replace("{{CSRF_TOKEN}}", csrf_token)
        .replace("{{BANDS}}", ",".join(b.value for b in Band))
        .replace("{{VERDICTS}}", ",".join(v.value for v in Verdict))
        .replace("{{CATEGORIES}}", ",".join(c.value for c in RequirementCategory))
        .replace("{{SOURCES}}", ",".join(s.value for s in RubricSource))
        .replace("{{MAX_BATCH_CVS}}", str(MAX_BATCH_CVS))
        .replace("{{TEST_GATE}}", str(TEST_GATE_MIN_CVS))
    )

    @api.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(index_html)

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    _register_rubric_routes(api, deps)
    _register_analysis_routes(api, deps)
    _register_batch_routes(api, deps)


def _stored_rubric_or_http(body: CreateRubricRequest, store: RubricStore) -> RubricOut:
    # A dropped durable write is a server fault; typed input failures map to bounded client errors.
    try:
        rubric = create_rubric(
            body.must_have_text,
            store,
            body.nice_to_have_text,
            body.jd_context,
            # Both suggestion boxes joined — provenance is matched against their union, so a
            # line the model drafted and the human kept verbatim is badged (ADR-0015).
            suggested_text=f"{body.suggested_must_have}\n{body.suggested_nice_to_have}",
        )
    except PersistenceError as exc:
        logger.error("event=rubric_persist_failed exc_type=%s", "PersistenceError")
        raise HTTPException(status_code=500, detail="could not store the rubric") from exc
    except ResourceLimitExceeded as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except GhirbalError as exc:
        raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
    return rubric_to_out(rubric)


def _register_rubric_routes(api: FastAPI, deps: _Deps) -> None:
    store = deps.rubric_store

    @api.post("/rubric")
    def create_rubric_route(body: CreateRubricRequest) -> RubricOut:
        try:
            enforce_requirement_budget(body.must_have_text, body.nice_to_have_text)
        except ResourceLimitExceeded as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        # Don't manufacture requirements from a pasted document (the ADR-0022 sin) — symmetric with
        # /suggest refusing a CV in the JD box. The model decides by TYPE, not length (a long
        # criterion is legit; a newline-pasted document is all-short-lines). Detect FIRST and, if it
        # is a document, assemble and store NOTHING — return only the wrong-box flag. force_criteria
        # is the human's override for the rare misread, so a real list is never blocked (INV-8).
        # Skip the classify for our own unedited suggestion (criteria_suggested) — correct by
        # construction — or when the human overrode a warning (force_criteria). Otherwise classify.
        if (
            not body.force_criteria
            and not body.criteria_suggested
            and criteria_look_like_document(
                body.must_have_text, body.nice_to_have_text, deps.backend
            )
        ):
            return RubricOut(
                version="", approved=False, requirements=[], criteria_look_like_document=True
            )
        return _stored_rubric_or_http(body, store)

    @api.post("/rubric/suggest")
    def suggest_route(body: SuggestRequirementsRequest) -> SuggestedCriteriaOut:
        # Drafts criteria FROM the JD to save typing; it stores nothing and creates no rubric — the
        # human edits the boxes and approves, so authorship (INV-8) stays with them. A model failure
        # returns empty boxes (fail-open is fine: nothing is scored, the human just types) rather
        # than a 500 that blocks the whole form.
        try:
            draft = suggest_requirements(body.jd_text, deps.backend)
        except GhirbalError:
            return SuggestedCriteriaOut(
                must_have_text="",
                nice_to_have_text="",
                truncated=True,
                not_a_job_description=False,
            )
        return SuggestedCriteriaOut(
            must_have_text=draft.must_have_text,
            nice_to_have_text=draft.nice_to_have_text,
            truncated=draft.truncated,
            not_a_job_description=draft.not_a_job_description,
        )

    @api.post("/rubric/{version}/approve")
    def approve_rubric_route(version: str) -> RubricOut:
        try:
            store.approve(version)  # the ONLY way approval is granted (INV-8)
            approved = store.get(version)
        except RubricNotFound as exc:
            raise HTTPException(status_code=404, detail="rubric not found") from exc
        except CorruptRubric as exc:
            logger.error(
                "event=corrupt_rubric rubric_version=%s exc_type=%s", version, "CorruptRubric"
            )
            raise HTTPException(status_code=500, detail="stored rubric is unreadable") from exc
        if approved is None:  # defensive: it existed a line ago
            raise HTTPException(status_code=404, detail="rubric not found")
        logger.info(
            "event=rubric_approved rubric_version=%s", version
        )  # the INV-8 human-audit line
        return rubric_to_out(approved)


def _cv_bytes(content: str | None, content_b64: str | None) -> bytes:
    # Text -> UTF-8; binary -> a STRICT base64 decode (rejects non-alphabet bytes). The PER-CV size
    # budgets are enforced HERE, not as DTO field caps, so one oversize CV in a batch is a single
    # review row, not a 422 that drops the batch (INV-5, red-team D2); the aggregate body is bounded
    # by BodySizeLimitMiddleware. The "exactly one source" rule is checked here too — /analyze's DTO
    # already guarantees it, but a batch item does not (BatchCvIn is loose, red-team F6), so a
    # both/neither item becomes a review row instead of 422-ing the whole batch.
    # EVERY malformed input normalizes to binascii.Error so both callers route it identically —
    # /analyze -> 422, /batch -> a review row (INV-4/5). Two cases raise a plain ValueError that is
    # NOT a binascii.Error and would otherwise crash the whole request (red-team D1): a non-ASCII
    # content_b64, and text carrying a lone surrogate (e.g. JSON "\ud800") that UTF-8 can't encode.
    if (content is None) == (content_b64 is None):
        raise binascii.Error("exactly one of content / content_b64 is required")
    if content is not None:
        if len(content) > MAX_CONTENT_CHARS:
            raise ResourceLimitExceeded("CV text over the char budget")
        try:
            return content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise binascii.Error("CV text is not valid UTF-8") from exc
    b64 = content_b64 or ""
    if len(b64) > MAX_CV_B64_CHARS:  # reject before the decode is allocated
        raise ResourceLimitExceeded("CV base64 over the char budget")
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError as exc:  # binascii.Error (bad alphabet) OR non-ASCII str -> plain ValueError
        raise binascii.Error("CV base64 is invalid") from exc
    if len(raw) > MAX_CV_BYTES:
        raise ResourceLimitExceeded(f"decoded CV is {len(raw)} bytes, over the byte budget")
    return raw


def _batch_cv(item: BatchCvIn) -> BatchCv:
    # In a batch, a malformed/oversize binary is a VISIBLE review row (b"" -> parser fails closed),
    # never a 422 that drops the whole batch — the other candidates still score (INV-4/5).
    try:
        data = _cv_bytes(item.content, item.content_b64)
    except (binascii.Error, ResourceLimitExceeded):
        data = b""
    return BatchCv(item.cv_id, item.filename, data)


def _approved_rubric(version: str, store: RubricStore) -> Rubric:
    # A CV is scored ONLY against a server-stored, HUMAN-APPROVED rubric (INV-8, KILL-1). Shared by
    # single-CV /analyze and the batch, so neither can score against a pending rubric.
    rubric = store.get(version)
    if rubric is None:
        raise RubricNotFound(version)
    if not rubric.approved:
        raise RubricNotApproved(version)
    return rubric


def _register_batch_routes(api: FastAPI, deps: _Deps) -> None:
    @api.post("/batch")
    def start_batch(body: BatchRequest) -> BatchStartOut:
        declared_bytes = declared_batch_decoded_bytes(body.cvs)
        if declared_bytes > MAX_BATCH_DECODED_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"batch decoded payload exceeds {MAX_BATCH_DECODED_BYTES} bytes",
            )
        try:
            rubric = _approved_rubric(body.rubric_version, deps.rubric_store)
        except CorruptRubric as exc:
            raise HTTPException(status_code=500, detail="stored rubric is unreadable") from exc
        except GhirbalError as exc:
            raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
        with deps.batch_decode_gate:
            cvs = tuple(_batch_cv(c) for c in body.cvs)
            try:
                job_id = deps.batch_runner.start(cvs, rubric)
            except TooManyActiveJobs as exc:
                raise HTTPException(status_code=429, detail=str(exc)) from exc
        return BatchStartOut(job_id=job_id, total=len(cvs))

    @api.get("/batch/{job_id}")
    def get_batch(job_id: str) -> BatchStatusOut:
        snapshot = deps.batch_runner.get(job_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="batch not found")
        return batch_status_to_out(snapshot)


def _register_analysis_routes(api: FastAPI, deps: _Deps) -> None:
    @api.post("/analyze")
    def analyze(body: AnalyzeRequest) -> ScorecardOut:
        try:
            request = AnalyzeCvRequest(
                cv_id=body.cv_id,
                data=_cv_bytes(body.content, body.content_b64),
                filename=body.filename,
                rubric=_approved_rubric(body.rubric_version, deps.rubric_store),
            )
            result = analyze_and_store(
                request, deps.parser, deps.backend, deps.repo, entailment=deps.entailment
            )
        except binascii.Error as exc:
            raise HTTPException(status_code=422, detail="invalid CV content") from exc
        except ResourceLimitExceeded as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except CorruptRubric as exc:
            raise HTTPException(status_code=500, detail="stored rubric is unreadable") from exc
        except GhirbalError as exc:
            raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
        return to_response(result.scorecard_id, result.scorecard)

    @api.get("/scorecard/{scorecard_id}")
    def get_scorecard(scorecard_id: str) -> ScorecardOut:
        try:
            card = deps.repo.get(scorecard_id)
        except CorruptScorecard as exc:
            logger.error(
                "event=corrupt_scorecard scorecard_id=%s exc_type=%s",
                scorecard_id,
                "CorruptScorecard",
            )
            raise HTTPException(status_code=500, detail="stored scorecard is unreadable") from exc
        if card is None:
            raise HTTPException(status_code=404, detail="scorecard not found")
        return to_response(scorecard_id, card)


async def _safe_validation_error(_request: Request, exc: Exception) -> Response:
    # FastAPI's default 422 handler echoes each field's raw `input` back — for a CV that means the
    # CV text / base64 leaks into the response (R-PII-1), and a lone surrogate in `input` even
    # crashes the JSON encoder into a 500 (red-team D4). Return only the field LOCATION and the
    # standard message; never the value. loc/msg are ASCII field paths + fixed strings, so encoding
    # can't fail on hostile input.
    errors: list[Any] = list(exc.errors()) if isinstance(exc, RequestValidationError) else []
    detail: list[dict[str, Any]] = [
        {"loc": list(e.get("loc", ())), "msg": e.get("msg", "invalid")} for e in errors
    ]
    return JSONResponse(status_code=422, content={"detail": detail})


async def _secure_error(_request: Request, _exc: Exception) -> Response:
    # An UNHANDLED exception is rendered by Starlette's outermost ServerErrorMiddleware, OUTSIDE the
    # guard middleware that stamps SECURITY_HEADERS — so without this a 500 would ship header-less
    # (red-team). A fixed constant body (never the exception text) keeps CV/PII out of the response
    # (R-PII-1); request_logging already logged the failure with its request id before this runs.
    return PlainTextResponse(
        "internal server error", status_code=500, headers=dict(SECURITY_HEADERS)
    )


def create_app(  # noqa: PLR0913 — composition root: five ports + two edge-config knobs
    parser: DocumentParser,
    backend: InferenceBackend,
    repo: ScorecardRepository,
    rubric_store: RubricStore,
    *,
    entailment: EntailmentChecker | None = None,
    allowed_hosts: list[str] | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
) -> FastAPI:
    hosts = allowed_hosts if allowed_hosts is not None else list(_DEFAULT_HOSTS)
    api = FastAPI(title="Ghirbal", docs_url=None, redoc_url=None, openapi_url=None)
    csrf_token = secrets.token_urlsafe(32)
    # Held server-side so tests can read app.state; clients only get it in the rendered page.
    api.state.csrf_token = csrf_token
    api.add_exception_handler(RequestValidationError, _safe_validation_error)  # no CV echo (D4)
    api.add_exception_handler(Exception, _secure_error)  # an unhandled 500 still carries headers
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    api.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
    install_guards(api, set(hosts), csrf_token)
    install_request_logging(api)  # after guards -> outermost -> sees the final status (ADR-0020)
    # The REAL body-size bound: counts bytes as they arrive, so a chunked/absent Content-Length
    # can't slip past the header fast-path (red-team D3). Added LAST -> outermost, above the
    # BaseHTTPMiddleware guards (which mishandle an early response); it logs its own 413.
    api.add_middleware(BodySizeLimitMiddleware, max_bytes=max_body_bytes)
    runner = BatchJobRunner(AnalysisPorts(parser, backend, repo, entailment))  # bounds live jobs
    _register_routes(
        api, _Deps(parser, backend, repo, rubric_store, runner, entailment), csrf_token
    )
    return api
