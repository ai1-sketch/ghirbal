"""The composition root's model-SHA trust decision (INV-6, structural honesty).

VERIFIED comes ONLY from the in-process ``supervisor_hashed`` fact (the app hashed the served bytes
itself) — never a config value, so it can't be forged from the environment. A bring-your-own-server
hash is at best the operator's unverified assertion. No hash is UNVERIFIED. This is the enforcement
that replaces relying on a doc comment to say "not verified".
"""

from __future__ import annotations

import pytest

from ghirbal.bootstrap.composition import _llama_cpp_build, _model_quantization, _sha_trust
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


def test_only_managed_versioned_llama_directory_stamps_a_build() -> None:
    settings = Settings(llama_dir="C:/Ghirbal/llama/b10015")
    assert _llama_cpp_build(settings, supervisor_hashed=True) == "b10015"
    assert _llama_cpp_build(settings, supervisor_hashed=False) == "unknown"
