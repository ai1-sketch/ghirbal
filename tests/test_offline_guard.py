"""The offline guard must block every outbound path and allow loopback (INV-1)."""

from __future__ import annotations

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
