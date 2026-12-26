# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Who started this process: a person's own terminal, or GAIA.

A terminal GAIA's agent can type into looks like a real terminal to the
program in it, so "is this a terminal" cannot tell a person from the agent.
Turning computer use on is refused when the command was started, at any depth,
by a GAIA agent or inside a GAIA app's terminal. Two signs, either refuses:

* the marker ``GAIA_AGENT_SHELL=1``, which GAIA sets on what its agent starts;
* a GAIA program among the processes that started this one, or that started
  the Windows job this one runs in.

When that chain cannot be read, the answer is also a refusal.

The terminal app applies the same rule in Go (``tui/internal/computeruse/origin.go``);
``tests/unit/computer/test_computer_use_apps_agree.py`` keeps the two lists in step.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

# Set to "1" on everything GAIA's agent starts, and in the desktop app's agent terminal.
from gaia.computer.store import AGENT_SHELL_ENV

#: Programs that are GAIA, by file name without ``.exe``, lower case.
AGENT_PROCESS_NAMES = (
    "gaiacpp",
    "gaia-agent",
    "gaia",
    "gaia-cli",
    "gaia-mcp",
    "gaia-ui",
    "gaia agent ui",
)

#: Programs that run someone else's code: what they run is read off their command line.
#: Electron is one: only an Electron running GAIA's desktop app counts, not every Electron app.
INTERPRETER_NAMES = ("py", "uv", "uvx", "node", "electron")
INTERPRETER_PREFIX = "python"

#: An interpreter is GAIA when its command line, lower case, holds one of these.
AGENT_COMMAND_MARKERS = (
    "gaia.daemon",
    "gaia.ui",
    "gaia.cli",
    "gaia.api",
    "gaia.mcp",
    "gaia_agent",
    "gaiapy",
    "gaia.exe",
    "gaia-cli",
    "gaia-mcp",
    "gaia-agent",
    "gaia-script.py",
    "@amd-gaia",
    "gaia\\apps\\webui",
    "gaia/apps/webui",
)

WHERE_INSTEAD = (
    "Turn it on in the desktop app under Settings > Safety and privacy > Computer use, "
    "or from your own terminal, outside GAIA."
)


@dataclass(frozen=True)
class Process:
    """One process that started this one. ``command`` is None when it cannot be read."""

    name: str
    command: Optional[Sequence[str]]


def _base(name: str) -> str:
    name = name.strip().lower()
    return name[:-4] if name.endswith(".exe") else name


def is_interpreter(name: str) -> bool:
    base = _base(name)
    return base.startswith(INTERPRETER_PREFIX) or base in INTERPRETER_NAMES


def gaia_process(process: Process) -> Optional[str]:
    """Why ``process`` counts as GAIA, or None. Raises LookupError when it cannot be told."""
    base = _base(process.name)
    if base in AGENT_PROCESS_NAMES:
        return process.name
    if not is_interpreter(base):
        return None
    if process.command is None:
        raise LookupError(f"the command line of {process.name} cannot be read")
    line = " ".join(process.command).lower()
    if any(marker in line for marker in AGENT_COMMAND_MARKERS):
        return process.name
    return None


def _own_launcher(process: Process, argv: Sequence[str]) -> bool:
    """Whether ``process`` only started this very command.

    ``gaia.exe`` and a virtual environment's ``python.exe`` each start the
    next one with the same arguments (and in a job of its own); they are this
    command, not its caller.
    """
    tail = list(argv[1:])
    command = list(process.command or [])
    named = _base(process.name) in AGENT_PROCESS_NAMES or is_interpreter(process.name)
    return bool(tail) and named and command[-len(tail) :] == tail


def _own_launchers(chain: Sequence[Process], argv: Sequence[str]) -> int:
    """How many of the nearest processes are this command's own launchers."""
    count = 0
    for process in chain:
        if not _own_launcher(process, argv):
            break
        count += 1
    return count


#: A Cygwin or MSYS program (Git Bash is one) keeps its own record of who started whom.
MSYS_LIBRARIES = ("msys-2.0.dll", "cygwin1.dll")
MSYS_PS = "ps.exe"
MAX_CHAIN = 64
_PS_ROW = re.compile(r"^\s*[A-Z]?\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s")


def msys_parent(table: str, pid: int) -> Optional[int]:
    """The Windows process that started ``pid``, read from ``ps -el``; None when it is a root.

    Starting a program from Git Bash can leave Windows pointing at a parent
    that has already gone, so the chain would end at a shell with no one above
    it. The shell's own table still knows. Raises LookupError when ``pid`` is
    not in it.
    """
    rows = {}
    for line in table.splitlines():
        found = _PS_ROW.match(line)
        if found:
            own, parent, _group, windows = (int(n) for n in found.groups())
            rows[own] = (parent, windows)
    mine = [parent for parent, windows in rows.values() if windows == pid]
    if not mine:
        raise LookupError(f"process {pid} is not in its shell's own process list")
    parent = rows.get(mine[0])
    return parent[1] if parent and parent[1] != pid else None


def _msys_table(process) -> Optional[str]:
    """``ps -el`` from the Cygwin or MSYS that ``process`` belongs to, or None when it is neither."""
    import psutil

    try:
        folder = os.path.dirname(process.exe())
    except (psutil.Error, OSError):
        return None
    if not any(os.path.isfile(os.path.join(folder, name)) for name in MSYS_LIBRARIES):
        return None
    ps = os.path.join(folder, MSYS_PS)
    try:
        listed = subprocess.run(
            [ps, "-el"], capture_output=True, text=True, timeout=20, check=True
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise LookupError(
            f"{process.name()} has no parent, and {ps} did not say why: {e}"
        ) from e
    return listed.stdout


def _parent(process):
    """What started ``process``, or None at the top of the chain."""
    import psutil

    parent = process.parent()
    if parent is not None or os.name != "nt":
        return parent
    table = _msys_table(process)
    if table is None:
        return None
    pid = msys_parent(table, process.pid)
    try:
        return psutil.Process(pid) if pid else None
    except psutil.NoSuchProcess:
        return None


def _describe(process) -> Process:
    import psutil

    try:
        command: Optional[Sequence[str]] = process.cmdline()
    except (psutil.AccessDenied, psutil.ZombieProcess):
        command = None
    return Process(process.name(), command)


def read_chain() -> List[Process]:
    """The processes that started this one, nearest first."""
    import psutil

    chain: List[Process] = []
    process = psutil.Process()
    seen = {process.pid}
    while True:
        parent = _parent(process)
        if parent is None or parent.pid in seen:
            return chain
        if len(chain) >= MAX_CHAIN:
            raise LookupError(f"more than {MAX_CHAIN} processes started this one")
        seen.add(parent.pid)
        chain.append(_describe(parent))
        process = parent


JOB_PROCESS_ID_LIST = 3
_MAX_JOB_PROCESSES = 16384


def job_process_ids() -> List[int]:
    """The processes in this process's Windows job, or [] when it is in none.

    A job holds a command and everything it starts, and nothing in it can
    leave: clearing a variable or outliving a parent does not get a process
    out. GAIA's native agent runs each command in a job of its own.
    """
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.IsProcessInJob.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    in_job = wintypes.BOOL()
    if not kernel32.IsProcessInJob(
        kernel32.GetCurrentProcess(), None, ctypes.byref(in_job)
    ):
        raise OSError(ctypes.get_last_error(), "IsProcessInJob failed")
    if not in_job.value:
        return []

    class IdList(ctypes.Structure):
        _fields_ = [
            ("assigned", wintypes.DWORD),
            ("listed", wintypes.DWORD),
            ("ids", ctypes.c_size_t * _MAX_JOB_PROCESSES),
        ]

    ids = IdList()
    if not kernel32.QueryInformationJobObject(
        None, JOB_PROCESS_ID_LIST, ctypes.byref(ids), ctypes.sizeof(ids), None
    ):
        raise OSError(ctypes.get_last_error(), "QueryInformationJobObject failed")
    if ids.assigned > ids.listed:
        raise OSError(f"this job holds {ids.assigned} processes, too many to check")
    return [int(pid) for pid in ids.ids[: ids.listed]]


def read_job_starters() -> List[Process]:
    """What started this process's job: each process outside it that started one inside it."""
    import psutil

    inside = set(job_process_ids())
    starters: List[Process] = []
    for pid in inside:
        try:
            parent = psutil.Process(pid).parent()
        except psutil.NoSuchProcess:
            continue
        if parent is not None and parent.pid not in inside:
            starters.append(_describe(parent))
    return starters


def started_inside_gaia(
    environ: Optional[dict] = None,
    chain: Optional[Callable[[], Sequence[Process]]] = None,
    argv: Optional[Sequence[str]] = None,
    job: Optional[Callable[[], Sequence[Process]]] = None,
) -> Optional[str]:
    """Why this command cannot take a person's yes, or None when a person started it."""
    environ = os.environ if environ is None else environ
    if environ.get(AGENT_SHELL_ENV, "").strip() not in ("", "0"):
        return (
            "Only you can turn computer use on, and this command was started by "
            f"GAIA ({AGENT_SHELL_ENV} is set). {WHERE_INSTEAD}"
        )
    unreadable = (
        "Only you can turn computer use on, and GAIA could not check which "
        "program started this command ({why}), so it can't tell you from an "
        f"agent. {WHERE_INSTEAD}"
    )
    try:
        processes = list((chain or read_chain)())
        starters = list((job or read_job_starters)())
    except Exception as e:  # pylint: disable=broad-except
        return unreadable.format(why=e)
    argv = sys.argv if argv is None else argv
    # The chain says who started this command; the job says who started the
    # command it is part of, even when the chain was cut on the way.
    callers = processes[_own_launchers(processes, argv) :]
    callers += [starter for starter in starters if not _own_launcher(starter, argv)]
    for process in callers:
        try:
            found = gaia_process(process)
        except LookupError as e:
            return unreadable.format(why=e)
        if found:
            return (
                "Only you can turn computer use on, and this command was started "
                f"inside GAIA (by {found}). {WHERE_INSTEAD}"
            )
    return None
