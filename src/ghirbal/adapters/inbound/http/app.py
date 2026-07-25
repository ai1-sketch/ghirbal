"""FastAPI inbound adapter — the app factory + the local UI (R-ARCH-6).

The app is assembled here: middleware, exception handlers, the static mount, the index page (with
its enum-vocab injection), and the route registration that wires each cohesive route module. The
endpoints themselves live under ``routes/`` — each validates input, invokes one use-case, and maps
the result; no business logic or SQL here. The server is locked to localhost as a real attack
surface (R-SEC-1): a trusted-host allow-list (from settings, single source), an Origin check on
state-changing requests, a strict CSP, no dev docs. UI assets are served locally — no CDN (INV-1).
Ports are injected; this adapter never imports bootstrap.
"""
# pyright: reportUnusedFunction=false
# ^ every route/middleware below is registered via a FastAPI decorator, which
#   pyright's unused-function check cannot see.

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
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
from ghirbal.adapters.inbound.http.routes.analysis import register_analysis_routes
from ghirbal.adapters.inbound.http.routes.batch import register_batch_routes
from ghirbal.adapters.inbound.http.routes.common import Deps
from ghirbal.adapters.inbound.http.routes.rubric import register_rubric_routes
from ghirbal.adapters.inbound.http.schemas import (
    MAX_BATCH_CVS,
    MAX_BATCH_DECODED_BYTES,
    MAX_BODY_BYTES,
    TEST_GATE_MIN_CVS,
)
from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.ports.rubric_store import RubricStore
from ghirbal.application.use_cases.batch_runner import BatchJobRunner
from ghirbal.application.use_cases.batch_score import AnalysisPorts, Band
from ghirbal.domain.limits import LOOPBACK_HOSTS, MAX_CV_BYTES
from ghirbal.domain.value_objects import RequirementCategory, RubricSource, Verdict

_DEFAULT_HOSTS = list(LOOPBACK_HOSTS)  # single-sourced from domain.limits (SSOT audit)
_STATIC_DIR = Path(__file__).parent / "static"


def _register_routes(api: FastAPI, deps: Deps, csrf_token: str) -> None:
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
        # The aggregate decoded-bytes cap, so the UI refuses an over-budget selection BEFORE reading
        # a byte (F024); the server 413 stays the authority. Same constant routes/batch enforces.
        .replace("{{MAX_BATCH_DECODED_BYTES}}", str(MAX_BATCH_DECODED_BYTES))
        .replace("{{TEST_GATE}}", str(TEST_GATE_MIN_CVS))
    )

    @api.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(index_html)

    @api.get("/health")
    def health() -> Response:
        # A REAL liveness probe (F008): ask the injected backend (the port method — works for the
        # fake AND the real llama-server, which GETs its /health). 200 when the model can serve, 503
        # when it can't. A fixed body only — never the backend's internals (R-PII-1); the supervisor
        # auto-restart monitor is a separate bootstrap concern, this endpoint just tells the truth.
        if deps.backend.health():
            return JSONResponse({"status": "ok"})
        return JSONResponse({"status": "unavailable"}, status_code=503)

    register_rubric_routes(api, deps)
    register_analysis_routes(api, deps)
    register_batch_routes(api, deps)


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


def create_app(  # noqa: PLR0913 — composition root: five ports + three edge-config knobs
    parser: DocumentParser,
    backend: InferenceBackend,
    repo: ScorecardRepository,
    rubric_store: RubricStore,
    *,
    entailment: EntailmentChecker | None = None,
    allowed_hosts: list[str] | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
    # The per-CV byte budget (GHIRBAL_MAX_CV_BYTES). Defaults to the domain constant so nothing else
    # breaks; composition passes settings.max_cv_bytes so ONE limit governs admission AND parsing.
    max_cv_bytes: int = MAX_CV_BYTES,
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
    deps = Deps(parser, backend, repo, rubric_store, runner, entailment, max_cv_bytes=max_cv_bytes)
    _register_routes(api, deps, csrf_token)
    return api
