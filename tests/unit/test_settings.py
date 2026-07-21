"""Settings edge validators (R-CFG-1)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghirbal.bootstrap.settings import Settings, _default_data_dir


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
