# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Who started this process: a person's own terminal, or GAIA.

A terminal GAIA's agent can type into looks like a real terminal to the
program in it, so "is this a terminal" cannot tell a person from the agent.
Turning computer use on is refused when the command was started, at any depth,
by a GAIA agent or inside a GAIA app's terminal. Two signs, either refuses:

* the marker ``GAIA_AGENT_SHELL=1``, which GAIA sets on what its agent starts;
* a GAIA program among the processes that started this one.

When that chain cannot be read, the answer is also a refusal.

The terminal app applies the same rule in Go (``tui/internal/computeruse/origin.go``);
``tests/unit/computer/test_computer_use_apps_agree.py`` keeps the two lists in step.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

#: Set to "1" on everything GAIA's agent starts, and in the desktop app's agent terminal.
AGENT_SHELL_ENV = "GAIA_AGENT_SHELL"

#: Programs that are GAIA, by file name without ``.exe``, lower case.
AGENT_PROCESS_NAMES = (
    "gaiacpp",
    "gaia-agent",
    "gaia",
    "gaia-cli",
    "gaia-mcp",
    "gaia agent ui",
    "electron",
)

#: Programs that run someone else's code: what they run is read off their command line.
INTERPRETER_NAMES = ("py", "uv", "uvx", "node")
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
)

WHERE_INSTEAD = (
    "Turn it on in the desktop app under Settings > Permissions > Computer use, "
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


def _own_launchers(chain: Sequence[Process], argv: Sequence[str]) -> int:
    """How many of the nearest processes only started this very command.

    ``gaia.exe`` and a virtual environment's ``python.exe`` each start the
    next one with the same arguments; they are this command, not its caller.
    """
    tail = list(argv[1:])
    count = 0
    for process in chain:
        command = list(process.command or [])
        named = _base(process.name) in AGENT_PROCESS_NAMES or is_interpreter(
            process.name
        )
        if not (tail and named and command[-len(tail) :] == tail):
            break
        count += 1
    return count


def read_chain() -> List[Process]:
    """The processes that started this one, nearest first."""
    import psutil

    chain = []
    for parent in psutil.Process().parents():
        try:
            command: Optional[Sequence[str]] = parent.cmdline()
        except (psutil.AccessDenied, psutil.ZombieProcess):
            command = None
        chain.append(Process(parent.name(), command))
    return chain


def started_inside_gaia(
    environ: Optional[dict] = None,
    chain: Optional[Callable[[], Sequence[Process]]] = None,
    argv: Optional[Sequence[str]] = None,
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
    except Exception as e:  # pylint: disable=broad-except
        return unreadable.format(why=e)
    argv = sys.argv if argv is None else argv
    for process in processes[_own_launchers(processes, argv) :]:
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
