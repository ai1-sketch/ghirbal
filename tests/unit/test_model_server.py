"""The model supervisor's child-process lifecycle (R-RUN-2, ADR-0021).

The device parse and the CPU/GPU choice live in test_launch_plan.py; the loopback opener and the
port-freeness proof in test_model_port_guard.py — each beside the module it covers.
"""

from __future__ import annotations

import hashlib
import http.server
import io
import socket
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from ghirbal.bootstrap import _winjob
from ghirbal.bootstrap.launch_plan import LaunchPlan
from ghirbal.bootstrap.model_server import (
    LlamaServerSupervisor,
    _open_child_pipe,
    sha256_file,
)


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    # Streams in chunks — the model provenance (INV-6) depends on this being the real file digest.
    blob = b"gemma weights " * 100_000
    f = tmp_path / "model.gguf"
    f.write_bytes(blob)
    assert sha256_file(f) == hashlib.sha256(blob).hexdigest()


# ---- start() guards + lifecycle I/O (R-RUN-2): stdout capture, gpu probe, job bind ----


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _supervisor(tmp_path: Path, port: int, *, expected_sha256: str = "") -> LlamaServerSupervisor:
    model = tmp_path / "model.gguf"
    model.write_bytes(b"gguf bytes")
    return LlamaServerSupervisor(
        model_path=model,
        llama_dir=tmp_path / "llama",
        host="127.0.0.1",
        port=port,
        context_size=32768,
        health_timeout=1.0,
        expected_sha256=expected_sha256,
    )


def test_start_refuses_a_foreign_server_already_on_the_port(tmp_path: Path) -> None:
    # A /health 200 from an UNKNOWN server must NOT be adopted as "ready" -- provenance would lie
    # (INV-6). start() refuses rather than stamp a SHA for a model it isn't actually serving.
    class _Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- base sig
            return  # silence the test server

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        sup = _supervisor(tmp_path, srv.server_address[1])
        with pytest.raises(RuntimeError, match="already answers"):
            sup.start()
    finally:
        srv.shutdown()


def test_start_refuses_a_foreign_server_still_loading_on_the_port(tmp_path: Path) -> None:
    # A foreign/stale server still LOADING answers /health with 503, not 200. The old 200-only
    # precheck let it through; we then spawned our child, it failed to bind, and only THEN errored.
    # ANY HTTP response means the port is taken, so refuse up front (INV-6, R-RUN-2).
    class _Loading(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(503)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- base sig
            return  # silence the test server

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Loading)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        sup = _supervisor(tmp_path, srv.server_address[1])
        with pytest.raises(RuntimeError, match="already answers"):
            sup.start()
    finally:
        srv.shutdown()


def test_start_refuses_a_sha256_mismatch(tmp_path: Path) -> None:
    # Tamper / wrong-file guard (INV-6): a configured SHA that mismatches the bytes is a hard stop,
    # before llama-server is ever launched. The hash is now taken LAST — immediately before the
    # spawn, so nothing can swap the file after we measured it — hence the exe has to exist here.
    exe = tmp_path / "llama" / "cpu" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    sup = _supervisor(tmp_path, _free_port(), expected_sha256="a" * 64)
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        sup.start()


def test_captured_output_ring_is_bounded_and_surfaced(tmp_path: Path) -> None:
    # R-RUN-2: the child output is captured (not DEVNULL'd) into a bounded ring, shown on fail.
    sup = _supervisor(tmp_path, _free_port())
    sup._drain(io.StringIO("".join(f"line {i}\n" for i in range(1000))))
    assert len(sup._output) == 40  # maxlen bound holds
    tail = sup._recent_output()
    assert "line 999" in tail and "line 0\n" not in tail  # most-recent lines, oldest evicted


def test_early_exit_surfaces_the_captured_output(tmp_path: Path) -> None:
    # A dead child is diagnosable, not silent: the failure carries the captured tail.
    sup = _supervisor(tmp_path, _free_port())
    sup._output.append("error: failed to load model: unknown architecture")
    sup._proc = types.SimpleNamespace(poll=lambda: 1, returncode=1)  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="unknown architecture"):
        sup._await_health()


def test_is_alive_tracks_the_child_process_lifecycle(tmp_path: Path) -> None:
    # The primitive a /health route or monitor uses to DETECT a mid-run death (F008/F070): False
    # before start (no child), True while it runs, False once it has exited — without a real child.
    sup = _supervisor(tmp_path, _free_port())
    assert sup.is_alive() is False  # never started -> no process to be alive
    sup._proc = types.SimpleNamespace(poll=lambda: None)  # type: ignore[assignment]
    assert sup.is_alive() is True  # poll() is None -> still running
    sup._proc = types.SimpleNamespace(poll=lambda: 0)  # type: ignore[assignment]
    assert sup.is_alive() is False  # poll() returned an exit code -> dead


def test_winjob_is_a_noop_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert _winjob.is_supported() is False
    assert _winjob.bind_kill_on_exit(1234) is None  # no truthy handle when unsupported


def test_winjob_returns_none_when_the_job_cannot_be_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The core of the finding: a failed Win32 bind must NOT return a truthy handle that lies the
    # child is reaped on exit (R-RUN-2). Simulate CreateJobObjectW failing.
    monkeypatch.setattr(sys, "platform", "win32")
    fake_k32 = types.SimpleNamespace(CreateJobObjectW=lambda *_a: 0)
    monkeypatch.setattr(
        _winjob.ctypes, "windll", types.SimpleNamespace(kernel32=fake_k32), raising=False
    )
    assert _winjob.bind_kill_on_exit(1234) is None


def test_child_pipe_survives_utf8_and_a_flood_without_deadlock(tmp_path: Path) -> None:
    # THE regression guard for the strict-decode deadlock: llama.cpp writes UTF-8 (Arabic kasra,
    # curly quotes, hyphens). Under text=True's cp1252/strict default on Windows the drain
    # thread dies on the first such byte, the child blocks on a full pipe, and start() would
    # hang to the 180s timeout. _open_child_pipe pins utf-8/replace; drive a real child of that
    # exact shape and assert no hang + the line is captured (decoded, not lost).
    code = (
        "import sys; "
        "s = chr(0x0650) + chr(0x201d) + chr(0x2010) + ' general.name model' + chr(10); "
        "sys.stdout.buffer.write(s.encode('utf-8')); "
        "sys.stdout.buffer.write(b'x' * 200000); "
        "sys.stdout.flush()"
    )
    proc = _open_child_pipe([sys.executable, "-c", code])
    sup = _supervisor(tmp_path, _free_port())
    reader = threading.Thread(target=sup._drain, args=(proc.stdout,), daemon=True)
    reader.start()
    assert proc.wait(timeout=15) == 0  # MUST NOT hang -- the deadlock lived here
    reader.join(timeout=5)
    assert any("general.name" in line for line in sup._output)  # captured, decoded, not mojibake


def test_winjob_returns_none_and_closes_the_job_when_assign_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The core of the finding: CreateJobObject succeeds but AssignProcessToJobObject FAILS -> bind
    # must return None (never a truthy handle lying the child is reaped) AND close the job.
    monkeypatch.setattr(sys, "platform", "win32")
    closed: list[int] = []
    fake = types.SimpleNamespace(
        CreateJobObjectW=lambda *a: 0xABC,
        SetInformationJobObject=lambda *a: 1,
        OpenProcess=lambda *a: 0xDEF,
        AssignProcessToJobObject=lambda *a: 0,  # the bind step FAILS
        CloseHandle=closed.append,
    )
    monkeypatch.setattr(
        _winjob.ctypes, "windll", types.SimpleNamespace(kernel32=fake), raising=False
    )
    assert _winjob.bind_kill_on_exit(1234) is None
    assert 0xABC in closed  # the job handle was closed -> no leak


def test_cpu_policy_touches_no_gpu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # GHIRBAL_GPU_POLICY=cpu is the documented escape hatch for a machine whose Vulkan driver
    # misbehaves — and it still spawned `llama-server --list-devices` (1.1 s measured, a 30 s
    # ceiling), loading the very driver it was set to avoid: select_plan short-circuits on its first
    # line, but the probe was an EAGERLY evaluated argument. "Do not USE a GPU" must mean "do not
    # TOUCH one".
    spawned: list[object] = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: spawned.append(a))
    exe = tmp_path / "llama" / "vulkan" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"gguf bytes")
    sup = LlamaServerSupervisor(
        model_path=model,
        llama_dir=tmp_path / "llama",
        host="127.0.0.1",
        port=_free_port(),
        gpu_policy="cpu",
        context_size=32768,
    )
    assert sup.plan() == LaunchPlan("cpu", 0, None)
    assert spawned == []


def test_a_wrong_llama_dir_names_the_variable_before_hashing_the_model(tmp_path: Path) -> None:
    # The cheap, NAMING checks now run first. The miss used to arrive only after a multi-GB hash
    # and a GPU probe, as a bare FileNotFoundError naming neither environment variable — the exact
    # failure the settings validator's own docstring claims to have eliminated (red-team).
    sup = _supervisor(tmp_path, _free_port())  # llama_dir exists nowhere
    with pytest.raises(FileNotFoundError, match="GHIRBAL_LLAMA_DIR"):
        sup.start()
    assert sup.model_sha256 == ""  # the multi-GB read never happened


def test_a_missing_model_file_names_its_variable_too(tmp_path: Path) -> None:
    exe = tmp_path / "llama" / "cpu" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    sup = LlamaServerSupervisor(
        model_path=tmp_path / "absent.gguf",
        llama_dir=tmp_path / "llama",
        host="127.0.0.1",
        port=_free_port(),
        gpu_policy="cpu",
        context_size=32768,
    )
    with pytest.raises(FileNotFoundError, match="GHIRBAL_MODEL_PATH"):
        sup.start()


def test_the_child_argv_removes_the_browser_reachable_surface(tmp_path: Path) -> None:
    # The child is a SECOND HTTP server on the recruiter's machine: llama.cpp enables its Web UI
    # and /slots (live slot state = the in-flight CV prompt) by DEFAULT, with permissive CORS and
    # no Host validation, while Ghirbal's own port demands a per-launch credential (R-SEC-1).
    sup = _supervisor(tmp_path, 18080)
    cmd = sup._launch_command(LaunchPlan("cpu", 0, None), tmp_path / "llama-server.exe")
    assert "--no-webui" in cmd and "--no-slots" in cmd
    assert cmd[cmd.index("--parallel") + 1] == "1"


def test_the_child_argv_carries_a_per_launch_credential(tmp_path: Path) -> None:
    # Removing the Web UI and /slots was only half the fix, MEASURED against the pinned build WITH
    # both flags: POST /completion from `Origin: https://evil.example.com` still answered 200 with
    # the Origin echoed back, so a background browser tab could hold the single --parallel 1 slot
    # until every inference hit its wall and the batch tripped to MODEL_UNAVAILABLE (R173/R210).
    # CORS never blocks the request, only the reader — so the child needs a credential (R-SEC-1).
    sup = _supervisor(tmp_path, 18080)
    cmd = sup._launch_command(LaunchPlan("cpu", 0, None), tmp_path / "llama-server.exe")
    assert cmd[cmd.index("--api-key") + 1] == sup.api_key
    assert len(sup.api_key) >= 32  # 256 bits — not guessable by a page on localhost
    assert not sup.api_key.startswith("-")  # never a value an arg parser could read as a flag
    # PER LAUNCH: a second supervisor must not inherit a token that may have leaked from the first.
    assert _supervisor(tmp_path, 18080).api_key != sup.api_key


def test_the_llama_build_is_a_measurement_with_a_lifetime(tmp_path: Path) -> None:
    # It used to be Path(GHIRBAL_LLAMA_DIR).name, so C:/evil/b99999999 minted an arbitrary build
    # number that rode beside model_trust=verified (red-team, PROVEN). It is now measured from the
    # binary at start() — so before a start, and after a stop, there is NOTHING to claim (INV-6).
    sup = _supervisor(tmp_path, _free_port())
    assert sup.llama_build == ""
    sup._build = "b10015"
    assert sup.llama_build == "b10015"
    sup.stop()
    assert sup.llama_build == ""  # no child -> no build to describe, like launch_plan


def test_launch_plan_is_exposed_for_provenance(tmp_path: Path) -> None:
    # INV-6: the compute backend is chosen per launch from live free VRAM, so it must be readable
    # by the composition root, not only visible in a log line.
    sup = _supervisor(tmp_path, _free_port())
    assert sup.launch_plan is None  # never started -> nothing to claim
    sup._launch_plan = LaunchPlan("vulkan", 99, 0)
    assert sup.launch_plan == LaunchPlan("vulkan", 99, 0)
    sup.stop()
    assert sup.launch_plan is None  # no child -> no runtime to describe
