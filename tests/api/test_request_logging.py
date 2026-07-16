"""The HTTP boundary logs one request line + echoes a correlation id, and flags guard rejections."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)

# request_done + guard_rejected are emitted by the middleware module (extracted from app.py).
_MW_LOGGER = "ghirbal.adapters.inbound.http.middleware"


def _app() -> FastAPI:
    return create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )


def test_request_done_is_logged_and_request_id_echoed(caplog: pytest.LogCaptureFixture) -> None:
    client = TestClient(_app(), base_url="http://localhost")
    with caplog.at_level(logging.INFO, logger=_MW_LOGGER):
        resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.headers.get("x-request-id")  # a report maps back to the log line
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "event=request_done" in m and "route=/health" in m and "status=200" in m for m in messages
    )


def test_guard_rejection_is_logged_with_a_reason_not_the_secret(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = TestClient(_app(), base_url="http://localhost")  # no Origin/CSRF -> rejected
    with caplog.at_level(logging.WARNING, logger=_MW_LOGGER):
        resp = client.post("/analyze", json={"cv_id": "x"})
    assert resp.status_code == 403
    messages = [r.getMessage() for r in caplog.records]
    assert any("event=guard_rejected" in m and "reason=bad_origin" in m for m in messages)
    assert not any("x-csrf-token" in m.lower() for m in messages)  # never log the token/headers
