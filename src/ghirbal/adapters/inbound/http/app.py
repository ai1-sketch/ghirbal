"""FastAPI inbound adapter — thin HTTP only (R-ARCH-6).

Endpoints validate input, invoke a use-case, and map the result. No business logic
or SQL lives here. The server is locked to localhost as a real attack surface
(R-SEC-1): trusted-host allow-list, a strict CSP, and no dev docs.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

_ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

Handler = Callable[[Request], Awaitable[Response]]


def create_app() -> FastAPI:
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

    return api
