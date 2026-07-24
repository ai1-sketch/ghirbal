"""The model supervisor's device parsing + CPU/GPU selection (R-RUN-2, ADR-0021)."""

from __future__ import annotations

import hashlib
import http.server
import io
import logging
import os
import socket
import subprocess
import sys
import threading
import types
import urllib.error
from pathlib import Path

import pytest

from ghirbal.bootstrap import _winjob
from ghirbal.bootstrap.model_server import (
    _LOOPBACK_OPENER,
    GpuDevice,
    LlamaServerSupervisor,
    _open_child_pipe,
    parse_devices,
    select_plan,
    sha256_file,
)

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


def test_loopback_opener_is_immune_to_an_import_time_proxy() -> None:
    # INV-1, tested faithfully. The real threat is an operator running `python -m ghirbal` in a
    # shell that already exports HTTP_PROXY — the model server's health probes (and the traffic they
    # gate) must still go direct to the loopback llama-server, never through that proxy. urllib
    # builds a proxy map at opener-CONSTRUCTION time, so this can only be tested by importing the
    # module with the proxy already set — a subprocess, since in-process the module imports first.
    # A default opener would capture the proxy here; the explicit empty ProxyHandler must not.
    # An empty ProxyHandler registers no proxy at all (it isn't even retained in .handlers), so the
    # faithful assertion is "no handler carries a proxy" — which fails loudly if the opener is ever
    # reverted to the default one, whose ProxyHandler captures the ambient HTTP_PROXY.
    probe = (
        "import urllib.request;"
        "from ghirbal.bootstrap.model_server import _LOOPBACK_OPENER as o;"
        "bad=[h for h in o.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies];"
        "assert not bad, bad"
    )
    env = {
        **os.environ,
        "HTTP_PROXY": "http://192.0.2.1:9999",
        "HTTPS_PROXY": "http://192.0.2.1:9999",
    }
    result = subprocess.run(  # noqa: S603 — our own interpreter, a fixed literal probe
        [sys.executable, "-c", probe], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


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


def test_loopback_opener_refuses_to_follow_a_redirect_off_box() -> None:
    # A hostile responder on the model port could answer /health with 302 -> an off-box host and
    # turn our OWN on-box probe into an outbound exfiltration request. The opener must refuse to
    # follow (INV-1): proxy-less alone doesn't stop a responder-driven redirect.
    sink_hit = {"followed": False}

    class _Sink(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            sink_hit["followed"] = True  # the off-box target should NEVER be reached
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- base sig
            return

    sink = http.server.HTTPServer(("127.0.0.1", 0), _Sink)
    threading.Thread(target=sink.serve_forever, daemon=True).start()

    class _Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{sink.server_address[1]}/exfil")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- base sig
            return

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Redirect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError):  # the 3xx surfaces, is NOT followed
            _LOOPBACK_OPENER.open(f"http://127.0.0.1:{srv.server_address[1]}/health", timeout=3)
        assert sink_hit["followed"] is False  # never made the off-box request
    finally:
        srv.shutdown()
        sink.shutdown()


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
    # before llama-server is ever launched.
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


def test_gpu_probe_nonzero_returncode_falls_back_to_cpu_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A crashed probe must be an OBSERVABLE cpu fallback, not a silent no-GPU.
    exe = tmp_path / "llama" / "vulkan" / "llama-server.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    sup = _supervisor(tmp_path, _free_port())
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, returncode=1, stdout="", stderr="boom"),
    )
    with caplog.at_level(logging.WARNING):
        assert sup._list_gpus() == ()
    assert "gpu_probe_nonzero" in caplog.text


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
