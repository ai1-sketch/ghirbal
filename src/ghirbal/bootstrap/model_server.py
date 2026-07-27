"""Supervise a local ``llama-server`` child so the app owns the model lifecycle, not the operator
(R-RUN-2), and MEASURE what it is serving (INV-6). CPU-first by default; automatically offloads to a
GPU when one with enough free VRAM is present (via the Vulkan build, which covers NVIDIA / AMD /
Intel), and falls back to CPU otherwise.

Loopback only (INV-1). On Windows the child is placed in a Job object with kill-on-close, so it can
never be orphaned if the app exits or crashes. A dead server is not a hang: the backend's next call
fails closed to a review state (INV-4), and the supervisor can be restarted.

One job each: the device choice is ``launch_plan.py``, the child's argv is ``child_argv.py``, the
port question is ``port_guard.py``, and the measured facts it hands the composition root are
``runtime_facts.py``. This module is the child-process lifecycle around them.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import logging
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import IO

from ghirbal.bootstrap import _winjob, _winnet
from ghirbal.bootstrap.child_argv import launch_command
from ghirbal.bootstrap.launch_plan import LaunchPlan, probe_build, probe_devices, select_plan
from ghirbal.bootstrap.port_guard import LOOPBACK_OPENER, refuse_if_taken
from ghirbal.bootstrap.runtime_facts import PortOwnership, RuntimeFacts
from ghirbal.domain.value_objects import ZERO_SHA256

logger = logging.getLogger(__name__)

_HTTP_OK = 200
# A bounded ring of the child's most recent output. R-RUN-2 wants failures diagnosable, not sent to
# DEVNULL; read ONLY on a startup failure, before any CV is sent, so it carries llama.cpp's load log
# (device/layers/port), never prompt content (R-PII-1).
_CAPTURE_LINES = 40  # lines kept AND surfaced in a failure message
_MAX_LINE_LEN = 4096  # cap a captured line so a no-newline flood can't grow a slot unbounded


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
    on an Arabic kasra — killing the drain thread and deadlocking the child on a full pipe
    (ADR-0026, on our own data). ``errors="replace"`` keeps a stray byte harmless."""
    return subprocess.Popen(  # noqa: S603 — caller passes our own build path + fixed args, no shell
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )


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
        # this a genuine model false-mismatches and is refused (red-team). Covers direct callers.
        self._expected_sha256 = expected_sha256.strip().lower()
        self._model_sha256 = ""  # computed at start(), tied to the bytes actually served (INV-6)
        self._build = ""  # measured at start() from the binary we launch (never a directory NAME)
        # A per-launch bearer credential for the child (see child_argv). Minted once per
        # supervisor, so a restart cannot reuse a token leaked from an earlier run. token_HEX, not
        # token_urlsafe: same 256 bits, but the base64url alphabet includes "-", so ~1.6% of
        # launches would hand the arg parser a value that LOOKS like a flag — this build accepts
        # that (measured), but a hex token need not depend on it staying true, and costs nothing.
        self._api_key = secrets.token_hex(32)
        self._launch_plan: LaunchPlan | None = None  # the compute plan the child actually got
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

    @property
    def llama_build(self) -> str:
        """The llama.cpp build the RUNNING child reported (``b10015``), or "" before start().

        Measured from the binary via ``--version``, not read off ``GHIRBAL_LLAMA_DIR``'s name: a
        path segment is an operator ASSERTION and was minting arbitrary build numbers beside
        ``model_trust=verified`` (red-team). "" -> composition stamps unknown (INV-4, INV-6).
        """
        return self._build

    @property
    def api_key(self) -> str:
        """The per-launch bearer token the child requires on every non-``/health`` request.

        The inference client must send it as ``Authorization: Bearer``; ``/health`` is exempt in
        llama.cpp (MEASURED), so this supervisor's own probes need no header.
        """
        return self._api_key

    @property
    def launch_plan(self) -> LaunchPlan | None:
        """The compute plan the RUNNING child was launched with, or None before start().

        Chosen per launch from live free VRAM, so the SAME machine, model and rubric can score CV
        #1 on Vulkan and CV #2 on CPU because a browser held VRAM in between. GPU and CPU ggml
        kernels reduce in different orders, so that can move a greedy verdict — an INV-6 fact
        ("compare/rank only across matching provenance"), not just a log line."""
        return self._launch_plan

    def _server_exe(self, backend: str) -> Path:
        return self._llama_dir / backend / "llama-server.exe"

    def plan(self) -> LaunchPlan:
        # Lazy on purpose: select_plan returns CPU on its first line for policy="cpu", but a
        # positional argument is evaluated EAGERLY — so the opt-out still spawned the Vulkan build
        # (1.1 s measured) and loaded the very driver GHIRBAL_GPU_POLICY=cpu is set to avoid.
        devices = () if self._gpu_policy == "cpu" else probe_devices(self._server_exe("vulkan"))
        return select_plan(
            devices,
            policy=self._gpu_policy,
            device_filter=self._gpu_device,
            min_free_mib=self._min_gpu_free_mib,
        )

    def _launch_command(self, plan: LaunchPlan, exe: Path) -> list[str]:
        return launch_command(
            exe=exe,
            model_path=self._model_path,
            host=self._host,
            port=self._port,
            context_size=self._context_size,
            api_key=self._api_key,
            plan=plan,
        )  # the argv itself, with its security rationale, lives in child_argv.py (one job each)

    def runtime_facts(self) -> RuntimeFacts:
        """Everything this supervisor MEASURED, re-derived at the moment of the call (INV-6).

        The ONE seam composition reads. Port ownership is deliberately NOT cached from start(): the
        child can die (OOM, a driver fault, an operator kill) and any local process can then bind
        the freed model port, so a fact proven once is not a fact that stays true. Re-deriving lets
        ``_sha_trust`` degrade instead of every later scorecard inheriting a constructor's optimism.
        """
        return RuntimeFacts(
            hashed=bool(self._model_sha256),
            model_sha256=self._model_sha256,
            llama_build=self._build,
            launch_plan=self._launch_plan,
            api_key=self._api_key,
            port_ownership=self._port_ownership(),
        )

    def _port_ownership(self) -> PortOwnership:
        """Who holds the model port RIGHT NOW — ONE measurement, read by both consumers.

        The start-up refusal and the provenance seam ask the same question in one place: two guards
        over one observable is how they drift apart. ``/health 200`` proves only that SOMETHING
        answers; the OS listener table proves WHO (``_winnet.listening_pids``, which answers None —
        unmeasured, never "nobody" — off Windows or on an API failure).
        """
        proc = self._proc
        if proc is None or not self.is_alive():
            return PortOwnership.CHILD_GONE
        owners = _winnet.listening_pids(self._port)
        if owners is None:
            return PortOwnership.UNPROVEN
        return PortOwnership.PROVEN if owners == frozenset({proc.pid}) else PortOwnership.FOREIGN

    def start(self) -> RuntimeFacts:
        if self._proc is not None:
            # `self._proc` is the ONLY handle stop() has, so a second start() overwrites it and
            # makes the first child unreachable — forever, holding the model port. Catch-and-retry,
            # the shape this class says it defends, is exactly what does it (R-RUN-2, red-team).
            raise RuntimeError(
                "this supervisor already owns a llama-server child; call stop() before start()"
            )
        refuse_if_taken(self.base_url, self._port)
        # Cheap, variable-NAMING checks first: both used to be diagnosed only after a GPU probe and
        # a multi-GB hash, as a bare stdlib error naming neither variable (red-team).
        plan = self.plan()
        exe = self._server_exe(plan.backend)
        if not exe.exists():
            raise FileNotFoundError(
                f"llama-server not found: {exe} — set GHIRBAL_LLAMA_DIR to the directory holding "
                f"the cpu/ and vulkan/ builds"
            )
        if not self._model_path.is_file():
            raise FileNotFoundError(
                f"model file not found: {self._model_path} — check GHIRBAL_MODEL_PATH"
            )
        # Which build will serve is a provenance fact (INV-6): MEASURE it from that binary
        # (~140 ms), never off the operator-controlled GHIRBAL_LLAMA_DIR directory name.
        self._build = probe_build(exe)
        # Provenance tied to the real bytes (INV-6): hash the file we're about to serve; a
        # configured-SHA mismatch is a hard stop (tamper/wrong-file). Measured LAST so only the
        # spawn sits between the hash and the process that mmaps those bytes.
        self._model_sha256 = sha256_file(self._model_path)
        if (
            self._expected_sha256 not in ("", ZERO_SHA256)
            and self._expected_sha256 != self._model_sha256
        ):
            raise RuntimeError(
                f"model SHA-256 mismatch: file {self._model_sha256[:12]} != "
                f"configured {self._expected_sha256[:12]}"
            )
        cmd = self._launch_command(plan, exe)
        # Re-probe immediately before the spawn: the first check ran before the GPU probe and the
        # multi-GB hash — a MEASURED ~4 s window a polling local process wins easily. This one
        # leaves only a few syscalls inside it.
        refuse_if_taken(self.base_url, self._port)
        # PII-safe: backend/device/port only, never model content (R-PII-1).
        logger.info(
            "event=model_server_start backend=%s n_gpu_layers=%s main_gpu=%s port=%s",
            plan.backend,
            plan.n_gpu_layers,
            plan.main_gpu,
            self._port,
        )
        self._launch_plan = plan  # stamped as provenance: CPU vs GPU kernels can move a verdict
        # R-RUN-2: capture the child's output into a bounded ring instead of DEVNULL, so a failed
        # start is diagnosable. A daemon thread drains the pipe (the child never blocks on a full OS
        # buffer); the ring is surfaced only if start() fails.
        self._output.clear()
        self._proc = _open_child_pipe(cmd)
        # From the spawn onward, start() OWNS a live child on EVERY exit path. The F140 fix covered
        # only the two _await_health failures, so an OS thread refusal, a Job-API error or a raising
        # log sink in between left a live llama-server holding the model port with nothing able to
        # reap it (red-team, REPRODUCED via __enter__ and via catch-and-retry). BaseException, not
        # Exception: a Ctrl+C during a slow load is when an orphan is least welcome. stop() is
        # idempotent, so the inner stop() calls that already exist stay harmless.
        try:
            self._start_drain(self._proc.stdout)
            job = _winjob.bind_kill_on_exit(self._proc.pid)  # can't orphan the child (R-RUN-2)
            if job is None and _winjob.is_supported():
                # Binding failed on Windows: the child survives a CRASH (stop() still reaps it on a
                # clean exit), so the crash guarantee is gone -> surface it.
                logger.warning("event=job_bind_unavailable port=%s", self._port)
            self._job = job
            self._await_health()
        except BaseException:
            self.stop()
            raise
        return self.runtime_facts()

    def _start_drain(self, stream: IO[str] | None) -> None:
        """Spawn the pipe-drain thread, failing CLOSED if the OS refuses one.

        Sibling batch_runner.py guards the identical ``Thread(...).start()`` against RuntimeError;
        this one did not. Unguarded, a refused thread left a live child whose stdout pipe fills and
        blocks it — the exact deadlock ``_open_child_pipe``'s docstring says it exists to prevent.
        """
        try:
            threading.Thread(target=self._drain, args=(stream,), daemon=True).start()
        except RuntimeError as exc:
            raise RuntimeError(
                "could not start the llama-server output drain thread (the OS refused a thread); "
                "refusing to run a child whose output pipe nobody reads"
            ) from exc

    def _drain(self, stream: IO[str] | None) -> None:
        """Move the child lines into the bounded ring, draining the pipe so it can never block."""
        if stream is None:
            return
        for line in stream:
            self._output.append(line.rstrip("\n")[:_MAX_LINE_LEN])

    def _recent_output(self) -> str:
        """Captured startup output for a failure message (load log, never CV content — R-PII-1)."""
        lines = list(self._output)  # a single GIL-held copy: cannot tear against the drain thread
        return "  " + "\n  ".join(lines) if lines else "(no output captured)"

    def _confirm_our_child_serves(self) -> None:
        """A /health 200 proves only that SOMETHING answers the port. Prove it is OUR child.

        VERIFIED provenance must derive from the process we spawned and the bytes we hashed. A local
        squatter holding the port answers the very first probe — before our child has even failed to
        bind — and everything downstream then describes the impostor (red-team, PROVEN). So ask the
        OS who owns the listening socket. CEILING: that table is Windows-only — see below.
        """
        ownership = self._port_ownership()
        if ownership is PortOwnership.PROVEN:
            return
        if ownership is PortOwnership.UNPROVEN:
            # NOT a silent pass and NOT a start-up refusal: the OS table is simply unreadable here
            # (off Windows, iphlpapi failing), and refusing would make the product unrunnable on
            # those machines. The honest consequence is carried FORWARD instead — runtime_facts()
            # reports UNPROVEN and composition degrades the model hash to ASSERTED, so no scorecard
            # from this run claims an attestation nobody made (INV-4, INV-6).
            logger.warning("event=model_port_owner_unproven port=%s", self._port)
            return
        self.stop()
        if ownership is PortOwnership.CHILD_GONE:
            raise RuntimeError(
                f"/health answered on port {self._port} but our llama-server is not running — "
                f"another process holds the port; refusing to adopt it (INV-6)"
            )
        raise RuntimeError(
            f"port {self._port} is not owned solely by our llama-server; "
            f"refusing to adopt a foreign responder (INV-6)"
        )

    def _await_health(self) -> None:
        deadline = time.monotonic() + self._health_timeout
        url = self.base_url + "/health"
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                code = self._proc.returncode
                # Release the Job handle + clear _proc, as the timeout path does, so a
                # caught-and-retried start() can't leak a handle per attempt (F140).
                self.stop()
                raise RuntimeError(
                    f"llama-server exited early (code {code}). Recent output:\n"
                    f"{self._recent_output()}"
                )
            with contextlib.suppress(OSError), LOOPBACK_OPENER.open(url, timeout=3) as resp:  # noqa: S310 — loopback, proxy-less (INV-1)
                if resp.status == _HTTP_OK:
                    self._confirm_our_child_serves()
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

        The single definition of "our child is running", read by ``_port_ownership`` — so process
        liveness is decided in one place and cannot drift from the ownership proof built on it. It
        USED to have no caller at all while its docstring claimed /health called it (red-team).

        HONEST STATUS, still true: nothing POLLS it. A mid-run death degrades the provenance of the
        next composed run and fails the next inference closed (INV-4), but is never recovered
        automatically — a restart needs a ``ModelRuntime`` port the app can hold, and the supervisor
        never leaves ``__main__``. This is PROCESS liveness, not SERVICE liveness: a wedged
        (accepting-but-never-answering) llama-server polls as alive.
        """
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(timeout=10)
        self._proc = None  # the daemon drain thread ends when the child's pipe closes
        self._launch_plan = None  # no child -> no runtime to describe, and no measured build
        self._build = ""  # either: a stale provenance is worse than an absent one (INV-4, INV-6)
        _winjob.release(self._job)  # kill-on-close reaps any straggler (no-op off Windows)
        self._job = None

    def __enter__(self) -> LlamaServerSupervisor:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
