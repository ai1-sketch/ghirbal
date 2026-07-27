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

# Set on EVERY response — happy path AND the guards' early 403/413 — so none leaves without them
# (red-team: the early returns used to skip the header block). An unhandled 500 is rendered ABOVE
# this middleware by Starlette, so app.py registers an Exception handler that stamps this same set
# (red-team). `Cache-Control: no-store` keeps a PII-bearing GET (/scorecard, /batch return the
# applicant's CV text) out of a shared/kiosk machine on-disk browser cache after close (R-SEC-1).
# base-uri 'none' and object-src 'none' are pinned explicitly: default-src does NOT fall back for
# base-uri (a <base> tag could rewrite every relative /static load to an attacker path), and object-
# src is belt-and-suspenders against <object>/<embed>. The app renders all untrusted CV/model text
# via textContent, never innerHTML, so there is no live HTML sink today — this is INV-7 hardening at
# zero cost (the UI loads no <object>/<embed> and needs no <base>).
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

# The ASGI-scope key BodySizeLimitMiddleware stamps with 413 and request_logging reads back, so the
# access line reports the real client status and not the phantom 400 the fed disconnect produces
# (red-team F5). ONE constant shared by writer (body_limit) and reader (this module) so a typo can't
# silently regress the guard — .get() would otherwise fall back to the wrong status with no error.
BODY_LIMIT_STATUS_SCOPE_KEY = "ghirbal_body_limit_status"


def _secure(response: Response) -> Response:
    response.headers.update(SECURITY_HEADERS)
    return response


# The page, the liveness probe, and bundled static assets are loaded by the browser BEFORE it holds
# the token (the page SERVES the token), so they cannot carry it. Every OTHER route is a data API
# requiring the per-launch session credential (R-SEC-1: the credential is required on APIs,
# reads included — not only on the state-changing subset that also needs CSRF).
_CREDENTIAL_EXEMPT = frozenset({"/", "/health"})


def _requires_credential(path: str) -> bool:
    return path not in _CREDENTIAL_EXEMPT and not path.startswith("/static/")


def install_guards(api: FastAPI, host_set: set[str], csrf_token: str) -> None:
    @api.middleware("http")
    async def guards(request: Request, call_next: Handler) -> Response:
        path = request.url.path
        # A state-changing request additionally needs a loopback Origin (CSRF; a MISSING one is
        # rejected too — a real browser sends Origin on same-origin POST, R-SEC-1/FIX-6), and gets a
        # cheap declared-size fast-path before the body is read.
        if request.method in _MUTATING:
            origin = request.headers.get("origin")
            if origin is None or urlparse(origin).hostname not in host_set:
                logger.warning(
                    "event=guard_rejected method=%s route=%s status=403 reason=%s",
                    request.method,
                    path,
                    "bad_origin",
                )
                return _secure(Response("request origin missing or not allowed", status_code=403))
            # Fast-path: reject by the DECLARED size before the body is read at all. A chunked /
            # absent / lying Content-Length skips it and is caught by BodySizeLimitMiddleware
            # counting real bytes as they arrive (the actual bound, red-team D3).
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
                logger.warning(
                    "event=guard_rejected method=%s route=%s status=413 reason=%s",
                    request.method,
                    path,
                    "oversized",
                )
                return _secure(Response("request body too large", status_code=413))
        # The per-launch session credential — required on EVERY data API, reads included, so a
        # malicious local page cannot read a scorecard's CV PII even if it learns the id (R-SEC-1).
        if _requires_credential(path) and not secrets.compare_digest(
            request.headers.get("x-csrf-token", ""), csrf_token
        ):
            logger.warning(
                "event=guard_rejected method=%s route=%s status=403 reason=%s",
                request.method,
                path,
                "csrf",
            )
            return _secure(Response("missing or invalid session credential", status_code=403))
        return _secure(await call_next(request))


# batch.js polls GET /batch/{id} at ~3.3 Hz for the *hours* a large batch runs (STATE.md), so a
# per-poll INFO line would churn the 20 MB bounded log and evict the real signal that lives ONLY
# there — the INV-4 needs_review WARNINGs, the INV-8 rubric_approved audit line (F064, R-OBS-1).
# batch_start/batch_finish already record the job's lifecycle; a status poll is not a unit of
# work, so its HAPPY path drops to DEBUG. Matched by prefix, not the "/batch/{id}" template: the
# collection route is POST "/batch" (no trailing slash), so a batch START is never swept in.
_STATUS_POLL_PREFIX = "/batch/"
_FIRST_ERROR_STATUS = 400  # 2xx/3xx = success; >= 400 is a client/server error worth keeping


def _is_status_poll(method: str, path: str) -> bool:
    return method == "GET" and path.startswith(_STATUS_POLL_PREFIX)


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
            status = request.scope.get(BODY_LIMIT_STATUS_SCOPE_KEY, response.status_code)
            # A SUCCESSFUL status poll is heartbeat, not a unit of work -> DEBUG, off the INFO log
            # so it can't churn the bounded file; everything else — and any non-success poll (404
            # on an unknown job, 5xx) — stays INFO because that IS a real event to keep (F064).
            poll = _is_status_poll(request.method, request.url.path)
            level = logging.DEBUG if poll and status < _FIRST_ERROR_STATUS else logging.INFO
            logger.log(
                level,
                "event=request_done method=%s route=%s status=%s duration_ms=%s",
                request.method,
                request.url.path,
                status,
                elapsed,
            )
            return response
        finally:
            request_id_var.reset(token)
