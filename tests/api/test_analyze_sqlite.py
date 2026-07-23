"""Regression: the analyze endpoint works with the REAL SQLite repo, cross-thread.

A sync FastAPI endpoint runs in a worker thread, so the SQLite connection is used
from a different thread than the one that opened it. In-memory-repo tests miss this;
this test (real adapter, through the app) reproduces and locks the fix.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import InMemoryRubricStore
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository


def test_analyze_and_fetch_with_real_sqlite(tmp_path: Path) -> None:
    repo = SqliteScorecardRepository(tmp_path / "ghirbal.db")
    canned = json.dumps(
        {
            "requirements": [
                {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
            ]
        }
    )
    app = create_app(
        TextDocumentParser(), FakeInferenceBackend(canned_text=canned), repo, InMemoryRubricStore()
    )
    client = TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )

    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    body = {
        "cv_id": "cv1",
        "filename": "cv.txt",
        "content": "Python developer, 6 years.\n\nLed a team.",
        "rubric_version": version,
    }
    resp = client.post("/analyze", json=body)
    assert resp.status_code == 200  # would be 500 (cross-thread SQLite) before the fix
    fetched = client.get(f"/scorecard/{resp.json()['scorecard_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["coverage"]["percent"] == 100.0
    repo.close()
