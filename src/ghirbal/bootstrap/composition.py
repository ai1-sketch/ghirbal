"""Composition root — the ONLY place that wires concrete adapters (R-ARCH-3).

Swapping the parser, the model backend, or the store is a one-line change here;
nothing else constructs an adapter.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI

from ghirbal.adapters.inbound.http.app import create_app
from ghirbal.adapters.outbound.entailment.onnx import OnnxEntailmentChecker
from ghirbal.adapters.outbound.inference.fake import FakeInferenceBackend
from ghirbal.adapters.outbound.inference.llamacpp import LlamaCppBackend
from ghirbal.adapters.outbound.parsing.docx import DocxDocumentParser
from ghirbal.adapters.outbound.parsing.pdf import PdfDocumentParser
from ghirbal.adapters.outbound.parsing.registry import RegistryDocumentParser
from ghirbal.adapters.outbound.parsing.subprocess_parser import SubprocessDocumentParser
from ghirbal.adapters.outbound.parsing.text import TextDocumentParser
from ghirbal.adapters.outbound.persistence.connection import LOCAL_OWNER
from ghirbal.adapters.outbound.persistence.sqlite_repo import SqliteScorecardRepository
from ghirbal.adapters.outbound.persistence.sqlite_rubric_store import SqliteRubricStore
from ghirbal.application.ports.entailment import EntailmentChecker
from ghirbal.application.ports.inference import InferenceBackend
from ghirbal.bootstrap.settings import Settings, load_settings
from ghirbal.domain.value_objects import ZERO_SHA256, ProvenanceTrust

logger = logging.getLogger(__name__)

_UNKNOWN_PROVENANCE = "unknown"
# setup_model.py remains the manifest source of truth. Keying the fact by the content hash makes a
# future/unrecognized model degrade to unknown instead of inheriting this model's quantization.
_MODEL_QUANTIZATION_BY_SHA256 = {
    "cd4526493dccbfd6791bee8822e37e30340074d1d4d9aada52ce09afefd6a33a": "QAT-Q4 (UD-Q4_K_XL)"
}


# What build_application constructed and therefore owns closing (R-ARCH-3). Concrete types on
# purpose: close() is NOT on the ports — fakes carry no lifecycle — so only bootstrap, which knows
# the concretes, can name what is closable.
_Closable = SqliteScorecardRepository | SqliteRubricStore | LlamaCppBackend


@dataclass(frozen=True)
class Application:
    settings: Settings
    api: FastAPI
    # In construction order; close() walks it in reverse — last opened, first closed.
    closables: tuple[_Closable, ...] = ()

    def close(self) -> None:
        # Best-effort over ALL closables: one failing close (a disk I/O error on the sqlite WAL)
        # must not abandon its siblings still open (red-team). The first failure re-raises AFTER
        # the walk — attempted-everything, silenced-nothing (INV-4).
        first: Exception | None = None
        for closable in reversed(self.closables):
            try:
                closable.close()
            except Exception as exc:  # noqa: BLE001 — keep closing the rest; first re-raised below
                if first is None:
                    first = exc
                else:
                    # A later failure can't also be raised, but dropping it silently is the swallow
                    # INV-4 forbids (and the comment above claims we don't) — record its type,
                    # PII-safe, no message (R-CODE-3, R-PII-1).
                    logger.warning("event=close_failed_suppressed exc_type=%s", type(exc).__name__)
        if first is not None:
            raise first


def _sha_trust(settings: Settings, *, supervisor_hashed: bool) -> ProvenanceTrust:
    """How far the configured model SHA can be trusted (INV-6). VERIFIED comes ONLY from
    ``supervisor_hashed`` — an in-process fact (the supervisor hashed the served bytes), never a
    config value, so env can't forge it. A bring-your-own-server hash is at best the operator's
    unverified assertion; no hash is UNVERIFIED (mirrors the supervisor's empty/zero test)."""
    if supervisor_hashed:
        return ProvenanceTrust.VERIFIED
    if settings.inference_model_sha256 in ("", ZERO_SHA256):
        return ProvenanceTrust.UNVERIFIED
    return ProvenanceTrust.ASSERTED


def _model_quantization(settings: Settings) -> str:
    return _MODEL_QUANTIZATION_BY_SHA256.get(settings.inference_model_sha256, _UNKNOWN_PROVENANCE)


def _llama_cpp_build(settings: Settings, *, supervisor_hashed: bool) -> str:
    # supervisor_hashed is also the in-process signal that __main__ started the managed server.
    # setup_model installs each build under llama/<version>; a manual inference URL has no such
    # trustworthy runtime fact and therefore stays unknown.
    if not supervisor_hashed or not settings.llama_dir:
        return _UNKNOWN_PROVENANCE
    build = Path(settings.llama_dir).name
    if not build.startswith("b") or not build[1:].isdigit():
        return _UNKNOWN_PROVENANCE
    return build


def build_application(
    settings: Settings | None = None, *, supervisor_hashed: bool = False
) -> Application:
    # Accept an already-loaded Settings so __main__ can configure logging from the SAME object,
    # before building; fall back to loading for direct callers/tests (R-CFG-1, ADR-0020).
    if settings is None:
        settings = load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    text_parser = TextDocumentParser(max_bytes=settings.max_cv_bytes)
    # The native (PyMuPDF / lxml) parsers run in a hard-timeout subprocess so a crafted file that
    # hangs or segfaults their C code can't wedge/kill the server (ADR-0019). Text stays in-process.
    timeout = settings.parse_timeout_seconds
    pdf_parser = SubprocessDocumentParser(
        PdfDocumentParser(max_bytes=settings.max_cv_bytes), timeout_seconds=timeout
    )
    docx_parser = SubprocessDocumentParser(
        DocxDocumentParser(max_bytes=settings.max_cv_bytes), timeout_seconds=timeout
    )
    parser = RegistryDocumentParser(
        {".txt": text_parser, ".md": text_parser, ".pdf": pdf_parser, ".docx": docx_parser}
    )
    # Everything constructed HERE gets closed by Application.close(), in reverse construction
    # order. Only the concretes we build join the list — the fake backend holds no resources.
    closables: list[_Closable] = []
    if settings.inference_url:
        llamacpp = LlamaCppBackend(
            settings.inference_url,
            settings.inference_model_id,
            settings.inference_model_sha256,
            trust=_sha_trust(settings, supervisor_hashed=supervisor_hashed),
            model_quantization=_model_quantization(settings),
            llama_cpp_build=_llama_cpp_build(settings, supervisor_hashed=supervisor_hashed),
            timeout=settings.inference_timeout_seconds,  # F068: operator knob, not a hardcode
        )
        closables.append(llamacpp)
        backend: InferenceBackend = llamacpp
    else:
        backend = FakeInferenceBackend()  # no model wired yet -> fail-closed fake
    try:
        # ADR-0027: the check an injection cannot talk to. Unconfigured -> None -> a no-op; the
        # 1.1 GB session is built once here, never per request.
        entailment: EntailmentChecker | None = None
        if settings.entailment_model_path and settings.entailment_tokenizer_path:
            entailment = OnnxEntailmentChecker(
                Path(settings.entailment_model_path), Path(settings.entailment_tokenizer_path)
            )

        # These two opens of the same file stay SEQUENTIAL — migration safety relies on serialized
        # opens (R-DATA-1); collect them in that same order so close() unwinds it exactly.
        repo = SqliteScorecardRepository(settings.db_path, owner_key=LOCAL_OWNER)
        closables.append(repo)
        rubric_store = SqliteRubricStore(settings.db_path, owner_key=LOCAL_OWNER)
        closables.append(rubric_store)

        # Record the effective NON-sensitive config once per run (R-CFG-1); data_dir especially —
        # a setup-script/app data-dir divergence is the one config drift that has actually bitten
        # this repo, and "which dir did this run use" is answerable only if it is logged (F197).
        logger.info(
            "event=startup backend=%s model_id=%s grounding=%s log_level=%s host=%s port=%s "
            "data_dir=%s max_cv_bytes=%s parse_timeout_seconds=%s",
            type(backend).__name__,
            settings.inference_model_id,
            # Whether the ADR-0027 check is live is exactly the kind of thing an operator must be
            # able to read back, not infer from their own env. A defense you cannot confirm is
            # running is a defense you should not claim.
            entailment is not None,
            settings.log_level,
            settings.host,
            settings.port,
            settings.data_dir,
            settings.max_cv_bytes,
            settings.parse_timeout_seconds,
        )
        api = create_app(
            parser,
            backend,
            repo,
            rubric_store,
            entailment=entailment,
            allowed_hosts=settings.allowed_hosts,
            max_cv_bytes=settings.max_cv_bytes,  # F033: ONE budget governs admission AND parsing
        )
        return Application(settings=settings, api=api, closables=tuple(closables))
    except Exception:
        # Partial construction must not leak what was already opened (a Windows file lock on the
        # DB) — the mirror, one level up, of open_connection's own close-on-error (red-team).
        # Suppressed: a failing cleanup close must not MASK the construction error being raised.
        for already in reversed(closables):
            with suppress(Exception):
                already.close()
        raise
