# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""End another process when this one ends, however it ends.

A process that is killed runs no cleanup, so what it started stays behind. On
Windows a Job Object held by this process ends the other one when the handle
closes. Linux and macOS have no such object, so a waiting ``/bin/sh`` sees its
input close and signals it. Only for a process that never needs to outlive
this one, nor starts anything that does: on Windows its children join the job.
"""

import functools
import os
import subprocess
import sys
import threading
from typing import Optional

import psutil

from gaia.logger import get_logger

logger = get_logger(__name__)

_lock = threading.Lock()
#: The process already tied to this one, and the shell waiting on its behalf.
_tied: Optional["tuple[int, float]"] = None
_guard: Optional[subprocess.Popen] = None

#: $1 the pid, $2 what to signal (a group as ``-pid``), $3 its start mark.
_STARTED_SH = """started() {
  if [ -r /proc/self/stat ]; then
    read -r line 2>/dev/null < "/proc/$1/stat" || return 0
    set -- ${line##*) }
    shift 19
    echo "$1"
  else
    # macOS pads the date, and it follows the time zone the PC is in now.
    set -- $(LC_ALL=C TZ=UTC0 ps -o lstart= -p "$1")
    echo "$*"
  fi
}
"""
_GUARD_SH = _STARTED_SH + """read -r _
[ "$(started "$1")" = "$3" ] || exit 0
kill -s TERM -- "$2"
sleep 5
[ "$(started "$1")" = "$3" ] && kill -s KILL -- "$2"
"""


def end_with_me(pid: int) -> None:
    """Have the OS end *pid* when this process ends, cleanly or not.

    One process at a time: tying another releases the last, which must have
    exited by then. Safe to call again for the same one.

    Raises:
        OSError: The tie could not be made; *pid* would outlive this process.
        psutil.NoSuchProcess: No such process.
    """
    global _tied
    started = psutil.Process(pid).create_time()
    with _lock:
        if _tied == (pid, started):
            return
        if sys.platform == "win32":
            _join_job(pid)
        else:
            _start_guard(pid)
        _tied = (pid, started)


def _start_guard(pid: int) -> None:
    global _guard
    mark = subprocess.run(
        ["/bin/sh", "-c", _STARTED_SH + 'started "$1"', "sh", str(pid)],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout.strip()
    if not mark:
        raise OSError(f"cannot read when pid {pid} started")
    leads_group = os.getpgid(pid) == pid  # pylint: disable=no-member
    target = f"-{pid}" if leads_group else str(pid)
    previous = _guard
    _guard = subprocess.Popen(  # pylint: disable=consider-using-with
        ["/bin/sh", "-c", _GUARD_SH, "gaia-guard", str(pid), target, mark],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd="/",
        start_new_session=True,
    )
    if previous is not None:
        previous.stdin.close()
        try:
            previous.wait(10)
        except subprocess.TimeoutExpired:
            logger.warning("the guard of an earlier process has not exited yet")


def _join_job(pid: int) -> None:
    """Put *pid*, and what it has already started, in this process's job."""
    _assign(pid)
    for child in psutil.Process(pid).children(recursive=True):
        try:
            _assign(child.pid)
        except psutil.NoSuchProcess:
            # A backend that already exited needs no lifetime guard.
            continue
        except OSError as e:
            # One already in a job of its own can't join; the server still does.
            if child.is_running():
                logger.warning(
                    "pid %s will not end with this process: %s", child.pid, e
                )


def _assign(pid: int) -> None:
    import ctypes

    kernel32, job = _job()
    # PROCESS_SET_QUOTA | PROCESS_TERMINATE | SYNCHRONIZE
    process = kernel32.OpenProcess(0x0100 | 0x0001 | 0x00100000, False, pid)
    if not process:
        error = ctypes.get_last_error()
        if error == 87 and pid > 0:  # ERROR_INVALID_PARAMETER for a vanished PID
            raise psutil.NoSuchProcess(pid)
        raise ctypes.WinError(error)
    try:
        if not kernel32.AssignProcessToJobObject(job, process):
            error = ctypes.get_last_error()
            # The process may have exited since create_time(). Windows can
            # still open it while Popen owns a handle, then deny assignment.
            # Check that same object, as the PID might already be reused.
            if kernel32.WaitForSingleObject(process, 0) == 0:  # WAIT_OBJECT_0
                raise psutil.NoSuchProcess(pid)
            raise ctypes.WinError(error)
    finally:
        kernel32.CloseHandle(process)


@functools.lru_cache(maxsize=1)
def _job():
    """This process's kill-on-close job; never closed, so it ends with us."""
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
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

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", ctypes.c_ulonglong * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
    ):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(job)
        raise ctypes.WinError(error)
    return kernel32, job
