"""The offline guard must block every outbound path and allow loopback (INV-1).

That first sentence used to be prose: the file hand-picked six entry points while a 19-row probe
showed six OTHER spellings of the same two capabilities leaving real queries. So the claim is now
machine-checked — every test below is parametrized over the SAME tables ``conftest`` installs its
patches from, and the last two tests fail if the tables stop covering the modules' public surface.
Adding a guarded name automatically adds its test row; adding an UNguarded one reds the suite.
"""

from __future__ import annotations

import _socket
import importlib.util
import socket
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

import conftest  # the guard's own capability tables — one source, guard and test (INV-1, C24)

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load_script(name: str) -> ModuleType:
    """Load a gate script by PATH — scripts/ is not a package (same shape as tests/unit/*)."""
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# One probe per guarded resolver. The coverage test below asserts these keys are exactly
# ``RESOLVER_NAMES``, so a resolver added to the guard without a probe is a red gate, not a silent
# row that never runs. All targets are documentation-reserved addresses; none is ever dialled —
# the guard raises before the real function is reached.
_RESOLVER_PROBES: dict[str, tuple[object, ...]] = {
    "getaddrinfo": ("example.com", 80),
    "gethostbyname": ("example.com",),
    "gethostbyname_ex": ("example.com",),
    "gethostbyaddr": ("192.0.2.1",),
    "getnameinfo": (("192.0.2.1", 80), 0),
    "getfqdn": ("example.com",),
}

# One probe per guarded socket method, each naming a destination the guard must refuse.
_METHOD_PROBES: dict[str, Callable[[object], object]] = {
    "connect": lambda sock: sock.connect(("example.com", 80)),  # type: ignore[attr-defined]
    "connect_ex": lambda sock: sock.connect_ex(("example.com", 80)),  # type: ignore[attr-defined]
    "sendto": lambda sock: sock.sendto(b"x", ("192.0.2.1", 53)),  # type: ignore[attr-defined]
    "sendmsg": lambda sock: sock.sendmsg(  # type: ignore[attr-defined]
        [b"x"], [], 0, ("192.0.2.1", 53)
    ),
}


def _resolver_ids() -> list[str]:
    return [f"{module.__name__}.{name}" for module, name in conftest.resolver_targets()]


@pytest.mark.parametrize(("module", "name"), conftest.resolver_targets(), ids=_resolver_ids())
def test_every_spelling_of_the_dns_capability_is_blocked(module: ModuleType, name: str) -> None:
    # MEASURED before the fix: `socket.getaddrinfo` raised the guard's RuntimeError while
    # gethostbyname / gethostbyname_ex / gethostbyaddr / getnameinfo raised the RESOLVER's gaierror
    # on both modules — i.e. a real DNS query left the process with the whole suite green. One
    # capability, six names, two modules: the guard now installs on all of them from one table.
    with pytest.raises(RuntimeError, match="INV-1"):
        getattr(module, name)(*_RESOLVER_PROBES[name])


def test_every_guarded_resolver_has_a_probe() -> None:
    # The two enumerations cannot drift: a name added to the guard with no probe fails HERE.
    assert set(_RESOLVER_PROBES) == set(conftest.RESOLVER_NAMES)


@pytest.mark.parametrize("module", [socket, _socket], ids=["socket", "_socket"])
@pytest.mark.parametrize("name", [name for name, _ in conftest.EGRESS_METHODS])
def test_every_addressed_send_is_blocked_on_both_socket_classes(
    module: ModuleType, name: str
) -> None:
    # Red-team (PROVEN): `socket.socket` is a SUBCLASS of `_socket.socket`, so guarding the subclass
    # left the base wide open — `_socket.socket(...).connect(...)` reached the real network stack
    # with every gate green. Both classes now carry the same guarded method table.
    # The class is read off the MODULE inside the test, never captured at collection time: the raw
    # guard is a swapped module ATTRIBUTE, so a collection-time reference holds the unguarded class
    # (that is residual #1 in conftest, pinned by the test below).
    factory = module.socket
    if not callable(getattr(factory, name, None)):
        pytest.skip(f"{name} is not available on this platform")
    sock = factory(socket.AF_INET, socket.SOCK_DGRAM if "send" in name else socket.SOCK_STREAM)
    try:
        with pytest.raises(RuntimeError, match="INV-1"):
            _METHOD_PROBES[name](sock)
    finally:
        sock.close()


def test_the_pre_bound_raw_class_is_a_KNOWN_residual_closed_statically() -> None:
    # Honest limit, pinned so it stays intentional (INV-4 over a false claim): the raw guard swaps a
    # module ATTRIBUTE, so a name bound BEFORE the fixture ran — `from _socket import socket`, or a
    # deliberate `socket.socket.__mro__[1]` — still holds the real, immutable C class. No runtime
    # patch can reach it. That path is closed STATICALLY instead: check_core_purity forbids
    # `_socket` in the core outright, which this asserts rather than assumes.
    guard = _load_script("check_core_purity")
    assert socket.socket.__mro__[1] is not _socket.socket  # the module attribute IS the guarded one
    assert guard.forbidden_core_imports("from _socket import socket\n") == {"_socket"}
    assert guard.forbidden_core_imports("import _socket\n") == {"_socket"}


def test_every_guarded_method_has_a_probe() -> None:
    assert set(_METHOD_PROBES) == {name for name, _ in conftest.EGRESS_METHODS}


def test_a_send_on_a_connected_socket_is_not_judged_against_a_missing_address() -> None:
    # Precision: `sendmsg(buffers)` carries no destination — connect() was the guarded gate it had
    # to pass. Treating "no address" as "not loopback" would red every loopback conversation.
    assert conftest._sendmsg_address((["x"],)) is conftest._CONNECTED
    assert conftest._sendmsg_address((["x"], [], 0, ("1.2.3.4", 53))) == ("1.2.3.4", 53)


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


def test_loopback_name_resolution_is_not_blocked() -> None:
    assert socket.getaddrinfo("localhost", 80)  # the allowed side of every resolver row


def _public_callables(module: ModuleType) -> list[str]:
    return [
        name
        for name in dir(module)
        if not name.startswith("_")
        and callable(getattr(module, name))
        and not isinstance(getattr(module, name), type)
    ]


@pytest.mark.parametrize("module", [socket, _socket], ids=["socket", "_socket"])
def test_every_public_module_callable_is_classified(module: ModuleType) -> None:
    # THE class test (C24). The guard's failure mode is not "this name was missed" but "nobody
    # enumerated the capability" — so every public callable of both modules must be either GUARDED
    # or carry a written reason why it cannot carry data off the machine. A resolver added by a
    # future CPython lands here as a red gate on the day the interpreter is bumped.
    classified = set(conftest.RESOLVER_NAMES) | set(conftest.NO_EGRESS)
    unclassified = [name for name in _public_callables(module) if name not in classified]
    assert not unclassified, (
        f"{module.__name__} exports {unclassified} — guard each in conftest.RESOLVER_NAMES or "
        "record in conftest.NO_EGRESS WHY it cannot reach the network (INV-1)"
    )


def test_every_connect_or_send_method_is_guarded_or_reasoned() -> None:
    # Same class test on the METHOD axis: any `connect*` / `send*` on the socket class is either in
    # the guarded table or in the reasoned set of sends that need an already-connected socket.
    guarded = {name for name, _ in conftest.EGRESS_METHODS}
    reasoned = set(conftest._SEND_WITHOUT_ADDRESS)
    egress_shaped = [
        name
        for name in dir(socket.socket)
        if not name.startswith("_") and (name.startswith("send") or name.startswith("connect"))
    ]
    assert not [name for name in egress_shaped if name not in guarded | reasoned]
