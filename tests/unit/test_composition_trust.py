"""The composition root's model-SHA trust decision (INV-6, structural honesty).

VERIFIED comes ONLY from the in-process ``supervisor_hashed`` fact (the app hashed the served bytes
itself) — never a config value, so it can't be forged from the environment. A bring-your-own-server
hash is at best the operator's unverified assertion. No hash is UNVERIFIED. This is the enforcement
that replaces relying on a doc comment to say "not verified".
"""

from __future__ import annotations

import pytest

from ghirbal.bootstrap.composition import _sha_trust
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
    # Even with the env var set AND a plausible operator hash, the manual path (supervisor_hashed
    # False) can only reach ASSERTED — env can never mint VERIFIED provenance (INV-6).
    monkeypatch.setenv("GHIRBAL_INFERENCE_SHA256_VERIFIED", "true")
    monkeypatch.setenv("GHIRBAL_INFERENCE_MODEL_SHA256", "a" * 64)
    settings = load_settings()
    assert _sha_trust(settings, supervisor_hashed=False) is ProvenanceTrust.ASSERTED
