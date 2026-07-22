"""The /batch endpoint: score many CVs vs one approved rubric, poll done/total (C9, Phase 2)."""

from __future__ import annotations

import json
import time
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


def _approved(client: TestClient) -> str:
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    return version


def _cv(cv_id: str, filename: str = "cv.txt") -> dict[str, str]:
    return {"cv_id": cv_id, "filename": filename, "content": "Python developer.\n\nLed a team."}


def _wait_done(client: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(250):
        data: dict[str, Any] = client.get(f"/batch/{job_id}").json()
        if data["status"] == "done":
            return data
        time.sleep(0.02)
    raise AssertionError("batch did not finish in time")


def test_batch_scores_all_and_polls_to_done() -> None:
    client = _client()
    version = _approved(client)
    start = client.post("/batch", json={"rubric_version": version, "cvs": [_cv("a"), _cv("b")]})
    assert start.status_code == 200
    assert start.json()["total"] == 2

    done = _wait_done(client, start.json()["job_id"])
    assert done["done"] == 2
    assert len(done["items"]) == 2
    assert all(i["scorecard_id"] is not None and i["error"] is None for i in done["items"])
    # a clean, fully-supported must-have -> the strong band, with the summary carried in the payload
    assert all(i["band"] == "no_gap" for i in done["items"])
    assert all(i["summary"]["percent"] == 100.0 for i in done["items"])


def test_batch_unreadable_cv_is_a_review_row_not_a_drop() -> None:
    client = _client()
    version = _approved(client)
    start = client.post(
        "/batch", json={"rubric_version": version, "cvs": [_cv("ok"), _cv("bad", "cv.pdf")]}
    )
    by_id = {i["cv_id"]: i for i in _wait_done(client, start.json()["job_id"])["items"]}
    assert by_id["ok"]["scorecard_id"] is not None
    assert by_id["bad"]["scorecard_id"] is None
    assert by_id["bad"]["error"] is not None  # nothing dropped (INV-5)


def test_batch_against_pending_rubric_is_422() -> None:
    client = _client()
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    resp = client.post("/batch", json={"rubric_version": version, "cvs": [_cv("a")]})
    assert resp.status_code == 422  # not approved (INV-8)


def test_unknown_batch_is_404() -> None:
    assert _client().get("/batch/deadbeef").status_code == 404
