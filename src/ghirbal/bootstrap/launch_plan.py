"""Decide HOW the local llama-server should compute: CPU, or which GPU with how much offload.

Split out of ``model_server.py`` so the supervisor is child-process lifecycle and this is capability
discovery + the choice (one job each, CON-SIZE). The parsing and the choice are pure functions over
data (unit-tested without spawning anything); ``probe_devices`` is the one I/O call around them.
"""

from __future__ import annotations

import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_DEVICE_RE = re.compile(r"Vulkan(\d+):\s*(.+?)\s*\((\d+)\s*MiB,\s*(\d+)\s*MiB free\)")
# `llama-server --version` prints `version: 10015 (12127defd)` — MEASURED on the pinned build.
_BUILD_RE = re.compile(r"^version:\s*(\d+)\s*\(", re.MULTILINE)
_OFFLOAD_ALL = 99  # -ngl: offload every layer that fits; llama.cpp keeps the rest on CPU
_PROBE_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class GpuDevice:
    index: int
    name: str
    free_mib: int


@dataclass(frozen=True)
class LaunchPlan:
    backend: str  # "cpu" | "vulkan"
    n_gpu_layers: int
    main_gpu: int | None  # the chosen Vulkan device index, or None for CPU

    def provenance_tag(self) -> str:
        """A short, comparable description of the numeric stack this run used (INV-6).

        Two runs that used different ggml kernels are NOT comparable, so their provenance must not
        read identically. Includes the device index: with two GPUs, "vulkan" alone still hides
        which one ran.
        """
        device = "" if self.main_gpu is None else f"/gpu{self.main_gpu}"
        return f"{self.backend}/ngl{self.n_gpu_layers}{device}"


def parse_build(version_output: str) -> str:
    """Parse ``llama-server --version`` text into a ``b<number>`` build id, "" if unrecognised."""
    match = _BUILD_RE.search(version_output)
    return f"b{match.group(1)}" if match is not None else ""


def probe_build(exe: Path) -> str:
    """Ask the binary that will actually serve WHICH llama.cpp build it is, or "" (INV-6).

    Measured, not asserted. The build stamped on every scorecard used to be
    ``Path(GHIRBAL_LLAMA_DIR).name`` gated on "b"+digits, so ``GHIRBAL_LLAMA_DIR=C:/evil/b99999999``
    minted an arbitrary build number that rode beside ``model_trust=verified`` (red-team, PROVEN) —
    an unverifiable NAME masquerading as a proven fact, exactly what its sibling ``_model_id``
    already refuses. ``--version`` costs ~140 ms (measured) and answers from the bytes we are about
    to run. Hashing the exe was the other candidate and is WORSE here: the shipped llama-server.exe
    is a 9 KB launcher whose digest need not move when the ggml DLLs beside it do.

    Every failure is LOGGED and returns "" -> composition stamps "unknown", never a borrowed
    number (INV-4). llama.cpp prints the line on stderr, so both streams are searched.
    """
    if not exe.exists():
        logger.warning("event=build_probe_exe_missing")
        return ""
    try:
        out = subprocess.run(  # noqa: S603 — our own build path + a fixed flag, no shell
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("event=build_probe_failed")
        return ""
    build = parse_build(out.stderr + "\n" + out.stdout)
    if not build:
        logger.warning("event=build_probe_unparsed")
    return build


def parse_devices(list_devices_output: str) -> tuple[GpuDevice, ...]:
    """Parse ``llama-server --list-devices`` text into the Vulkan devices it reports."""
    return tuple(
        GpuDevice(int(m.group(1)), m.group(2).strip(), int(m.group(4)))
        for m in _DEVICE_RE.finditer(list_devices_output)
    )


def select_plan(
    devices: tuple[GpuDevice, ...], *, policy: str, device_filter: str, min_free_mib: int
) -> LaunchPlan:
    """Pick CPU vs GPU and which device. ``policy``: auto | cpu | gpu.

    auto: use the GPU with the MOST free VRAM that clears ``min_free_mib``, else CPU. gpu: same but
    error if none qualifies. cpu: force CPU. ``device_filter`` (a case-insensitive name substring,
    e.g. "RTX") narrows the candidates — the escape hatch when a laptop has both a discrete and an
    integrated GPU and "most free VRAM" would pick the wrong one.
    """
    if policy == "cpu":
        return LaunchPlan("cpu", 0, None)
    if policy not in ("auto", "gpu"):
        raise ValueError(f"unknown gpu_policy {policy!r} (auto|cpu|gpu)")
    affordable = [d for d in devices if d.free_mib >= min_free_mib]
    candidates = (
        [d for d in affordable if device_filter.lower() in d.name.lower()]
        if device_filter
        else affordable
    )
    if not candidates:
        # Name the ACTUAL cause. A typo'd gpu_device reported "no device met the free-VRAM budget"
        # even when every device cleared it — sending the operator after a VRAM problem that does
        # not exist — and under `auto` it dropped to CPU with NO signal, indistinguishable from a
        # machine with no GPU. Silently discarding explicit operator intent is what INV-4/R-CFG-1
        # forbid, so the fallback names its cause (device COUNT only, never a name — R-PII-1).
        filtered_out = bool(device_filter) and bool(affordable)
        if policy == "gpu":
            reason = "gpu_device matched no device" if filtered_out else "no device met the budget"
            raise RuntimeError(f"gpu_policy=gpu but {reason} (free-VRAM >= {min_free_mib} MiB)")
        if filtered_out:
            logger.warning("event=gpu_device_filter_matched_nothing devices=%s", len(affordable))
        return LaunchPlan("cpu", 0, None)
    best = max(candidates, key=lambda d: d.free_mib)
    return LaunchPlan("vulkan", _OFFLOAD_ALL, best.index)


def probe_devices(exe: Path) -> tuple[GpuDevice, ...]:
    """Ask the Vulkan build which devices exist. Every failure is LOGGED, never a silent no-GPU."""
    if not exe.exists():
        # The one probe-failure branch that used to be silent — and the one that is certainly a
        # CONFIG error. Without it, a wrong GHIRBAL_LLAMA_DIR is reported downstream as "no device
        # met the free-VRAM budget", i.e. the operator is told to go buy VRAM (R-CFG-1).
        logger.warning("event=gpu_probe_exe_missing")
        return ()
    try:
        out = subprocess.run(  # noqa: S603 — our own build path + a fixed flag, no shell
            [str(exe), "--list-devices"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("event=gpu_probe_failed")  # no device info -> treat as CPU-only
        return ()
    if out.returncode != 0:
        # A crashed probe (missing Vulkan runtime, driver fault) must not pass as "no GPU":
        # log WHY we are falling back to CPU instead of silently running slow (returncode only).
        logger.warning("event=gpu_probe_nonzero returncode=%s", out.returncode)
        return ()
    return parse_devices(out.stdout)
