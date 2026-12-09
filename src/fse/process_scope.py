"""Own a detached worker's process tree and inspect its liveness.

Call protect_tree before the worker launches any native or analysis process.
Names are canonical ``native-<UUID>`` or ``analysis-<UUID>`` identifiers.
Windows keeps a non-inheritable named Job Object handle open until worker exit.
"""

from __future__ import annotations

import errno
import os
import re
import sys

_NAME = re.compile(
    r"(?:native|analysis)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_protected_name: str | None = None
_protected_handle: int | None = None


def _check_name(name: str) -> None:
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        raise ValueError("Process scope name must be native-<UUID> or analysis-<UUID>.")


def _check_pid(pid: int) -> None:
    if type(pid) is not int or not 0 < pid <= 0x7FFFFFFF:
        raise ValueError("Process scope leader PID must be a positive process ID.")


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _ERROR_ALREADY_EXISTS = 183
    _ERROR_FILE_NOT_FOUND = 2
    _ERROR_PATH_NOT_FOUND = 3
    _ERROR_INVALID_PARAMETER = 87
    _WAIT_OBJECT_0 = 0
    _WAIT_TIMEOUT = 0x102
    _SYNCHRONIZE = 0x00100000
    _JOB_OBJECT_QUERY = 0x0004
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

    class _BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _BasicAccountingInformation(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_longlong),
            ("TotalKernelTime", ctypes.c_longlong),
            ("ThisPeriodTotalUserTime", ctypes.c_longlong),
            ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.OpenJobObjectW.restype = wintypes.HANDLE
    _kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p
    ]
    _kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL


    def _windows_name(name: str) -> str:
        return "Local\\fse-" + name


    def _windows_protect(name: str) -> int:
        ctypes.set_last_error(0)
        handle = _kernel32.CreateJobObjectW(None, _windows_name(name))
        creation_error = ctypes.get_last_error()
        if not handle:
            raise ctypes.WinError(creation_error)
        try:
            if creation_error == _ERROR_ALREADY_EXISTS:
                raise FileExistsError("Process scope Job Object already exists.")
            os.set_handle_inheritable(handle, False)
            limits = _ExtendedLimitInformation()
            limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not _kernel32.SetInformationJobObject(
                handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if not _kernel32.AssignProcessToJobObject(handle, _kernel32.GetCurrentProcess()):
                raise ctypes.WinError(ctypes.get_last_error())
            return handle
        except BaseException:
            _kernel32.CloseHandle(handle)
            raise


    def _windows_pid_alive(pid: int) -> bool | None:
        process = _kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
        if not process:
            return False if ctypes.get_last_error() == _ERROR_INVALID_PARAMETER else None
        try:
            state = _kernel32.WaitForSingleObject(process, 0)
            if state == _WAIT_TIMEOUT:
                return True
            return False if state == _WAIT_OBJECT_0 else None
        finally:
            _kernel32.CloseHandle(process)


    def _windows_tree_alive(name: str, leader_pid: int) -> bool | None:
        job = _kernel32.OpenJobObjectW(_JOB_OBJECT_QUERY, False, _windows_name(name))
        if job:
            try:
                accounting = _BasicAccountingInformation()
                if not _kernel32.QueryInformationJobObject(
                    job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
                    ctypes.byref(accounting), ctypes.sizeof(accounting), None,
                ):
                    return None
                if accounting.ActiveProcesses:
                    return True
            finally:
                _kernel32.CloseHandle(job)
        elif ctypes.get_last_error() not in {_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND}:
            return None
        # A live launcher may still be between process creation and Job assignment.
        return _windows_pid_alive(leader_pid)


def protect_tree(name: str) -> None:
    """Bind a detached launcher to an OS-owned process tree before it spawns.

    Failure raises rather than allowing the engine to start without protection.
    """
    global _protected_name, _protected_handle

    _check_name(name)
    if _protected_name is not None:
        if _protected_name != name:
            raise RuntimeError("A launcher can own only one process scope.")
        return
    if sys.platform == "win32":
        _protected_handle = _windows_protect(name)
    else:
        if os.getpgrp() != os.getpid():
            raise RuntimeError("The POSIX launcher must be its own detached process-group leader.")
    _protected_name = name


def tree_alive(name: str, leader_pid: int) -> bool | None:
    """Return True for a live tree, False for proven absence, or None if unknown.

    On POSIX, ``leader_pid`` is also the detached launcher's process-group ID.
    Windows checks the named Job, then the launcher PID during assignment races.
    """
    _check_name(name)
    _check_pid(leader_pid)
    if sys.platform == "win32":
        return _windows_tree_alive(name, leader_pid)
    try:
        os.killpg(leader_pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    except OSError as exc:
        return False if exc.errno == errno.ESRCH else None
    return True
