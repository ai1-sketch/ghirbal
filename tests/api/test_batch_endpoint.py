"""The /batch endpoint: score many CVs vs one approved rubric, poll done/total (C9, Phase 2)."""

from __future__ import annotations

import json
import threading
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
from ghirbal.application.ports.inference import (
    InferenceBackend,
    InferenceRequest,
    InferenceResult,
    StopReason,
)
from ghirbal.domain.errors import BackendUnavailable
from ghirbal.domain.value_objects import ZERO_SHA256, ProvenanceTrust

_CANNED = json.dumps(
    {
        "requirements": [
            {"requirement_id": "R1", "verdict": "supported", "support_block_ids": ["B1"]}
        ]
    }
)


def _client_with(backend: InferenceBackend) -> TestClient:
    app = create_app(
        TextDocumentParser(),
        backend,
        InMemoryScorecardRepository(),
        InMemoryRubricStore(),
    )
    return TestClient(
        app,
        base_url="http://localhost",
        headers={"Origin": "http://localhost", "X-CSRF-Token": app.state.csrf_token},
    )


def _client() -> TestClient:
    return _client_with(FakeInferenceBackend(canned_text=_CANNED))


class _GatedBackend:
    """infer() blocks until the test releases it, so a batch can be observed mid-run and cancelled.

    The wait is BOUNDED (never infinite) so a logic bug can't hang the suite; it is fully offline.
    """

    def __init__(self, canned_text: str) -> None:
        self._canned = canned_text
        self.entered = threading.Event()  # set once infer() is reached -> the batch is RUNNING
        self.release = threading.Event()  # the test sets it to let the in-flight CV complete

    def infer(self, request: InferenceRequest) -> InferenceResult:
        self.entered.set()
        self.release.wait(timeout=5.0)  # bounded: a stuck test fails fast, never hangs
        return InferenceResult(
            text=self._canned,
            model_id="fake",
            model_sha256=ZERO_SHA256,
            model_trust=ProvenanceTrust.UNVERIFIED,
            stop_reason=StopReason.COMPLETE,
        )

    def health(self) -> bool:
        return True


class _AlwaysUnavailableBackend:
    """Every inference fails as if the model server went away — trips the batch circuit breaker."""

    def infer(self, request: InferenceRequest) -> InferenceResult:
        raise BackendUnavailable("connection refused")

    def health(self) -> bool:
        return True


def _approved(client: TestClient) -> str:
    version = client.post("/rubric", json={"must_have_text": "python"}).json()["version"]
    client.post(f"/rubric/{version}/approve")
    return version


def _approved_offline(client: TestClient) -> str:
    # Approve WITHOUT touching the backend: criteria_suggested=True skips the wrong-box classify, so
    # a gated/unavailable backend is exercised only by batch scoring, not by rubric creation.
    resp = client.post("/rubric", json={"must_have_text": "python", "criteria_suggested": True})
    version = resp.json()["version"]
    client.post(f"/rubric/{version}/approve")
    return version


def _cv(cv_id: str, filename: str = "cv.txt") -> dict[str, str]:
    return {"cv_id": cv_id, "filename": filename, "content": "Python developer.\n\nLed a team."}


def _wait_status(client: TestClient, job_id: str, status: str) -> dict[str, Any]:
    for _ in range(250):
        data: dict[str, Any] = client.get(f"/batch/{job_id}").json()
        if data["status"] == status:
            return data
        time.sleep(0.02)
    raise AssertionError(f"batch did not reach status={status} in time")


def _wait_done(client: TestClient, job_id: str) -> dict[str, Any]:
    return _wait_status(client, job_id, "done")


def test_batch_scores_all_and_polls_to_done() -> None:
    client = _client()
    version = _approved(client)
    start = client.post("/batch", json={"rubric_version": version, "cvs": [_cv("a"), _cv("b")]})
    assert start.status_code == 200
    assert start.json()["total"] == 2

    done = _wait_done(client, start.json()["job_id"])
    assert done["done"] == 2
    assert len(done["items"]) == 2
    assert done["failure"] is None  # a healthy DONE batch carries no failure cause (F032)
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


def test_cancel_running_batch_transitions_to_cancelled() -> None:
    # F001: a gated backend holds the first CV mid-inference so the job is observably RUNNING. The
    # cancel is answered 200 with the CURRENT status (still running — cancellation is cooperative),
    # then the job polls to the terminal "cancelled" state with the already-scored CV kept (INV-5).
    backend = _GatedBackend(_CANNED)
    client = _client_with(backend)
    version = _approved_offline(client)  # no backend classify, so the gate is scoring-only
    job_id = client.post(
        "/batch", json={"rubric_version": version, "cvs": [_cv("a"), _cv("b")]}
    ).json()["job_id"]

    assert backend.entered.wait(timeout=5.0)  # the batch is inside CV a's inference -> RUNNING
    resp = client.post(f"/batch/{job_id}/cancel")
    assert resp.status_code == 200
    assert resp.json()["status"] == "running"  # signalled, not yet transitioned (cooperative)
    assert resp.json()["done"] == 0

    backend.release.set()  # let CV a finish; the loop then sees the cancel BEFORE CV b
    data = _wait_status(client, job_id, "cancelled")
    assert data["done"] == 1  # CV a scored + kept; CV b skipped by the cancel (partial, INV-5)
    assert len(data["items"]) == 1


def test_cancel_terminal_batch_is_idempotent_200() -> None:
    # Cancelling an ALREADY-terminal job is a harmless idempotent 200 that leaves it terminal — a
    # retry/refresh must not error just because the job already finished.
    client = _client()
    version = _approved(client)
    job_id = client.post("/batch", json={"rubric_version": version, "cvs": [_cv("a")]}).json()[
        "job_id"
    ]
    _wait_done(client, job_id)
    resp = client.post(f"/batch/{job_id}/cancel")
    assert resp.status_code == 200
    assert resp.json()["status"] == "done"  # unchanged terminal state, not an error


def test_cancel_unknown_batch_is_404() -> None:
    assert _client().post("/batch/deadbeef/cancel").status_code == 404


def test_failed_batch_surfaces_its_cause_over_http() -> None:
    # F032/F036: when the model server is down for the whole batch, the circuit breaker fails the
    # job and the failure CAUSE is surfaced so the client can tell "model_unavailable" (retry once
    # it's back) from an internal crash — not one opaque "failed".
    client = _client_with(_AlwaysUnavailableBackend())
    version = _approved_offline(client)
    job_id = client.post(
        "/batch", json={"rubric_version": version, "cvs": [_cv("a"), _cv("b"), _cv("c")]}
    ).json()["job_id"]
    data = _wait_status(client, job_id, "failed")
    assert data["failure"] == "model_unavailable"
