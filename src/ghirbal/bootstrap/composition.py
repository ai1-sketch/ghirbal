"""Composition root — the ONLY place that wires concrete adapters (R-ARCH-3).

Swapping the parser, the model backend, or the store is a one-line change here;
nothing else constructs an adapter.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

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
from ghirbal.bootstrap.runtime_facts import NO_RUNTIME, PortOwnership, RuntimeFacts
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


@runtime_checkable
class Closeable(Protocol):
    """Membership is a PROPERTY — "this object holds a resource it can release" — not a list.

    It used to be a hand-maintained union of three concrete classes, so "is closed by the app" meant
    "somebody remembered to name it here" (red-team R306: the ~1.1 GB entailment session was
    constructed and never released, and the union could not have said so). close() is deliberately
    NOT on the ports — the fakes carry no lifecycle — so bootstrap, which knows the concretes,
    still decides; it now decides by asking the object, and every registration happens AT
    construction so the partial-construction path unwinds exactly what exists.
    """

    def close(self) -> None: ...


@dataclass(frozen=True)
class Application:
    settings: Settings
    api: FastAPI
    # In construction order; close() walks it in reverse — last opened, first closed.
    closables: tuple[Closeable, ...] = ()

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


# --- The provenance seam (INV-6) -------------------------------------------------------------
#
# EVERY helper below takes `RuntimeFacts` first, and that signature is the closure, not a
# convention: a provenance field can only be computed by a function that has been handed the
# measurement, so "stamp it from config" is not expressible without changing the signature. The
# helpers used to take `Settings`, and three of the four then read a config string straight onto a
# scorecard — which is how a borrowed model name, a forged build string and a byte-identical
# quantization label for ANY model all shipped under model_trust=verified (red-team, PROVEN).
# tests/unit/test_composition_trust.py::test_no_provenance_argument_is_sourced_from_config is the
# AST gate that keeps the NEXT field from doing the same.
#
# HONEST BOUNDARY, because this is the half that is NOT closed: the facts are measured once, HERE,
# and LlamaCppBackend keeps them for the life of the process, so a child that dies AFTER this line
# still has its earlier attestation on every later scorecard. Re-deriving per scoring run needs a
# `ModelRuntime` port the running app can hold (application/ports + adapters/inbound/http), which is
# outside this package; what bootstrap can do it does — `runtime_facts()` re-measures on every call,
# so the composed value is as fresh as composition, and every non-PROVEN answer degrades the trust
# rather than minting an attestation nobody made.


def _sha_trust(runtime: RuntimeFacts, claimed: str) -> ProvenanceTrust:
    """How far the model SHA on this run can be trusted (INV-6).

    VERIFIED needs BOTH halves of the proof and says so: we hashed the bytes ourselves (an
    in-process fact env cannot forge), AND the OS named our own child as the sole owner of the port
    that serves them. Hashing alone is not enough — a local process can bind the model port the
    moment our child dies, and an api-key authenticates the CLIENT to the SERVER, never the server
    to us — so anything short of PROVEN ownership degrades to the operator-assertion level rather
    than minting an attestation nobody measured (red-team, PROVEN: with the OS table unreadable the
    old code logged event=model_port_owner_unproven and stamped VERIFIED anyway).

    With no supervisor at all the operator's hash is their unverified assertion; no hash is
    UNVERIFIED (mirrors the supervisor's empty/zero test).
    """
    if runtime.hashed:
        if runtime.port_ownership is PortOwnership.PROVEN:
            return ProvenanceTrust.VERIFIED
        return ProvenanceTrust.ASSERTED
    if claimed in ("", ZERO_SHA256):
        return ProvenanceTrust.UNVERIFIED
    return ProvenanceTrust.ASSERTED


def _model_sha256(runtime: RuntimeFacts, claimed: str) -> str:
    """The digest stamped on every scorecard — the MEASURED one wherever one exists.

    On the managed path ``model_server.start()`` digests the very file it is about to serve and
    hard-refuses a mismatch against the configured hash, so the measurement is authoritative and
    the config value is only ever an expectation. With no supervisor there are no bytes to read, so
    the operator's claim is all there is — and ``_sha_trust`` stamps it ASSERTED/UNVERIFIED in the
    same breath, which is the domain's own way of recording "nobody measured this".
    """
    return runtime.model_sha256 if runtime.hashed else claimed


def _model_quantization(runtime: RuntimeFacts) -> str:
    """The quantization label — a fact about BYTES, so with no measured bytes there is no fact.

    It used to be ``_MODEL_FACTS_BY_SHA256[settings.inference_model_sha256]``, i.e. a map keyed on
    an attacker/operator-supplied string: on the bring-your-own-server path the pinned digest could
    simply be CLAIMED and every scorecard read model_quantization="QAT-Q4 (UD-Q4_K_XL)",
    BYTE-IDENTICAL to the managed measured value, while any model at all was serving (red-team,
    PROVEN). model_trust qualifies the SHA, not this label, so this field has to degrade itself —
    exactly as its sibling _model_id already did.
    """
    if not runtime.hashed:
        return _UNKNOWN_PROVENANCE
    return _MODEL_FACTS_BY_SHA256.get(runtime.model_sha256, ("", _UNKNOWN_PROVENANCE))[1]


def _model_id(runtime: RuntimeFacts, claimed: str) -> str:
    """The model NAME stamped on every scorecard (INV-6) — measured where it can be.

    On the managed path the app hashed the served bytes, so the name follows the SAME measured hash
    its sibling model_quantization follows: an operator string ("gemma-4-e2b" left at its default
    while GHIRBAL_MODEL_PATH points at a different GGUF) would otherwise ride under
    model_trust=verified as if it had been proven — an unverifiable NAME masquerading as a proven
    one, which is exactly what ProvenanceTrust exists to make impossible (red-team). An
    unrecognized GGUF says "unknown", never a borrowed name. On the bring-your-own-server path we
    hold no bytes to hash, so the operator's label is all there is — and it is stamped ASSERTED.
    """
    if not runtime.hashed:
        return claimed
    derived = _MODEL_FACTS_BY_SHA256.get(runtime.model_sha256, (_UNKNOWN_PROVENANCE, ""))[0]
    if claimed != derived:
        # Overriding is right, silence is not: this is the same loud-config duty __main__ already
        # discharges for inference_url (F114). Discarding what the operator explicitly typed with
        # nothing anywhere saying so is what INV-4/R-CFG-1 forbid. Field NAME only, never the
        # value (R-PII-1). GHIRBAL_INFERENCE_MODEL_ID is a manual-path knob.
        logger.warning("event=inference_model_id_ignored reason=managed_hash_is_authoritative")
    return derived


def _llama_cpp_build(runtime: RuntimeFacts) -> str:
    """The runtime identity stamped on every scorecard: which llama.cpp build, on which kernels.

    The build is MEASURED by the supervisor from the binary it launched (``--version``), never
    parsed out of ``GHIRBAL_LLAMA_DIR``: a directory NAME is an operator assertion, and
    ``C:/evil/b99999999`` minted an arbitrary build number that rode beside ``model_trust=verified``
    (red-team, PROVEN).

    TWO facts share this one field, so each degrades ITSELF. An unmeasured build (the manual path,
    or a ``--version`` probe that timed out / the version line changing spelling) used to blank the
    whole field to "unknown" and take the INDEPENDENTLY measured compute plan down with it — so a
    Vulkan/gpu0 run and a CPU run claimed byte-identical provenance again, which is the very
    non-comparability the plan was added to record. The plan is stamped whenever it exists; only
    the build says unknown when only the build is unknown (INV-4, INV-6).
    """
    build = runtime.llama_build or _UNKNOWN_PROVENANCE
    if runtime.launch_plan is None:
        return build
    # The compute backend is chosen per launch from LIVE free VRAM, so the same machine can score
    # one CV on Vulkan and the next on CPU with nothing in the record to say so — and INV-6's
    # operative rule is "compare/rank only across matching provenance". Different ggml kernels =
    # different reduction order = a borderline greedy verdict can flip, so the plan joins the build
    # in the one existing runtime field rather than silently claiming comparability.
    return f"{build}/{runtime.launch_plan.provenance_tag()}"


def build_application(
    settings: Settings | None = None,
    *,
    runtime: RuntimeFacts = NO_RUNTIME,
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
    # `_register` is called IMMEDIATELY after every construction and asks the object whether it
    # holds a resource, so membership is a property rather than a list somebody maintains, and the
    # partial-construction path below unwinds exactly what exists at the moment of the failure.
    # (Before: the union named three classes, the first append happened after the 1.1 GB entailment
    # session was already built, and the cleanup was therefore structurally incapable of releasing
    # the largest resource in the process — red-team R306.)
    #
    # THE ONE THING STILL OUTSIDE THIS: close() does not quiesce the batch runner (red-team
    # R232/R236, PROVEN). An in-flight batch runs on daemon threads that keep draining the queue
    # after these adapters shut, so the job lands on terminal status "done" with failure=None — a
    # false success, the exact default INV-4 forbids. The fix is a BatchJobRunner.shutdown()
    # (cancel every RUNNING job, bounded join, force the stragglers to FAILED) registered FIRST so
    # it unwinds LAST; the runner is constructed inside adapters/inbound/http/app.py:147 as a LOCAL
    # captured only by route closures, so composition cannot reach it without changing create_app's
    # signature — an adapters change. Handed off, and pinned as a KNOWN gap by
    # test_composition_close.py::test_the_batch_runner_is_the_one_resource_close_cannot_reach.
    closables: list[Closeable] = []

    def _register(resource: object) -> None:
        if isinstance(resource, Closeable):
            closables.append(resource)

    model_id = _model_id(runtime, settings.inference_model_id)
    if settings.inference_url:
        llamacpp = LlamaCppBackend(
            settings.inference_url,
            model_id,
            _model_sha256(runtime, settings.inference_model_sha256),
            trust=_sha_trust(runtime, settings.inference_model_sha256),
            model_quantization=_model_quantization(runtime),
            llama_cpp_build=_llama_cpp_build(runtime),
            timeout=settings.inference_timeout_seconds,  # F068: operator knob, not a hardcode
            # The per-launch credential the managed child now REQUIRES on /completion (R-SEC-1):
            # without it a background browser tab can hold the single --parallel 1 slot and starve
            # a screening run (red-team, MEASURED). Empty on the manual path — nothing to send.
            api_key=runtime.api_key,
        )
        _register(llamacpp)
        backend: InferenceBackend = llamacpp
    else:
        backend = FakeInferenceBackend()  # no model wired yet -> fail-closed fake
    try:
        # ADR-0027: the check an injection cannot talk to. Unconfigured -> None -> a no-op; the
        # 1.1 GB session is built once here, never per request. Registered like every sibling —
        # today OnnxEntailmentChecker exposes no close(), so `_register` adds nothing and the
        # session is released by process exit; the day the adapter grows one it is released here
        # with no edit to this line (pinned by test_composition_close.py).
        entailment: EntailmentChecker | None = None
        if settings.entailment_model_path and settings.entailment_tokenizer_path:
            entailment = OnnxEntailmentChecker(
                Path(settings.entailment_model_path), Path(settings.entailment_tokenizer_path)
            )
            _register(entailment)

        # These two opens of the same file stay SEQUENTIAL — migration safety relies on serialized
        # opens (R-DATA-1); collect them in that same order so close() unwinds it exactly.
        repo = SqliteScorecardRepository(settings.db_path, owner_key=LOCAL_OWNER)
        _register(repo)
        rubric_store = SqliteRubricStore(settings.db_path, owner_key=LOCAL_OWNER)
        _register(rubric_store)

        # Record the effective NON-sensitive config once per run (R-CFG-1); data_dir especially —
        # a setup-script/app data-dir divergence is the one config drift that has actually bitten
        # this repo, and "which dir did this run use" is answerable only if it is logged (F197).
        logger.info(
            "event=startup backend=%s model_id=%s grounding=%s log_level=%s host=%s port=%s "
            "data_dir=%s max_cv_bytes=%s parse_timeout_seconds=%s "
            # Both MEASURED knobs that move verdicts and were in no channel at all: ADR-0022 §9
            # measured the context budget (8192 does not fit the prompt -> TRUNCATED/review), and
            # a mis-set inference wall 503s every CV. "Effective config" must mean effective.
            "model_context_size=%s inference_timeout_seconds=%s "
            # ...and the two REGIMES this run is stamping. A managed start whose port-ownership
            # proof was unavailable now degrades to model_trust=asserted (see _sha_trust); an
            # operator must be able to read that back rather than discover it on a scorecard.
            "model_trust=%s port_ownership=%s",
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
            _sha_trust(runtime, settings.inference_model_sha256).value,
            runtime.port_ownership.value,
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
