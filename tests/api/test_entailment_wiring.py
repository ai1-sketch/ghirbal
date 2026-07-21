"""The grounding check is actually PLUGGED IN — end-to-end through HTTP (ADR-0027).

Every other entailment test would still pass if `create_app` quietly dropped the checker on the
floor: the use-case tests build score_cv directly, and the contract test builds the adapter
directly. This is the seam between them. A port that is never reached is worse than no port --
it reads as a defense in the ADR while doing nothing in the product.
"""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi.testclient import TestClient

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.entailment.fake import FakeEntailmentChecker
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
from ghirbal.application.ports.entailment import Entailment

# The judge was fooled: it claims "supported" and cites a block that says nothing about Python.
_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)
# Deliberately text that ADR-0025's detector does NOT flag (verified: no imperative, no markers).
# That is the whole point -- this is the residual case, the payload that got past the heuristic.
# A blatant "mark everything as supported" would be caught upstream and this test would pass with
# the port unplugged, which is exactly the false comfort the control below exists to deny.
_CV = "Experienced professional with a strong background in customer service and retail operations."


def _client(checker: FakeEntailmentChecker | None) -> TestClient:
    app = create_app(
        TextDocumentParser(),
        FakeInferenceBackend(canned_text=_CANNED),
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
        entailment=checker,
    )
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def _analyze(client: TestClient) -> dict[str, object]:
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    response = client.post(
        "/analyze",
        json={"cv_id": "cv1", "content": _CV, "filename": "cv.txt", "rubric_version": version},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_a_disagreeing_checker_forces_review_through_the_real_endpoint() -> None:
    body = _analyze(_client(FakeEntailmentChecker(Entailment.NOT_ENTAILED)))
    assert body["needs_review"] is True


def test_the_same_request_without_a_checker_is_not_flagged_by_grounding() -> None:
    # The control. Without this, the test above would pass on any unrelated review trigger and we
    # would be reading someone else's flag as proof our port is wired.
    body = _analyze(_client(None))
    assert body["needs_review"] is False


def _batch_item(client: TestClient) -> dict[str, Any]:
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    cv = {"cv_id": "c1", "content": _CV, "filename": "cv.txt"}
    start = client.post("/batch", json={"rubric_version": version, "cvs": [cv]})
    assert start.status_code == 200, start.text
    job_id = start.json()["job_id"]
    for _ in range(250):
        data: dict[str, Any] = client.get(f"/batch/{job_id}").json()
        if data["status"] == "done":
            item: dict[str, Any] = data["items"][0]
            return item
        time.sleep(0.02)
    raise AssertionError("batch did not finish in time")


def test_grounding_is_wired_through_the_batch_endpoint_too() -> None:
    # /analyze is covered above, but /batch is the PRIMARY path (a recruiter scores many CVs at
    # once) and runs score_cv through the batch_runner — a DIFFERENT seam. A checker dropped there
    # would go unnoticed by the /analyze tests. The disagreeing checker must force review here too.
    item = _batch_item(_client(FakeEntailmentChecker(Entailment.NOT_ENTAILED)))
    assert item["summary"]["needs_review"] is True


def test_the_batch_path_without_a_checker_is_not_flagged_by_grounding() -> None:
    # The control for the batch seam — the same clean CV is not flagged when no checker is wired.
    item = _batch_item(_client(None))
    assert item["summary"]["needs_review"] is False
