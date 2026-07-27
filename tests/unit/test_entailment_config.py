"""Enabling the grounding check is all-or-nothing, and says so out loud (ADR-0027).

Both empty is a legitimate choice: no checker, a pure no-op. But a HALF-configured install -- one
variable set, the other typo'd -- used to build fine and run with the defense silently off. That is
the failure INV-4 exists to forbid, and it is the easiest mistake to make when copying five
variables out of a setup script.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghirbal.bootstrap.composition import build_application
from ghirbal.bootstrap.settings import Settings

_MODEL = "C:/models/mdeberta.onnx"
_TOKENIZER = "C:/models/mdeberta.tokenizer.json"


def test_neither_set_is_a_legitimate_disabled_install() -> None:
    settings = Settings()
    assert settings.entailment_model_path == ""
    assert settings.entailment_tokenizer_path == ""


def test_both_set_is_accepted() -> None:
    settings = Settings(entailment_model_path=_MODEL, entailment_tokenizer_path=_TOKENIZER)
    assert settings.entailment_model_path == _MODEL


def test_model_path_without_its_tokenizer_fails_loudly() -> None:
    # Setting one states an intent to enable the check. Honouring that with silence would leave the
    # app running and healthy-looking with the defense off — so it must not start.
    with pytest.raises(ValidationError, match="must be set together"):
        Settings(entailment_model_path=_MODEL)


def test_tokenizer_without_its_model_fails_loudly() -> None:
    with pytest.raises(ValidationError, match="must be set together"):
        Settings(entailment_tokenizer_path=_TOKENIZER)


def test_a_mistyped_env_var_is_why_this_validator_exists() -> None:
    # The trap this closes. `extra="forbid"` rejects an unknown KWARG but NOT an unknown env var --
    # pydantic-settings' env source only looks up fields we declare, so GHIRBAL_ENTAILMENT_TOKENISER
    # _PATH (British spelling) is silently ignored. Without the validator that produced a running,
    # healthy-looking app with the defense off. The kwarg path proves the asymmetry is real.
    with pytest.raises(ValidationError):
        Settings(entailment_tokeniser_path=_TOKENIZER)  # type: ignore[call-arg]  # the point


def test_startup_log_reports_whether_grounding_is_live(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    # An operator must be able to READ BACK that the check is on, not infer it from their own env.
    # A defense you cannot confirm is running is a defense you should not claim.
    # data_dir=tmp_path is load-bearing: a bare Settings() defaults to the REAL per-user data dir,
    # and building would mkdir + migrate the developer's live database from a unit test.
    with caplog.at_level(logging.INFO):
        application = build_application(Settings(data_dir=tmp_path))
    application.close()  # what this test builds, it closes — the records are already captured
    startup = [r for r in caplog.records if "event=startup" in r.getMessage()]
    assert startup, "no startup line logged"
    assert "grounding=False" in startup[0].getMessage()
