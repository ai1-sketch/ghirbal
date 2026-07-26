"""The offline guard must block every outbound path and allow loopback (INV-1)."""

from __future__ import annotations

import _socket
import socket

import pytest


def test_tcp_connect_to_hostname_is_blocked() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with pytest.raises(RuntimeError, match="INV-1"):
        sock.connect(("example.com", 80))


def test_connect_ex_is_blocked() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with pytest.raises(RuntimeError, match="INV-1"):
        sock.connect_ex(("example.com", 80))


def test_udp_sendto_is_blocked() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with pytest.raises(RuntimeError, match="INV-1"):
        sock.sendto(b"x", ("93.184.216.34", 53))


def test_dns_resolution_is_blocked() -> None:
    with pytest.raises(RuntimeError, match="INV-1"):
        socket.getaddrinfo("example.com", 80)


def test_the_raw_c_socket_module_is_blocked_too() -> None:
    # Red-team (PROVEN): `socket.socket` is a SUBCLASS of `_socket.socket`, so guarding the subclass
    # left the base wide open — `_socket.socket(...).connect(...)` reached the real network stack
    # with every gate green. Both INV-1 guards fell to the same one-line import.
    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    with pytest.raises(RuntimeError, match="INV-1"):
        sock.connect(("example.com", 80))
    sock.close()


def test_the_raw_c_dns_resolver_is_blocked_too() -> None:
    # `socket.getaddrinfo` is a thin wrapper over `_socket.getaddrinfo`; patching only the wrapper
    # left the resolver reachable.
    with pytest.raises(RuntimeError, match="INV-1"):
        _socket.getaddrinfo("example.com", 80)


def test_loopback_is_not_blocked_by_guard() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.05)
    try:
        sock.connect(("127.0.0.1", 9))  # discard port; usually closed
    except RuntimeError:
        pytest.fail("loopback must not be blocked by the guard")
    except OSError:
        pass  # connection refused / timeout is fine — the guard allowed the attempt
    finally:
        sock.close()
