"""Measure locality with the OS instead of guessing at it (INV-1) — two Win32 facts, one job.

- Which processes hold a LISTENING socket on a loopback TCP port. The model supervisor needs it to
  prove that the server answering ``/health`` on the model port is the child IT spawned: "something
  answered the port" is not provenance — a local process that binds first can serve every CV prompt
  and have its verdicts stamped ``VERIFIED`` (INV-6, R-RUN-2).
- Whether a volume is REMOTE, so a mapped drive cannot quietly put the CV database on a share.

Both were previously conceded as "needs WinAPI"; each is one ctypes call against a table the OS
already keeps. Every function is a no-op off Windows and never returns a false "local"/"ours".
``ctypes.windll`` is Windows-only, hence the module-level ignore — mirrors ``_winjob.py``.
"""
# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import wintypes

logger = logging.getLogger(__name__)

_AF_INET = 2
_AF_INET6 = 23
_TCP_TABLE_OWNER_PID_LISTENER = 3
_ERROR_INSUFFICIENT_BUFFER = 122
_NO_ERROR = 0
_SIZING_ATTEMPTS = 3  # the table can grow between the sizing call and the fetch
_DRIVE_REMOTE = 4  # GetDriveTypeW: the volume is a network share / mapped drive
_V6_ANY = bytes(16)  # ::   — the wildcard bind, which DOES conflict with ours
_V6_LOOPBACK = bytes(15) + b"\x01"  # ::1
_V4_LOOPBACK_OCTET = 127  # 127.0.0.0/8 — the first octet, read out of the little-endian DWORD
_V4_ANY = 0  # 0.0.0.0


def is_supported() -> bool:
    """True where these OS tables exist (Windows) — lets a caller tell a real answer apart from
    the off-Windows no-op."""
    return sys.platform == "win32"


def is_remote_volume(anchor: str) -> bool:
    """True when ``anchor`` (a path root like ``Z:\\`` or ``\\\\nas\\hr\\``) is a NETWORK volume.

    False off Windows and for anything the API cannot classify — an unmeasured answer must never
    read as "remote" and false-reject a working local install (the string UNC test still stands).
    """
    if not anchor or not is_supported():
        return False
    try:
        return int(ctypes.windll.kernel32.GetDriveTypeW(anchor)) == _DRIVE_REMOTE
    except OSError:
        return False


class _TcpRow4(ctypes.Structure):
    """MIB_TCPROW_OWNER_PID."""

    _fields_ = (
        ("dwState", wintypes.DWORD),
        ("dwLocalAddr", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("dwRemoteAddr", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    )


class _TcpRow6(ctypes.Structure):
    """MIB_TCP6ROW_OWNER_PID."""

    _fields_ = (
        ("ucLocalAddr", ctypes.c_ubyte * 16),
        ("dwLocalScopeId", wintypes.DWORD),
        ("dwLocalPort", wintypes.DWORD),
        ("ucRemoteAddr", ctypes.c_ubyte * 16),
        ("dwRemoteScopeId", wintypes.DWORD),
        ("dwRemotePort", wintypes.DWORD),
        ("dwState", wintypes.DWORD),
        ("dwOwningPid", wintypes.DWORD),
    )


def _read_table(family: int) -> ctypes.Array[ctypes.c_char] | None:
    """The raw listener table for one address family, or None if it could not be read.

    Two-call pattern: the first call sizes the buffer (and MUST report "too small"), the second
    fills it. RETRIED, because the table can grow between the two — an unmeasured answer makes the
    supervisor fail closed and refuse a legitimate start, so a routine race must not cause one.
    Anything else is unmeasured, never an empty table (INV-4).
    """
    api = ctypes.windll.iphlpapi.GetExtendedTcpTable
    size = wintypes.DWORD(0)
    for _ in range(_SIZING_ATTEMPTS):
        if api(None, ctypes.byref(size), False, family, _TCP_TABLE_OWNER_PID_LISTENER, 0) != (
            _ERROR_INSUFFICIENT_BUFFER
        ):
            return None
        buffer = ctypes.create_string_buffer(size.value)
        result = api(buffer, ctypes.byref(size), False, family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
        if result == _NO_ERROR:
            return buffer
        if result != _ERROR_INSUFFICIENT_BUFFER:  # a real failure, not the table growing
            return None
    return None


def _is_loopback_v4(row: ctypes.Structure) -> bool:
    """True when an IPv4 row's LOCAL address is one a loopback child could be holding.

    ``dwLocalAddr`` is the address in network byte order stored little-endian — MEASURED on this
    machine: ``127.0.0.1`` reads 0x0100007F, ``0.0.0.0`` reads 0, ``192.168.0.183`` reads
    0xB700A8C0. Only the wildcard (which does conflict with our bind) and 127.0.0.0/8 count.
    """
    addr = int(row.dwLocalAddr)
    return addr == _V4_ANY or (addr & 0xFF) == _V4_LOOPBACK_OCTET


def _is_loopback_v6(row: ctypes.Structure) -> bool:
    """The IPv6 twin: the unspecified address (``::``) or the loopback one (``::1``)."""
    return bytes(row.ucLocalAddr) in (_V6_ANY, _V6_LOOPBACK)


def _owners_for_family(
    family: int,
    row_type: type[ctypes.Structure],
    port: int,
    is_loopback: Callable[[ctypes.Structure], bool],
) -> set[int] | None:
    """PIDs listening on loopback ``port`` in one address family, or None if unreadable.

    The LOCAL ADDRESS is part of the question, not decoration. Matching on the port NUMBER alone
    counted a listener held on a different interface — this machine has four (WSL/Hyper-V
    vEthernets, the LAN address) — as "the port is taken", while 127.0.0.1:<port> was provably
    bindable and answered nobody: a false refusal to start, and worse, ``_confirm_our_child_serves``
    then saw owners={ours, theirs} and KILLED our own healthy child (red-team, REPRODUCED). The
    address is already in the struct, so read it (INV-6: measure, never infer).
    """
    buffer = _read_table(family)
    if buffer is None:
        return None
    count = int(ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD))[0])
    rows = ctypes.cast(
        ctypes.byref(buffer, ctypes.sizeof(wintypes.DWORD)), ctypes.POINTER(row_type)
    )
    owners: set[int] = set()
    for index in range(count):
        row = rows[index]
        raw = int(row.dwLocalPort) & 0xFFFF  # network byte order in the low word
        if (((raw & 0xFF) << 8) | (raw >> 8)) == port and is_loopback(row):
            owners.add(int(row.dwOwningPid))
    return owners


def listening_pids(port: int) -> frozenset[int] | None:
    """PIDs holding a LISTENING socket on LOOPBACK ``port`` (IPv4 + IPv6), or None if unmeasurable.

    None means "the OS could not tell us" (off Windows, or the API failed) — the caller must treat
    that as unknown, never as "nobody is there". An empty set is a real answer: nothing listens on
    an address our loopback child could be bound to (a listener on this box's LAN or vEthernet
    address is a different socket and is deliberately not counted — see ``_owners_for_family``).
    """
    if not is_supported():
        return None
    try:
        v4 = _owners_for_family(_AF_INET, _TcpRow4, port, _is_loopback_v4)
        v6 = _owners_for_family(_AF_INET6, _TcpRow6, port, _is_loopback_v6)
    except OSError:  # a missing/failing iphlpapi is unmeasured, not "free"
        logger.warning("event=port_owner_probe_failed port=%s", port)
        return None
    if v4 is None or v6 is None:
        logger.warning("event=port_owner_probe_failed port=%s", port)
        return None
    return frozenset(v4 | v6)
