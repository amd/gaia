# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run git for the session panel, and find the repositories a chat changed.

Commits, pushes and pull requests are the agent's work in the chat; nothing
here makes them.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, List, Optional, Tuple

from gaia.agents.base import file_snapshots
from gaia.automations.checks import program_on_path
from gaia.logger import get_logger
from gaia.utils.process_tree import kill_tree, popen_kwargs

from .database import ChatDatabase

logger = get_logger(__name__)

_TIMEOUT_S = 120
_GIT_PLACE_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)


class GitActionError(RuntimeError):
    """A git command the session panel ran that failed or was refused."""


def _git_exe() -> str:
    exe = program_on_path("git")
    if exe is None:
        raise GitActionError(
            "Git is not installed or not on PATH. Install it from "
            "https://git-scm.com/downloads and restart GAIA."
        )
    return exe


def _shown(argv: List[str]) -> str:
    """The command as a person would name it: ``git worktree add``."""
    words = [Path(argv[0]).stem]
    rest = iter(argv[1:])
    for arg in rest:
        if arg == "-c":
            next(rest, None)  # a setting GAIA passed, not the command
        elif not arg.startswith("-"):
            words.append(arg)
        elif len(words) > 1:
            break
        if len(words) == 3:
            break
    return " ".join(words)


_TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}


def _exec(
    argv: List[str],
    cwd: str,
    stdin: Optional[Any] = None,
    literal: bool = True,
    raw: bool = False,
    timeout: float = _TIMEOUT_S,
) -> "subprocess.CompletedProcess":
    """Run *argv* and hand back its exit code and output, whatever they are.

    *raw* passes bytes both ways: text mode rewrites line endings on Windows,
    which a patch must keep exactly.
    """
    env = dict(os.environ)
    # A credential or sign-in question nobody can answer must fail, not wait.
    env["GIT_TERMINAL_PROMPT"] = "0"
    # git's messages are matched as text, so they stay in English.
    env["LANGUAGE"] = "en"
    # Inherited, these would point every command at another repository.
    for name in _GIT_PLACE_ENV:
        env.pop(name, None)
    env["GH_PROMPT_DISABLED"] = "1"
    if literal:
        # File names are names, never patterns: `*` must not stage the repo.
        env["GIT_LITERAL_PATHSPECS"] = "1"
    else:
        env.pop("GIT_LITERAL_PATHSPECS", None)
    try:
        # Not a `with`: leaving one waits for whatever still holds git's output.
        proc = subprocess.Popen(  # pylint: disable=consider-using-with
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **popen_kwargs(),
            **({} if raw else _TEXT),
        )
    except OSError as e:
        raise GitActionError(f"Could not run {argv[0]}: {e}") from e
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        # git's own children too: one left running keeps writing files.
        kill_tree(proc)
        raise GitActionError(
            f"`{_shown(argv)}` took longer than {timeout} s and was stopped."
        ) from e
    except BaseException:
        kill_tree(proc)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _run(
    argv: List[str],
    cwd: str,
    stdin: Optional[str] = None,
    ok_codes: Tuple[int, ...] = (0,),
    literal: bool = True,
    timeout: float = _TIMEOUT_S,
) -> str:
    proc = _exec(argv, cwd, stdin=stdin, literal=literal, timeout=timeout)
    if proc.returncode not in ok_codes:
        detail = (proc.stderr or proc.stdout).strip()
        raise GitActionError(f"`{_shown(argv)}` failed: {detail[:800]}")
    # Leading space is meaningful: `git status --porcelain` starts lines with it.
    return proc.stdout.rstrip()


def _read_git_argv(git: str, *args: str) -> List[str]:
    """Git read argv with repo hooks and fsmonitor disabled for unasked calls."""
    return [
        git,
        "-c",
        "core.fsmonitor=false",
        "-c",
        f"core.hooksPath={os.devnull}",
        *args,
    ]


def _toplevel(folder: str) -> Optional[str]:
    try:
        return str(
            Path(
                _run(_read_git_argv(_git_exe(), "rev-parse", "--show-toplevel"), folder)
            )
        )
    except GitActionError as e:
        if "not a git repository" not in str(e).lower():
            # Not "no repository": git refused or timed out, and the reason must be findable.
            logger.warning(
                "Could not tell whether %s is in a git repository: %s", folder, e
            )
        return None


def _existing_parent(path: str) -> Optional[str]:
    p = Path(path).parent
    while not p.is_dir():
        if p.parent == p:
            return None
        p = p.parent
    return str(p)


def _changed_by_chat(db: ChatDatabase, session_id: str) -> List[str]:
    """The chat's changed files, minus any in a folder the user removed."""
    from . import session_environment

    withheld = session_environment.load(db, session_id)["withheld"]
    return [
        f["path"]
        for f in file_snapshots.session_changes(session_id)["files"]
        if not any(session_environment.within(f["path"], w) for w in withheld)
    ]
