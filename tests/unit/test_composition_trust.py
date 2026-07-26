"""The composition root's model-SHA trust decision (INV-6, structural honesty).

VERIFIED comes ONLY from the in-process ``supervisor_hashed`` fact (the app hashed the served bytes
itself) — never a config value, so it can't be forged from the environment. A bring-your-own-server
hash is at best the operator's unverified assertion. No hash is UNVERIFIED. This is the enforcement
that replaces relying on a doc comment to say "not verified".
"""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

import pytest

from ghirbal.bootstrap.composition import (
    _MODEL_FACTS_BY_SHA256,
    _llama_cpp_build,
    _model_id,
    _model_quantization,
    _sha_trust,
)
from ghirbal.bootstrap.launch_plan import LaunchPlan
from ghirbal.bootstrap.settings import Settings, load_settings
from ghirbal.domain.value_objects import ZERO_SHA256, ProvenanceTrust


def test_supervisor_self_hashed_sha_is_verified() -> None:
    s = Settings(inference_model_sha256="a" * 64)
    assert _sha_trust(s, supervisor_hashed=True) is ProvenanceTrust.VERIFIED


def test_operator_supplied_sha_is_only_asserted() -> None:
    # A real-looking hash on the manual path (no supervisor hashing) must NOT look verified.
    s = Settings(inference_model_sha256="a" * 64)
    assert _sha_trust(s, supervisor_hashed=False) is ProvenanceTrust.ASSERTED


def test_zero_sha_is_unverified() -> None:
    s = Settings(inference_model_sha256=ZERO_SHA256)
    assert _sha_trust(s, supervisor_hashed=False) is ProvenanceTrust.UNVERIFIED


def test_empty_sha_is_unverified() -> None:
    assert _sha_trust(Settings(inference_model_sha256=""), supervisor_hashed=False) is (
        ProvenanceTrust.UNVERIFIED
    )


def test_verified_is_not_a_settings_field() -> None:
    # Structural guard: the "sha verified" signal must NOT live on Settings, or it would be
    # env-loadable (GHIRBAL_*) and a manual-path operator could forge VERIFIED (red-team).
    assert "inference_sha256_verified" not in Settings.model_fields


def test_env_cannot_forge_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    # "sha verified" is deliberately not a Settings field, so env can never mint VERIFIED (INV-6).
    # As of 023, load_settings REJECTS any unknown GHIRBAL_* var outright, so the forge attempt via
    # GHIRBAL_INFERENCE_SHA256_VERIFIED now fails CLOSED at startup — a stronger guarantee than the
    # previous silent-ignore (it can't even boot). The manual-path -> ASSERTED semantics is covered
    # by test_operator_supplied_sha_is_only_asserted.
    monkeypatch.setenv("GHIRBAL_INFERENCE_SHA256_VERIFIED", "true")
    monkeypatch.setenv("GHIRBAL_INFERENCE_MODEL_SHA256", "a" * 64)
    with pytest.raises(ValueError, match="GHIRBAL_INFERENCE_SHA256_VERIFIED"):
        load_settings()


def test_pinned_model_sha_selects_its_manifest_quantization() -> None:
    settings = Settings(
        inference_model_sha256=("cd4526493dccbfd6791bee8822e37e30340074d1d4d9aada52ce09afefd6a33a")
    )
    assert _model_quantization(settings) == "QAT-Q4 (UD-Q4_K_XL)"
    assert _model_quantization(Settings(inference_model_sha256="a" * 64)) == "unknown"


def test_only_a_measured_build_is_stamped_never_a_directory_name() -> None:
    # PROVEN red-team: the build was Path(GHIRBAL_LLAMA_DIR).name gated on "b"+digits, so
    # GHIRBAL_LLAMA_DIR=C:/evil/b99999999 minted an arbitrary build number that rode on every
    # scorecard beside model_trust=verified — an unverifiable NAME masquerading as a proven fact,
    # which is exactly what its sibling _model_id already refuses. Only the supervisor's
    # `--version` measurement reaches this function now; nothing measured -> unknown.
    assert _llama_cpp_build("b10015") == "b10015"
    assert _llama_cpp_build("") == "unknown"  # manual path, or a probe that failed


_PINNED_SHA = "cd4526493dccbfd6791bee8822e37e30340074d1d4d9aada52ce09afefd6a33a"


def test_the_compute_backend_is_part_of_the_recorded_runtime() -> None:
    # INV-6 says "compare/rank only across matching provenance". The backend is chosen at EVERY
    # start() from live free VRAM, so one launch can score on Vulkan and the next on CPU because a
    # browser held VRAM — different ggml kernels, different reduction order, a borderline greedy
    # verdict can flip — and both runs used to stamp the byte-identical string "b10015".
    gpu = _llama_cpp_build("b10015", LaunchPlan("vulkan", 99, 0))
    cpu = _llama_cpp_build("b10015", LaunchPlan("cpu", 0, None))
    assert gpu == "b10015/vulkan/ngl99/gpu0"
    assert cpu == "b10015/cpu/ngl0"
    assert gpu != cpu  # THE point: two non-comparable runs no longer claim matching provenance
    # No supervisor -> no runtime fact of any kind, exactly as before.
    assert _llama_cpp_build("", None) == "unknown"


def test_the_model_name_follows_the_measured_hash_on_the_managed_path() -> None:
    # The app hashes the served bytes, then stamped an operator STRING beside that hash under
    # model_trust=verified: leave GHIRBAL_INFERENCE_MODEL_ID at its default while GHIRBAL_MODEL_PATH
    # points at a different GGUF and an unverifiable NAME rides as a proven one (red-team). Its
    # sibling model_quantization was already sha-keyed for exactly this reason.
    pinned = Settings(inference_model_sha256=_PINNED_SHA, inference_model_id="anything-i-type")
    assert _model_id(pinned, supervisor_hashed=True) == "gemma-4-e2b"
    stranger = Settings(inference_model_sha256="a" * 64, inference_model_id="gemma-4-e2b")
    assert _model_id(stranger, supervisor_hashed=True) == "unknown"  # never a borrowed name


def test_the_operator_label_survives_on_the_bring_your_own_server_path() -> None:
    # No bytes to hash there, so the label is all there is — and it is stamped ASSERTED, not
    # VERIFIED. Don't blank out a legitimate manual configuration.
    manual = Settings(inference_model_id="qwen-on-my-own-server")
    assert _model_id(manual, supervisor_hashed=False) == "qwen-on-my-own-server"


def test_discarding_an_operator_model_id_is_LOUD_not_silent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Overriding is right (the sha is authoritative on the managed path) — silence is not. This is
    # the same loud-config duty __main__ already discharges for inference_url via
    # event=inference_url_ignored: silently discarding what the operator explicitly typed is what
    # INV-4 / R-CFG-1 forbid, and RUNBOOK still documents the variable as stamped provenance.
    typed = Settings(inference_model_sha256=_PINNED_SHA, inference_model_id="operator-typed-name")
    with caplog.at_level(logging.WARNING):
        assert _model_id(typed, supervisor_hashed=True) == "gemma-4-e2b"
    assert "inference_model_id_ignored" in caplog.text
    assert "operator-typed-name" not in caplog.text  # field NAME only, never the value (R-PII-1)
    # ...and when the operator's value already AGREES with the measurement there is nothing to warn
    # about — a warning on every managed startup would be noise nobody reads.
    caplog.clear()
    agrees = Settings(inference_model_sha256=_PINNED_SHA, inference_model_id="gemma-4-e2b")
    with caplog.at_level(logging.WARNING):
        assert _model_id(agrees, supervisor_hashed=True) == "gemma-4-e2b"
    assert "inference_model_id_ignored" not in caplog.text


def test_the_manifest_sha_stays_pinned_to_its_provenance_facts() -> None:
    """A manifest bump must not silently degrade TWO INV-6 facts to "unknown" with a green gate.

    _MODEL_FACTS_BY_SHA256 is keyed by the model's content hash and now carries BOTH the model_id
    and the quantization, so bumping scripts/setup_model.py's MANIFEST for ADR-0011's "different
    model" axis without touching this map leaves every scorecard stamping model_id=unknown,
    model_quantization=unknown — and nothing in CI noticed. Mirrors the _app_data_dir drift pin.
    """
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
