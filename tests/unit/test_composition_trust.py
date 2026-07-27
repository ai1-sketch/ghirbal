"""The composition root's provenance seam (INV-6, structural honesty).

A provenance field must be produced by the component that MEASURED it and must degrade to the
``unknown``/least-trusting sentinel when no measurement exists. That is enforced here in two ways:
the behaviour of each helper, and — the CLASS closure — an AST gate asserting that no ``settings.*``
expression can reach a provenance argument at all, so the next field added cannot re-open the hole
that produced a borrowed model name, a forged build string and a byte-identical quantization label.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
import inspect
import logging
from pathlib import Path

import pytest

from ghirbal.adapters.outbound.inference.llamacpp import LlamaCppBackend
from ghirbal.bootstrap import composition
from ghirbal.bootstrap.composition import (
    _MODEL_FACTS_BY_SHA256,
    _llama_cpp_build,
    _model_id,
    _model_quantization,
    _model_sha256,
    _sha_trust,
    build_application,
)
from ghirbal.bootstrap.launch_plan import LaunchPlan
from ghirbal.bootstrap.runtime_facts import NO_RUNTIME, PortOwnership, RuntimeFacts
from ghirbal.bootstrap.settings import Settings, load_settings
from ghirbal.domain.scorecard import Provenance
from ghirbal.domain.value_objects import ZERO_SHA256, ProvenanceTrust

_PINNED_SHA = "cd4526493dccbfd6791bee8822e37e30340074d1d4d9aada52ce09afefd6a33a"


def _managed(**overrides: object) -> RuntimeFacts:
    """Hashed the served bytes AND proved it owns the port — unless a row says otherwise."""
    facts = {
        "hashed": True,
        "model_sha256": _PINNED_SHA,
        "port_ownership": PortOwnership.PROVEN,
    }
    return RuntimeFacts(**(facts | overrides))  # type: ignore[arg-type]


# --- trust: BOTH halves of the proof, or it is not VERIFIED --------------------------------------


def test_hashing_the_bytes_and_owning_the_port_is_what_verified_means() -> None:
    assert _sha_trust(_managed(), "a" * 64) is ProvenanceTrust.VERIFIED


@pytest.mark.parametrize(
    "ownership",
    [PortOwnership.UNPROVEN, PortOwnership.FOREIGN, PortOwnership.CHILD_GONE],
)
def test_an_unproven_port_owner_degrades_verified_to_asserted(ownership: PortOwnership) -> None:
    # THE red-team break, end to end: on every reachable branch where `_winnet.listening_pids`
    # answers None (off Windows, an iphlpapi OSError, GetExtendedTcpTable failing), start() logged
    # event=model_port_owner_unproven, RETURNED, and the full VERIFIED attestation was minted
    # anyway. Hashing proves which BYTES we read; only the OS listener table proves which PROCESS
    # serves them — and an api-key authenticates the client to the server, never the reverse.
    assert _sha_trust(_managed(port_ownership=ownership), "a" * 64) is ProvenanceTrust.ASSERTED


def test_operator_supplied_sha_is_only_asserted() -> None:
    assert _sha_trust(NO_RUNTIME, "a" * 64) is ProvenanceTrust.ASSERTED


def test_zero_and_empty_sha_are_unverified() -> None:
    assert _sha_trust(NO_RUNTIME, ZERO_SHA256) is ProvenanceTrust.UNVERIFIED
    assert _sha_trust(NO_RUNTIME, "") is ProvenanceTrust.UNVERIFIED


def test_verified_is_not_a_settings_field() -> None:
    # Structural guard: the "sha verified" signal must NOT live on Settings, or it would be
    # env-loadable (GHIRBAL_*) and a manual-path operator could forge VERIFIED (red-team).
    assert "inference_sha256_verified" not in Settings.model_fields


def test_env_cannot_forge_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    # load_settings REJECTS any unknown GHIRBAL_* var outright, so the forge attempt fails CLOSED at
    # startup — a stronger guarantee than a silent ignore (it can't even boot).
    monkeypatch.setenv("GHIRBAL_INFERENCE_SHA256_VERIFIED", "true")
    with pytest.raises(ValueError, match="GHIRBAL_INFERENCE_SHA256_VERIFIED"):
        load_settings()


# --- the other three provenance fields degrade THEMSELVES ---------------------------------------


def test_the_quantization_label_is_a_fact_about_bytes_nobody_measured() -> None:
    # PROVEN forgery: `_MODEL_FACTS_BY_SHA256.get(settings.inference_model_sha256, ...)` is a map
    # keyed on an operator-supplied string, so a bring-your-own-server run that simply CLAIMED the
    # pinned digest stamped model_quantization="QAT-Q4 (UD-Q4_K_XL)" — byte-identical to the managed
    # measured value — while any model at all was serving. model_trust qualifies the SHA, not this
    # label, so the label has to degrade itself.
    assert _model_quantization(_managed()) == "QAT-Q4 (UD-Q4_K_XL)"
    assert _model_quantization(RuntimeFacts(hashed=False, model_sha256=_PINNED_SHA)) == "unknown"
    assert _model_quantization(_managed(model_sha256="a" * 64)) == "unknown"  # unrecognised bytes


def test_the_model_name_follows_the_measured_hash_on_the_managed_path() -> None:
    # An operator string ("gemma-4-e2b" left at its default while GHIRBAL_MODEL_PATH points at a
    # different GGUF) would otherwise ride under model_trust=verified as if it had been proven.
    assert _model_id(_managed(), "anything-i-type") == "gemma-4-e2b"
    assert _model_id(_managed(model_sha256="a" * 64), "gemma-4-e2b") == "unknown"  # never borrowed
    # No bytes to hash -> the operator's label is all there is, and it is stamped ASSERTED.
    assert _model_id(NO_RUNTIME, "qwen-on-my-own-server") == "qwen-on-my-own-server"


def test_the_stamped_sha_is_the_measured_one_not_the_configured_one() -> None:
    # The configured hash is an EXPECTATION the supervisor hard-checks against the file; the digest
    # that reaches a scorecard is the one we took ourselves.
    assert _model_sha256(_managed(), "b" * 64) == _PINNED_SHA
    assert _model_sha256(NO_RUNTIME, "b" * 64) == "b" * 64


def test_discarding_an_operator_model_id_is_LOUD_not_silent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Overriding is right (the sha is authoritative on the managed path) — silence is not; that is
    # the same loud-config duty __main__ discharges for inference_url (INV-4 / R-CFG-1).
    with caplog.at_level(logging.WARNING):
        assert _model_id(_managed(), "operator-typed-name") == "gemma-4-e2b"
    assert "inference_model_id_ignored" in caplog.text
    assert "operator-typed-name" not in caplog.text  # field NAME only, never the value (R-PII-1)
    caplog.clear()
    with caplog.at_level(logging.WARNING):  # ...and nothing to warn about when they AGREE
        assert _model_id(_managed(), "gemma-4-e2b") == "gemma-4-e2b"
    assert "inference_model_id_ignored" not in caplog.text


def test_an_unmeasured_build_degrades_ITSELF_and_never_erases_the_kernels() -> None:
    # TWO independently measured facts share one field. A probe failure (a 30 s timeout, AV
    # blocking the exec, a version-line respelling) does not abort start(), and it used to blank the
    # WHOLE field — so a Vulkan/gpu0 run and a CPU run claimed byte-identical provenance again, the
    # exact non-comparability the launch plan was added to record (INV-6).
    gpu = LaunchPlan("vulkan", 99, 0)
    assert _llama_cpp_build(RuntimeFacts(llama_build="b10015", launch_plan=gpu)) == (
        "b10015/vulkan/ngl99/gpu0"
    )
    assert _llama_cpp_build(RuntimeFacts(llama_build="", launch_plan=gpu)) == (
        "unknown/vulkan/ngl99/gpu0"
    )
    cpu = _llama_cpp_build(RuntimeFacts(llama_build="", launch_plan=LaunchPlan("cpu", 0, None)))
    assert cpu == "unknown/cpu/ngl0"
    assert cpu != _llama_cpp_build(RuntimeFacts(llama_build="", launch_plan=gpu))  # THE point
    assert _llama_cpp_build(NO_RUNTIME) == "unknown"  # nothing measured at all


def test_the_manifest_sha_stays_pinned_to_its_provenance_facts() -> None:
    """A manifest bump must not silently degrade TWO INV-6 facts to "unknown" with a green gate."""
    spec = importlib.util.spec_from_file_location(
        "setup_model_pin", Path(__file__).resolve().parents[2] / "scripts" / "setup_model.py"
    )
    assert spec is not None and spec.loader is not None
    setup_model = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup_model)
    sha = str(setup_model.MANIFEST["sha256"])
    assert sha in _MODEL_FACTS_BY_SHA256
    assert _MODEL_FACTS_BY_SHA256[sha][0] == str(setup_model.MANIFEST["model_id"])
    assert _MODEL_FACTS_BY_SHA256[sha][1] == str(setup_model.MANIFEST["quant"])


# --- CLASS TEST (C06): the AST gate over the seam -----------------------------------------------


def _provenance_bearing_params() -> frozenset[str]:
    """Which backend constructor parameters ATTEST something, derived — never a hand list.

    A parameter is provenance-bearing when its name is a ``Provenance`` field, or when its
    annotation is one of the non-builtin types ``Provenance`` uses (``ProvenanceTrust`` and
    friends). Adding a field to ``Provenance`` therefore extends this gate automatically.
    """
    fields = {f.name: str(f.type) for f in dataclasses.fields(Provenance)}
    marker_types = {t for t in fields.values() if t not in {"str", "int", "float", "bool"}}
    return frozenset(
        name
        for name, param in inspect.signature(LlamaCppBackend).parameters.items()
        if name in fields or str(param.annotation) in marker_types
    )


def _provenance_violations(source: str) -> list[str]:
    """Every provenance argument in ``build_application`` NOT produced by a measured-fact helper.

    The rule, stated once: a provenance argument must be a call to a module-level ``_helper`` whose
    FIRST parameter is the measurement (``RuntimeFacts``). That is what makes "stamp it straight
    from config" inexpressible — a config value has no measurement to hand the helper — rather than
    a per-field promise that the next field will not break.
    """
    tree = ast.parse(source)
    assignments: dict[str, ast.expr] = {
        node.targets[0].id: node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
    }
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "LlamaCppBackend"
    ]
    assert len(calls) == 1, "the composition seam must construct the backend exactly once"
    params = list(inspect.signature(LlamaCppBackend).parameters)
    bound: dict[str, ast.expr] = {params[i]: arg for i, arg in enumerate(calls[0].args)}
    bound |= {kw.arg: kw.value for kw in calls[0].keywords if kw.arg is not None}

    violations: list[str] = []
    for name in sorted(_provenance_bearing_params()):
        expr = bound.get(name)
        if isinstance(expr, ast.Name):
            expr = assignments.get(expr.id, expr)  # follow the one local binding level
        if not (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)):
            violations.append(f"{name}: not produced by a helper call")
            continue
        helper = getattr(composition, expr.func.id, None)
        first = next(iter(inspect.signature(helper).parameters.values()), None) if helper else None
        if first is None or str(first.annotation) != "RuntimeFacts":
            violations.append(f"{name}: {expr.func.id}() does not take the measurement")
    return violations


def test_no_provenance_argument_is_sourced_from_config() -> None:
    # The gate the auditors specified, run over the real seam. It found ONE violation at HEAD
    # (model_sha256 <- settings.inference_model_sha256) and the three helpers that still took
    # Settings; nothing in CI forbade the next field from doing the same, which is precisely the
    # mechanism that produced the borrowed model name and the forged build string.
    assert len(_provenance_bearing_params()) >= 5, "the gate must cover the fields it claims to"
    source = Path(inspect.getfile(composition)).read_text(encoding="utf-8")
    assert _provenance_violations(source) == []


def test_the_provenance_gate_fails_on_a_planted_violation() -> None:
    # An unarmed gate is a comment. Plant exactly the shape that shipped — a config attribute, and
    # a helper that never sees a measurement — and assert the gate refuses both.
    planted = (
        "def _from_config(settings):\n    return settings.inference_model_id\n\n"
        "def build_application(settings, *, runtime=None):\n"
        "    model_id = _from_config(settings)\n"
        "    llamacpp = LlamaCppBackend(\n"
        "        settings.inference_url,\n"
        "        model_id,\n"
        "        settings.inference_model_sha256,\n"
        "        trust=_sha_trust(runtime, ''),\n"
        "        model_quantization=_model_quantization(runtime),\n"
        "        llama_cpp_build=_llama_cpp_build(runtime),\n"
        "    )\n"
    )
    violations = _provenance_violations(planted)
    assert any("model_sha256" in v for v in violations)  # a bare settings.* attribute
    assert any("model_id" in v for v in violations)  # a helper with no measurement


# --- the seam is actually WIRED (mutation guards for composition.py:192/201/245) -----------------


def _built(tmp_path: Path, runtime: RuntimeFacts, **settings: object) -> LlamaCppBackend:
    application = build_application(
        Settings(data_dir=tmp_path, inference_url="http://127.0.0.1:18080", **settings),  # type: ignore[arg-type]
        runtime=runtime,
    )
    application.close()
    backend = application.closables[0]
    assert isinstance(backend, LlamaCppBackend)
    return backend


def test_the_measured_facts_reach_the_constructed_backend(tmp_path: Path) -> None:
    # The pure helpers were well tested and their single CALL SITE was not, so every one of them
    # could be disconnected with a green gate (mutation audit: P25/P26 both survived deletion).
    backend = _built(
        tmp_path,
        _managed(llama_build="b10015", launch_plan=LaunchPlan("cpu", 0, None), api_key="tok123"),
        inference_model_id="anything-i-type",
    )
    assert backend._model_id == "gemma-4-e2b"  # the sha-derived name, not the operator string
    assert backend._model_sha256 == _PINNED_SHA
    assert backend._trust is ProvenanceTrust.VERIFIED
    assert backend._model_quantization == "QAT-Q4 (UD-Q4_K_XL)"
    assert backend._llama_cpp_build == "b10015/cpu/ngl0"
    # Without the credential the managed child answers 401 to 100% of scoring, and no test noticed.
    assert backend._client.headers["Authorization"] == "Bearer tok123"


def test_the_manual_path_carries_no_credential_and_no_measured_fact(tmp_path: Path) -> None:
    backend = _built(tmp_path, NO_RUNTIME, inference_model_id="qwen-on-my-own-server")
    assert backend._model_id == "qwen-on-my-own-server"
    assert backend._trust is ProvenanceTrust.UNVERIFIED  # default sha is ZERO_SHA256
    assert backend._llama_cpp_build == "unknown"
    assert "Authorization" not in backend._client.headers  # nothing to send


def test_the_startup_line_reports_the_effective_config_and_the_regimes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # "Effective config must mean effective": both MEASURED knobs that move verdicts (ADR-0022 §9's
    # context budget, the inference wall) were in no channel at all, and the field list is asserted
    # nowhere — so dropping them again was a green mutation. The two REGIMES join them, because a
    # managed start whose ownership proof was unavailable now stamps a different trust level and an
    # operator must be able to read that back.
    with caplog.at_level(logging.INFO):
        build_application(Settings(data_dir=tmp_path), runtime=NO_RUNTIME).close()
    startup = next(r.getMessage() for r in caplog.records if "event=startup" in r.getMessage())
    for field in (
        "model_context_size=",
        "inference_timeout_seconds=",
        "data_dir=",
        "model_trust=unverified",
        "port_ownership=unproven",
    ):
        assert field in startup, f"missing {field}"
