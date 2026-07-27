"""Bind a child process's lifetime to ours via a Windows Job object with kill-on-close, so a
supervised llama-server can never be orphaned if the app exits or is force-killed (R-RUN-2). Every
function is a no-op off Windows. ``ctypes.windll`` is Windows-only, hence the module-level ignore.
"""
# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
# ^ reportUnknownVariableType is needed OFF Windows only: `ctypes.windll` does not exist in the
#   Linux typeshed, so `k32`/`job`/`handle` and this function's return all resolve to Unknown and
#   the ubuntu CI leg failed strict pyright while the Windows leg passed. Mirrors `_winnet.py`.

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

logger = logging.getLogger(__name__)

_KILL_ON_JOB_CLOSE = 0x2000
_JOB_EXTENDED_LIMIT_INFO_CLASS = 9
_PROCESS_ALL_ACCESS = 0x1F0FFF


def is_supported() -> bool:
    """True where kill-on-close job binding exists (Windows). Lets a caller tell a real binding
    failure apart from the no-op off-Windows return."""
    return sys.platform == "win32"


class _BasicLimits(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
        ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    )


class _ExtendedLimits(ctypes.Structure):
    _fields_ = (
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_byte * 48),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


def bind_kill_on_exit(pid: int) -> int | None:
    """Assign the process to a kill-on-close Job; return the job handle to keep alive, or None.

    Returns None whenever the binding did NOT fully succeed — a truthy handle would lie that the
    child is reaped on our exit when it is actually orphan-able (R-RUN-2). Every Win32 call is
    checked; on any failure the job handle is closed and None is returned.
    """
    if not is_supported():
        return None
    k32 = ctypes.windll.kernel32
    job = k32.CreateJobObjectW(None, None)
    if not job:
        logger.warning("event=job_create_failed")
        return None
    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
    configured = bool(
        k32.SetInformationJobObject(
            job, _JOB_EXTENDED_LIMIT_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info)
        )
    )
    assigned = False
    handle = k32.OpenProcess(_PROCESS_ALL_ACCESS, False, pid)
    if handle:
        assigned = bool(k32.AssignProcessToJobObject(job, handle))
        k32.CloseHandle(handle)
    if not (configured and assigned):
        logger.warning("event=job_bind_failed configured=%s assigned=%s", configured, assigned)
        k32.CloseHandle(job)
        return None
    return job


def release(job: int | None) -> None:
    """Close the job handle — kill-on-close then reaps any straggling child (no-op off Windows)."""
    if job is not None and is_supported():
        ctypes.windll.kernel32.CloseHandle(job)
