"""Settings edge validators (R-CFG-1)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghirbal.bootstrap.settings import Settings, _default_data_dir, load_settings


def test_inference_sha_is_normalized_lower_and_stripped() -> None:
    # Windows `certutil` prints the digest UPPERCASE and a stray space/newline sneaks in on paste;
    # our sha256_file() is lowercase. Both must fold together, or the supervisor refuses a genuine
    # model as "tampered" (red-team: a self-inflicted denial of service on a correct file).
    messy = "  " + "A" * 64 + "\n"
    assert Settings(inference_model_sha256=messy).inference_model_sha256 == "a" * 64


def test_the_loopback_hosts_are_accepted() -> None:
    for host in ("127.0.0.1", "localhost"):
        assert Settings(host=host).host == host


def test_a_non_loopback_host_is_rejected() -> None:
    # INV-1: the server is a real attack surface locked to loopback. A bind to a public interface
    # must fail loudly at startup, not open the port to the network.
    for host in ("0.0.0.0", "192.168.1.5", "evil.example"):  # noqa: S104 — asserting it is REFUSED
        with pytest.raises(ValidationError, match="loopback"):
            Settings(host=host)


def test_ipv6_loopback_is_rejected_not_accepted_then_bricked() -> None:
    # ::1 used to pass this validator but was absent from the browser trusted-host allow-list, so
    # binding to it made every request 400 and produced malformed http://::1:PORT URLs. 127.0.0.1
    # and localhost cover loopback, so ::1 is refused up front rather than accepted-then-bricked.
    with pytest.raises(ValidationError, match="loopback"):
        Settings(host="::1")


def test_inference_url_accepts_loopback_and_rejects_non_loopback() -> None:
    assert Settings(inference_url="http://127.0.0.1:8080").inference_url == "http://127.0.0.1:8080"
    with pytest.raises(ValidationError, match="loopback"):
        Settings(inference_url="http://192.168.1.5:8080")


def test_inference_url_with_a_malformed_port_is_a_clean_error_not_a_boot_crash() -> None:
    # The validator checked only the hostname, so a non-numeric port ("127.0.0.1:abc") passed it,
    # then crashed httpx.Client construction at boot with an UNTYPED httpx.InvalidURL (re-audit).
    # It must surface as a clean settings ValidationError instead.
    with pytest.raises(ValidationError, match="malformed"):
        Settings(inference_url="http://127.0.0.1:abc")


def test_default_data_dir_is_absolute_never_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    # R-CFG-1: the scorecard DB must live under a stable per-user dir, never the CWD. With no
    # platform data-dir env (macOS / a stock shell) the old fallback was a relative "./Ghirbal".
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert _default_data_dir().is_absolute()


def test_default_settings_still_constructs_with_a_local_absolute_data_dir() -> None:
    # R-CFG-1: validating defaults must preserve the supported per-user app-data configuration.
    assert Settings().data_dir.is_absolute()


def test_app_port_outside_the_transport_range_is_rejected() -> None:
    # R-CFG-1/R-SEC-2: an invalid bind port must fail at startup, not at server construction.
    for port in (0, 70000):
        with pytest.raises(ValidationError, match="R-CFG-1"):
            Settings(port=port)


def test_model_port_outside_the_transport_range_is_rejected() -> None:
    # R-CFG-1/R-SEC-2: an invalid model port must fail before the supervisor starts its process.
    for port in (-1, 65536):
        with pytest.raises(ValidationError, match="R-CFG-1"):
            Settings(model_port=port)


def test_non_positive_cv_byte_limit_is_rejected() -> None:
    # R-SEC-2: a broken upload budget must not turn every CV into a late review-row failure.
    for limit in (-5, 0):
        with pytest.raises(ValidationError, match="R-SEC-2"):
            Settings(max_cv_bytes=limit)


def test_parse_timeout_must_be_finite_and_positive() -> None:
    # R-SEC-2: zero/negative timeouts break parsing, while NaN/inf remove a real hard wall.
    for timeout in (0.0, -1.0, math.nan, math.inf, -math.inf):
        with pytest.raises(ValidationError, match="R-SEC-2"):
            Settings(parse_timeout_seconds=timeout)


def test_inference_timeout_must_be_finite_and_positive() -> None:
    # F068/R-SEC-2: the inference HTTP hard wall is now a settings knob. Zero/negative would make
    # every inference fail instantly; NaN/inf would remove the wall so a wedged server hangs.
    for timeout in (0.0, -1.0, math.nan, math.inf, -math.inf):
        with pytest.raises(ValidationError, match="R-SEC-2"):
            Settings(inference_timeout_seconds=timeout)


def test_inference_timeout_defaults_to_120_and_accepts_a_positive_override() -> None:
    # The default matches the backend ctor default (F068); a positive override is honoured.
    assert Settings().inference_timeout_seconds == 120.0
    assert Settings(inference_timeout_seconds=5.0).inference_timeout_seconds == 5.0


def test_non_positive_model_context_size_is_rejected() -> None:
    # R-SEC-2: an unusable context budget must fail before model process construction.
    for context_size in (-1, 0):
        with pytest.raises(ValidationError, match="R-SEC-2"):
            Settings(model_context_size=context_size)


def test_relative_data_dir_is_rejected() -> None:
    # R-CFG-1: user data must never follow the process into an arbitrary working directory.
    with pytest.raises(ValidationError, match="R-CFG-1"):
        Settings(data_dir=Path("relative/Ghirbal"))


def test_unc_data_dir_is_rejected() -> None:
    # INV-1/R-DATA-3: SMB would move CV PII off-box and WAL is unsupported there.
    for data_dir in (Path(r"\\server\share\G"), Path("//server/share/G")):
        with pytest.raises(ValidationError, match="local absolute path"):
            Settings(data_dir=data_dir)


def test_local_absolute_data_dir_is_accepted(tmp_path: Path) -> None:
    # INV-1/R-DATA-3: an ordinary local absolute directory remains the supported storage target.
    assert Settings(data_dir=tmp_path).data_dir == tmp_path


def test_inference_url_rejects_a_non_http_scheme() -> None:
    # INV-1: ftp://127.0.0.1:21 or file://127.0.0.1/etc pass the loopback host test yet are nonsense
    # inference URLs — reject at startup, not confusingly at request time (Wave-5 re-audit).
    for url in ("ftp://127.0.0.1:21", "file://127.0.0.1/etc"):
        with pytest.raises(ValidationError, match="http/https"):
            Settings(inference_url=url)


def test_inference_url_rejects_port_zero() -> None:
    # Port 0 means "any port" for a bind; it is not a valid CONNECT target (Wave-5 re-audit).
    with pytest.raises(ValidationError, match="non-zero"):
        Settings(inference_url="http://127.0.0.1:0")


def test_https_inference_url_is_accepted() -> None:
    assert (
        Settings(inference_url="https://127.0.0.1:8080").inference_url == "https://127.0.0.1:8080"
    )


def test_port_and_model_port_must_differ_when_a_model_is_managed() -> None:
    # When the managed llama-server runs (model_path set) both bind loopback; equal ports collide at
    # bind time -> a clean startup error, not a late silent failure (R-CFG-1, R-RUN-2).
    with pytest.raises(ValidationError, match="must differ"):
        Settings(port=8756, model_port=8756, model_path="/models/gemma.gguf")


def test_equal_ports_are_allowed_when_no_model_is_managed() -> None:
    # No model_path -> model_port is never bound, so an equal value is harmless. Don't false-reject
    # a working fake-backend / bring-your-own-server config (final holistic audit).
    assert Settings(port=8756, model_port=8756).port == 8756


def test_model_path_without_llama_dir_is_rejected() -> None:
    # F012: model_path set enables the managed llama-server, whose exe lives at
    # llama_dir/<backend>/llama-server.exe. With llama_dir empty the supervisor probes the port and
    # hashes the multi-GB GGUF, THEN dies on a CWD-relative path naming neither variable. Half-
    # configured must fail loud at startup, where a human is watching (R-CFG-1, INV-4, ADR-0021).
    with pytest.raises(ValidationError, match="llama_dir is empty"):
        Settings(model_path="/models/gemma.gguf")


def test_managed_runtime_with_both_paths_is_accepted() -> None:
    # The legitimate managed config: both set. Must NOT be false-rejected (default ports differ).
    settings = Settings(model_path="/models/gemma.gguf", llama_dir="/opt/llama/b10015")
    assert settings.model_path == "/models/gemma.gguf"
    assert settings.llama_dir == "/opt/llama/b10015"


def test_llama_dir_without_model_path_is_inert_not_rejected() -> None:
    # Directional, NOT both-or-neither: model_path alone gates the managed runtime, so a lone
    # llama_dir starts no server and changes no behaviour (composition._llama_cpp_build reads it
    # only when the supervisor actually hashed a model). Rejecting it would false-break that
    # provenance path; it is inert config, not the silent-wrong-behaviour shape INV-4 guards (F012).
    assert Settings(llama_dir="C:/Ghirbal/llama/b10015").llama_dir == "C:/Ghirbal/llama/b10015"


def test_bring_your_own_inference_url_is_not_rejected_by_the_runtime_check() -> None:
    # Neither model_path nor llama_dir set -> the managed check is a no-op; a bring-your-own server
    # via inference_url stays a legitimate config (F012: don't false-reject it).
    assert Settings(inference_url="http://127.0.0.1:9000").model_path == ""


def test_malformed_model_sha256_is_rejected() -> None:
    # A typo'd digest must not be STAMPED as provenance (INV-6): a non-hex or wrong-length value
    # fails at startup instead of recording a garbage hash (Wave-5 re-audit).
    for sha in ("not-a-sha", "abc123", "z" * 64):
        with pytest.raises(ValidationError, match="64 hex"):
            Settings(inference_model_sha256=sha)


def test_valid_and_empty_model_sha256_are_accepted() -> None:
    # A real 64-hex digest (and the all-zero "no hash" sentinel, and empty) still normalize + pass.
    assert Settings(inference_model_sha256="A" * 64).inference_model_sha256 == "a" * 64
    assert Settings(inference_model_sha256="").inference_model_sha256 == ""
    assert Settings(inference_model_sha256="0" * 64).inference_model_sha256 == "0" * 64


def test_load_settings_rejects_an_unknown_ghirbal_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    # 023: a mistyped GHIRBAL_* var (here GHIRBAL_PROT, a typo of PORT) is otherwise SILENTLY
    # ignored -- the app runs on the default port and nothing says so. load_settings must fail loud
    # at the raw config edge, where a human is watching (R-CFG-1, INV-4).
    monkeypatch.setenv("GHIRBAL_PROT", "9000")
    with pytest.raises(ValueError, match="GHIRBAL_PROT"):
        load_settings()


def test_load_settings_accepts_valid_vars_and_folds_case(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # No false rejection: real field vars pass, and the unknown-var check folds case (Windows env is
    # case-insensitive, mirroring pydantic-settings) so a lowercase name is still accepted.
    monkeypatch.setenv("GHIRBAL_PORT", "8756")
    monkeypatch.setenv("ghirbal_log_level", "DEBUG")
    monkeypatch.setenv("GHIRBAL_DATA_DIR", str(tmp_path))
    settings = load_settings()
    assert settings.port == 8756
    assert settings.log_level == "DEBUG"
