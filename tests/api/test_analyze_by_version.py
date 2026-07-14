"""/analyze via a server-approved rubric_version — the secure path (C5, ADR-0016/KILL-1)."""

from __future__ import annotations

import json
from typing import Any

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
_CV = {"cv_id": "cv1", "filename": "cv.txt", "content": "Python developer.\n\nLed a team."}


def _client() -> TestClient:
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


def _analyze(client: TestClient, **over: Any) -> Any:
    return client.post("/analyze", json={**_CV, **over})


def test_analyze_with_approved_version_scores() -> None:
    client = _client()
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    resp = _analyze(client, rubric_version=version)
    assert resp.status_code == 200
    assert resp.json()["coverage"]["percent"] == 100.0


def test_analyze_with_pending_version_is_refused() -> None:
    client = _client()
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    resp = _analyze(client, rubric_version=version)  # never approved
    assert resp.status_code == 422  # RubricNotApproved (INV-8)


def test_analyze_with_unknown_version_is_refused() -> None:
    assert _analyze(_client(), rubric_version="deadbeef").status_code == 422  # RubricNotFound


def test_inline_rubric_alone_is_refused() -> None:
    # The legacy inline path is gone (C7/KILL-1): an inline rubric with no version is refused, and
    # a client-asserted `approved` is meaningless — the server owns approval now.
    inline = {
        "requirements": [{"id": "r1", "text": "python", "category": "must_have", "weight": 1.0}],
        "version": "v1",
        "approved": True,
    }
    assert _analyze(_client(), rubric=inline).status_code == 422  # rubric_version is required


def test_missing_version_is_422() -> None:
    assert _client().post("/analyze", json=_CV).status_code == 422  # rubric_version is required
