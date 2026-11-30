# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Opening GAIA's terminal UI from the ``gaia`` command.

A bare ``gaia`` typed in a terminal opens the terminal UI on gaiacpp, the
native assistant. The saved ``flagship_agent`` is not rewritten: the program
is named for that launch only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

#: The terminal UI's file name, newest first: an older install has ``gaia-tui``.
TERMINAL_UI_NAMES = ("gaia-cli", "gaia-tui")

#: The program a bare ``gaia`` runs the terminal UI on.
BARE_LAUNCH_HARNESS = "gaiacpp"


def terminal_attached() -> bool:
    """True when stdin and stdout are both a terminal: someone is there to use a UI."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        # A closed or replaced stream is not a terminal.
        return False


def _install_dir() -> Optional[Path]:
    if sys.platform != "win32":
        return None
    from gaia.installer.init_command import InitCommand

    return InitCommand._nsis_install_dir()


def _python_script_dirs() -> List[Path]:
    """Where pip puts console scripts for this interpreter.

    A ``gaia-cli`` there is this very command under its old name, not the
    terminal UI: running it would start ``gaia`` again with the wrong arguments.
    """
    import sysconfig

    dirs = [Path(sys.executable).parent]
    scripts = sysconfig.get_path("scripts")
    if scripts:
        dirs.append(Path(scripts))
    return [d.resolve() for d in dirs]


def terminal_ui_path() -> Optional[Path]:
    """The installed terminal UI by full path, else ``None``.

    Looked for beside a packaged ``gaia``, in GAIA's bin folder, where the
    Windows installer puts it, then on PATH. Python's own script folders are
    never searched (see :func:`_python_script_dirs`).
    """
    from gaia.config import gaia_home
    from gaia.frozen import is_frozen

    suffix = ".exe" if sys.platform == "win32" else ""
    folders: List[Path] = []
    if is_frozen():
        folders.append(Path(sys.executable).parent)
    folders.append(gaia_home() / "bin")
    install_dir = _install_dir()
    if install_dir is not None:
        folders.append(install_dir)
    not_the_tui = [] if is_frozen() else _python_script_dirs()
    for name in TERMINAL_UI_NAMES:
        for folder in folders:
            candidate = folder / f"{name}{suffix}"
            if candidate.is_file():
                return candidate
        on_path = shutil.which(name)
        if on_path and Path(on_path).resolve().parent not in not_the_tui:
            return Path(on_path).resolve()
    return None


def bare_launch_command(tui: Path) -> List[str]:
    """The command a bare ``gaia`` runs, and why on stderr when it isn't gaiacpp.

    gaiacpp is named for this launch when it is on this PC. When it isn't, the
    terminal UI starts on the saved program and says how to get gaiacpp there.
    """
    from gaia.daemon.sidecars import fetch

    if fetch.native_flagship(BARE_LAUNCH_HARNESS) is not None:
        return [str(tui), "--agent-program", BARE_LAUNCH_HARNESS]
    print(
        f"{BARE_LAUNCH_HARNESS} is not on this PC yet, so the terminal UI is starting "
        f"on your saved agent program. Type /agent {BARE_LAUNCH_HARNESS} there to "
        "download it.",
        file=sys.stderr,
    )
    return [str(tui)]


def run(command: List[str]) -> int:
    """Run the terminal UI in this terminal and return its exit code."""
    try:
        return subprocess.call(command, env=os.environ.copy())
    except OSError as e:
        raise RuntimeError(f"Could not start the terminal UI {command[0]}: {e}") from e
