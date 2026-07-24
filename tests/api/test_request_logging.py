"""The HTTP boundary logs one request line + echoes a correlation id, and flags guard rejections."""

from __future__ import annotations

import json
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

_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)


def _app() -> FastAPI:
    return create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )


def _credentialed_client() -> TestClient:
    # The batch routes need the per-launch credential + a loopback Origin (R-SEC-1); read the token
    # server-side from app.state, exactly as the batch endpoint tests do.
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_CANNED),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def _start_batch(client: TestClient) -> str:
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    cv = {"cv_id": "a", "filename": "cv.txt", "content": "Python developer."}
    start = client.post("/batch", json={"rubric_version": version, "cvs": [cv]})
    return str(start.json()["job_id"])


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


def test_batch_start_is_info_but_status_poll_is_debug(caplog: pytest.LogCaptureFixture) -> None:
    # The 3.3 Hz status poll is heartbeat -> DEBUG so it can't churn the 20 MB log; the batch START
    # it polls IS a unit of work and stays at INFO. The "/batch" vs "/batch/{id}" split proves the
    # collection route is never swept in (F064).
    client = _credentialed_client()
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    cv = {"cv_id": "a", "filename": "cv.txt", "content": "Python developer."}
    with caplog.at_level(logging.DEBUG, logger=_MW_LOGGER):
        start = client.post("/batch", json={"rubric_version": version, "cvs": [cv]})
        job_id = start.json()["job_id"]
        poll = client.get(f"/batch/{job_id}")
    assert start.status_code == 200 and poll.status_code == 200
    done = [r for r in caplog.records if "event=request_done" in r.getMessage()]
    start_line = next(r for r in done if "method=POST route=/batch status=200" in r.getMessage())
    poll_line = next(
        r for r in done if f"method=GET route=/batch/{job_id} status=200" in r.getMessage()
    )
    assert start_line.levelno == logging.INFO  # a batch start is a unit of work
    assert poll_line.levelno == logging.DEBUG  # its status poll is heartbeat, off the INFO log


def test_unknown_batch_poll_stays_info_as_signal(caplog: pytest.LogCaptureFixture) -> None:
    # A poll that 404s (the job vanished — batch.js only polls a job it just started) is a real
    # event, not heartbeat: the level downgrade is gated on success, so this stays INFO (F064).
    client = _credentialed_client()
    with caplog.at_level(logging.DEBUG, logger=_MW_LOGGER):
        resp = client.get("/batch/deadbeef")
    assert resp.status_code == 404
    polls = [
        r
        for r in caplog.records
        if "event=request_done" in r.getMessage() and "route=/batch/deadbeef" in r.getMessage()
    ]
    assert polls  # the poll is still logged — never silent (INV-4)
    assert all(r.levelno == logging.INFO for r in polls)  # a non-success poll keeps its signal
