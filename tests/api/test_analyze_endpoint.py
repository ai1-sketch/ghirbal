"""The analyze/scorecard HTTP endpoints, end-to-end via TestClient (in-process)."""

from __future__ import annotations

import hashlib
import json

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)

_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)
_CV = "Python developer, 6 years.\n\nLed a team of five."


def _client(canned_text: str = _CANNED) -> TestClient:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=canned_text),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def _approved(client: TestClient) -> str:
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    return version


def test_health_ok() -> None:
    assert _client().get("/health").status_code == 200


def test_analyze_then_fetch_round_trip() -> None:
    client = _client()
    version = _approved(client)
    body = {"cv_id": "cv1", "filename": "cv.txt", "content": _CV, "rubric_version": version}
    resp = client.post("/analyze", json=body)
    assert resp.status_code == 200
    data = resp.json()
    assert data["coverage"]["percent"] == 100.0
    assert data["needs_review"] is False
    assert data["provenance"]["schema_version"] == "4"
    assert data["provenance"]["extractor"] == "text/1"
    assert data["provenance"]["input_hash"] == hashlib.sha256(_CV.encode("utf-8")).hexdigest()

    fetched = client.get(f"/scorecard/{data['scorecard_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["cv_id"] == "cv1"


def test_missing_scorecard_is_404() -> None:
    assert _client().get("/scorecard/nope").status_code == 404


def test_security_headers_present() -> None:
    resp = _client().get("/health")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
