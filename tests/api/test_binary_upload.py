"""Binary (PDF/DOCX) upload via base64: transport + decoded-byte budget + fail-closed (ADR-0019)."""

from __future__ import annotations

import base64
import io
import json
import time
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient
from fpdf import FPDF

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.inbound.http.routes import batch as batch_routes
from ghirbal.adapters.inbound.http.routes import common as common_routes
from ghirbal.adapters.inbound.http.schemas import (
    MAX_BATCH_DECODED_BYTES,
    MAX_BODY_BYTES,
    MAX_CONTENT_CHARS,
    MAX_CV_BYTES,
)
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser
from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
from ghirbal.application.use_cases.batch_runner import _MAX_RUNNING_JOBS
from ghirbal.bootstrap.settings import Settings

_CANNED = (
    '{"requirements": [{"requirement_id": "R1", "verdict": "supported",'
    ' "support_block_ids": ["B1"]}]}'
)


def _client() -> TestClient:
    parser = RegistryDocumentParser(
        {".txt": TextDocumentParser(), ".pdf": PdfDocumentParser(), ".docx": DocxDocumentParser()}
    )
    app = create_app(
        parser,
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


def _pdf_b64(text: str) -> str:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    pdf.multi_cell(0, 10, text)
    return base64.b64encode(bytes(pdf.output())).decode("ascii")


def _docx_b64(text: str) -> str:
    document = Document()
    document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _wait_done(client: TestClient, job_id: str) -> dict[str, Any]:
    for _ in range(250):
        data: dict[str, Any] = client.get(f"/batch/{job_id}").json()
        if data["status"] == "done":
            return data
        time.sleep(0.02)
    raise AssertionError("batch did not finish")


def test_max_cv_bytes_matches_settings() -> None:
    assert (
        Settings().max_cv_bytes == MAX_CV_BYTES
    )  # the drift guard (adapter can't import bootstrap)


def test_decoded_budget_matches_the_runner_concurrency_bound() -> None:
    # Eight retained jobs plus one serialized decode admission stay below the wire cap.
    assert (_MAX_RUNNING_JOBS + 1) * MAX_BATCH_DECODED_BYTES <= MAX_BODY_BYTES


def test_batch_over_aggregate_budget_is_413_before_base64_decode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    version = _approved(client)
    monkeypatch.setattr(batch_routes, "MAX_BATCH_DECODED_BYTES", 5)

    def _unexpected_decode(*_args: object, **_kwargs: object) -> bytes:
        raise AssertionError("aggregate preflight decoded a CV")

    monkeypatch.setattr(common_routes.base64, "b64decode", _unexpected_decode)
    cvs = [
        {"cv_id": "a", "filename": "a.txt", "content_b64": "eHl6"},
        {"cv_id": "b", "filename": "b.txt", "content_b64": "eHl6"},
    ]
    resp = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    assert resp.status_code == 413


def test_batch_allows_exactly_the_aggregate_decoded_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    version = _approved(client)
    monkeypatch.setattr(batch_routes, "MAX_BATCH_DECODED_BYTES", 6)
    cvs = [{"cv_id": "a", "filename": "a.txt", "content_b64": "UHl0aG9u"}]
    start = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    assert start.status_code == 200
    assert _wait_done(client, start.json()["job_id"])["items"][0]["scorecard_id"] is not None


def test_analyze_accepts_a_base64_pdf() -> None:
    client = _client()
    version = _approved(client)
    body = {
        "cv_id": "a",
        "filename": "cv.pdf",
        "content_b64": _pdf_b64("Python dev"),
        "rubric_version": version,
    }
    assert client.post("/analyze", json=body).status_code == 200


def test_analyze_accepts_a_base64_docx() -> None:
    # A 200 proves the DOCX decoded -> parsed to non-empty blocks -> scored; an empty or
    # unparseable DOCX would fail closed to 422, so this pins the whole server-side path (ADR-0019).
    client = _client()
    version = _approved(client)
    body = {
        "cv_id": "a",
        "filename": "cv.docx",
        "content_b64": _docx_b64("Python developer, six years."),
        "rubric_version": version,
    }
    assert client.post("/analyze", json=body).status_code == 200


def test_text_content_path_still_works() -> None:
    client = _client()
    version = _approved(client)
    body = {
        "cv_id": "a",
        "filename": "cv.txt",
        "content": "Python developer",
        "rubric_version": version,
    }
    assert client.post("/analyze", json=body).status_code == 200


def test_analyze_rejects_bad_base64() -> None:
    client = _client()
    version = _approved(client)
    body = {
        "cv_id": "a",
        "filename": "cv.pdf",
        "content_b64": "!!! not base64",
        "rubric_version": version,
    }
    assert client.post("/analyze", json=body).status_code == 422


def test_analyze_non_ascii_base64_is_422_not_500() -> None:
    # A non-ASCII content_b64 makes base64 raise a plain ValueError (not binascii.Error); it must
    # fail closed to 422, never a 500 (red-team D1).
    client = _client()
    version = _approved(client)
    body = {"cv_id": "a", "filename": "cv.pdf", "content_b64": "café", "rubric_version": version}
    assert client.post("/analyze", json=body).status_code == 422


def test_batch_non_ascii_base64_is_a_review_row_not_a_batch_crash() -> None:
    # A non-ASCII content_b64 makes base64 raise a plain ValueError (not binascii.Error). It must
    # not drop the whole batch with a 500 — it becomes a visible review row while the other CVs
    # still score (INV-5, red-team D1).
    client = _client()
    version = _approved(client)
    cvs = [
        {"cv_id": "bad_b64", "filename": "bad.pdf", "content_b64": "café"},
        {"cv_id": "ok", "filename": "ok.txt", "content": "Python developer"},
    ]
    start = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    assert start.status_code == 200
    by_id = {i["cv_id"]: i for i in _wait_done(client, start.json()["job_id"])["items"]}
    assert by_id["bad_b64"]["error"] is not None  # nothing dropped (INV-5)
    assert by_id["ok"]["scorecard_id"] is not None  # the valid CV still scored


def _raw_json(obj: dict[str, Any]) -> bytes:
    # Default ensure_ascii=True escapes a lone surrogate to the ASCII text "\ud800"; the server's
    # JSON parser then rebuilds the surrogate (httpx itself refuses to put one on the wire).
    return json.dumps(obj).encode("ascii")


def test_validation_error_does_not_echo_cv_content() -> None:
    # A validation failure must not echo the raw CV back — the default handler would (R-PII-1, D4).
    client = _client()
    version = _approved(client)
    marker = "SECRET_CV_TEXT_MARKER_9f3a"
    both = {
        "cv_id": "a",
        "filename": "cv.txt",
        "content": marker,
        "content_b64": "eA==",  # both sources set -> the xor validator fails
        "rubric_version": version,
    }
    resp = client.post("/analyze", json=both)
    assert resp.status_code == 422
    assert marker not in resp.text  # the CV text is NOT reflected in the error body


def test_lone_surrogate_input_is_clean_422_not_500() -> None:
    # A lone surrogate in `content` is rejected by pydantic-core; the default handler tries to echo
    # it and 500-crashes the JSON encoder. Our handler returns a clean 422 (red-team D4).
    client = _client()
    version = _approved(client)
    body = {"cv_id": "a", "filename": "cv.txt", "content": "\ud800", "rubric_version": version}
    resp = client.post(
        "/analyze", content=_raw_json(body), headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422


def test_batch_oversize_cv_is_a_review_row_not_a_whole_batch_drop() -> None:
    # One oversize CV must NOT 422 the whole batch (which the old DTO field cap did) — it becomes a
    # review row while the others still score (INV-5, red-team D2).
    client = _client()
    version = _approved(client)
    cvs = [
        {"cv_id": "big", "filename": "big.txt", "content": "x" * (MAX_CONTENT_CHARS + 1)},
        {"cv_id": "ok", "filename": "ok.txt", "content": "Python developer"},
    ]
    start = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    assert start.status_code == 200
    by_id = {i["cv_id"]: i for i in _wait_done(client, start.json()["job_id"])["items"]}
    assert by_id["big"]["error"] is not None  # nothing dropped (INV-5)
    assert by_id["ok"]["scorecard_id"] is not None  # the valid CV still scored


def test_batch_long_filename_cv_scores_and_does_not_drop_the_batch() -> None:
    # A CV with a long filename (cv_id = filename + "#idx" > 128 chars) is a valid CV — it must
    # score, and must NOT 422 the whole batch via a DTO id cap (INV-5, red-team F6).
    client = _client()
    version = _approved(client)
    long_name = "résumé_" + "a" * 130 + ".txt"
    cvs = [
        {"cv_id": long_name + "#0", "filename": long_name, "content": "Python developer"},
        {"cv_id": "ok#1", "filename": "ok.txt", "content": "Python developer"},
    ]
    start = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    assert start.status_code == 200
    by_id = {i["cv_id"]: i for i in _wait_done(client, start.json()["job_id"])["items"]}
    assert by_id[long_name + "#0"]["scorecard_id"] is not None  # the long-name CV still scored
    assert by_id["ok#1"]["scorecard_id"] is not None


def test_batch_bad_source_combo_is_a_review_row_not_a_batch_drop() -> None:
    # A batch item with BOTH or NEITHER source must become a review row, not a 422 that drops the
    # whole batch — BatchCvIn has no DTO xor; _cv_bytes enforces it per-CV (INV-5, red-team F6).
    client = _client()
    version = _approved(client)
    cvs = [
        {"cv_id": "both", "filename": "b.txt", "content": "x", "content_b64": "eA=="},
        {"cv_id": "neither", "filename": "n.txt"},
        {"cv_id": "ok", "filename": "ok.txt", "content": "Python developer"},
    ]
    start = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    assert start.status_code == 200
    by_id = {i["cv_id"]: i for i in _wait_done(client, start.json()["job_id"])["items"]}
    assert by_id["both"]["error"] is not None  # nothing dropped (INV-5)
    assert by_id["neither"]["error"] is not None
    assert by_id["ok"]["scorecard_id"] is not None


def test_both_or_neither_source_rejected() -> None:
    client = _client()
    version = _approved(client)
    both = {
        "cv_id": "a",
        "filename": "cv.txt",
        "content": "x",
        "content_b64": "eA==",
        "rubric_version": version,
    }
    neither = {"cv_id": "a", "filename": "cv.txt", "rubric_version": version}
    assert client.post("/analyze", json=both).status_code == 422
    assert client.post("/analyze", json=neither).status_code == 422


def test_batch_bad_binary_is_a_review_row_others_scored() -> None:
    client = _client()
    version = _approved(client)
    cvs = [
        {"cv_id": "ok", "filename": "ok.pdf", "content_b64": _pdf_b64("Python developer")},
        {"cv_id": "bad", "filename": "bad.pdf", "content_b64": "!!!"},  # undecodable -> review row
    ]
    start = client.post("/batch", json={"rubric_version": version, "cvs": cvs})
    by_id = {i["cv_id"]: i for i in _wait_done(client, start.json()["job_id"])["items"]}
    assert by_id["ok"]["scorecard_id"] is not None
    assert by_id["bad"]["error"] is not None  # nothing dropped (INV-5)
