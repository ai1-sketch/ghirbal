"""The model port must be PROVEN ours, never inferred from "something answered" (INV-6, R-RUN-2).

A local squatter that binds the model port first defeated BOTH start-time defences and had its
output stamped ProvenanceTrust.VERIFIED. These are the two proofs that replace the inference: a
port is free only on a genuine connection REFUSAL, and a /health 200 counts only when the OS says
the listening socket belongs to the child we spawned. Covers ``bootstrap/port_guard.py`` (the
measurement + the two refusals) and the ``_winnet`` table read underneath it.
"""

from __future__ import annotations

import ctypes
import http.server
import os
import socket
import struct
import subprocess
import sys
import threading
import types
import urllib.error
from pathlib import Path

import pytest

from ghirbal.bootstrap import _winnet, port_guard
from ghirbal.bootstrap.model_server import LlamaServerSupervisor


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _supervisor(tmp_path: Path, port: int) -> LlamaServerSupervisor:
    model = tmp_path / "model.gguf"
    model.write_bytes(b"gguf bytes")
    return LlamaServerSupervisor(
        model_path=model,
        llama_dir=tmp_path / "llama",
        host="127.0.0.1",
        port=port,
        context_size=32768,
        health_timeout=1.0,
    )


def _fake_child(*, alive: bool) -> types.SimpleNamespace:
    """A stand-in Popen: stop() terminates it, so the refusal paths must survive that call."""
    return types.SimpleNamespace(
        pid=4242,
        poll=lambda: None if alive else 1,
        returncode=None if alive else 1,
        terminate=lambda: None,
        wait=lambda timeout=None: 0,
    )


def _a_non_loopback_local_address() -> str:
    """One of THIS machine's own non-loopback IPv4 addresses, read off the OS listener table.

    Not DNS on purpose: the offline guard (INV-1) blocks resolving anything but loopback, and this
    needs a real interface address to bind. The table is a local OS fact, no network involved.
    """
    buffer = _winnet._read_table(_winnet._AF_INET)
    if buffer is None:
        return ""
    count = int(ctypes.cast(buffer, ctypes.POINTER(ctypes.c_uint32))[0])
    rows = ctypes.cast(
        ctypes.byref(buffer, ctypes.sizeof(ctypes.c_uint32)), ctypes.POINTER(_winnet._TcpRow4)
    )
    for index in range(count):
        raw = int(rows[index].dwLocalAddr)
        if raw != 0 and (raw & 0xFF) != 127:
            return ".".join(str((raw >> shift) & 0xFF) for shift in (0, 8, 16, 24))
    return ""


def test_only_a_loopback_or_wildcard_row_can_be_our_child() -> None:
    # The rule itself, on the MEASURED encodings: dwLocalAddr holds the address in network byte
    # order stored little-endian, so 127.0.0.1 reads 0x0100007F, 0.0.0.0 reads 0 and 192.168.0.183
    # reads 0xB700A8C0. Only the wildcard (which DOES conflict with our bind) and 127.0.0.0/8 may
    # count — the whole field used to be ignored, which is the false refusal below.
    row4 = _winnet._TcpRow4()
    for addr, expected in ((0x0100007F, True), (0x0000007F, True), (0, True), (0xB700A8C0, False)):
        row4.dwLocalAddr = addr
        assert _winnet._is_loopback_v4(row4) is expected
    row6 = _winnet._TcpRow6()
    v6_cases = ((bytes(16), True), (bytes(15) + b"\x01", True), (b"\x20" + bytes(15), False))
    for raw, expected in v6_cases:
        row6.ucLocalAddr = (ctypes.c_ubyte * 16)(*raw)
        assert _winnet._is_loopback_v6(row6) is expected


def _rst_squatter(port_holder: socket.socket) -> None:
    """Serve the port forever: RST the first connection, then answer 200 like a ready server."""
    served = 0
    while True:
        try:
            conn, _ = port_holder.accept()
        except OSError:
            return
        served += 1
        with conn:
            if served == 1:  # SO_LINGER(on, 0) -> a hard reset instead of a graceful close
                # Windows uses two shorts; POSIX exposes struct linger as two ints.
                linger_shape = "hh" if os.name == "nt" else "ii"
                reset_linger = struct.pack(linger_shape, 1, 0)
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, reset_linger)
            else:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")


def test_a_squatter_that_resets_the_probe_is_not_read_as_a_free_port(tmp_path: Path) -> None:
    # THE critical red-team break, reproduced: the squatter HOLDS the port (so our child can never
    # bind) but RSTs the probe. ConnectionResetError is an OSError, which the old handler counted as
    # "connection refused -> the port is free", so start() spawned a child that died, adopted the
    # impostor's /health 200, and stamped its output ProvenanceTrust.VERIFIED (INV-6 forgery).
    # Only a genuine REFUSAL proves the port is free; everything else fails closed (INV-4).
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(8)
    threading.Thread(target=_rst_squatter, args=(holder,), daemon=True).start()
    try:
        port = holder.getsockname()[1]
        expected_status = (
            port_guard.PORT_TAKEN if sys.platform == "win32" else port_guard.PORT_UNKNOWN
        )
        assert port_guard.port_status(f"http://127.0.0.1:{port}", port) == expected_status
        sup = _supervisor(tmp_path, port)
        # The explicit status probe consumed the one RST; the squatter answers this second probe.
        with pytest.raises(RuntimeError, match="already answers"):
            sup.start()
        assert sup.model_sha256 == ""  # refused BEFORE hashing -> nothing to stamp
    finally:
        holder.close()


def test_a_genuinely_free_port_is_still_free() -> None:
    # The other side of the fail-closed change: a connection REFUSAL must still read as free, or
    # every start would be refused and the guard would brick the product.
    port = _free_port()
    assert port_guard.port_status(f"http://127.0.0.1:{port}", port) == port_guard.PORT_FREE


def test_a_listener_on_another_interface_does_not_make_our_loopback_port_taken() -> None:
    """A row was matched by PORT NUMBER alone, ignoring the local address in the same struct.

    So any listener on the SAME port number but a NON-loopback address — this machine has four
    (WSL/Hyper-V vEthernets, the LAN address) — read as "the port is taken" while 127.0.0.1:<port>
    was provably bindable and answered nobody. Two hard failures on a machine where nothing is
    wrong: start() refused with a false message, and _confirm_our_child_serves() saw
    owners={ours, theirs}, called stop() and KILLED our own healthy child after a /health 200.
    """
    if sys.platform != "win32":
        pytest.skip("the OS port table is a Windows measurement")
    address = _a_non_loopback_local_address()
    if not address:
        pytest.skip("no non-loopback IPv4 listener on this machine to borrow an address from")
    port = _free_port()
    holder = socket.socket()
    holder.bind((address, port))
    holder.listen(1)
    try:
        assert _winnet.listening_pids(port) == frozenset()  # a different socket, not this port
        assert port_guard.port_status(f"http://127.0.0.1:{port}", port) == port_guard.PORT_FREE
        port_guard.refuse_if_taken(f"http://127.0.0.1:{port}", port)  # ...so start() won't refuse
        # ...and once WE hold the loopback bind, the foreign row still must not join the owners:
        # _confirm_our_child_serves compares against exactly {our pid} and stops the child on
        # anything else, so a stray row there kills a healthy server after a successful /health.
        ours = socket.socket()
        ours.bind(("127.0.0.1", port))
        ours.listen(1)
        try:
            assert _winnet.listening_pids(port) == frozenset({os.getpid()})
        finally:
            ours.close()
    finally:
        holder.close()


def test_an_unreadable_port_table_refuses_with_its_own_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On Windows a connect to a genuinely FREE loopback port TIMES OUT rather than being refused,
    # so with the OS table unreadable EVERY port reads inconclusive. Failing closed is right
    # (INV-4), but "stop it, or set a different GHIRBAL_MODEL_PORT" sends the operator to a remedy
    # that cannot work — the next port answers identically. Name the probe instead (red-team).
    def _timeout(*_args: object, **_kwargs: object) -> object:
        raise TimeoutError("timed out")

    monkeypatch.setattr(_winnet, "listening_pids", lambda _port: None)
    monkeypatch.setattr(port_guard.LOOPBACK_OPENER, "open", _timeout)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    assert port_guard.port_status(base, port) == port_guard.PORT_UNKNOWN
    with pytest.raises(RuntimeError, match="could not prove port"):
        port_guard.refuse_if_taken(base, port)


def test_listening_pids_measures_the_real_owner() -> None:
    # The measurement the VERIFIED claim now rests on. Windows-only; elsewhere it must answer None
    # ("unmeasured"), never an empty set that would read as "nobody is there".
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        owners = _winnet.listening_pids(holder.getsockname()[1])
    if sys.platform != "win32":
        assert owners is None
        return
    assert owners == frozenset({os.getpid()})
    assert _winnet.listening_pids(_free_port()) == frozenset()


def test_health_200_from_a_foreign_owner_is_refused_not_adopted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A /health 200 proves only that SOMETHING answers. With our child alive (poll() is None — the
    # exact 50 ms window the attacker won), the OS says a DIFFERENT pid owns the listening socket:
    # refuse, so base_url + supervisor_hashed can never describe an impostor (INV-6).
    sup = _supervisor(tmp_path, _free_port())
    sup._proc = _fake_child(alive=True)  # type: ignore[assignment]
    monkeypatch.setattr(_winnet, "listening_pids", lambda _port: frozenset({9999}))
    with pytest.raises(RuntimeError, match="foreign responder"):
        sup._confirm_our_child_serves()

    sup._proc = _fake_child(alive=True)  # type: ignore[assignment]
    monkeypatch.setattr(_winnet, "listening_pids", lambda _port: frozenset({4242}))
    sup._confirm_our_child_serves()  # our own child -> accepted, no exception


def test_health_200_while_our_child_is_dead_is_refused(tmp_path: Path) -> None:
    # The impostor's other shape: our child has already exited, so whoever answered is not ours.
    sup = _supervisor(tmp_path, _free_port())
    sup._proc = _fake_child(alive=False)  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="not running"):
        sup._confirm_our_child_serves()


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
        "from ghirbal.bootstrap.port_guard import LOOPBACK_OPENER as o;"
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
        url = f"http://127.0.0.1:{srv.server_address[1]}/health"
        with pytest.raises(urllib.error.HTTPError):  # the 3xx surfaces, is NOT followed
            port_guard.LOOPBACK_OPENER.open(url, timeout=3)
        assert sink_hit["followed"] is False  # never made the off-box request
    finally:
        srv.shutdown()
        sink.shutdown()
