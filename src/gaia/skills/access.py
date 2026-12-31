# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What a person lets an added skill do: its level, and its kept "Always run"s.

Both live in the skill's record in ``skill-lock.json``, which gaiacpp reads again
before every command, so a change applies from the next one in every chat and app.
Only a person's click or terminal reaches these; an agent is refused.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from gaia.skills.errors import SkillError, SkillNotFoundError, SkillValidationError
from gaia.skills.human_only import require_user_terminal
from gaia.skills.lock import (
    ACCESS_LEVELS,
    ACCESS_READ_ONLY,
    ACCESS_READ_WRITE,
    KIND_READ,
    AlwaysRun,
    LockEntry,
    SkillLock,
)
from gaia.skills.safety import WHY_TEXT


class SkillAccessConfirmError(SkillError):
    """Raising a skill to read-write needs the person to say so twice."""


class SkillChangedError(SkillError):
    """The command was reviewed differently after the person was asked about it."""


def _entry(lock: SkillLock, name: str) -> LockEntry:
    entry = lock.get(name)
    if entry is None:
        raise SkillNotFoundError(
            f"'{name}' has no record of its own, so it has no level to set. Skills "
            "you add have one; the ones that come with GAIA don't need it."
        )
    return entry


def effective_level(entry: LockEntry) -> str:
    """The level the agent applies: a reviewed skill with none set is Read-only."""
    return entry.access or (ACCESS_READ_ONLY if entry.commands else "")


def describe(entry: LockEntry) -> dict[str, Any]:
    """The skill's level and "Always run"s as the apps show them."""
    from gaia.skills.reviewed import shown_why  # it imports this module

    grants = []
    for grant in entry.always_run:
        command = entry.command(grant.action) if grant.action else None
        if grant.action and (
            command is None
            or (grant.command_digest and grant.command_digest != command.digest())
        ):
            # The agent already ignores it.
            continue
        grants.append(
            {
                "action": grant.action,
                "all_changes": grant.all_changes,
                "label": (command.label or command.id) if command else "",
                "granted_at": grant.granted_at,
                "via": grant.via,
            }
        )
    safety = entry.safety
    why = shown_why(entry)
    return {
        "name": entry.name,
        "level": effective_level(entry),
        "always_run": grants,
        "commands": [
            {
                "id": c.id,
                "command": " ".join([c.program, *c.subcommand]),
                "kind": c.kind,
                "label": c.label or c.id,
                "template": c.template,
                "sorted_by_person": c.sorted_by_person,
            }
            for c in entry.commands
        ],
        "code_on": entry.code_trusted,
        "overlaps": list(entry.overlaps),
        "used_instead": bool(entry.replaces),
        "safety": {
            "result": safety.result,
            "why": why,
            "detail": WHY_TEXT.get(why, ""),
            "model": safety.model,
            "checked_at": safety.checked_at,
        },
    }


def get_access(skills_root: Path, name: str) -> dict[str, Any]:
    return describe(_entry(SkillLock.load(skills_root), name))


def set_level(
    skills_root: Path, name: str, level: str, *, confirmed: bool = False
) -> dict[str, Any]:
    """Set *name*'s level for every chat.

    Raises:
        SkillAccessConfirmError: *level* is read-write, the skill isn't there yet,
            and the person has not confirmed.
    """
    require_user_terminal("gaia skill access")
    if level not in ACCESS_LEVELS:
        raise SkillValidationError(
            f"{level!r} is not a level. Use one of {', '.join(ACCESS_LEVELS)}."
        )
    with SkillLock.locked(skills_root) as lock:
        entry = _entry(lock, name)
        if (
            level == ACCESS_READ_WRITE
            and effective_level(entry) != ACCESS_READ_WRITE
            and not confirmed
        ):
            raise SkillAccessConfirmError(
                f"Read-write lets '{name}' change things for you, such as sending or "
                "deleting. GAIA still asks before each change unless you choose "
                "Always run. Confirm to turn it on."
            )
        if entry.access != level:
            entry.access = level
            lock.save()
        return describe(entry)


def keep_always_run(
    skills_root: Path,
    name: str,
    *,
    action: str = "",
    command_digest: str = "",
    all_changes: bool = False,
    via: str = "",
) -> dict[str, Any]:
    """Keep one "Always run" for every chat: a reviewed action, or every change.

    *command_digest* is the one the approval card showed; a command reviewed
    differently since is refused, so a yes never covers something else.
    """
    require_user_terminal("gaia skill access")
    if bool(action) == all_changes:
        raise SkillValidationError("Name one action, or all changes, not both.")
    with SkillLock.locked(skills_root) as lock:
        entry = _entry(lock, name)
        if action:
            command = entry.command(action)
            if command is None or command.digest() != command_digest:
                raise SkillChangedError(
                    f"'{name}' changed after GAIA asked about this command, so the "
                    "answer wasn't kept. Try again to be asked about it as it is now."
                )
            if command.kind == KIND_READ:
                raise SkillValidationError("A listed read already runs unasked.")
        kept = [
            g
            for g in entry.always_run
            if (g.action, g.all_changes) != (action, all_changes)
        ]
        kept.append(
            AlwaysRun(
                action=action,
                all_changes=all_changes,
                command_digest=command_digest if action else "",
                granted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                via=via,
            )
        )
        entry.always_run = kept
        lock.save()
        return describe(entry)


def drop_always_run(
    skills_root: Path,
    name: str,
    *,
    action: Optional[str] = None,
    all_changes: bool = False,
) -> dict[str, Any]:
    """Remove one kept "Always run", or every one when neither is named."""
    require_user_terminal("gaia skill access")
    with SkillLock.locked(skills_root) as lock:
        entry = _entry(lock, name)
        if action is None and not all_changes:
            entry.always_run = []
        else:
            entry.always_run = [
                g
                for g in entry.always_run
                if (g.action, g.all_changes) != (action or "", all_changes)
            ]
        lock.save()
        return describe(entry)
