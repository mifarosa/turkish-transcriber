"""Suspend and resume a Windows process without losing its work."""

import ctypes
from contextlib import contextmanager
from ctypes import wintypes

SUSPEND_RESUME = 0x0800
QUERY_LIMITED = 0x1000
STILL_ACTIVE = 259
# FILETIME counts 100 ns steps since 1601; Unix time starts this many seconds later.
EPOCH_OFFSET = 11_644_473_600

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, wintypes.LPDWORD]
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
ntdll.NtSuspendProcess.argtypes = [wintypes.HANDLE]
ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]


@contextmanager
def open_job(pid, started):
    """Yield a handle, or None if the job has ended.

    Windows reuses process ids, so a process created after the job started
    is a different program and must never be touched.
    """
    handle = kernel32.OpenProcess(SUSPEND_RESUME | QUERY_LIMITED, False, pid)
    if not handle:
        yield None
        return
    try:
        code = wintypes.DWORD()
        created, *rest = [wintypes.FILETIME() for _ in range(4)]
        valid = (
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            and code.value == STILL_ACTIVE
            and kernel32.GetProcessTimes(
                handle, ctypes.byref(created), *[ctypes.byref(t) for t in rest])
            and ((created.dwHighDateTime << 32) + created.dwLowDateTime) / 1e7
            - EPOCH_OFFSET <= started
        )
        yield handle if valid else None
    finally:
        kernel32.CloseHandle(handle)


def is_alive(pid, started):
    with open_job(pid, started) as handle:
        return handle is not None


def set_suspended(pid, started, suspended):
    """Return True if the process was suspended or resumed."""
    with open_job(pid, started) as handle:
        if handle is None:
            return False
        action = ntdll.NtSuspendProcess if suspended else ntdll.NtResumeProcess
        return action(handle) == 0
