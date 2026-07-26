"""Settings edge validators (R-CFG-1)."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghirbal.bootstrap import _winnet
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


def test_inference_url_may_not_point_at_the_web_port() -> None:
    # Red-team, PROVEN: GET /health calls backend.health(), which GETs {inference_url}/health — so
    # aiming it at our OWN port makes the probe recurse into itself, ~31 nested self-requests per
    # call, parking anyio threadpool workers for the full inference wall. The project already
    # closed this hazard for port-vs-model_port and left the other inference path open (R-SEC-2).
    with pytest.raises(ValidationError, match="recurse"):
        Settings(port=8756, inference_url="http://127.0.0.1:8756")
    # ...and a DIFFERENT loopback port is still perfectly legitimate.
    assert Settings(port=8756, inference_url="http://127.0.0.1:8757").port == 8756


def test_timeouts_outside_the_usable_range_are_rejected() -> None:
    # Sign+finiteness accepted two measured 100%-failure configs: 1e-300 clamps to a 1 ns socket
    # timeout (every inference BackendTimeouts in 15 ms) and >=1e7 s raises an UNTYPED OverflowError
    # out of socket.settimeout, escaping the typed fail-closed contract (INV-4).
    for field in (
        "inference_timeout_seconds",
        "parse_timeout_seconds",
        "model_load_timeout_seconds",
    ):
        for value in (1e-300, 0.000001, 1e7, 8589934.592, 1e100):
            with pytest.raises(ValidationError, match="R-SEC-2"):
                # model_validate, not a **dict splat: pyright resolves the splat against EVERY
                # declared field and reported 16 reportArgumentType errors ("float" vs "str"),
                # reddening the whole gate. Same validation path, same ValidationError.
                Settings.model_validate({field: value})


def test_the_model_load_wall_is_an_operator_knob_with_a_180s_default() -> None:
    # The FIRST wall a slow CPU box hits was the only time budget with no env var at all (R-RUN-2).
    assert Settings().model_load_timeout_seconds == 180.0
    assert Settings(model_load_timeout_seconds=600.0).model_load_timeout_seconds == 600.0


def test_context_size_and_cv_budget_have_real_ranges_not_just_positivity() -> None:
    # -c 1 starts cleanly, answers /health 200, and truncates every prompt -> every CV a review row.
    for context_size in (1, 1024, 1_000_000_000_000):
        with pytest.raises(ValidationError, match="R-SEC-2"):
            Settings(model_context_size=context_size)
    assert Settings(model_context_size=8192).model_context_size == 8192
    # A per-CV budget above the AGGREGATE batch budget lets one legal CV 413 a whole batch; 1 byte
    # turns every upload into a review row.
    for limit in (1, 60_000_000, 600_000_000):
        with pytest.raises(ValidationError, match="R-SEC-2"):
            Settings(max_cv_bytes=limit)


def test_project_owned_tooling_env_vars_do_not_brick_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The rejector claimed the whole GHIRBAL_ namespace while the project itself uses it for test
    # tooling, so exporting the documented classifier-eval variable made `python -m ghirbal` refuse
    # to start (red-team, PROVEN). Reserved names are exempt; a genuine typo still fails loud.
    monkeypatch.setenv("GHIRBAL_CLASSIFIER_SET", "C:/sets/a.json")
    monkeypatch.setenv("GHIRBAL_DEV_HERMETIC_CANARY", "1")
    assert load_settings().port == 8756
    monkeypatch.setenv("GHIRBAL_PROT", "9000")
    with pytest.raises(ValueError, match="GHIRBAL_PROT"):
        load_settings()


def test_data_dir_default_follows_the_environment_per_instantiation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The default used to be computed ONCE in the class body at import, so Settings().data_dir and
    # _default_data_dir() could disagree — and an unresolvable home killed the whole import, even
    # when GHIRBAL_DATA_DIR was set to recover from exactly that (red-team).
    monkeypatch.setenv("LOCALAPPDATA", str(Path("C:/SECOND")))
    assert Settings().data_dir == _default_data_dir() == Path("C:/SECOND/Ghirbal")


def test_an_unresolvable_home_is_a_typed_config_error_naming_the_escape_hatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(_no_home))
    with pytest.raises(ValueError, match="GHIRBAL_DATA_DIR"):
        _default_data_dir()


def _no_home() -> Path:
    raise RuntimeError("Could not determine home directory.")


def test_inference_url_rejects_padding_credentials_path_and_an_implicit_port() -> None:
    # urlparse strips a LEADING space and still reports hostname=127.0.0.1 while httpx does not, so
    # " http://..." passed every check and then made every request "%20http://.../completion" — 100%
    # of scoring 503ing with the recruiter pointed at the model server (red-team, PROVEN).
    with pytest.raises(ValidationError, match="whitespace"):
        Settings(inference_url=" http://127.0.0.1:8080")
    for url in (
        "http://127.0.0.1:8080?a=b",
        "http://127.0.0.1:8080/v1/api",
        "http://127.0.0.1:8080#x",
    ):
        with pytest.raises(ValidationError, match="scheme://host:port"):
            Settings(inference_url=url)
    with pytest.raises(ValidationError, match="credentials"):
        Settings(inference_url="http://user:pw@127.0.0.1:8080")
    with pytest.raises(ValidationError, match="explicit port"):
        Settings(inference_url="http://127.0.0.1")


def test_inference_model_id_is_validated_like_its_sha_sibling() -> None:
    # It is stamped on every scorecard and on the startup line: a stray space forges logfmt fields
    # ("model_id=gemma grounding=True model_trust=verified"), and 1 MB rides into every row (INV-6).
    for bad in ("", "   ", "gemma grounding=True", "A" * 129):
        with pytest.raises(ValidationError, match="inference_model_id"):
            Settings(inference_model_id=bad)
    assert Settings(inference_model_id="  gemma-4-e2b  ").inference_model_id == "gemma-4-e2b"


def test_whitespace_only_paths_mean_unset_not_configured() -> None:
    # ' ' is TRUTHY, so it armed the managed runtime on Path(' ') and satisfied the entailment
    # both-or-neither gate while meaning "unset" (red-team).
    assert Settings(model_path="  ", llama_dir=" ").model_path == ""
    assert Settings(entailment_model_path="  ").entailment_tokenizer_path == ""


def test_a_network_data_dir_is_refused_even_when_it_is_spelled_locally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # INV-1 is the headline promise. The string test only caught direct UNC, so an IT-mapped H:/Z:
    # drive or a junction onto a share sailed through and put ghirbal.db on SMB (red-team).
    monkeypatch.setattr(_winnet, "is_remote_volume", lambda _anchor: True)
    with pytest.raises(ValidationError, match="network drive"):
        Settings(data_dir=tmp_path)


@pytest.mark.skipif(sys.platform != "win32", reason="GetDriveTypeW is Windows-only")
def test_the_remote_volume_probe_is_a_real_measurement() -> None:
    # Not a guess: the OS classifies the volume. A UNC root reports REMOTE, a fixed disk does not.
    assert _winnet.is_remote_volume(r"\\localhost\C$" + "\\") is True
    assert _winnet.is_remote_volume("C:\\") is False
    assert _winnet.is_remote_volume("") is False
