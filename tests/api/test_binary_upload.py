"""Binary (PDF/DOCX) upload via base64: transport + decoded-byte budget + fail-closed (ADR-0019)."""

from __future__ import annotations

import base64
import io
import time
from typing import Any

from docx import Document
from fastapi.testclient import TestClient
from fpdf import FPDF

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.inbound.http.schemas import MAX_CV_BYTES
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser
from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.memory import (
    InMemoryRubricStore,
    InMemoryScorecardRepository,
)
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
