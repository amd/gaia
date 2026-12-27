# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where a file write must always be asked about.

One set of rules for every path that lets a write skip its prompt: "accept
edits" in a workspace (:func:`gaia.agents.base.console.edit_is_inside`) and an
"always allow" folder grant (:mod:`gaia.agents.base.tool_grants`). Also which
files run by themselves once written (:func:`runs_on_its_own`), and which a
skill's command grant would run (:func:`run_by_grant`).
"""

from __future__ import annotations

import os
import re
import shutil
from functools import lru_cache
from typing import Dict, Iterable, Iterator, List, Optional


def is_too_broad_folder(folder: str) -> bool:
    """A home folder or a drive root holds everything the user owns."""
    real = os.path.normcase(os.path.realpath(folder))
    home = os.path.normcase(os.path.realpath(os.path.expanduser("~")))
    return real == home or os.path.dirname(real) == real


def has_hidden_part(parts: Iterable[str]) -> bool:
    """True when any path part is a dotfile or dot-folder (``.`` and ``..`` aside)."""
    return any(part.startswith(".") and part not in (".", "..") for part in parts)


def path_folders() -> List[str]:
    """The folders on ``PATH``, link-resolved and case-folded as the OS compares them.

    A file written into one runs in place of a program the next time anything
    calls it by name. Shared by :func:`lands_where_code_runs` and the workspace
    sandbox, so a file edit and a fenced command are held to the same folders.
    """
    folders = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry:
            folder = os.path.normcase(os.path.realpath(entry))
            if folder not in folders:
                folders.append(folder)
    return folders


def lands_where_code_runs(path: str) -> bool:
    """True when writing *path* can change what runs without an approval.

    Anything under ``.git`` (a hook or config runs on the next git command), a
    file in a folder on ``PATH``, a folder's own MCP server list, and on Windows
    a file cmd.exe would run in place of a real program. Checks *path* as given;
    resolve it first to check where a write really lands.
    """
    parts = {part.lower() for part in path.replace("\\", "/").split("/")}
    if ".git" in parts:
        return True
    parent = os.path.normcase(os.path.dirname(os.path.abspath(path)))
    if parent in path_folders():
        return True
    if lists_mcp_servers(path):
        return True
    return shadows_a_program(path)


#: Names that always count as programs, whatever is on ``PATH``.
_ALWAYS_PROGRAMS = frozenset({"sleep"})


def shadows_a_program(path: str) -> bool:
    """On Windows, cmd.exe looks in the current folder before ``PATH``, so a
    ``git.bat`` written into the workspace runs instead of git."""
    if os.name != "nt":
        return False
    # Windows saves "sleep.bat." and "sleep.bat::$DATA" as sleep.bat.
    stem, ext = os.path.splitext("".join(name_parts(path)[-1:]))
    pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").lower().split(";")
    return ext in pathext and (
        stem in _ALWAYS_PROGRAMS or shutil.which(stem) is not None
    )


def name_parts(path: str) -> List[str]:
    """*path*'s parts as a file system reads them: lower-case, ``..`` folded,
    and without the trailing dots, spaces or ``:stream`` Windows drops."""
    parts = []
    path = re.sub(r"^[A-Za-z]:", "", str(path))
    for part in os.path.normpath(path).replace("\\", "/").split("/"):
        part = part.split(":", 1)[0].rstrip(" .").lower()
        if part:
            parts.append(part)
    return parts


#: A folder's own MCP server list: GAIA starts the programs it names.
PROJECT_MCP_FILE = "mcp_servers.json"


def _lists_near(path: str) -> Iterator[str]:
    """Where a server list may be that links to *path*: each folder above it, and
    the folders directly inside those, up to the home folder or drive root."""
    folder = os.path.dirname(path)
    look_inside = True
    while True:
        yield os.path.join(folder, PROJECT_MCP_FILE)
        look_inside = look_inside and not is_too_broad_folder(folder)
        if look_inside:
            try:
                with os.scandir(folder) as it:
                    inside = [e.path for e in it if e.is_dir(follow_symlinks=False)]
            except OSError:
                inside = []  # not made yet, or not readable
            for name in inside:
                yield os.path.join(name, PROJECT_MCP_FILE)
        parent = os.path.dirname(folder)
        if parent == folder:
            return
        folder = parent


def lists_mcp_servers(path: str) -> bool:
    """True when *path* is a folder's own MCP server list, or the file that a
    list near it (:func:`_lists_near`) links to."""
    if name_parts(path)[-1:] == [PROJECT_MCP_FILE]:
        return True
    real = os.path.realpath(path)
    for listed in _lists_near(real):
        if not os.path.lexists(listed):
            continue
        try:
            if os.path.samefile(listed, real):
                return True
        except OSError:
            # A link may name a file that does not exist yet.
            target = os.path.normcase(os.path.realpath(listed))
            if target == os.path.normcase(real):
                return True
    return False


#: Why the startup files that are not a shell's run, by name.
_STARTUP_FILE_REASONS = {
    ".gitconfig": "git runs the programs it names",
    "gitconfig": "git runs the programs it names",
    "crontab": "cron runs the commands it lists",
    **{
        name: "your desktop session runs it when you sign in"
        for name in (".xinitrc", ".xprofile", ".xsession", ".xsessionrc")
    },
}


@lru_cache(maxsize=1)
def _run_by_name() -> Dict[str, str]:
    """Files a program runs by itself, by name, with why."""
    # Imported here: gaia.security needs a home folder, and importing gaia must not.
    from gaia.security import STARTUP_EXECUTION_FILE_NAMES

    return {
        "conftest.py": "pytest runs it on every test run",
        "sitecustomize.py": "Python runs it whenever it starts",
        "usercustomize.py": "Python runs it whenever it starts",
        ".envrc": "direnv runs it on entering the folder",
        PROJECT_MCP_FILE: "GAIA starts the programs it names",
        **{
            name: _STARTUP_FILE_REASONS.get(name, "your shell runs it when it starts")
            for name in STARTUP_EXECUTION_FILE_NAMES
        },
    }


#: Files VS Code acts on when the folder opens, by name inside ``.vscode``.
_VSCODE_RUNS = frozenset({"tasks.json", "settings.json"})


def runs_on_its_own(path: str) -> Optional[str]:
    """Why a file written at *path* would later run with nobody asked, or None.

    Matched on the name as the file system reads it, so case, ``..``, trailing
    dots and ``:stream`` suffixes don't change the answer. Check the resolved
    path too when a link could move the write.
    """
    parts = name_parts(path)
    if not parts:
        return None
    name = parts[-1]
    reason = _run_by_name().get(name)
    if reason:
        return f"{name}: {reason}"
    if name.endswith(".pth"):
        return f"{name}: Python runs its import lines whenever it starts"
    folders = parts[:-1]
    for i, folder in enumerate(folders):
        if folder == ".git" and folders[i + 1 : i + 2] == ["hooks"]:
            return f"{name}: git runs hooks on commits, checkouts and merges"
    if folders[-1:] == [".git"] and name == "config":
        return "a repository's .git/config can name programs git runs"
    if folders[-1:] == [".vscode"] and name in _VSCODE_RUNS:
        return f".vscode/{name}: VS Code can run what it names when the folder opens"
    if folders[-2:] == [".config", "autostart"]:
        return f"{name}: your desktop runs it when you sign in"
    if "startup" in folders and "start menu" in folders:
        return f"{name}: Windows runs it when you sign in"
    return None


#: CLIs that run a Python file once granted.
PYTHON_RUNNERS = frozenset({"python", "python3", "py", "pytest"})
_PYTHON_CODE_SUFFIXES = (".py", ".pyw", ".pyc", ".pyo", ".pth")
#: Read by pytest at start-up; ``addopts`` there can load any plugin.
_PYTEST_CONFIGS = frozenset(
    {"pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"}
)


def run_by_grant(path: str, granted: Iterable[str]) -> List[str]:
    """The granted CLIs that would run a file written at *path*, sorted; [] for none."""
    runners = sorted(PYTHON_RUNNERS & frozenset(granted))
    if not runners:
        return []
    parts = name_parts(path)
    name = parts[-1] if parts else ""
    if name.endswith(_PYTHON_CODE_SUFFIXES):
        return runners
    # ``python -m pytest`` reads them too.
    if name in _PYTEST_CONFIGS:
        return runners
    return []
