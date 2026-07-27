"""Global test guards: no real outbound network (INV-1 / R-CI-2), and a hermetic environment.

Every test runs under these autouse fixtures. ``block_network`` makes any non-loopback connect /
send / DNS lookup raise, so a stray network call can never be merged. ``hermetic_env`` strips the
ambient ``GHIRBAL_*`` configuration so a test's result depends only on what the test itself sets,
never on the machine it runs on — the founder's own machine now carries a persisted config, and a
test that reads it silently would pass in CI and fail (or worse, falsely pass) on that machine.

The egress guard is declared as a CAPABILITY TABLE, not as a list of patched names. A guard written
one name at a time is the bug it exists to prevent: patching ``getaddrinfo`` alone left the SAME DNS
capability reachable as ``gethostbyname`` / ``gethostbyname_ex`` / ``gethostbyaddr`` /
``getnameinfo`` on BOTH ``socket`` and ``_socket``, and a measured probe showed the resolver's own
``gaierror`` — i.e. a real query left the process while the suite stayed green. So:
- ``RESOLVER_NAMES`` names the DNS capability once and is installed on EVERY module that exports it;
- ``NO_EGRESS`` classifies every other public callable of those modules, each with its reason;
- ``tests/test_offline_guard.py`` parametrizes over THESE tables and asserts they COVER the modules'
  public surface, so a resolver added by a future CPython is a red gate rather than a silent hole.
"""

from __future__ import annotations

import _socket  # the C base module behind `socket` — guarded separately below (INV-1)
import ipaddress
import os
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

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


# --- the egress capability tables (INV-1) --------------------------------------------------------
# The DNS capability, named ONCE. `socket` does `from _socket import *`, so most of these are the
# same C function under two module attributes; a caller may reach either, so both are patched.
RESOLVER_NAMES: tuple[str, ...] = (
    "getaddrinfo",
    "gethostbyname",
    "gethostbyname_ex",
    "gethostbyaddr",
    "getnameinfo",
    "getfqdn",
)

# Every OTHER public callable of `socket` / `_socket`, with the reason it cannot carry data off the
# machine. This half is what makes the table a CLOSURE rather than a longer list: the completeness
# test fails on any public callable that is in neither set, so a new name must be classified by a
# human before the suite goes green again.
NO_EGRESS: dict[str, str] = {
    "CMSG_LEN": "pure ancillary-data buffer length calculation",
    "CMSG_SPACE": "pure ancillary-data buffer alignment calculation",
    "close": "closes a file descriptor",
    "dup": "duplicates a file descriptor",
    "fromfd": "wraps an EXISTING descriptor — the guarded connect is still the only way out",
    "fromshare": "rebuilds a socket from another process's share() blob; connect stays guarded",
    "socketpair": "a connected pair inside this process; no address, no route off the machine",
    "create_connection": "resolves + connects through the guarded getaddrinfo and socket.connect",
    "create_server": "binds a LISTENING socket — inbound, not egress",
    "has_dualstack_ipv6": "probes local IPv6 support by binding; never connects",
    "gethostname": "reads the LOCAL host name; no query leaves the machine",
    "getdefaulttimeout": "reads a process-wide setting",
    "setdefaulttimeout": "writes a process-wide setting",
    "sethostname": "changes the local kernel hostname; it opens no connection",
    "getprotobyname": "local /etc/protocols table",
    "getservbyname": "local /etc/services table",
    "getservbyport": "local /etc/services table",
    "htonl": "byte-order conversion",
    "htons": "byte-order conversion",
    "ntohl": "byte-order conversion",
    "ntohs": "byte-order conversion",
    "inet_aton": "address-literal parsing",
    "inet_ntoa": "address-literal formatting",
    "inet_ntop": "address-literal formatting",
    "inet_pton": "address-literal parsing",
    "if_indextoname": "reads the LOCAL interface table",
    "if_nameindex": "reads the LOCAL interface table",
    "if_nametoindex": "reads the LOCAL interface table",
    "send_fds": "passes descriptors over an ALREADY-CONNECTED AF_UNIX socket",
    "recv_fds": "receives descriptors over an ALREADY-CONNECTED AF_UNIX socket",
}

# A send that carries NO address rides an already-CONNECTED socket, and `connect` is the guarded
# gate it had to pass — so those calls are allowed rather than judged against an address that is
# not there. (Blocking them by treating a missing address as "not loopback" would red every
# legitimate loopback conversation.)
_CONNECTED = object()

# ``socket.socket`` methods that can name a DESTINATION, with where that destination sits in the
# call. Same-shaped table, same reason: a method guarded by one spelling leaves its siblings open.
_SEND_WITHOUT_ADDRESS = (
    "send",
    "sendall",
    "sendfile",
    "sendmsg_afalg",  # Linux AF_ALG kernel crypto; its operation socket has no network destination
)


def _connect_address(args: tuple[object, ...]) -> object:
    return args[0] if args else None


def _sendto_address(args: tuple[object, ...]) -> object:
    """``sendto(bytes, address)`` / ``sendto(bytes, flags, address)`` — address is always last."""
    return args[-1] if args else None


def _sendmsg_address(args: tuple[object, ...]) -> object:
    """``sendmsg(buffers[, ancdata[, flags[, address]]])`` — an address only in the 4-arg form."""
    return args[3] if len(args) > 3 else _CONNECTED


EGRESS_METHODS: tuple[tuple[str, Callable[[tuple[object, ...]], object]], ...] = (
    ("connect", _connect_address),
    ("connect_ex", _connect_address),
    ("sendto", _sendto_address),
    ("sendmsg", _sendmsg_address),  # POSIX only; installed when the platform has it
)


def resolver_targets() -> tuple[tuple[ModuleType, str], ...]:
    """Every (module, attribute) pair the DNS guard is installed on — the tests iterate THIS."""
    return tuple(
        (module, name)
        for name in RESOLVER_NAMES
        for module in (socket, _socket)
        if callable(getattr(module, name, None))
    )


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


def _guarded_resolver(real: Callable[..., object], where: str) -> Callable[..., object]:
    """A DNS guard bound to ONE real resolver, so each row delegates AT ITS OWN LEVEL.

    ``socket.getaddrinfo`` is a thin wrapper over ``_socket.getaddrinfo``; a shared guard that
    always called back into the socket layer would recurse forever on an ALLOWED loopback lookup.
    ``getnameinfo`` takes a sockaddr TUPLE rather than a host string — ``_host_of`` covers both.
    The default ``""`` keeps the no-argument form (``socket.getfqdn()``) working; it is loopback.
    """

    def guarded(host: object = "", *args: object, **kwargs: object) -> object:
        if not _is_loopback(_host_of(host)):
            raise _blocked(where, host)
        return real(host, *args, **kwargs)

    return guarded


def _guarded_method(
    real: Callable[..., object],
    address_of: Callable[[tuple[object, ...]], object],
    where: str,
) -> Callable[..., object]:
    def guarded(self: object, *args: object) -> object:
        address = address_of(args)
        if address is not _CONNECTED and not _is_loopback(_host_of(address)):
            raise _blocked(where, address)
        return real(self, *args)

    return guarded


def _guarded_raw_socket(methods: dict[str, Callable[..., object]]) -> type[_socket.socket]:
    """A ``_socket.socket`` subclass carrying the same guarded methods as the layer above it.

    ``socket.socket`` SUBCLASSES ``_socket.socket``, so patching the subclass leaves the base
    untouched: a red-team opened a real outbound connection with ``_socket.socket(...)`` while every
    gate stayed green (INV-1). The base is an IMMUTABLE extension type — its methods cannot be
    patched at all — so the module attribute is swapped for this guarded subclass instead.
    """
    return type("_GuardedRawSocket", (_socket.socket,), dict(methods))


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    guarded_methods: dict[str, Callable[..., object]] = {}
    for name, address_of in EGRESS_METHODS:
        real_method = getattr(socket.socket, name, None)
        if callable(real_method):
            guarded_methods[name] = _guarded_method(real_method, address_of, name)

    # Capture every real resolver BEFORE patching any of them, so no row delegates into a guard.
    reals = {(module, name): getattr(module, name) for module, name in resolver_targets()}
    for (module, name), real in reals.items():
        monkeypatch.setattr(module, name, _guarded_resolver(real, name))
    for name, guarded in guarded_methods.items():
        monkeypatch.setattr(socket.socket, name, guarded)
    # Residuals, stated honestly rather than patched around — both are closed STATICALLY instead,
    # by scripts/check_core_purity.py forbidding `_socket`/`_ssl` outright in the core:
    #   1. a module that bound `from _socket import socket` BEFORE this fixture ran holds the real
    #      class;
    #   2. the real, immutable base is still reachable as `socket.socket.__mro__[1]` /
    #      `__bases__[0]` — the same object every pre-existing socket instance inherits from — so
    #      `socket.socket.__mro__[1].connect(sock, addr)` reaches the syscall. Deliberate MRO reach
    #      is out of scope for a runtime patch; no realistic dependency takes that path.
    monkeypatch.setattr(_socket, "socket", _guarded_raw_socket(guarded_methods))
    yield
