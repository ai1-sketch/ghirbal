"""The local UI is served with its assets, all same-origin (INV-1 / R-SEC-1)."""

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
    return TestClient(app, base_url="http://localhost")


def test_index_page_served() -> None:
    resp = _client().get("/")
    assert resp.status_code == 200
    assert "غِربال" in resp.text
    assert "/static/js/main.js" in resp.text  # ES-module entry, local, not a CDN


def test_static_assets_served() -> None:
    client = _client()
    assert client.get("/static/js/main.js").status_code == 200
    assert client.get("/static/js/export.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_csp_header_is_self_only() -> None:
    resp = _client().get("/")
    assert "default-src 'self'" in resp.headers["content-security-policy"]


def test_csrf_token_injected_into_page() -> None:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    html = TestClient(app, base_url="http://localhost").get("/").text
    assert "{{CSRF_TOKEN}}" not in html  # placeholder was replaced
    assert app.state.csrf_token in html  # the real per-process token is embedded
