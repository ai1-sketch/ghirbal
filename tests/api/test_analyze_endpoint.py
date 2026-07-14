"""The analyze/scorecard HTTP endpoints, end-to-end via TestClient (in-process)."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)

_BODY = {
    "cv_id": "cv1",
    "filename": "cv.txt",
    "content": "Python developer, 6 years.\n\nLed a team of five.",
    "rubric": {
        "requirements": [{"id": "r1", "text": "python", "category": "must_have", "weight": 1.0}],
        "version": "v1",
        "approved": True,
    },
}


def _client(canned_text: str) -> TestClient:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=canned_text),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    # base_url Host is TrustedHost-allowed; Origin + CSRF token simulate the local browser UI.
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def test_health_ok() -> None:
    assert _client("{}").get("/health").status_code == 200


def test_analyze_then_fetch_round_trip() -> None:
    canned = json.dumps(
        {
            "requirements": [
                {"requirement_id": "r1", "verdict": "supported", "support_block_ids": ["B1"]}
            ]
        }
    )
    client = _client(canned)

    resp = client.post("/analyze", json=_BODY)
    assert resp.status_code == 200
    data = resp.json()
    assert data["coverage"]["percent"] == 100.0
    assert data["needs_review"] is False

    fetched = client.get(f"/scorecard/{data['scorecard_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["cv_id"] == "cv1"


def test_unapproved_rubric_is_422() -> None:
    body = {**_BODY, "rubric": {**_BODY["rubric"], "approved": False}}
    resp = _client("{}").post("/analyze", json=body)
    assert resp.status_code == 422


def test_missing_scorecard_is_404() -> None:
    assert _client("{}").get("/scorecard/nope").status_code == 404


def test_security_headers_present() -> None:
    resp = _client("{}").get("/health")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
