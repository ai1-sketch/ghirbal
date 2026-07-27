"""A pure-ASGI request-body size cap enforced as the body is received (ADR-0019, red-team D3).

The Content-Length header check in ``app.py`` is a cheap fast-path, but a chunked / absent / lying
Content-Length skips it. This middleware accounts received bytes across concurrent requests and,
when admitting a chunk would pass the cap, sends a 413 and feeds the app ``http.disconnect``. This
bounds in-flight wire bytes; JSON parsing and decoded payload overhead are separate (R-SEC-2).
It is pure ASGI (not ``BaseHTTPMiddleware``) so it wraps ``receive`` without consuming the stream:
under the cap the app reads the body normally.

Sending the 413 from inside the wrapped ``receive`` (rather than raising) is deliberate: FastAPI
turns any exception raised from ``receive`` into a generic 400 "error parsing the body", so a raise
would bound memory but return the wrong status. Emitting the response here keeps the 413 correct.

Precondition: every Ghirbal route reads the request body (during validation) BEFORE it emits its
response, so the cap always trips before the app has started responding. A future endpoint that
streamed a response while still lazily reading the body would break that assumption (a 413 injected
mid-response is a protocol error) and would need this revisited.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from starlette.requests import ClientDisconnect
from starlette.responses import PlainTextResponse

from ghirbal.adapters.inbound.http.middleware import (
    BODY_LIMIT_STATUS_SCOPE_KEY,
    SECURITY_HEADERS,
)
from ghirbal.application.correlation import request_id_var

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)


class BodySizeLimitMiddleware:
    """Reject when one body or all concurrent in-flight bodies exceed ``max_bytes``."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes
        self._in_flight_bytes = 0
        self._lock = threading.Lock()

    def _reserve(self, size: int) -> bool:
        with self._lock:
            if self._in_flight_bytes + size > self._max_bytes:
                return False
            self._in_flight_bytes += size
            return True

    def _release(self, size: int) -> None:
        with self._lock:
            self._in_flight_bytes -= size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # websockets/lifespan carry no HTTP body — pass through
            await self._app(scope, receive, send)
            return

        reserved = 0
        rejected = False

        async def counting_receive() -> Message:
            nonlocal reserved, rejected
            if rejected:  # already answered with 413 — starve the app so it unwinds
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                chunk_size = len(message.get("body", b""))
                if not self._reserve(chunk_size):
                    rejected = True
                    # The disconnect we feed makes the inner app produce a 400 that we then swallow;
                    # record the REAL client status so the outer request-logging (nested inside this
                    # middleware) reports 413, not that phantom 400 (red-team F5).
                    scope[BODY_LIMIT_STATUS_SCOPE_KEY] = 413
                    # PII-safe: only the route path + the cap, never body content (R-PII-1).
                    logger.warning(
                        "event=body_too_large route=%s max_bytes=%s status=413",
                        scope.get("path", "?"),
                        self._max_bytes,
                    )
                    # Carry the SAME correlation id the nested request-logging mints on entry, so a
                    # 413 the client sees maps to its access line just like every other response.
                    response = PlainTextResponse(
                        "request body too large",
                        status_code=413,
                        # This 413 is emitted OUTSIDE the guards middleware, so stamp the same
                        # security headers here or it would ship without them (red-team).
                        headers={"X-Request-Id": request_id_var.get(), **SECURITY_HEADERS},
                    )
                    await response(scope, receive, send)
                    return {"type": "http.disconnect"}
                reserved += chunk_size
            return message

        async def guarded_send(message: Message) -> None:
            if not rejected:  # once we've sent our 413, drop whatever the app tries to send
                await send(message)

        try:
            await self._app(scope, counting_receive, guarded_send)
        except ClientDisconnect:
            # The app read the http.disconnect WE fed it after sending the 413 and surfaced it as a
            # ClientDisconnect. That's expected — our response already went out. A genuine client
            # disconnect (rejected is False) is a real error and must still propagate.
            if not rejected:
                raise
        finally:
            self._release(reserved)
