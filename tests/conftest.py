"""Global test guards: no real outbound network (INV-1 / R-CI-2), and a hermetic environment.

Every test runs under these autouse fixtures. ``block_network`` makes any non-loopback connect /
send / DNS lookup raise, so a stray network call can never be merged. ``hermetic_env`` strips the
ambient ``GHIRBAL_*`` configuration so a test's result depends only on what the test itself sets,
never on the machine it runs on — the founder's own machine now carries a persisted config, and a
test that reads it silently would pass in CI and fail (or worse, falsely pass) on that machine.
"""

from __future__ import annotations

import _socket  # the C base module behind `socket` — guarded separately below (INV-1)
import ipaddress
import os
import socket
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

_ALLOWED_NAMES = frozenset({"localhost", "ip6-localhost", ""})

# The files whose tests legitimately read the real GHIRBAL_* environment — the opt-in integration
# evals (a running llama-server, the provisioned NLI model). Every OTHER test is stripped hermetic.
# Keyed on (parent-dir, filename) LOCATION, deliberately NOT on the pytest marker: a stray
# ``pytest.mark.entailment`` on a unit test must never hand it the founder's real config. The
# marker is only for pytest's own ``-m`` selection; the environment boundary is decided here, by
# where the test actually lives. contract/ holds many hermetic tests, so we name the one eval file
# in it, not the directory.
_EVAL_FILES = frozenset(
    {
        ("golden", "test_golden.py"),
        ("classifier_eval", "test_classifier_quality.py"),
        ("contract", "test_entailment_onnx.py"),
    }
)


def _is_eval_file(path: Path) -> bool:
    parts = path.parts
    return len(parts) >= 2 and (parts[-2], parts[-1]) in _EVAL_FILES


@pytest.fixture(autouse=True)
def hermetic_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Strip ambient ``GHIRBAL_*`` config so a test reads only defaults + what it sets itself.

    Without this, ``Settings()`` (pydantic-settings reads the process env) picks up whatever the
    developer has persisted — the founder's machine now carries a full config — so the same test
    behaves differently per machine. The opt-in evals are exempt: they read the real environment on
    purpose. (This strips ``GHIRBAL_*`` only; ``LOCALAPPDATA``/``XDG_DATA_HOME`` still influence a
    bare ``Settings().data_dir``, so tests needing a fixed dir pass ``data_dir=tmp_path``.)
    """
    if _is_eval_file(request.node.path):
        return
    for key in [k for k in os.environ if k.startswith("GHIRBAL_")]:
        monkeypatch.delenv(key, raising=False)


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


def _guarded_resolver(real: Callable[..., object]) -> Callable[..., object]:
    """A DNS guard bound to one specific real resolver (``socket``'s or ``_socket``'s)."""

    def guarded(host: object, *args: object, **kwargs: object) -> object:
        if not _is_loopback(host):
            raise _blocked("getaddrinfo", host)
        return real(host, *args, **kwargs)

    return guarded


def _guarded_raw_socket(
    on_connect: Callable[..., None],
    on_connect_ex: Callable[..., int],
    on_sendto: Callable[..., int],
) -> type[_socket.socket]:
    """A ``_socket.socket`` subclass carrying the same guards as the ``socket`` layer above it.

    ``socket.socket`` SUBCLASSES ``_socket.socket``, so patching the subclass leaves the base
    untouched: a red-team opened a real outbound connection with ``_socket.socket(...)`` while every
    gate stayed green (INV-1). The base is an IMMUTABLE extension type — its methods cannot be
    patched at all — so the module attribute is swapped for this guarded subclass instead.
    """

    class _GuardedRawSocket(_socket.socket):
        def connect(self, address: object) -> None:
            on_connect(self, address)

        def connect_ex(self, address: object) -> int:
            return on_connect_ex(self, address)

        def sendto(self, *args: object) -> int:
            return on_sendto(self, *args)

    return _GuardedRawSocket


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

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", guarded_sendto)
    # Each resolver delegates to the real function AT ITS OWN LEVEL. `socket.getaddrinfo` is a thin
    # wrapper over `_socket.getaddrinfo`, so a shared guard that always called back into the socket
    # layer would recurse forever on an ALLOWED loopback lookup.
    monkeypatch.setattr(socket, "getaddrinfo", _guarded_resolver(real_getaddrinfo))
    # Residual, stated honestly: a module that bound `from _socket import socket` BEFORE this
    # fixture ran still holds the real class. That path is closed statically instead —
    # scripts/check_core_purity.py forbids `_socket`/`_ssl` outright in the core.
    raw = _guarded_raw_socket(guarded_connect, guarded_connect_ex, guarded_sendto)
    monkeypatch.setattr(_socket, "socket", raw)
    monkeypatch.setattr(_socket, "getaddrinfo", _guarded_resolver(_socket.getaddrinfo))
    yield
