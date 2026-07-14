"""Composition root — the ONLY place that wires concrete adapters (R-ARCH-3).

Swapping the parser, the model backend, or the store is a one-line change here;
nothing else constructs an adapter.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import FastAPI

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser
from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.bootstrap.settings import Settings, load_settings


@dataclass(frozen=True)
class Application:
    settings: Settings
    api: FastAPI


def build_application() -> Application:
    settings = load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    text_parser = TextDocumentParser(max_bytes=settings.max_cv_bytes)
    pdf_parser = PdfDocumentParser(max_bytes=settings.max_cv_bytes)
    docx_parser = DocxDocumentParser(max_bytes=settings.max_cv_bytes)
    parser = RegistryDocumentParser(
        {".txt": text_parser, ".md": text_parser, ".pdf": pdf_parser, ".docx": docx_parser}
    )
    backend = FakeInferenceBackend()  # a real llama.cpp backend replaces this later
    repo = SqliteScorecardRepository(settings.db_path)

    api = create_app(parser, backend, repo, allowed_hosts=settings.allowed_hosts)
    return Application(settings=settings, api=api)
