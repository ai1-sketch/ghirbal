"""The pure-ASGI body-size cap rejects an oversize body even without a Content-Length (ADR-0019)."""

from __future__ import annotations

from collections.abc import Iterator

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from ghirbal.adapters.inbound.http.body_limit import BodySizeLimitMiddleware


async def _echo(request: object) -> PlainTextResponse:
    body = await request.body()  # type: ignore[attr-defined]
    return PlainTextResponse(f"got {len(body)}")


def _client(max_bytes: int) -> TestClient:
    # add_middleware (not an outer wrap) places it inside Starlette's ServerErrorMiddleware, the
    # same layering create_app uses, so the 413 is emitted cleanly through the real stack.
    app = Starlette(routes=[Route("/", _echo, methods=["POST"])])
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=max_bytes)
    return TestClient(app)


def test_small_body_passes_through_intact() -> None:
    resp = _client(1000).post("/", content=b"x" * 100)
    assert resp.status_code == 200
    assert resp.text == "got 100"  # the body still reached the route unchanged


def test_oversize_body_with_content_length_is_413() -> None:
    resp = _client(100).post("/", content=b"x" * 200)
    assert resp.status_code == 413


def test_oversize_body_without_content_length_is_413() -> None:
    # A streamed (chunked) body carries no Content-Length, so the header fast-path can't see it —
    # the streaming counter must still stop it (the whole point of red-team D3).
    def chunks() -> Iterator[bytes]:
        for _ in range(10):
            yield b"x" * 50  # 500 bytes total, over the 100-byte cap

    resp = _client(100).post("/", content=chunks())
    assert resp.status_code == 413


def test_small_chunked_body_still_passes() -> None:
    # A legitimate chunked request under the cap must NOT be rejected (no false positive).
    def chunks() -> Iterator[bytes]:
        yield b"x" * 30
        yield b"x" * 30

    resp = _client(1000).post("/", content=chunks())
    assert resp.status_code == 200
    assert resp.text == "got 60"
