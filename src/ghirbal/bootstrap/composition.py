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
from ghirbal.bootstrap.launch_plan import LaunchPlan
from ghirbal.bootstrap.settings import Settings, load_settings
from ghirbal.domain.value_objects import ZERO_SHA256, ProvenanceTrust

logger = logging.getLogger(__name__)

_UNKNOWN_PROVENANCE = "unknown"
# setup_model.py remains the manifest source of truth. Keying the facts by the content hash makes a
# future/unrecognized model degrade to unknown instead of inheriting this model's identity.
_MODEL_FACTS_BY_SHA256 = {
    "cd4526493dccbfd6791bee8822e37e30340074d1d4d9aada52ce09afefd6a33a": (
        "gemma-4-e2b",
        "QAT-Q4 (UD-Q4_K_XL)",
    )
}


# What build_application constructed and CAN close (R-ARCH-3). Concrete types on purpose: close()
# is NOT on the ports — fakes carry no lifecycle — so only bootstrap, which knows the concretes,
# can name what is closable.
#
# KNOWN GAP, named rather than implied (red-team R306): OnnxEntailmentChecker is built below and is
# deliberately absent, because the adapter has no close() to call — its ~1.1 GB ort.InferenceSession
# and native threads are released by process exit, not by Application.close(), and the object graph
# is cyclic so refcounting does not free it either. Giving it one is an adapters/ change; every
# close() caller today exits the process immediately afterwards, so the live cost is bounded to
# in-process rebuilds (tests). Handed off — not silently covered by the list.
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
    return _MODEL_FACTS_BY_SHA256.get(settings.inference_model_sha256, ("", _UNKNOWN_PROVENANCE))[1]


def _model_id(settings: Settings, *, supervisor_hashed: bool) -> str:
    """The model NAME stamped on every scorecard (INV-6) — measured where it can be.

    On the managed path the app hashed the served bytes, so the name must follow the SAME hash its
    sibling model_quantization already follows: an operator string ("gemma-4-e2b" left at its
    default while GHIRBAL_MODEL_PATH points at a different GGUF) would otherwise ride under
    model_trust=verified as if it had been proven — an unverifiable NAME masquerading as a proven
    one, which is exactly what ProvenanceTrust exists to make impossible (red-team). An
    unrecognized GGUF says "unknown", never a borrowed name. On the bring-your-own-server path we
    hold no bytes to hash, so the operator's label is all there is — and it is stamped ASSERTED.
    """
    if not supervisor_hashed:
        return settings.inference_model_id
    derived = _MODEL_FACTS_BY_SHA256.get(
        settings.inference_model_sha256, (_UNKNOWN_PROVENANCE, "")
    )[0]
    if settings.inference_model_id != derived:
        # Overriding is right, silence is not: this is the same loud-config duty __main__ already
        # discharges for inference_url (F114). Discarding what the operator explicitly typed with
        # nothing anywhere saying so is what INV-4/R-CFG-1 forbid. Field NAME only, never the
        # value (R-PII-1). GHIRBAL_INFERENCE_MODEL_ID is a manual-path knob.
        logger.warning("event=inference_model_id_ignored reason=managed_hash_is_authoritative")
    return derived


def _llama_cpp_build(build: str, runtime: LaunchPlan | None = None) -> str:
    """The runtime identity stamped on every scorecard: which llama.cpp build, on which kernels.

    ``build`` is MEASURED by the supervisor from the binary it launched (``--version``), never
    parsed out of ``GHIRBAL_LLAMA_DIR``: a directory NAME is an operator assertion, and
    ``C:/evil/b99999999`` minted an arbitrary build number that rode beside ``model_trust=verified``
    (red-team, PROVEN) — the same "unverifiable name masquerading as a proven one" its sibling
    ``_model_id`` already refuses. Nothing measured (the manual bring-your-own-server path, or a
    probe that failed) -> unknown, never a borrowed number.
    """
    if not build:
        return _UNKNOWN_PROVENANCE
    if runtime is None:
        return build
    # The compute backend is chosen per launch from LIVE free VRAM, so the same machine can score
    # one CV on Vulkan and the next on CPU with nothing in the record to say so — and INV-6's
    # operative rule is "compare/rank only across matching provenance". Different ggml kernels =
    # different reduction order = a borderline greedy verdict can flip, so the plan joins the build
    # in the one existing runtime field rather than silently claiming comparability.
    return f"{build}/{runtime.provenance_tag()}"


def build_application(
    settings: Settings | None = None,
    *,
    supervisor_hashed: bool = False,
    runtime: LaunchPlan | None = None,
    llama_build: str = "",
    api_key: str = "",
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
    # Everything appended here is closed by Application.close(), in reverse construction order —
    # which is NOT the same as "everything constructed here" (see _Closable for the entailment
    # session). Only the concretes we build join the list; the fake backend holds no resources.
    #
    # AND close() does not quiesce the batch runner (red-team R232/R236, PROVEN): an in-flight
    # batch runs on daemon threads that keep draining the queue after these adapters shut, so the
    # job lands on terminal status "done" with failure=None — a false success, the exact default
    # INV-4 forbids. The root fix is a BatchJobRunner.shutdown() (cancel every RUNNING job, bounded
    # join, force the stragglers to FAILED) called FIRST from close(); the runner lives in
    # application/use_cases + adapters/inbound/http, so it is handed off there, not fixed here.
    closables: list[_Closable] = []
    model_id = _model_id(settings, supervisor_hashed=supervisor_hashed)
    if settings.inference_url:
        llamacpp = LlamaCppBackend(
            settings.inference_url,
            model_id,
            settings.inference_model_sha256,
            trust=_sha_trust(settings, supervisor_hashed=supervisor_hashed),
            model_quantization=_model_quantization(settings),
            llama_cpp_build=_llama_cpp_build(llama_build, runtime),
            timeout=settings.inference_timeout_seconds,  # F068: operator knob, not a hardcode
            # The per-launch credential the managed child now REQUIRES on /completion (R-SEC-1):
            # without it a background browser tab can hold the single --parallel 1 slot and starve
            # a screening run (red-team, MEASURED). Empty on the manual path — nothing to send.
            api_key=api_key,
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
            "data_dir=%s max_cv_bytes=%s parse_timeout_seconds=%s "
            # Both MEASURED knobs that move verdicts and were in no channel at all: ADR-0022 §9
            # measured the context budget (8192 does not fit the prompt -> TRUNCATED/review), and
            # a mis-set inference wall 503s every CV. "Effective config" must mean effective.
            "model_context_size=%s inference_timeout_seconds=%s",
            type(backend).__name__,
            model_id,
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
            settings.model_context_size,
            settings.inference_timeout_seconds,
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
