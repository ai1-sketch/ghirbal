"""Global test guard: no real outbound network, ever (INV-1 / R-CI-2).

Every test runs under this autouse fixture. Any attempt to connect, send, or
resolve a NON-loopback address raises, so a stray network call can never be
merged — including via ``connect_ex``, UDP ``sendto``, or a DNS lookup.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterator

import pytest

_ALLOWED_NAMES = frozenset({"localhost", "ip6-localhost", ""})


def _is_loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    if not isinstance(host, str):
        return False
    if host in _ALLOWED_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_of(address: object) -> object:
    return address[0] if isinstance(address, tuple) and address else address


def _blocked(where: str, address: object) -> RuntimeError:
    return RuntimeError(f"outbound network blocked (INV-1): {where} -> {address!r}")


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_sendto = socket.socket.sendto
    real_getaddrinfo = socket.getaddrinfo

    def guarded_connect(self: socket.socket, address: object) -> None:
        if not _is_loopback(_host_of(address)):
            raise _blocked("connect", address)
        real_connect(self, address)  # type: ignore[arg-type]

    def guarded_connect_ex(self: socket.socket, address: object) -> int:
        if not _is_loopback(_host_of(address)):
            raise _blocked("connect_ex", address)
        return real_connect_ex(self, address)  # type: ignore[arg-type]

    def guarded_sendto(self: socket.socket, *args: object) -> int:
        if not _is_loopback(_host_of(args[-1] if args else None)):
            raise _blocked("sendto", args[-1] if args else None)
        return real_sendto(self, *args)  # type: ignore[arg-type]

    def guarded_getaddrinfo(host: object, *args: object, **kwargs: object) -> object:
        if not _is_loopback(host):
            raise _blocked("getaddrinfo", host)
        return real_getaddrinfo(host, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", guarded_sendto)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    yield
