"""Bind a child process's lifetime to ours via a Windows Job object with kill-on-close, so a
supervised llama-server can never be orphaned if the app exits or is force-killed (R-RUN-2). Every
function is a no-op off Windows. ``ctypes.windll`` is Windows-only, hence the module-level ignore.
"""
# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_KILL_ON_JOB_CLOSE = 0x2000
_JOB_EXTENDED_LIMIT_INFO_CLASS = 9
_PROCESS_ALL_ACCESS = 0x1F0FFF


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
    """Assign the process to a kill-on-close Job; return the job handle to keep alive, or None."""
    if sys.platform != "win32":
        return None
    k32 = ctypes.windll.kernel32
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(
        job, _JOB_EXTENDED_LIMIT_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info)
    )
    handle = k32.OpenProcess(_PROCESS_ALL_ACCESS, False, pid)
    if handle:
        k32.AssignProcessToJobObject(job, handle)
        k32.CloseHandle(handle)
    return job


def release(job: int | None) -> None:
    """Close the job handle — kill-on-close then reaps any straggling child (no-op off Windows)."""
    if job is not None and sys.platform == "win32":
        ctypes.windll.kernel32.CloseHandle(job)
