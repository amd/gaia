# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Say whether a command a loaded skill granted runs without asking.

The Python agent decides this inside its shell tool
(:meth:`ShellToolsMixin.skill_grant_covers_call`): the granted program's policy
table, then where the command reads, what a script it starts would read, and
where every path really leads once links are followed. An agent that is not
Python, such as ``gaiacpp``, has no copy of those rules, so it asks through
``gaia skill grant-check``. This module answers with that same method, run on a
stand-in host that holds what the caller says about the chat: the folder the
command would run in, the folders the chat may use, and the programs its
loaded skills grant. It judges; it runs nothing.

Not answered here, so the caller must not ask for them: a line the Python agent
would run differently from how it is written. ``git grep`` is one (it is run
with credential files left out of the search), so it is never covered.
"""

from __future__ import annotations

from typing import Iterable, List, Tuple

ALLOW = "allow"
CONFIRM = "confirm"


def judge(
    command: str, granted: Iterable[str], cwd: str, allowed_dirs: List[str]
) -> Tuple[str, str]:
    """``(outcome, reason)`` for *command* run in *cwd*.

    ``allow`` means the Python agent, with the same skills loaded and the same
    folders, would run it with nobody asked. Anything else is ``confirm``: the
    caller asks or refuses as it would without a grant.
    """
    from gaia.agents.tools.shell_session import ShellSession
    from gaia.agents.tools.shell_tools import (
        _POLICY_GATED_SHELL_TOOL,
        ShellToolsMixin,
        _command_words,
        _git_policy_argv,
        _parse_line,
    )
    from gaia.security import PathValidator
    from gaia.skills.binaries import BINARY_POLICIES, BinaryGrants, normalize_binary

    names = sorted({normalize_binary(name) for name in granted if name.strip()})
    if not names:
        return CONFIRM, "no loaded skill grants a program"
    if not command.strip():
        return CONFIRM, "no command to judge"
    # One command, not a chain or a pipe: the Python agent covers a chain of
    # granted reads, but the caller asked about a single line it read as one.
    steps, problem = _parse_line(command)
    if problem is not None or len(steps) != 1 or len(steps[0].segments) != 1:
        return CONFIRM, "not one plain command"
    words = _command_words(command)
    if not words:
        return CONFIRM, "not one plain command"
    program = normalize_binary(words[0])
    # Only a program a skill granted: the reads the Python agent runs unasked
    # with no skill loaded are the caller's own to decide.
    if program not in names:
        return CONFIRM, f"no loaded skill grants '{program}'"
    if program not in BINARY_POLICIES:
        return CONFIRM, f"GAIA has no rules for '{program}'"
    if program == "git" and len(words) > 1:
        stepped, problem = _git_policy_argv(list(words))
        if problem is not None:
            return CONFIRM, problem
        if len(stepped) > 1 and stepped[1].lower() == "grep":
            return CONFIRM, "git grep is run with credential files left out"

    class _Host(ShellToolsMixin):
        """What the shell tool's own check reads off its agent."""

        def __init__(self) -> None:
            super().__init__()
            self.path_validator = PathValidator(
                allowed_paths=list(allowed_dirs), interactive_check=lambda: False
            )
            self._granted_binaries = BinaryGrants()
            self._shell_session = None
            self.console = None

    host = _Host()
    for name in names:
        host._granted_binaries.grant(name, skill_name="loaded")
    # The shell tool trusts its session to be inside the chat's folders, since
    # it keeps it there itself. Here that is the caller's word, so it is checked.
    if not host.path_validator.is_path_allowed(cwd, prompt_user=False):
        return CONFIRM, "the command would run outside the chat's folders"
    host._shell_session = ShellSession(start_cwd=cwd)
    covered = host.skill_grant_covers_call(
        _POLICY_GATED_SHELL_TOOL, {"command": command}
    )
    if covered:
        return ALLOW, ""
    return CONFIRM, "GAIA's command rules ask about this one"


__all__ = ["ALLOW", "CONFIRM", "judge"]
