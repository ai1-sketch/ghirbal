"""The model supervisor's device parsing + CPU/GPU selection (R-RUN-2, ADR-0021)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ghirbal.bootstrap.model_server import GpuDevice, parse_devices, select_plan, sha256_file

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


def _plan(policy: str = "auto", device_filter: str = "", output: str = _LIST_DEVICES):  # noqa: ANN202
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


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    # Streams in chunks — the model provenance (INV-6) depends on this being the real file digest.
    blob = b"gemma weights " * 100_000
    f = tmp_path / "model.gguf"
    f.write_bytes(blob)
    assert sha256_file(f) == hashlib.sha256(blob).hexdigest()
