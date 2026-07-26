"""Device discovery + the CPU/GPU choice (R-RUN-2, ADR-0021).

Moved out of test_model_server.py with the code it covers: these are pure functions plus one probe,
and the supervisor is child-process lifecycle.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest

from ghirbal.bootstrap.launch_plan import (
    GpuDevice,
    LaunchPlan,
    parse_build,
    parse_devices,
    probe_build,
    probe_devices,
    select_plan,
)

# Verbatim `llama-server --version` output from the pinned b10015 build on this machine (it goes to
# STDERR, which is why probe_build searches both streams).
_VERSION_OUTPUT = "version: 10015 (12127defd)\nbuilt with Clang 20.1.8 for Windows x86_64\n"

_LIST_DEVICES = """Available devices:
  Vulkan0: NVIDIA GeForce RTX 4050 Laptop GPU (5920 MiB, 5152 MiB free)
  Vulkan1: AMD Radeon 740M Graphics (16522 MiB, 15696 MiB free)
"""


def test_parse_devices_reads_index_name_and_free_vram() -> None:
    devices = parse_devices(_LIST_DEVICES)
    assert devices == (
        GpuDevice(0, "NVIDIA GeForce RTX 4050 Laptop GPU", 5152),
        GpuDevice(1, "AMD Radeon 740M Graphics", 15696),
    )


def test_parse_devices_no_gpu_is_empty() -> None:
    assert parse_devices("Available devices:\n") == ()
    assert parse_devices("") == ()


def _plan(policy: str = "auto", device_filter: str = "", output: str = _LIST_DEVICES) -> LaunchPlan:
    return select_plan(
        parse_devices(output), policy=policy, device_filter=device_filter, min_free_mib=4096
    )


def test_cpu_policy_forces_cpu() -> None:
    plan = _plan("cpu")
    assert plan.backend == "cpu" and plan.n_gpu_layers == 0 and plan.main_gpu is None


def test_auto_picks_the_gpu_with_most_free_vram() -> None:
    plan = _plan("auto")
    assert plan.backend == "vulkan" and plan.n_gpu_layers == 99 and plan.main_gpu == 1  # 15696>5152


def test_device_filter_overrides_most_free_vram() -> None:
    # The escape hatch: pin the discrete RTX even though the integrated GPU reports more free VRAM.
    plan = _plan("auto", device_filter="RTX")
    assert plan.backend == "vulkan" and plan.main_gpu == 0


def test_auto_falls_back_to_cpu_when_no_device_fits() -> None:
    devices = (GpuDevice(0, "tiny iGPU", 512),)
    plan = select_plan(devices, policy="auto", device_filter="", min_free_mib=4096)
    assert plan.backend == "cpu"


def test_gpu_policy_errors_when_nothing_qualifies() -> None:
    with pytest.raises(RuntimeError):
        select_plan((), policy="gpu", device_filter="", min_free_mib=4096)


def test_unknown_policy_is_rejected() -> None:
    with pytest.raises(ValueError, match="gpu_policy"):
        select_plan((), policy="metal", device_filter="", min_free_mib=4096)


def test_a_typod_device_filter_names_its_own_cause_not_vram(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Red-team: with BOTH devices clearing the budget, a filter that matches neither reported
    # "no Vulkan device met the free-VRAM budget" under policy=gpu (sending the operator after a
    # VRAM problem that does not exist) and dropped SILENTLY to CPU under the default `auto` —
    # indistinguishable from a machine with no GPU. Each cause must name itself (R-CFG-1, INV-4).
    with pytest.raises(RuntimeError, match="gpu_device matched no device"):
        _plan("gpu", device_filter="RTZ-9090")
    with caplog.at_level(logging.WARNING):
        assert _plan("auto", device_filter="RTZ-9090").backend == "cpu"
    assert "gpu_device_filter_matched_nothing" in caplog.text


def test_a_real_vram_shortfall_still_reports_vram(caplog: pytest.LogCaptureFixture) -> None:
    # The other half: no filter involved -> the budget message stays, and the CPU fallback under
    # `auto` stays quiet (a laptop with no GPU is not a misconfiguration).
    devices = (GpuDevice(0, "tiny iGPU", 512),)
    with pytest.raises(RuntimeError, match="no device met the budget"):
        select_plan(devices, policy="gpu", device_filter="", min_free_mib=4096)
    with caplog.at_level(logging.WARNING):
        select_plan(devices, policy="auto", device_filter="", min_free_mib=4096)
    assert "gpu_device_filter_matched_nothing" not in caplog.text


def test_provenance_tag_distinguishes_cpu_from_gpu_and_names_the_device() -> None:
    # INV-6: two runs on different ggml kernels must not stamp identical provenance.
    assert LaunchPlan("cpu", 0, None).provenance_tag() == "cpu/ngl0"
    assert LaunchPlan("vulkan", 99, 1).provenance_tag() == "vulkan/ngl99/gpu1"
    assert LaunchPlan("vulkan", 99, 0).provenance_tag() != "vulkan/ngl99/gpu1"


def test_gpu_probe_nonzero_returncode_falls_back_to_cpu_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A crashed probe must be an OBSERVABLE cpu fallback, not a silent no-GPU.
    exe = tmp_path / "vulkan" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, returncode=1, stdout="", stderr="boom"),
    )
    with caplog.at_level(logging.WARNING):
        assert probe_devices(exe) == ()
    assert "gpu_probe_nonzero" in caplog.text


def test_a_missing_vulkan_exe_is_logged_not_silent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The ONE probe-failure branch that stayed silent was the one that is certainly a config error:
    # a wrong GHIRBAL_LLAMA_DIR then surfaced downstream as "no device met the free-VRAM budget",
    # i.e. the operator was told to go buy VRAM (red-team, R-CFG-1).
    with caplog.at_level(logging.WARNING):
        assert probe_devices(tmp_path / "nope" / "llama-server.exe") == ()
    assert "gpu_probe_exe_missing" in caplog.text


def test_parse_build_reads_the_build_number_and_nothing_else() -> None:
    # The build stamped on every scorecard used to be Path(GHIRBAL_LLAMA_DIR).name gated on
    # "b"+digits, so GHIRBAL_LLAMA_DIR=C:/evil/b99999999 minted an arbitrary build number that rode
    # beside model_trust=verified (red-team, PROVEN). It is now read from the binary itself.
    assert parse_build(_VERSION_OUTPUT) == "b10015"
    for junk in ("", "usage: llama-server [options]", "version: unknown", "b10015"):
        assert parse_build(junk) == ""  # unrecognised -> nothing, never a borrowed number (INV-4)


def test_probe_build_measures_the_binary_and_fails_to_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    exe = tmp_path / "cpu" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="", stderr=_VERSION_OUTPUT),
    )
    assert probe_build(exe) == "b10015"
    # Every failure is LOGGED and answers "", so composition stamps unknown rather than a guess.
    with caplog.at_level(logging.WARNING):
        assert probe_build(tmp_path / "nope" / "llama-server.exe") == ""
    assert "build_probe_exe_missing" in caplog.text
    monkeypatch.setattr(subprocess, "run", _raise_oserror)
    with caplog.at_level(logging.WARNING):
        assert probe_build(exe) == ""
    assert "build_probe_failed" in caplog.text


def _raise_oserror(*_args: object, **_kwargs: object) -> object:
    raise OSError("not a valid Win32 application")
