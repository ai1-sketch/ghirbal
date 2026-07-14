"""The /rubric assemble + approve endpoints — server-side approval (ADR-0016, KILL-1)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)


def _client() -> TestClient:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def test_create_rubric_returns_version_and_pending_requirements() -> None:
    resp = _client().post("/rubric", json={"must_have_text": "5 years Python\nUAE driving license"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["approved"] is False  # stored pending — only the human approves (INV-8)
    assert [r["text"] for r in data["requirements"]] == ["5 years Python", "UAE driving license"]
    assert all(r["category"] == "must_have" for r in data["requirements"])
    assert all(r["source"] == "typed" for r in data["requirements"])


def test_approve_flips_the_stored_rubric() -> None:
    client = _client()
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    resp = client.post(f"/rubric/{version}/approve")
    assert resp.status_code == 200
    assert resp.json()["approved"] is True


def test_empty_must_have_is_422() -> None:
    resp = _client().post("/rubric", json={"must_have_text": "   \n\n  "})
    assert resp.status_code == 422  # EmptyRubric — no requirements from any source


def test_approve_unknown_version_is_404() -> None:
    assert _client().post("/rubric/deadbeef/approve").status_code == 404
