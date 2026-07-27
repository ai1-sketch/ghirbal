"""Red-team hardening, verified at the HTTP edge (INV-3/8, R-SEC-1/2)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.inbound.http.schemas import MAX_BODY_BYTES, MAX_CONTENT_CHARS
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)

# The assembled rubric gives its single must-have the id R1 (assemble_rubric).
_SUPPORTED_R1 = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)
_CV = "Python developer, 6 years.\n\nLed a team."


def _app() -> Any:
    return create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_SUPPORTED_R1),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )


def _client() -> TestClient:
    app = _app()
    # Default Origin + CSRF token simulate the local browser UI (both required on mutations).
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def _approved(client: TestClient, must_have: str = "python") -> str:
    version = client.post("/rubric", json={"must_have_text": must_have}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    return version


def _body(version: str, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "cv_id": "cv1",
        "filename": "cv.txt",
        "content": _CV,
        "rubric_version": version,
    }
    body.update(over)
    return body


def test_evidence_is_the_claim_text_not_an_id() -> None:
    client = _client()
    resp = client.post("/analyze", json=_body(_approved(client)))
    assert resp.status_code == 200
    scored = resp.json()["scored"]
    assert scored[0]["evidence"] == ["Python developer, 6 years."]  # the actual paragraph (INV-3)


def test_oversized_content_is_413() -> None:
    # Size is enforced per-CV in _cv_bytes now (not a DTO field cap), so oversize text is a clean
    # 413 on /analyze — and a per-CV review row in a batch, never a whole-batch drop (D2).
    client = _client()
    body = _body(_approved(client), content="x" * (MAX_CONTENT_CHARS + 1))
    assert client.post("/analyze", json=body).status_code == 413


def test_oversized_body_is_413_before_it_is_buffered() -> None:
    # A body whose declared size exceeds the ceiling is rejected at the guard, before parsing.
    resp = _client().post(
        "/analyze",
        content=b'{"cv_id":"x"}',
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(MAX_BODY_BYTES + 1),
        },
    )
    assert resp.status_code == 413


def _small_cap_client() -> TestClient:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_SUPPORTED_R1),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
        max_body_bytes=200,
    )
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def test_chunked_body_without_content_length_is_413() -> None:
    # A chunked body carries NO Content-Length, so the header fast-path can't see it; the streaming
    # cap must still stop it through the real middleware stack (red-team D3). Streaming an iterator
    # makes httpx omit Content-Length and use chunked transfer.
    resp = _small_cap_client().post("/analyze", content=(b"x" * 100 for _ in range(5)))
    assert resp.status_code == 413


def test_body_cap_rejection_is_logged_as_413_not_400(caplog: pytest.LogCaptureFixture) -> None:
    # The streaming 413 replaces a swallowed inner 400; the request_done access line must report the
    # real client status (413), not the phantom 400 (red-team F5).
    with caplog.at_level(logging.INFO):
        resp = _small_cap_client().post("/analyze", content=(b"x" * 100 for _ in range(5)))
    assert resp.status_code == 413
    done = [r.getMessage() for r in caplog.records if "event=request_done" in r.getMessage()]
    assert done, "no request_done access line was logged"
    assert all("status=413" in m for m in done)
    assert not any("status=400" in m for m in done)


def test_body_cap_413_carries_a_real_request_id() -> None:
    # The 413 must carry X-Request-Id like every other response, not the unset "-" default — proving
    # the correlation id set by the nested request-logging reaches the outer middleware's response,
    # so a rejected upload is traceable. Both read the same contextvar, so the id also matches the
    # request_done access line by construction (observability follow-up).
    resp = _small_cap_client().post("/analyze", content=(b"x" * 100 for _ in range(5)))
    assert resp.status_code == 413
    header_id = resp.headers.get("X-Request-Id", "")
    assert re.fullmatch(r"[0-9a-f]{12}", header_id)  # a real minted id (uuid4().hex[:12]), not "-"


def test_oversize_batch_body_is_413() -> None:
    # A /batch whose TOTAL body exceeds the budget is 413'd even when the file COUNT is within cap —
    # the UI shows a size-specific message for exactly this status (red-team residual).
    client = _small_cap_client()
    version = _approved(client)
    cvs = [
        {"cv_id": f"c{i}", "filename": f"c{i}.txt", "content": "python developer " * 5}
        for i in range(5)
    ]
    resp = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    assert resp.status_code == 413


def test_normal_request_under_cap_still_works_with_the_middleware() -> None:
    # The body cap must not be a false positive: a normal small request still reaches the route and
    # scores 200 with the middleware in the stack.
    client = _small_cap_client()
    version = _approved(client)
    body = {"cv_id": "c", "filename": "c.txt", "content": "python", "rubric_version": version}
    resp = client.post("/analyze", json=body)
    assert resp.status_code == 200


def test_cross_origin_post_is_rejected() -> None:
    resp = _client().post("/analyze", json=_body("x"), headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403  # rejected at the guard, before the body is even read


def test_same_origin_post_is_allowed() -> None:
    client = _client()
    resp = client.post(
        "/analyze", json=_body(_approved(client)), headers={"Origin": "http://localhost"}
    )
    assert resp.status_code == 200


def test_missing_origin_post_is_rejected() -> None:
    client = TestClient(_app(), base_url="http://localhost")  # no Origin, no token
    assert client.post("/analyze", json=_body("x")).status_code == 403


def test_read_apis_require_the_session_credential() -> None:
    # R-SEC-1: the per-launch session credential is required on APIs, READS included — a GET
    # /scorecard returns CV PII, so a malicious local page cannot read it without the token even if
    # it learns the id. The credential check sits in the guard, before the route (so no id needed).
    no_token = TestClient(_app(), base_url="http://localhost")
    assert no_token.get("/scorecard/anything").status_code == 403
    assert no_token.get("/batch/anything").status_code == 403
    # ...but the page and the liveness probe are exempt (the browser loads them BEFORE it holds the
    # token — the page is what serves it).
    assert no_token.get("/health").status_code == 200
    assert no_token.get("/").status_code == 200


def test_read_apis_pass_with_the_credential() -> None:
    # With the token, a read reaches the route: a missing scorecard is a 404 (not a 403), proving
    # the credential gate opened and did not swallow a legitimate read.
    app = _app()
    client = TestClient(
        app, base_url="http://localhost", headers={"X-CSRF-Token": app.state.csrf_token}
    )
    assert client.get("/scorecard/does-not-exist").status_code == 404


def test_secure_headers_on_an_early_reject() -> None:
    # Every response — including the guard's early 403 — carries the security headers (red-team: the
    # early returns used to skip them); PII-bearing responses also carry Cache-Control: no-store.
    resp = TestClient(_app(), base_url="http://localhost").get("/scorecard/x")
    assert resp.status_code == 403
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["cache-control"] == "no-store"


def test_missing_csrf_token_post_is_rejected() -> None:
    client = TestClient(_app(), base_url="http://localhost", headers={"Origin": "http://localhost"})
    assert client.post("/analyze", json=_body("x")).status_code == 403
