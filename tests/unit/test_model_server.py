"""The model supervisor's child-process lifecycle and the runtime facts it MEASURES (R-RUN-2,
ADR-0021, INV-6). The device parse and the CPU/GPU choice live in test_launch_plan.py; the loopback
opener and the port-freeness proof in test_model_port_guard.py — each beside its module."""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import io
import socket
import subprocess
import sys
import threading
import types
from collections.abc import Iterator
from pathlib import Path

import pytest

from ghirbal.bootstrap import _winjob, _winnet, model_server
from ghirbal.bootstrap.composition import _sha_trust
from ghirbal.bootstrap.launch_plan import LaunchPlan
from ghirbal.bootstrap.model_server import (
    LlamaServerSupervisor,
    _open_child_pipe,
    sha256_file,
)
from ghirbal.bootstrap.runtime_facts import PortOwnership
from ghirbal.domain.value_objects import ProvenanceTrust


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


def _supervisor(
    tmp_path: Path,
    port: int,
    *,
    expected_sha256: str = "",
    gpu_policy: str = "auto",
    with_exe: bool = False,  # with_exe -> start() gets past the cheap naming checks to the spawn
) -> LlamaServerSupervisor:
    model = tmp_path / "model.gguf"
    model.write_bytes(b"gguf bytes")
    if with_exe:
        exe = tmp_path / "llama" / "cpu" / "llama-server.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"")
    return LlamaServerSupervisor(
        model_path=model,
        llama_dir=tmp_path / "llama",
        host="127.0.0.1",
        port=port,
        gpu_policy=gpu_policy,
        context_size=32768,
        health_timeout=1.0,
        expected_sha256=expected_sha256,
    )


@contextlib.contextmanager
def _foreign_server(status: int) -> Iterator[int]:
    """A stranger holding a loopback port and answering /health — yields the port it bound."""

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(status)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- base sig
            return  # silence the test server

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield int(srv.server_address[1])
    finally:
        srv.shutdown()


@pytest.mark.parametrize("status", [200, 503])
def test_start_refuses_a_foreign_server_already_on_the_port(tmp_path: Path, status: int) -> None:
    # A /health response from an UNKNOWN server must NOT be adopted as "ready" -- provenance would
    # lie (INV-6). 503 is the same refusal: a stale server still LOADING answers 503, and the old
    # 200-only precheck let it through — our child then failed to bind, and only THEN did it error.
    with _foreign_server(status) as port:
        sup = _supervisor(tmp_path, port)
        with pytest.raises(RuntimeError, match="already answers"):
            sup.start()


def test_start_refuses_a_sha256_mismatch(tmp_path: Path) -> None:
    # Tamper / wrong-file guard (INV-6): a configured SHA that mismatches the bytes is a hard stop,
    # before llama-server is launched. The hash is taken LAST — immediately before the spawn, so
    # nothing can swap the file after we measured it — hence the exe has to exist here.
    sup = _supervisor(tmp_path, _free_port(), expected_sha256="a" * 64, with_exe=True)
    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        sup.start()


def test_captured_output_ring_is_bounded_and_surfaced(tmp_path: Path) -> None:
    # R-RUN-2: the child output is captured (not DEVNULL'd) into a bounded ring, shown on fail.
    sup = _supervisor(tmp_path, _free_port())
    sup._drain(io.StringIO("".join(f"line {i}\n" for i in range(1000))))
    assert len(sup._output) == 40  # maxlen bound holds
    tail = sup._recent_output()
    assert "line 999" in tail and "line 0\n" not in tail  # most-recent lines, oldest evicted


def _fake_child(pid: int = 4242, *, alive: bool = True) -> types.SimpleNamespace:
    reaped: list[str] = []
    return types.SimpleNamespace(
        poll=lambda: None if alive else 0,
        pid=pid,
        returncode=0 if alive else 1,
        stdout=None,
        terminate=lambda: reaped.append("terminate"),
        wait=lambda timeout: 0,
        reaped=reaped,
    )


def test_early_exit_surfaces_the_captured_output(tmp_path: Path) -> None:
    # A dead child is diagnosable, not silent: the failure carries the captured tail. is_alive() is
    # the single definition of "our child runs" — the primitive _port_ownership reads (F008/F070).
    sup = _supervisor(tmp_path, _free_port())
    assert sup.is_alive() is False  # never started -> no process to be alive
    sup._output.append("error: failed to load model: unknown architecture")
    sup._proc = _fake_child(alive=False)  # type: ignore[assignment]
    assert sup.is_alive() is False
    with pytest.raises(RuntimeError, match="unknown architecture"):
        sup._await_health()
    sup._proc = _fake_child()  # type: ignore[assignment]
    assert sup.is_alive() is True  # poll() is None -> still running


def test_ownership_is_re_derived_on_every_read_never_cached_from_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # THE C06 break: _confirm_our_child_serves ran ONCE inside start() and every later scorecard was
    # stamped VERIFIED from the backend's constructor state — while the child can die and any local
    # process can then bind the freed port. The proof has a LIFETIME; runtime_facts() re-measures.
    sup = _supervisor(tmp_path, 18080)
    sup._proc = _fake_child()  # type: ignore[assignment]
    sup._model_sha256 = "a" * 64  # as if start() had hashed the served bytes

    monkeypatch.setattr(_winnet, "listening_pids", lambda _port: frozenset({4242}))
    assert sup.runtime_facts().port_ownership is PortOwnership.PROVEN
    monkeypatch.setattr(_winnet, "listening_pids", lambda _port: frozenset({9999}))
    assert sup.runtime_facts().port_ownership is PortOwnership.FOREIGN  # the port was taken over
    monkeypatch.setattr(_winnet, "listening_pids", lambda _port: None)
    assert sup.runtime_facts().port_ownership is PortOwnership.UNPROVEN  # OS table unreadable
    sup._proc = _fake_child(alive=False)  # type: ignore[assignment]
    assert sup.runtime_facts().port_ownership is PortOwnership.CHILD_GONE
    # ...and each of those is what the composition root turns into a degraded attestation.
    assert _sha_trust(sup.runtime_facts(), "a" * 64) is ProvenanceTrust.ASSERTED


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
    sup = _supervisor(tmp_path, _free_port(), gpu_policy="cpu", with_exe=True)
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


def test_the_child_argv_closes_the_browser_reachable_surface(tmp_path: Path) -> None:
    # The child is a SECOND HTTP server on the recruiter's machine: llama.cpp enables its Web UI and
    # /slots (live slot state = the in-flight CV prompt) by DEFAULT. Removing those was only half —
    # MEASURED against the pinned build WITH both flags, `POST /completion` from
    # `Origin: https://evil.example.com` still answered 200 with the Origin echoed back, so a
    # background tab could hold the single --parallel 1 slot until every inference hit its wall and
    # the batch tripped to MODEL_UNAVAILABLE. CORS never blocks the REQUEST, only the reader — so
    # the child also needs a per-launch credential, like Ghirbal's own port (R-SEC-1, R173/R210).
    sup = _supervisor(tmp_path, 18080)
    cmd = sup._launch_command(LaunchPlan("cpu", 0, None), tmp_path / "llama-server.exe")
    assert "--no-webui" in cmd and "--no-slots" in cmd
    assert cmd[cmd.index("--parallel") + 1] == "1"
    assert cmd[cmd.index("--api-key") + 1] == sup.api_key
    assert len(sup.api_key) >= 32  # 256 bits — not guessable by a page on localhost
    assert not sup.api_key.startswith("-")  # never a value an arg parser could read as a flag
    # PER LAUNCH: a second supervisor must not inherit a token that may have leaked from the first.
    assert _supervisor(tmp_path, 18080).api_key != sup.api_key


def _raise(exc: BaseException) -> object:
    def _boom(*_a: object, **_k: object) -> None:
        raise exc

    return _boom


def test_start_re_probes_the_port_immediately_before_the_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first check runs BEFORE the GPU probe and the multi-GB hash — a MEASURED ~4 s window a
    # polling local process wins easily; only the second leaves a few syscalls inside it. Nothing
    # pinned it: deleting it as "redundant" left 138 tests green (mutation audit M2).
    probes: list[int] = []
    monkeypatch.setattr(model_server, "refuse_if_taken", lambda _url, port: probes.append(port))
    monkeypatch.setattr(model_server, "probe_build", lambda _exe: "b10015")
    monkeypatch.setattr(model_server, "_open_child_pipe", _raise(OSError("spawn refused")))
    with pytest.raises(OSError):
        _supervisor(tmp_path, 18080, gpu_policy="cpu", with_exe=True).start()
    assert probes == [18080, 18080]  # once at the top, once immediately before the spawn


def test_start_stamps_the_facts_it_MEASURED_and_hands_them_to_composition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The measurements and their consumers were both pinned; the WIRE was not. Deleting
    # `self._build = probe_build(exe)` (M7) or `self._launch_plan = plan` (M8) left the suite green,
    # because the test below assigns both by hand. Nothing here touches a private attribute.
    child = _fake_child()
    monkeypatch.setattr(model_server, "refuse_if_taken", lambda _url, _port: None)
    monkeypatch.setattr(model_server, "probe_build", lambda _exe: "b10015")
    monkeypatch.setattr(model_server, "_open_child_pipe", lambda _cmd: child)
    monkeypatch.setattr(_winnet, "listening_pids", lambda _port: frozenset({child.pid}))
    monkeypatch.setattr(LlamaServerSupervisor, "_await_health", lambda _self: None)
    sup = _supervisor(tmp_path, 18080, gpu_policy="cpu", with_exe=True)

    facts = sup.start()

    assert facts.llama_build == "b10015"  # M7: measured from the binary start() chose
    assert facts.launch_plan == LaunchPlan("cpu", 0, None)  # M8: the plan the child was given
    assert facts.hashed and facts.model_sha256 == sha256_file(tmp_path / "model.gguf")
    assert facts.api_key == sup.api_key  # P25: the credential the child was launched with
    assert facts.port_ownership is PortOwnership.PROVEN


def test_start_never_orphans_the_child_it_spawned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every raise BETWEEN the spawn and _await_health leaked a live llama-server holding the model
    # port: the F140 fix covered only the two _await_health paths. REPRODUCED via the class's OWN
    # __enter__ (a failed __enter__ means __exit__ never runs) and via catch-and-retry, the pattern
    # this class says it defends. start() now owns what it spawns on every exit path.
    child = _fake_child()
    monkeypatch.setattr(model_server, "refuse_if_taken", lambda _url, _port: None)
    monkeypatch.setattr(model_server, "probe_build", lambda _exe: "b10015")
    monkeypatch.setattr(model_server, "_open_child_pipe", lambda _cmd: child)
    monkeypatch.setattr(threading, "Thread", _raise(RuntimeError("can't start new thread")))
    sup = _supervisor(tmp_path, 18080, gpu_policy="cpu", with_exe=True)

    with pytest.raises(RuntimeError, match="drain thread"):
        sup.start()

    assert child.reaped == ["terminate"]  # reaped, not left holding the port
    assert sup._proc is None
    sup._proc = _fake_child()  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="already owns"):
        sup.start()


def test_await_health_is_what_wires_the_ownership_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Replacing `self._confirm_our_child_serves()` inside _await_health with `pass` left the suite
    # green (mutation audit M3): every test caller was DIRECT, so the whole PROVEN squatter-adoption
    # defence could be unhooked with a green gate. Exercise it THROUGH the health wait instead.
    with _foreign_server(200) as port:
        sup = _supervisor(tmp_path, port)
        sup._proc = _fake_child()  # type: ignore[assignment]
        monkeypatch.setattr(_winnet, "listening_pids", lambda _p: frozenset({9999}))
        with pytest.raises(RuntimeError, match="foreign responder"):
            sup._await_health()


def test_an_unreadable_port_table_answers_unmeasured_never_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The fail-OPEN this branch exists to prevent: port_guard maps an empty set to PORT_FREE, so a
    # GetExtendedTcpTable failure answering frozenset() would let start() spawn onto a taken port.
    # Neither half runs on either CI leg — on win32 the real table always reads, and the off-Windows
    # assertion in test_model_port_guard sits inside `if sys.platform != "win32"`.
    monkeypatch.setattr(_winnet, "is_supported", lambda: True)  # force the win32 path on BOTH legs
    monkeypatch.setattr(_winnet, "_read_table", lambda _family: None)
    assert _winnet.listening_pids(18080) is None  # NOT frozenset() — "unmeasured", not "nobody"
    monkeypatch.setattr(_winnet, "is_supported", lambda: False)
    assert _winnet.listening_pids(18080) is None  # ...and the off-Windows early return, pinned too


def test_the_measured_runtime_facts_have_a_LIFETIME(tmp_path: Path) -> None:
    # The build used to be Path(GHIRBAL_LLAMA_DIR).name, so C:/evil/b99999999 minted an arbitrary
    # number riding beside model_trust=verified (red-team, PROVEN); the plan is chosen per launch
    # from live VRAM. Both are measured at start(), so before a start and after a stop NEITHER can
    # claim anything (INV-6). That start() POPULATES them is pinned above, with no assignment.
    sup = _supervisor(tmp_path, _free_port())
    assert sup.llama_build == "" and sup.launch_plan is None
    sup._build, sup._launch_plan = "b10015", LaunchPlan("vulkan", 99, 0)
    assert sup.llama_build == "b10015"
    assert sup.launch_plan == LaunchPlan("vulkan", 99, 0)
    sup.stop()
    assert sup.llama_build == "" and sup.launch_plan is None  # no child -> nothing to describe
