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

from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ghirbal.adapters.inbound.http.schemas import AnalyzeRequest, ScorecardOut, to_response
from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.domain.errors import CorruptScorecard, GhirbalError, ResourceLimitExceeded

_DEFAULT_HOSTS = ["localhost", "127.0.0.1"]
_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
_STATIC_DIR = Path(__file__).parent / "static"

Handler = Callable[[Request], Awaitable[Response]]


def _install_guards(api: FastAPI, host_set: set[str]) -> None:
    @api.middleware("http")
    async def guards(request: Request, call_next: Handler) -> Response:
        # CSRF: a state-changing request must carry a loopback Origin. A MISSING Origin is
        # rejected too (fail-closed) — a real browser sends Origin on same-origin POST, so a
        # request without one is not the local UI (R-SEC-1; batch red team FIX-6).
        if request.method in _MUTATING:
            origin = request.headers.get("origin")
            if origin is None or urlparse(origin).hostname not in host_set:
                return Response("request origin missing or not allowed", status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def _register_routes(
    api: FastAPI,
    parser: DocumentParser,
    backend: InferenceBackend,
    repo: ScorecardRepository,
) -> None:
    index_html = (_STATIC_DIR / "index.html").read_text(encoding="utf-8")

    @api.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(index_html)

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.post("/analyze")
    def analyze(body: AnalyzeRequest) -> ScorecardOut:
        try:
            request = AnalyzeCvRequest(
                cv_id=body.cv_id,
                data=body.content.encode("utf-8"),
                filename=body.filename,
                rubric=body.rubric.to_domain(),
            )
            result = analyze_and_store(request, parser, backend, repo)
        except ResourceLimitExceeded as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except GhirbalError as exc:
            raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
        return to_response(result.scorecard_id, result.scorecard)

    @api.get("/scorecard/{scorecard_id}")
    def get_scorecard(scorecard_id: str) -> ScorecardOut:
        try:
            card = repo.get(scorecard_id)
        except CorruptScorecard as exc:
            raise HTTPException(status_code=500, detail="stored scorecard is unreadable") from exc
        if card is None:
            raise HTTPException(status_code=404, detail="scorecard not found")
        return to_response(scorecard_id, card)


def create_app(
    parser: DocumentParser,
    backend: InferenceBackend,
    repo: ScorecardRepository,
    *,
    allowed_hosts: list[str] | None = None,
) -> FastAPI:
    hosts = allowed_hosts if allowed_hosts is not None else list(_DEFAULT_HOSTS)
    api = FastAPI(title="Ghirbal", docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    api.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
    _install_guards(api, set(hosts))
    _register_routes(api, parser, backend, repo)
    return api
