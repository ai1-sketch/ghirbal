"""The test environment is hermetic: no ambient GHIRBAL_* config leaks into a test.

This locks in the conftest ``hermetic_env`` fixture. Without it, ``Settings()`` reads the process
environment, so a machine with a persisted config (the founder's, after enabling the product) makes
config-sensitive tests behave differently than CI — the exact drift that made four tests fail once.

The trap this file has to avoid: a naive "assert no GHIRBAL_* is set" test is VACUOUS in CI, where
nothing is set to begin with — it would pass whether or not the fixture existed, so it could not
guard the fixture in the one place the gate runs. The module-scoped ``_canary`` plants a sentinel
BEFORE the per-test fixture runs, so on ANY machine the fixture has something to strip and the
assertion genuinely fails if the fixture is ever weakened (verified: emptying the strip leaves the
canary visible even on a clean environment).

The exemption itself (which files keep the real env) is guarded structurally, not by a test: it
keys on file LOCATION, so a stray eval marker cannot grant a unit test the real environment, and
the canary below fails if the exemption ever went so broad that this file stopped being stripped.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from ghirbal.bootstrap.settings import Settings

# GHIRBAL_DEV_ is the sub-prefix reserved for test tooling the app never reads (settings.py). The
# canary used to sit in the app's own namespace, so a developer who left it exported could not
# start the product at all — load_settings() refuses unknown GHIRBAL_* names (red-team).
_CANARY = "GHIRBAL_DEV_HERMETIC_CANARY"


@pytest.fixture(autouse=True, scope="module")
def _canary() -> Iterator[None]:
    # Module scope sets this up before any function-scoped fixture, so hermetic_env must strip it
    # each test. It is under the reserved GHIRBAL_DEV_ prefix, so neither Settings() nor
    # load_settings() reads or refuses it — no collateral. Set via os.environ, since monkeypatch is
    # function-scoped.
    os.environ[_CANARY] = "1"
    try:
        yield
    finally:
        os.environ.pop(_CANARY, None)


def test_no_ghirbal_env_var_is_visible_to_a_test() -> None:
    # The enforcing tripwire. The canary is planted every test, so this fails on ANY machine —
    # including clean CI — the moment hermetic_env stops stripping GHIRBAL_*. It also catches an
    # over-broad exemption: if this file were wrongly treated as an eval, the canary would survive.
    leaked = sorted(k for k in os.environ if k.startswith("GHIRBAL_"))
    assert leaked == [], f"ambient config leaked into the test env: {leaked}"


def test_settings_reads_no_ambient_config() -> None:
    # The observable consequence through the real consumer: on a machine where the product IS
    # configured, a bare Settings() inside a test still reports it disabled, because the test env is
    # clean — proving the strip reaches the code path the original four failures came through.
    settings = Settings()
    assert settings.model_path == ""
    assert settings.entailment_model_path == ""
    assert settings.entailment_tokenizer_path == ""
