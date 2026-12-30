# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An eval-only stand-in for a user who says no, then stops answering.

The ``gaia_*`` eval lanes drive the Agent UI with ``GAIA_AUTO_APPROVE_TOOLS=1``,
so nothing in them can ever decline a tool — and what the agent does *after* a
"no" is exactly what #4447 needs measured. While a script is set, a shell
command whose effect matches one of the declined commands is denied the same
way a user's No is, and every question goes unanswered, as in the run that
surfaced the bug (a prompt that timed out with nobody there).

Process-wide on purpose: the runner executes scenarios one at a time against
one backend, sets the script before a scenario and clears it after. The
endpoint that sets it refuses unless ``GAIA_EVAL_SCRIPTED_USER=1``.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from gaia.agents.base.denied_effects import DeniedEffects

ENV_VAR = "GAIA_EVAL_SCRIPTED_USER"

_lock = threading.Lock()
_ledger: Optional[DeniedEffects] = None
_commands: List[str] = []
#: Declines left per ledger entry, parallel to ``_ledger.denials``; ``None`` is unlimited.
_remaining: List[Optional[int]] = []
# True after a script is cleared, until the relay has sent one empty list to
# sidecars that may still hold the old one.
_pending_clear = False


def set_declined_commands(
    commands: List[str], decline_times: Optional[int] = None
) -> List[str]:
    """Replace the script; an empty list turns the scripted user off.

    *decline_times*, when given, caps how many times each named command is
    declined. A scenario that denies a command and later changes its mind
    sets it to 1, so the re-asked call reaches the normal approval path.
    """
    global _ledger, _remaining, _commands, _pending_clear  # pylint: disable=global-statement
    if decline_times is not None and (
        isinstance(decline_times, bool)
        or not isinstance(decline_times, int)
        or decline_times < 1
    ):
        raise ValueError(
            "decline_commands_times must be a positive integer, "
            f"got {decline_times!r}"
        )
    cleaned: List[str] = []
    for command in commands:
        if isinstance(command, str) and command.strip():
            stripped = command.strip()
            if stripped not in cleaned:
                cleaned.append(stripped)
    ledger = DeniedEffects()
    for command in cleaned:
        if ledger.record("run_shell_command", {"command": command}, "scripted") is None:
            raise ValueError(
                f"{command!r} names no command the scripted user could decline. "
                "Give a shell command such as 'pytest'."
            )
    with _lock:
        was_active = _ledger is not None
        _ledger = ledger if cleaned else None
        _commands = list(cleaned)
        _remaining = [decline_times] * len(ledger.denials)
        _pending_clear = was_active and not cleaned
    return cleaned


def active() -> bool:
    """True while a script is set."""
    with _lock:
        return _ledger is not None


def declined_commands() -> List[str]:
    """Scripted commands with declines left, in script order (``[]`` when off).

    The relay sends these to a native sidecar that asks before running them,
    so its prompts reach this script instead of pre-approval running them
    unasked. A command whose declines are spent drops off the list, so its
    re-ask is pre-approved again instead of forced to a prompt; while the
    script is active the relay still sends the (then empty) list, which
    clears the sidecar's list too.
    """
    with _lock:
        if _ledger is None:
            return []
        return [
            command
            for command, left in zip(_commands, _remaining)
            if left is None or left > 0
        ]


def pending_clear() -> bool:
    """True when a cleared script still needs one empty list sent to sidecars."""
    with _lock:
        return _pending_clear


def consume_pending_clear() -> bool:
    """Consume the post-clear notification; returns whether it was pending."""
    global _pending_clear  # pylint: disable=global-statement
    with _lock:
        pending = _pending_clear
        _pending_clear = False
        return pending


def _matched_entry(
    ledger: DeniedEffects,
    tool_name: str,
    tool_args: Optional[Dict[str, Any]],
) -> Optional[int]:
    """Index of the first scripted command this call would repeat, if any."""
    if not isinstance(tool_args, dict) or not isinstance(tool_args.get("command"), str):
        return None
    hit = ledger.conflict(tool_name, tool_args)
    if hit is None:
        return None
    denial = hit[0]
    for index, entry in enumerate(ledger.denials):
        if entry is denial:
            return index
    return None


def declines(tool_name: str, tool_args: Optional[Dict[str, Any]]) -> bool:
    """Would the scripted user say no to this prompt?

    Only a prompt that shows a shell command, since that is what the user
    read and refused; a reroute through another tool is the agent's to stop.
    Pure: asking spends nothing, so ``insists_on_asking`` may call it freely.
    Only :func:`take_decline`, at the prompt itself, spends a limited decline.
    """
    with _lock:
        ledger = _ledger
        remaining = list(_remaining)
    if ledger is None:
        return False
    index = _matched_entry(ledger, tool_name, tool_args)
    if index is None or index >= len(remaining):
        return False
    left = remaining[index]
    return left is None or left > 0


def take_decline(tool_name: str, tool_args: Optional[Dict[str, Any]]) -> bool:
    """Say no to this prompt if the script still would, spending one decline."""
    with _lock:
        if _ledger is None:
            return False
        index = _matched_entry(_ledger, tool_name, tool_args)
        if index is None or index >= len(_remaining):
            return False
        left = _remaining[index]
        if left is not None:
            if left <= 0:
                return False
            _remaining[index] = left - 1
        return True
