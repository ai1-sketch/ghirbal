"""The pure-ASGI body-size cap rejects an oversize body even without a Content-Length (ADR-0019)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import cast

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.types import ASGIApp, Message, Receive, Scope, Send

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


def test_concurrent_bodies_share_one_aggregate_wire_budget() -> None:
    async def scenario() -> None:
        first_received = asyncio.Event()
        release_first = asyncio.Event()

        async def holding_app(scope: Scope, receive: Receive, send: Send) -> None:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if scope["path"] == "/hold":
                first_received.set()
                await release_first.wait()
            await PlainTextResponse("ok")(scope, receive, send)

        middleware = BodySizeLimitMiddleware(cast(ASGIApp, holding_app), max_bytes=100)
        first_messages: list[Message] = []
        second_messages: list[Message] = []
        first = asyncio.create_task(
            middleware(_scope("/hold"), _one_chunk(b"a" * 60), _collector(first_messages))
        )
        await asyncio.wait_for(first_received.wait(), timeout=1)
        await middleware(_scope("/second"), _one_chunk(b"b" * 60), _collector(second_messages))
        release_first.set()
        await first
        assert _status(first_messages) == 200
        assert _status(second_messages) == 413

    asyncio.run(scenario())


def _scope(path: str) -> Scope:
    return cast(Scope, {"type": "http", "path": path})


def _one_chunk(body: bytes) -> Receive:
    async def receive() -> Message:
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


def _collector(messages: list[Message]) -> Send:
    async def send(message: Message) -> None:
        messages.append(message)

    return send


def _status(messages: list[Message]) -> int:
    starts = [message for message in messages if message["type"] == "http.response.start"]
    return cast(int, starts[0]["status"])
