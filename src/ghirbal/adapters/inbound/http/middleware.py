"""Cross-cutting HTTP middleware — the security guard and the request log (R-ARCH-6, ADR-0020).

Kept apart from the route handlers in ``app.py``: these run on EVERY request regardless of route,
and their order matters (guards first, so the logger — registered after and thus outermost — sees
the guards' early 403/413 and reports the final status). Nothing here is business logic.
"""
# pyright: reportUnusedFunction=false
# ^ each middleware is registered via the @api.middleware("http") decorator, which pyright's
#   unused-function check cannot see (same as app.py).

from __future__ import annotations

import logging
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

from fastapi import FastAPI, Request, Response

from ghirbal.adapters.inbound.http.schemas import MAX_BODY_BYTES
from ghirbal.application.correlation import request_id_var

logger = logging.getLogger(__name__)

Handler = Callable[[Request], Awaitable[Response]]
_MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def install_guards(api: FastAPI, host_set: set[str], csrf_token: str) -> None:
    @api.middleware("http")
    async def guards(request: Request, call_next: Handler) -> Response:
        # CSRF, two locks: a state-changing request must carry a loopback Origin (a MISSING one is
        # rejected too — a real browser sends Origin on same-origin POST, R-SEC-1/FIX-6) AND the
        # per-process token served in the page, so only the human-rendered UI can drive a mutation.
        if request.method in _MUTATING:
            origin = request.headers.get("origin")
            if origin is None or urlparse(origin).hostname not in host_set:
                logger.warning(
                    "event=guard_rejected method=%s route=%s status=403 reason=%s",
                    request.method,
                    request.url.path,
                    "bad_origin",
                )
                return Response("request origin missing or not allowed", status_code=403)
            if not secrets.compare_digest(request.headers.get("x-csrf-token", ""), csrf_token):
                logger.warning(
                    "event=guard_rejected method=%s route=%s status=403 reason=%s",
                    request.method,
                    request.url.path,
                    "csrf",
                )
                return Response("missing or invalid CSRF token", status_code=403)
            # Fast-path: reject by the DECLARED size before the body is read at all. This is only a
            # cheap optimization for the honest-header case; a chunked/absent/lying Content-Length
            # skips it and is caught instead by BodySizeLimitMiddleware, which counts real bytes as
            # they arrive (the actual bound, red-team D3).
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
                logger.warning(
                    "event=guard_rejected method=%s route=%s status=413 reason=%s",
                    request.method,
                    request.url.path,
                    "oversized",
                )
                return Response("request body too large", status_code=413)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def install_request_logging(api: FastAPI) -> None:
    # Registered AFTER the guards so it observes the guards' early 403/413, mints the request_id
    # every downstream log line carries (ADR-0020), and reports the final status. One layer sits
    # OUTSIDE it — BodySizeLimitMiddleware — whose streaming 413 replaces a swallowed inner 400, so
    # it stamps the real client status in the scope for us to read (red-team F5). Route = the path
    # only, never the query string; a CV never rides in a URL.
    @api.middleware("http")
    async def request_logging(request: Request, call_next: Handler) -> Response:
        token = request_id_var.set(uuid.uuid4().hex[:12])
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception:
                elapsed = round((time.perf_counter() - started) * 1000, 1)
                logger.error(
                    "event=request_failed method=%s route=%s status=500 duration_ms=%s",
                    request.method,
                    request.url.path,
                    elapsed,
                    exc_info=True,
                )
                raise
            elapsed = round((time.perf_counter() - started) * 1000, 1)
            response.headers["X-Request-Id"] = request_id_var.get()  # map a report to log lines
            # The outer body-cap middleware overrides the response with a 413; trust its stamped
            # status over the swallowed inner one (red-team F5).
            status = request.scope.get("ghirbal_body_limit_status", response.status_code)
            logger.info(
                "event=request_done method=%s route=%s status=%s duration_ms=%s",
                request.method,
                request.url.path,
                status,
                elapsed,
            )
            return response
        finally:
            request_id_var.reset(token)
