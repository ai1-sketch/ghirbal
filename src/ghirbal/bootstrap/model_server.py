"""Supervise a local ``llama-server`` child so the app owns the model lifecycle, not the operator
(R-RUN-2). CPU-first by default; automatically offloads to a GPU when one with enough free VRAM is
present (via the Vulkan build, which covers NVIDIA / AMD / Intel), and falls back to CPU otherwise.

Loopback only (INV-1). On Windows the child is placed in a Job object with kill-on-close, so it can
never be orphaned if the app exits or crashes. A dead server is not a hang: the backend's next call
fails closed to a review state (INV-4), and the supervisor can be restarted.

Which device to use and how much to offload lives in ``launch_plan.py`` (pure functions + one
probe); this class is the child-process lifecycle around them.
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
from ghirbal.bootstrap.launch_plan import LaunchPlan, probe_build, probe_devices, select_plan
from ghirbal.bootstrap.port_guard import LOOPBACK_OPENER, refuse_if_taken
from ghirbal.domain.value_objects import ZERO_SHA256

logger = logging.getLogger(__name__)

_HTTP_OK = 200
# A bounded ring of the child's most recent output. R-RUN-2 wants failures diagnosable, not sent to
# DEVNULL; the bound keeps memory flat and — read ONLY on a startup failure, before any CV is sent —
# it carries llama.cpp's load log (device/layers/port), never prompt content (R-PII-1).
_CAPTURE_LINES = 40  # lines kept AND surfaced in a failure message
_MAX_LINE_LEN = (
    4096  # cap each captured line so a rare no-newline flood can't grow a slot unbounded
)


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
        self._build = ""  # measured at start() from the binary we launch (never a directory NAME)
        # A per-launch bearer credential for the child (see _launch_command). Minted here, once per
        # supervisor, so a restart cannot reuse a token that leaked from an earlier run. token_HEX,
        # not token_urlsafe: same 256 bits, but the base64url alphabet includes "-", so ~1.6% of
        # launches would hand the arg parser a value that LOOKS like a flag. This build accepts it
        # (measured: `--api-key -dashLeading123 --list-devices` -> exit 0), but a hex token cannot
        # depend on that staying true across llama.cpp versions, and costs nothing.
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

        This is chosen per launch from live free VRAM, so the SAME machine, model and rubric can
        score CV #1 on Vulkan and CV #2 on CPU because a browser held VRAM in between. GPU and CPU
        ggml kernels reduce in different orders, so that can move a greedy verdict — which makes it
        an INV-6 fact ("compare/rank only across matching provenance"), not just a log line. It is
        an in-process fact like model_sha256, so env cannot forge it."""
        return self._launch_plan

    def _server_exe(self, backend: str) -> Path:
        return self._llama_dir / backend / "llama-server.exe"

    def plan(self) -> LaunchPlan:
        # Lazy on purpose: select_plan returns CPU on its first line for policy="cpu", but a
        # positional argument is evaluated EAGERLY — so the opt-out still spawned the Vulkan build
        # (1.1 s measured, a 30 s ceiling) and loaded the very driver an operator sets
        # GHIRBAL_GPU_POLICY=cpu to avoid. "Do not USE a GPU" must also mean "do not TOUCH one".
        devices = () if self._gpu_policy == "cpu" else probe_devices(self._server_exe("vulkan"))
        return select_plan(
            devices,
            policy=self._gpu_policy,
            device_filter=self._gpu_device,
            min_free_mib=self._min_gpu_free_mib,
        )

    def _launch_command(self, plan: LaunchPlan, exe: Path) -> list[str]:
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
            # The child is a SECOND HTTP server on the recruiter's machine, and llama.cpp enables a
            # browser Web UI and a /slots endpoint (live slot state = the in-flight CV prompt) BY
            # DEFAULT, with permissive CORS and no Host validation. Removing those two is NOT
            # enough, MEASURED against this pinned build WITH both flags: `POST /completion` with
            # `Origin: https://evil.example.com` still answered 200 (and echoed the Origin back in
            # Access-Control-Allow-Origin), as did /v1/chat/completions and /v1/models. CORS never
            # blocks the REQUEST, only the reader — so a background browser tab could still hold the
            # single --parallel 1 slot until every Ghirbal inference hit its wall and the batch
            # tripped to MODEL_UNAVAILABLE. So the child also gets a per-launch credential, the same
            # posture Ghirbal's own port already has (R-SEC-1); /health is exempt in llama.cpp, so
            # our probes still work unauthenticated. CEILING, stated plainly: the token rides on the
            # child's ARGV, so a local process that can read our command line can read it — this
            # closes the BROWSER path, which is the one a recruiter is actually exposed to. All
            # three flags verified in the pinned build's --help (b10015) — an unknown flag would
            # make llama-server exit at startup, which start() surfaces with its captured output.
            "--api-key",
            self._api_key,
            "--no-webui",
            "--no-slots",
        ]
        if plan.main_gpu is not None:
            cmd += ["--main-gpu", str(plan.main_gpu), "-sm", "none"]
        return cmd

    def start(self) -> None:
        refuse_if_taken(self.base_url, self._port)
        # Cheap, variable-NAMING checks first. Both used to be diagnosed only after a GPU probe and
        # a multi-GB hash, as a bare stdlib error naming neither environment variable (red-team).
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
        # Which build will serve is a provenance fact (INV-6), so MEASURE it from that binary
        # (~140 ms) instead of reading the operator-controlled directory name off GHIRBAL_LLAMA_DIR.
        self._build = probe_build(exe)
        # Provenance tied to the real bytes (INV-6): hash the file we're about to serve; if an
        # expected SHA is configured, a mismatch is a hard stop (tamper/wrong-file guard). Measured
        # LAST so only the spawn sits between the hash and the process that mmaps those bytes.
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
        # multi-GB hash — a MEASURED ~4 s window, not the "sub-millisecond" once documented here —
        # which a polling local process wins easily. This leaves only a few syscalls inside it.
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

    def _confirm_our_child_serves(self) -> None:
        """A /health 200 proves only that SOMETHING answers the port. Prove it is OUR child.

        VERIFIED provenance must derive from the process we spawned and the bytes we hashed. A
        local squatter that holds the port answers the very first probe — before our child has even
        failed to bind — and everything downstream (base_url, supervisor_hashed -> VERIFIED) then
        describes the impostor (red-team, PROVEN). So ask the OS who owns the listening socket.

        CEILING, stated honestly: the table is Windows-only. Where it cannot be read we require the
        child to be running and LOG that ownership was unproven — never a silent pass (INV-4).
        """
        proc = self._proc
        if proc is None or proc.poll() is not None:
            self.stop()
            raise RuntimeError(
                f"/health answered on port {self._port} but our llama-server is not running — "
                f"another process holds the port; refusing to adopt it (INV-6)"
            )
        owners = _winnet.listening_pids(self._port)
        if owners is None:
            logger.warning("event=model_port_owner_unproven port=%s", self._port)
            return
        if owners != frozenset({proc.pid}):
            self.stop()
            raise RuntimeError(
                f"port {self._port} is not owned solely by our llama-server "
                f"(owning pids: {len(owners)}); refusing to adopt a foreign responder (INV-6)"
            )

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

        HONEST STATUS (red-team): this has NO production caller today. The docstring here used to
        claim "the /health wave calls this and can restart via stop()+start()"; that wave shipped a
        route calling ``backend.health()`` — an HTTP probe of whatever answers the model port — and
        the supervisor object never leaves ``__main__``, so nothing in the running app can reach
        this. A mid-run model death is therefore discovered only by the next inference failing
        closed (INV-4), never recovered automatically. Wiring it needs a port the app can hold (a
        ``ModelRuntime``) and belongs to the HTTP layer, not here; until that exists this comment
        says what HEAD does, because a docstring naming a caller that does not exist is worse than
        no docstring. Note also that this is PROCESS liveness, not SERVICE liveness: a wedged
        (accepting-but-never-answering) llama-server still polls as alive.
        """
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(timeout=10)
        self._proc = None  # the daemon drain thread ends when the child's pipe closes
        self._launch_plan = None  # no child -> no runtime to describe (never a stale provenance)
        self._build = ""  # ...and no measured build either, for the same reason
        _winjob.release(self._job)  # kill-on-close reaps any straggler (no-op off Windows)
        self._job = None

    def __enter__(self) -> LlamaServerSupervisor:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
