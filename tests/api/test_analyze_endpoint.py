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
from ghirbal.application.ports.inference import InferenceBackend, InferenceRequest, InferenceResult
from ghirbal.application.ports.repository import ScorecardRepository
from ghirbal.domain.errors import BackendUnavailable, PersistenceError
from ghirbal.domain.scorecard import Scorecard
from ghirbal.domain.value_objects import ScorecardId

_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)
_CV = "Python developer, 6 years.\n\nLed a team of five."


def _make_client(backend: InferenceBackend, repo: ScorecardRepository) -> TestClient:
    app = create_app(TextDocumentParser(), backend, repo, InMemoryRubricStore())
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def _client(canned_text: str = _CANNED) -> TestClient:
    return _make_client(
        FakeInferenceBackend(canned_text=canned_text), InMemoryScorecardRepository()
    )


class _DownBackend(FakeInferenceBackend):
    """A backend whose server is unreachable — health() reports it (the /health 503 path)."""

    def health(self) -> bool:
        return False


class _UnavailableBackend(FakeInferenceBackend):
    """infer() fails as if the model server went away — the /analyze 503 mapping (F010/F034)."""

    def infer(self, request: InferenceRequest) -> InferenceResult:
        raise BackendUnavailable("connection refused")


class _SaveFailsRepo(InMemoryScorecardRepository):
    """save() hits a durable-storage fault — the /analyze 500 mapping (F021: not a 422)."""

    def save(self, scorecard: Scorecard) -> ScorecardId:
        raise PersistenceError("disk full")


class _DeleteFailsRepo(InMemoryScorecardRepository):
    """delete() hits a durable-storage fault — the DELETE 500 mapping (F004)."""

    def delete(self, scorecard_id: str) -> bool:
        raise PersistenceError("disk full")


def _approved(client: TestClient) -> str:
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    return version


def test_health_ok() -> None:
    resp = _client().get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_health_unavailable_is_503() -> None:
    # F008: a real probe of the backend port. When the model server can't serve, /health is 503 with
    # a fixed body — never leaking internals (R-PII-1), so the UI can show an honest offline state.
    client = _make_client(_DownBackend(), InMemoryScorecardRepository())
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json() == {"status": "unavailable"}


def test_analyze_backend_unavailable_is_503_not_422() -> None:
    # F010/F034: a backend transport failure is the SERVER's problem (503 "retry"), never a 422 that
    # tells the browser its perfectly-valid request was malformed.
    client = _make_client(_UnavailableBackend(), InMemoryScorecardRepository())
    version = _approved(client)
    body = {"cv_id": "cv1", "filename": "cv.txt", "content": _CV, "rubric_version": version}
    assert client.post("/analyze", json=body).status_code == 503


def test_analyze_persistence_error_is_500_not_422() -> None:
    # F021: now PersistenceError is typed, a disk-full while storing the scorecard is a 500 (a real
    # server fault), not the 422 the old GhirbalError catch-all mislabelled it as.
    client = _make_client(FakeInferenceBackend(canned_text=_CANNED), _SaveFailsRepo())
    version = _approved(client)
    body = {"cv_id": "cv1", "filename": "cv.txt", "content": _CV, "rubric_version": version}
    assert client.post("/analyze", json=body).status_code == 500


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


def _analyze(client: TestClient) -> str:
    version = _approved(client)
    body = {"cv_id": "cv1", "filename": "cv.txt", "content": _CV, "rubric_version": version}
    return client.post("/analyze", json=body).json()["scorecard_id"]


def test_delete_scorecard_erases_it_204_then_gone() -> None:
    # F004/F037: real CV-PII deletion. A stored scorecard is deleted (204), then a fetch 404s —
    # proving the evidence quotes are actually gone, not just hidden (the local privacy promise).
    client = _client()
    scorecard_id = _analyze(client)
    assert client.get(f"/scorecard/{scorecard_id}").status_code == 200  # exists first

    resp = client.delete(f"/scorecard/{scorecard_id}")
    assert resp.status_code == 204
    assert resp.content == b""  # 204 No Content carries no body
    assert client.get(f"/scorecard/{scorecard_id}").status_code == 404  # erased


def test_delete_missing_scorecard_is_404() -> None:
    assert _client().delete("/scorecard/does-not-exist").status_code == 404


def test_delete_is_idempotent_second_delete_is_404() -> None:
    # Deleting the same id twice: the first erases (204), the second finds nothing (404) — a clean
    # not-found, never a 500.
    client = _client()
    scorecard_id = _analyze(client)
    assert client.delete(f"/scorecard/{scorecard_id}").status_code == 204
    assert client.delete(f"/scorecard/{scorecard_id}").status_code == 404


def test_delete_persistence_error_is_500() -> None:
    # A storage fault during deletion surfaces as a typed 500 (R-ARCH-2), never a raw crash or a
    # false 204 that would claim erasure that did not happen.
    client = _make_client(FakeInferenceBackend(canned_text=_CANNED), _DeleteFailsRepo())
    assert client.delete("/scorecard/anything").status_code == 500


def test_delete_requires_the_session_credential() -> None:
    # DELETE is a mutation on PII: without the per-launch credential + loopback Origin the guard
    # rejects it at 403, before the route (R-SEC-1) — a malicious local page can't erase records.
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    no_token = TestClient(app, base_url="http://localhost")
    assert no_token.delete("/scorecard/anything").status_code == 403
