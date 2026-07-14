"""FastAPI inbound adapter — thin HTTP only (R-ARCH-6).

Endpoints validate input, invoke one use-case, and map the result — no business
logic or SQL. The server is locked to localhost as a real attack surface
(R-SEC-1): trusted-host allow-list, a strict CSP, and no dev docs. Ports are
injected; this adapter never imports the composition root.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ghirbal.adapters.inbound.http.schemas import AnalyzeRequest, ScorecardOut, to_response
from ghirbal.application.ports.document import DocumentParser
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.application.use_cases.analyze_and_store import analyze_and_store
from ghirbal.application.use_cases.analyze_cv import AnalyzeCvRequest
from ghirbal.domain.errors import GhirbalError

_ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

Handler = Callable[[Request], Awaitable[Response]]


def create_app(
    parser: DocumentParser,
    backend: InferenceBackend,
    repo: ScorecardRepository,
) -> FastAPI:
    api = FastAPI(title="Ghirbal", docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=_ALLOWED_HOSTS)

    @api.middleware("http")
    async def security_headers(  # pyright: ignore[reportUnusedFunction]  # used by @middleware
        request: Request, call_next: Handler
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @api.get("/health")
    def health() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]  # used by @api.get
        return {"status": "ok"}

    @api.post("/analyze")
    def analyze(body: AnalyzeRequest) -> ScorecardOut:  # pyright: ignore[reportUnusedFunction]
        request = AnalyzeCvRequest(
            cv_id=body.cv_id,
            data=body.content.encode("utf-8"),
            filename=body.filename,
            rubric=body.rubric.to_domain(),
        )
        try:
            result = analyze_and_store(request, parser, backend, repo)
        except GhirbalError as exc:
            raise HTTPException(status_code=422, detail=str(exc) or type(exc).__name__) from exc
        return to_response(result.scorecard_id, result.scorecard)

    @api.get("/scorecard/{scorecard_id}")
    def get_scorecard(scorecard_id: str) -> ScorecardOut:  # pyright: ignore[reportUnusedFunction]
        card = repo.get(scorecard_id)
        if card is None:
            raise HTTPException(status_code=404, detail="scorecard not found")
        return to_response(scorecard_id, card)

    return api
