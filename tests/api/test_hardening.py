"""Red-team hardening, verified at the HTTP edge (INV-3/8, R-SEC-1/2)."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.inbound.http.schemas import MAX_CONTENT_CHARS
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)

_SUPPORTED_R1 = json.dumps(
    {
        "requirements": [
            {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)


def _client(canned: str = _SUPPORTED_R1) -> TestClient:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=canned),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    # Default Origin + CSRF token simulate the local browser UI (both required on mutations).
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def _body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "cv_id": "cv1",
        "filename": "cv.txt",
        "content": "Python developer, 6 years.\n\nLed a team.",
        "rubric": {
            "requirements": [
                {"id": "r1", "text": "python", "category": "must_have", "weight": 1.0}
            ],
            "version": "v1",
            "approved": True,
        },
    }
    body.update(over)
    return body


def test_evidence_is_the_claim_text_not_an_id() -> None:
    resp = _client().post("/analyze", json=_body())
    assert resp.status_code == 200
    scored = resp.json()["scored"]
    assert scored[0]["evidence"] == ["Python developer, 6 years."]  # the actual paragraph (INV-3)


def test_duplicate_requirement_ids_is_422() -> None:
    rubric = {
        "requirements": [
            {"id": "r1", "text": "python", "category": "must_have", "weight": 1.0},
            {"id": "r1", "text": "sql", "category": "must_have", "weight": 1.0},
        ],
        "version": "v1",
        "approved": True,
    }
    assert _client().post("/analyze", json=_body(rubric=rubric)).status_code == 422


def test_negative_weight_is_422() -> None:
    rubric = {
        "requirements": [{"id": "r1", "text": "python", "category": "must_have", "weight": -1.0}],
        "version": "v1",
        "approved": True,
    }
    assert _client().post("/analyze", json=_body(rubric=rubric)).status_code == 422


def test_oversized_content_is_422() -> None:
    assert (
        _client().post("/analyze", json=_body(content="x" * (MAX_CONTENT_CHARS + 1))).status_code
        == 422
    )


def test_cross_origin_post_is_rejected() -> None:
    resp = _client().post("/analyze", json=_body(), headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403


def test_same_origin_post_is_allowed() -> None:
    resp = _client().post("/analyze", json=_body(), headers={"Origin": "http://localhost"})
    assert resp.status_code == 200


def test_missing_origin_post_is_rejected() -> None:
    # No Origin header at all → not the local UI → reject fail-closed (FIX-6).
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_SUPPORTED_R1),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    client = TestClient(app, base_url="http://localhost")
    assert client.post("/analyze", json=_body()).status_code == 403


def test_missing_csrf_token_post_is_rejected() -> None:
    # Valid Origin but no CSRF token → not the human-rendered UI → reject (batch red-team FIX-6).
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_SUPPORTED_R1),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    client = TestClient(app, base_url="http://localhost", headers={"Origin": "http://localhost"})
    assert client.post("/analyze", json=_body()).status_code == 403
