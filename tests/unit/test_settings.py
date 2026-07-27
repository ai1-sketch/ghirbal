"""Settings edge validators (R-CFG-1)."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghirbal.application.use_cases import batch_runner
from ghirbal.bootstrap import _winnet, cross_limits
from ghirbal.bootstrap.cross_limits import CROSS_LIMITS
from ghirbal.bootstrap.settings import Settings, _default_data_dir, load_settings


def test_inference_sha_is_normalized_lower_and_stripped() -> None:
    # Windows `certutil` prints the digest UPPERCASE and a stray space/newline sneaks in on paste;
    # our sha256_file() is lowercase. Both must fold together, or the supervisor refuses a genuine
    # model as "tampered" (red-team: a self-inflicted denial of service on a correct file).
    messy = "  " + "A" * 64 + "\n"
    assert Settings(inference_model_sha256=messy).inference_model_sha256 == "a" * 64


def test_only_the_two_supported_loopback_hosts_are_accepted() -> None:
    # INV-1: the server is a real attack surface locked to loopback, so a bind to a public interface
    # fails loudly at startup rather than opening the port. ::1 is refused too: it passed this
    # validator once while being absent from the browser trusted-host allow-list, so binding to it
    # made every request 400 and produced malformed http://::1:PORT URLs — accepted-then-bricked.
    for host in ("127.0.0.1", "localhost"):
        assert Settings(host=host).host == host
    for host in ("0.0.0.0", "192.168.1.5", "evil.example", "::1"):  # noqa: S104 — asserting REFUSAL
        with pytest.raises(ValidationError, match="loopback"):
            Settings(host=host)


def test_inference_url_accepts_loopback_and_rejects_non_loopback() -> None:
    assert Settings(inference_url="http://127.0.0.1:8080").inference_url == "http://127.0.0.1:8080"
    with pytest.raises(ValidationError, match="loopback"):
        Settings(inference_url="http://192.168.1.5:8080")


def test_inference_url_with_a_malformed_port_is_a_clean_error_not_a_boot_crash() -> None:
    # A non-numeric port ("127.0.0.1:abc") passed the hostname-only check, then crashed
    # httpx.Client construction at boot with an UNTYPED httpx.InvalidURL (re-audit).
    with pytest.raises(ValidationError, match="malformed"):
        Settings(inference_url="http://127.0.0.1:abc")


def test_default_data_dir_is_absolute_never_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    # R-CFG-1: the DB lives under a stable per-user dir, never the CWD (the old fallback was "./"),
    # and validating the DEFAULTS must preserve the supported per-user app-data configuration.
    assert Settings().data_dir.is_absolute()
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert _default_data_dir().is_absolute()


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
    # F068/R-SEC-2: zero/negative fails every inference instantly; NaN/inf removes the wall.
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


def test_only_a_local_absolute_data_dir_is_accepted(tmp_path: Path) -> None:
    # R-CFG-1: user data must never follow the process into an arbitrary working directory.
    # INV-1/R-DATA-3: SMB would move CV PII off-box, and WAL is unsupported there.
    with pytest.raises(ValidationError, match="R-CFG-1"):
        Settings(data_dir=Path("relative/Ghirbal"))
    for data_dir in (Path(r"\\server\share\G"), Path("//server/share/G")):
        with pytest.raises(ValidationError, match="local absolute path"):
            Settings(data_dir=data_dir)
    assert Settings(data_dir=tmp_path).data_dir == tmp_path  # ...and the supported target works


def test_inference_url_rejects_a_non_http_scheme() -> None:
    # INV-1: ftp:// and file:// pass the loopback host test yet are nonsense inference URLs.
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
    # Both bind loopback when the managed server runs; equal ports collide at bind time -> a clean
    # startup error, not a late silent failure (R-CFG-1, R-RUN-2).
    with pytest.raises(ValidationError, match="must differ"):
        Settings(port=8756, model_port=8756, model_path="/models/gemma.gguf")

    # ...but with no model_path the model port is never bound, so an equal value is harmless — a
    # working fake-backend / bring-your-own-server config must NOT be false-rejected.
    assert Settings(port=8756, model_port=8756).port == 8756


def test_model_path_without_llama_dir_is_rejected() -> None:
    # F012: with llama_dir empty the supervisor probes the port and hashes the multi-GB GGUF, THEN
    # dies on a CWD-relative path naming neither variable — fail loud at startup instead (INV-4).
    with pytest.raises(ValidationError, match="llama_dir is empty"):
        Settings(model_path="/models/gemma.gguf")


def test_the_legitimate_managed_and_manual_configurations_are_not_false_rejected() -> None:
    # Directional, NOT both-or-neither (F012): model_path alone gates the managed runtime, so a lone
    # llama_dir starts no server and changes no behaviour — inert config, not silent wrong
    # behaviour. And with neither set, a bring-your-own server via inference_url stays legitimate.
    settings = Settings(model_path="/models/gemma.gguf", llama_dir="/opt/llama/b10015")
    assert settings.model_path == "/models/gemma.gguf"
    assert settings.llama_dir == "/opt/llama/b10015"
    assert Settings(llama_dir="C:/Ghirbal/llama/b10015").llama_dir == "C:/Ghirbal/llama/b10015"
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
    # aiming it at our OWN port makes the probe recurse, ~31 nested self-requests per call, parking
    # anyio workers for the full inference wall (R-SEC-2).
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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The default used to be computed ONCE in the class body at import, so Settings().data_dir and
    # _default_data_dir() could disagree — and an unresolvable home killed the whole import, even
    # when GHIRBAL_DATA_DIR was set to recover from exactly that (red-team).
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert Settings().data_dir == _default_data_dir() == tmp_path / "Ghirbal"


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
    # drive or a junction onto a share sailed through and put ghirbal.db on SMB (red-team). BOTH
    # halves are exercised: the OS volume class, and the RESOLVED spelling — that second half had no
    # test at all (this one patched is_remote_volume, so it passed for any anchor and never reached
    # resolution), and deleting `.expanduser().resolve()` left the suite green (mutation audit P37).
    monkeypatch.setattr(_winnet, "is_remote_volume", lambda _anchor: True)
    with pytest.raises(ValidationError, match="network drive"):
        Settings(data_dir=tmp_path)


@pytest.mark.skipif(sys.platform != "win32", reason="GetDriveTypeW is Windows-only")
def test_the_remote_volume_probe_is_a_real_measurement() -> None:
    # Not a guess: the OS classifies the volume. A UNC root reports REMOTE, a fixed disk does not.
    assert _winnet.is_remote_volume(r"\\localhost\C$" + "\\") is True
    assert _winnet.is_remote_volume("C:\\") is False
    assert _winnet.is_remote_volume("") is False


# --- CLASS TEST (C39): the cross-limit list is the artifact, so enumerate it ---------------------

# One row per relationship: the override that BREAKS it. The keys are asserted equal to the live
# list below, so a limit added without a row — or a row for a limit that was quietly dropped — reds.
_BREAKERS: dict[str, dict[str, object]] = {
    "distinct_ports": {"model_path": "/m.gguf", "llama_dir": "/l", "model_port": 8756},
    "inference_url_is_not_our_own_port": {"inference_url": "http://127.0.0.1:8756"},
    "managed_runtime_has_its_builds": {"model_path": "/m.gguf", "llama_dir": ""},
    "entailment_is_whole_or_absent": {"entailment_model_path": "/m.onnx"},
    "the_inference_wall_survives_the_queue": {"inference_timeout_seconds": 2.0},
}


def test_every_cross_limit_holds_for_the_defaults_and_is_rejected_when_broken() -> None:
    # A knob checked only against a predicate of its OWN can still be guaranteed-broken in
    # combination — an inference_url on our own port, a wall eight jobs cannot share. Each was found
    # separately; the CLASS is the unasserted relationship, so the LIST is the artifact here.
    assert {limit.name for limit in CROSS_LIMITS} == set(_BREAKERS), "a relationship with no row"
    defaults = Settings(port=8756)
    assert cross_limits.violations(defaults) == []  # the shipped configuration is self-consistent
    for limit in CROSS_LIMITS:
        # model_construct skips validation, so the BROKEN state is representable and each rule can
        # be asked directly whether it notices — the check, not the raise, is what is under test.
        fields: dict[str, object] = defaults.model_dump() | _BREAKERS[limit.name]
        broken = Settings.model_construct(None, **fields)
        assert not limit.holds(broken), f"{limit.name} accepted a configuration that breaks it"
        assert limit.message in "; ".join(cross_limits.violations(broken))


def test_the_queue_bound_is_the_batch_runners_own_number() -> None:
    # The inequality is only as true as the constant in it. Restated in bootstrap because pyright
    # strict refuses a private cross-package read; pinned here, where tests run at standard level,
    # so a change to the runner's backstop reds CI instead of silently loosening the wall check.
    assert cross_limits.MAX_CONCURRENT_JOBS == batch_runner._MAX_RUNNING_JOBS


def test_the_gpu_budget_is_an_operator_knob_not_a_constructor_default() -> None:
    # It lived ONLY as a LlamaServerSupervisor ctor default while _reject_unknown_ghirbal_env
    # actively REFUSED GHIRBAL_MIN_GPU_FREE_MIB, so an operator whose 4 GB default mispicks had a
    # knob named nowhere and settable nowhere (red-team). Bounded like its budget siblings.
    assert Settings().min_gpu_free_mib == 4096
    assert Settings(min_gpu_free_mib=8192).min_gpu_free_mib == 8192
    for bad in (0, 255, 2_000_000):
        with pytest.raises(ValidationError, match="min_gpu_free_mib"):
            Settings(min_gpu_free_mib=bad)


def test_a_data_dir_is_judged_by_where_it_RESOLVES_not_how_it_is_spelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The junction-onto-a-share the validator's docstring names: local-looking link, UNC TARGET.
    local_looking = tmp_path / "data"
    local_looking.mkdir()
    share = Path("//nas/hr/ghirbal")
    monkeypatch.setattr(Path, "resolve", lambda _self, strict=False: share)  # noqa: ARG005
    with pytest.raises(ValidationError, match="local absolute path"):
        Settings(data_dir=local_looking)
