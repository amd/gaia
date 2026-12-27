# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Checks: the cheap half of a trigger.

"Alert me if main breaks" is not a summary on a timer. A check is one
read-only command the bridge runs on the schedule's interval with no model in
the loop; GAIA is woken only when what the check prints changes.

The bridge runs it unattended for as long as the trigger exists, so the set
is deliberately small: a GitHub read through ``gh`` (its policy's read tier,
naming the repository, never paginating) or one of ``gaia discord``'s own
reads such as ``ci-status``. Nothing that runs code, touches local files or
depends on the folder it starts in.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

#: A check that has not answered by then is reported as failing.
CHECK_TIMEOUT_SECONDS = 60
#: Kept, compared and shown to the agent; past it the output is clipped.
MAX_OUTPUT_CHARS = 4000
#: The CLIs a check may call, each only within its policy's read tier.
CHECK_BINARIES = frozenset({"gh", "gaia"})

_RULE = (
    "A check runs on its own every few minutes, so it must be one GitHub read "
    "— `gaia automation ci-status --repo OWNER/REPO --branch main`, or a gh read "
    "naming the repo, like `gh pr view 12 --repo OWNER/REPO --json "
    "reviewDecision --jq .reviewDecision`."
)


class CheckError(ValueError):
    """A check GAIA will not run unattended; the message says what to write."""


def check_argv(command: str) -> List[str]:
    """The argv of *command* if it may run as a check; raises ``CheckError``."""
    from gaia.agents.tools.shell_tools import _parse_line
    from gaia.skills.binaries import (
        BINARY_POLICIES,
        normalize_binary,
        policy_argv,
        validate_invocation,
    )

    command = (command or "").strip()
    if not command:
        raise CheckError(f"--check is empty. {_RULE}")
    steps, error = _parse_line(command)
    if error is not None or len(steps) != 1 or len(steps[0].segments) != 1:
        raise CheckError(f"`{command}` is not a single command. {_RULE}")
    argv = list(steps[0].segments[0])
    binary = normalize_binary(argv[0])
    if argv[0] != binary or binary not in CHECK_BINARIES:
        raise CheckError(f"`{command}` is not a GitHub read. {_RULE}")
    if validate_invocation(BINARY_POLICIES[binary], policy_argv(argv)) is not None:
        raise CheckError(f"`{command}` is not a read. {_RULE}")
    if binary == "gh":
        if "--paginate" in argv:
            raise CheckError(f"`{command}` pages through everything. {_RULE}")
        names_repo = any(
            a in ("-R", "--repo") or a.startswith("--repo=") for a in argv
        ) or (len(argv) > 2 and argv[1] == "api" and argv[2].startswith("repos/"))
        if not names_repo:
            raise CheckError(
                f"`{command}` does not name the repository, so it would depend on "
                f"the folder the bridge runs in. {_RULE}"
            )
    return argv


#: Where macOS keeps stubs that open the "install developer tools" dialog when
#: run on a Mac without them, instead of running the program.
MACOS_TOOL_STUB_DIR = "/usr/bin"
_MACOS_TOOL_STUBS = frozenset(
    {"git", "python3", "pip3", "make", "cc", "c++", "gcc", "g++", "clang", "clang++"}
    | {"swift", "swiftc", "lldb"}
)
_developer_tools_present: Optional[bool] = None


def _macos_developer_tools_present() -> bool:
    """Whether ``xcode-select -p`` names a developer folder; it never opens the dialog.

    Only a yes is kept, so tools installed while GAIA runs are seen.
    """
    global _developer_tools_present
    if not _developer_tools_present:
        try:
            done = subprocess.run(
                ["/usr/bin/xcode-select", "-p"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        _developer_tools_present = done.returncode == 0
    return bool(_developer_tools_present)


def _is_macos_tool_stub(candidate: str, name: str) -> bool:
    """A /usr/bin stub on a Mac with no developer tools: running it asks to install them."""
    return (
        sys.platform == "darwin"
        and name in _MACOS_TOOL_STUBS
        and os.path.dirname(candidate) == MACOS_TOOL_STUB_DIR
        and not _macos_developer_tools_present()
    )


def program_on_path(name: str, search_path: Optional[str] = None) -> Optional[str]:
    """Where PATH alone finds program *name*: never the current folder.

    ``shutil.which`` looks in the current folder first on Windows, so a
    planted ``gh.exe`` there would run instead. Relative PATH entries, and
    one that is the current folder, are skipped for the same reason.
    *search_path* defaults to this process's PATH.
    """
    if os.sep in name or (os.altsep and os.altsep in name) or ":" in name:
        return None
    path = os.environ.get("PATH", "") if search_path is None else search_path
    here = os.path.normcase(os.path.realpath(os.getcwd()))
    if os.name == "nt":
        listed = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
        suffixes = [ext.lower() for ext in listed if ext]
        if os.path.splitext(name)[1].lower() in suffixes:
            suffixes = ["", *suffixes]
    else:
        suffixes = [""]
    for entry in path.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        if os.path.normcase(os.path.realpath(entry)) == here:
            continue
        for suffix in suffixes:
            candidate = os.path.join(entry, name + suffix)
            # A stub is passed over, so nothing GAIA runs on its own pops up Apple's installer.
            if (
                os.path.isfile(candidate)
                and os.access(candidate, os.X_OK)
                and not _is_macos_tool_stub(candidate, name)
            ):
                return candidate
    return None


def _program(name: str, env: Optional[Dict[str, str]]) -> Optional[str]:
    program = program_on_path(name, (env or {}).get("PATH"))
    # A .cmd or .bat launcher runs through cmd.exe, which re-reads its arguments.
    if program and os.name == "nt" and not program.lower().endswith(".exe"):
        return None
    return program


def run_check(command: str, env: Optional[Dict[str, str]] = None) -> Tuple[bool, str]:
    """Run *command* as a check: ``(succeeded, output)``.

    A check that exits non-zero but prints something has still answered
    (``gh pr checks`` exits 1 while checks fail); one that prints nothing has
    failed, and the output is then what went wrong, for the user.
    """
    try:
        argv = check_argv(command)
    except CheckError as e:
        return False, str(e)
    program = _program(argv[0], env)
    if program is None:
        return False, f"`{argv[0]}` is not installed on this PC as a program."
    try:
        proc = subprocess.run(  # nosec B603 - argv from check_argv, no shell
            [program, *argv[1:]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CHECK_TIMEOUT_SECONDS,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"`{command}` did not finish within {CHECK_TIMEOUT_SECONDS}s."
    except OSError as e:
        return False, f"`{command}` could not start: {e}"
    output = (proc.stdout or "").strip()
    if proc.returncode != 0 and not output:
        detail = (proc.stderr or "").strip()[:500]
        return False, f"`{command}` exited with {proc.returncode}: {detail}"
    return True, _clip(output)


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n… ({len(text) - MAX_OUTPUT_CHARS} more chars)"
