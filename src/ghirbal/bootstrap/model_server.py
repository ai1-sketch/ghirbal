"""Supervise a local ``llama-server`` child so the app owns the model lifecycle, not the operator
(R-RUN-2). CPU-first by default; automatically offloads to a GPU when one with enough free VRAM is
present (via the Vulkan build, which covers NVIDIA / AMD / Intel), and falls back to CPU otherwise.

Loopback only (INV-1). On Windows the child is placed in a Job object with kill-on-close, so it can
never be orphaned if the app exits or crashes. A dead server is not a hang: the backend's next call
fails closed to a review state (INV-4), and the supervisor can be restarted.

The device-parsing and the build/offload choice are pure functions (unit-tested); the class is the
thin I/O around them.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import logging
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from ghirbal.bootstrap import _winjob
from ghirbal.domain.value_objects import ZERO_SHA256

logger = logging.getLogger(__name__)

_DEVICE_RE = re.compile(r"Vulkan(\d+):\s*(.+?)\s*\((\d+)\s*MiB,\s*(\d+)\s*MiB free\)")
_OFFLOAD_ALL = 99  # -ngl: offload every layer that fits; llama.cpp keeps the rest on CPU
_HTTP_OK = 200
# A bounded ring of the child's most recent output. R-RUN-2 wants failures diagnosable, not sent to
# DEVNULL; the bound keeps memory flat and — read ONLY on a startup failure, before any CV is sent —
# it carries llama.cpp's load log (device/layers/port), never prompt content (R-PII-1).
_CAPTURE_LINES = 40  # lines kept AND surfaced in a failure message
_MAX_LINE_LEN = (
    4096  # cap each captured line so a rare no-newline flood can't grow a slot unbounded
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse to follow a redirect. A hostile responder on the model port could answer /health with
    a 302 to an off-box host and turn our OWN on-box probe into an outbound (exfiltration) request —
    the proxy-less opener alone doesn't stop that (INV-1). We only probe a loopback llama-server,
    which answers directly (200/503) and never redirects, so refusing all redirects is free here."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        # urllib passes (req, fp, code, msg, headers, newurl); we ignore all and refuse — so it
        # raises the 3xx as an HTTPError instead of following it off-box.
        return None


# The model server is always loopback (INV-1). urllib.request.urlopen consults the ambient
# HTTP(S)_PROXY via the default opener, so on a machine with a system/corporate proxy these health
# probes — and the model traffic they gate — would be routed off the device. A proxy-less opener
# (empty ProxyHandler) PLUS a redirect refuser enforces the direct, on-box path regardless of the
# environment: no proxy, and no responder-driven redirect off loopback either.
_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _open_child_pipe(cmd: list[str]) -> subprocess.Popen[str]:
    """Spawn a child with stdout+stderr merged into a UTF-8 (replace-on-error) text pipe.

    UTF-8 is pinned on purpose: llama.cpp writes UTF-8 (model names, chat templates), but
    ``text=True`` alone inherits the platform default (cp1252 on Windows), whose STRICT decode dies
    on bytes like the Arabic kasra -- which kills the drain thread and deadlocks the child on a full
    pipe (ADR-0026's lesson, on our own data). ``errors="replace"`` keeps a stray byte harmless.
    """
    return subprocess.Popen(  # noqa: S603 — caller passes our own build path + fixed args, no shell
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )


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
    candidates = [d for d in devices if d.free_mib >= min_free_mib]
    if device_filter:
        candidates = [d for d in candidates if device_filter.lower() in d.name.lower()]
    if not candidates:
        if policy == "gpu":
            raise RuntimeError("gpu_policy=gpu but no Vulkan device met the free-VRAM budget")
        return LaunchPlan("cpu", 0, None)
    best = max(candidates, key=lambda d: d.free_mib)
    return LaunchPlan("vulkan", _OFFLOAD_ALL, best.index)


class LlamaServerSupervisor:
    def __init__(  # noqa: PLR0913 — a runtime supervisor's config: paths + host/port + GPU policy
        self,
        *,
        model_path: Path,
        llama_dir: Path,
        host: str,
        port: int,
        gpu_policy: str = "auto",
        gpu_device: str = "",
        min_gpu_free_mib: int = 4096,
        # No default, deliberately: 8192 used to live here as a second copy of a value ADR-0022
        # MEASURED (32768). `Settings.model_context_size` is the single source — a caller that
        # forgets it now fails to construct, instead of silently reverting the measurement.
        context_size: int,
        health_timeout: float = 180.0,
        expected_sha256: str = "",
    ) -> None:
        self._model_path = model_path
        self._llama_dir = llama_dir
        self._host = host
        self._port = port
        self._gpu_policy = gpu_policy
        self._gpu_device = gpu_device
        self._min_gpu_free_mib = min_gpu_free_mib
        self._context_size = context_size
        self._health_timeout = health_timeout
        # Normalize: certutil/paste can be UPPERCASE or padded; our digests are lowercase. Without
        # this a genuine model false-mismatches and is refused (red-team). Settings normalizes too;
        # this covers direct callers.
        self._expected_sha256 = expected_sha256.strip().lower()
        self._model_sha256 = ""  # computed at start(), tied to the bytes actually served (INV-6)
        self._proc: subprocess.Popen[str] | None = None
        self._job: int | None = None  # Windows Job handle kept alive to bind the child's lifetime
        self._output: collections.deque[str] = collections.deque(maxlen=_CAPTURE_LINES)

    @property
    def base_url(self) -> str:
        return f"http://{self._host}:{self._port}"

    @property
    def model_sha256(self) -> str:
        """SHA-256 of the model file this supervisor loaded — the real provenance (INV-6)."""
        return self._model_sha256

    def _port_already_serving(self) -> bool:
        """True if ANYTHING already answers on our port — not only a fully-ready (200) server.

        A foreign/stale server still LOADING answers /health with 503, not 200; the old 200-only
        check let it pass, we spawned our child, it failed to bind, and only then did start() error.
        Any HTTP response — success OR error status — means the port is taken, so refuse up front: a
        foreign responder must never be adopted and stamped as our VERIFIED model (INV-6, R-RUN-2).

        CEILING (documented, not silently covered): this closes the "foreign server already present"
        cases. It does NOT close a sub-millisecond TOCTOU where a foreign process binds the port in
        the gap AFTER this check and BEFORE our child binds it. Modern llama-server binds early and
        exits on an in-use port — so our child would fail and _await_health reports the early exit —
        but PROVING the /health responder is our child needs OS port-ownership or a live-verified
        model-identity probe: a measurement, not a guess (ADR-0021, measure-before-you-trust).
        """
        try:
            with _LOOPBACK_OPENER.open(  # noqa: S310 — loopback only, proxy-less (INV-1)
                self.base_url + "/health", timeout=2
            ):
                return True  # a server responded with a success status
        except urllib.error.HTTPError:
            return True  # an error status (e.g. 503 "loading model") — a server still responded
        except (urllib.error.URLError, OSError):
            return False  # connection refused / nothing listening -> the port is free

    def _server_exe(self, backend: str) -> Path:
        return self._llama_dir / backend / "llama-server.exe"

    def _list_gpus(self) -> tuple[GpuDevice, ...]:
        exe = self._server_exe("vulkan")
        if not exe.exists():
            return ()
        try:
            out = subprocess.run(  # noqa: S603 — our own build path + a fixed flag, no shell
                [str(exe), "--list-devices"],
                capture_output=True,
                text=True,
                timeout=30,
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

    def plan(self) -> LaunchPlan:
        return select_plan(
            self._list_gpus(),
            policy=self._gpu_policy,
            device_filter=self._gpu_device,
            min_free_mib=self._min_gpu_free_mib,
        )

    def start(self) -> None:
        # Refuse to attach to a foreign/stale server on our port: otherwise a /health 200 from an
        # UNKNOWN model would be taken as "ready" and every scorecard would stamp a provenance SHA
        # that doesn't match the model actually answering (red-team, INV-6).
        if self._port_already_serving():
            raise RuntimeError(
                f"a server already answers /health on port {self._port} — stop it, "
                f"or set a different GHIRBAL_MODEL_PORT"
            )
        # Provenance tied to the real bytes (INV-6): hash the file we're about to serve; if an
        # expected SHA is configured, a mismatch is a hard stop (tamper/wrong-file guard).
        self._model_sha256 = sha256_file(self._model_path)
        if (
            self._expected_sha256 not in ("", ZERO_SHA256)
            and self._expected_sha256 != self._model_sha256
        ):
            raise RuntimeError(
                f"model SHA-256 mismatch: file {self._model_sha256[:12]} != "
                f"configured {self._expected_sha256[:12]}"
            )
        plan = self.plan()
        exe = self._server_exe(plan.backend)
        if not exe.exists():
            raise FileNotFoundError(f"llama-server not found: {exe}")
        cmd = [
            str(exe),
            "-m",
            str(self._model_path),
            "--host",
            self._host,
            "--port",
            str(self._port),
            "-ngl",
            str(plan.n_gpu_layers),
            "-c",
            str(self._context_size),
            # One slot: Ghirbal is a single-user local app scoring CVs one at a time, so parallel
            # slots only split the KV cache and add reused-vs-fresh-prefix variance (ADR-0022).
            "--parallel",
            "1",
        ]
        if plan.main_gpu is not None:
            cmd += ["--main-gpu", str(plan.main_gpu), "-sm", "none"]
        # PII-safe: backend/device/port only, never model content (R-PII-1).
        logger.info(
            "event=model_server_start backend=%s n_gpu_layers=%s main_gpu=%s port=%s",
            plan.backend,
            plan.n_gpu_layers,
            plan.main_gpu,
            self._port,
        )
        # R-RUN-2: capture the child's output into a bounded ring instead of DEVNULL, so a failed
        # start is diagnosable. A daemon thread drains the pipe (so the child never blocks on a full
        # OS buffer); the ring is surfaced only if start() fails.
        self._output.clear()
        self._proc = _open_child_pipe(cmd)
        threading.Thread(target=self._drain, args=(self._proc.stdout,), daemon=True).start()
        job = _winjob.bind_kill_on_exit(self._proc.pid)  # can't orphan the child (R-RUN-2)
        if job is None and _winjob.is_supported():
            # kill-on-close binding failed on Windows: the child survives a crash. stop() still
            # terminates it on a clean exit, but the crash guarantee is gone -> surface it.
            logger.warning("event=job_bind_unavailable port=%s", self._port)
        self._job = job
        self._await_health()

    def _drain(self, stream: IO[str] | None) -> None:
        """Move the child lines into the bounded ring, draining the pipe so it can never block."""
        if stream is None:
            return
        for line in stream:
            self._output.append(line.rstrip("\n")[:_MAX_LINE_LEN])

    def _recent_output(self) -> str:
        """Captured startup output for a failure message (load log, never CV content — R-PII-1)."""
        # list(deque) is a single GIL-held copy, so it can't tear against the drain thread's append.
        lines = list(self._output)
        return "  " + "\n  ".join(lines) if lines else "(no output captured)"

    def _await_health(self) -> None:
        deadline = time.monotonic() + self._health_timeout
        url = self.base_url + "/health"
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                code = self._proc.returncode
                # Release the Job handle + clear _proc, exactly as the timeout path does, so a
                # caught-and-retried start() can't leak a handle per attempt (F140). The child is
                # already dead here, so stop()'s terminate() is a no-op.
                self.stop()
                raise RuntimeError(
                    f"llama-server exited early (code {code}). Recent output:\n"
                    f"{self._recent_output()}"
                )
            with contextlib.suppress(OSError), _LOOPBACK_OPENER.open(url, timeout=3) as resp:  # noqa: S310 — loopback, proxy-less (INV-1)
                if resp.status == _HTTP_OK:
                    logger.info("event=model_server_ready port=%s", self._port)
                    return
            time.sleep(2)
        self.stop()
        raise TimeoutError(
            f"llama-server not healthy within {self._health_timeout}s. Recent output:\n"
            f"{self._recent_output()}"
        )

    def is_alive(self) -> bool:
        """True while the supervised child is running (spawned and not yet exited).

        The clean primitive a real /health route or a runtime monitor uses to DETECT a mid-run
        death (F008/F070) instead of only discovering it on the next inference's fail-closed error.
        No side effects, so it is safe to poll. Bounded auto-restart is deliberately NOT built here:
        it needs a caller/monitor to trigger it, and start() re-hashes the model + re-probes the GPU
        and blocks up to health_timeout — a heavy monitor thread this server-only wave must not own
        (R-CODE-9). The /health wave calls this and can restart via stop()+start() when it is False.
        """
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(timeout=10)
        self._proc = None  # the daemon drain thread ends when the child's pipe closes
        _winjob.release(self._job)  # kill-on-close reaps any straggler (no-op off Windows)
        self._job = None

    def __enter__(self) -> LlamaServerSupervisor:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
