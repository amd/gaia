# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
When an added skill and one of GAIA's own cover the same service.

GAIA uses its own until the person picks the added one (:func:`use_instead`). The
record holds both lists, ``overlaps`` and ``replaces``, and gaiacpp follows them.
"""

from __future__ import annotations

import re
from pathlib import Path

from gaia.skills.errors import SkillNotFoundError, SkillValidationError
from gaia.skills.human_only import require_user_terminal
from gaia.skills.lock import LockEntry, SkillLock

#: Words that name a service -> GAIA's own skills for it.
SERVICES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (
        re.compile(r"\b(?:e-?mails?|mailbox|inbox|outlook mail|gmail)\b", re.I),
        ("inbox-triage", "send-email"),
    ),
    (re.compile(r"\bcalendars?\b", re.I), ("calendar",)),
    (re.compile(r"\bgithub\b", re.I), ("github-triage",)),
)


def overlaps_with(name: str, description: str) -> list[str]:
    """GAIA's own skills that cover a service *name* or *description* mentions."""
    text = f"{name.replace('-', ' ')} {description}"
    found: list[str] = []
    for words, skills in SERVICES:
        if words.search(text):
            found += [s for s in skills if s != name]
    return found


def use_instead(skills_root: Path, name: str, chosen: bool) -> LockEntry:
    """Use *name* instead of GAIA's own skills for the same service, or go back.

    Choosing it takes the service over from any other added skill that had it.
    """
    require_user_terminal("gaia skill access")
    with SkillLock.locked(skills_root) as lock:
        entry = lock.get(name)
        if entry is None:
            raise SkillNotFoundError(f"'{name}' is not a skill you added.")
        if chosen and not entry.overlaps:
            raise SkillValidationError(
                f"'{name}' doesn't cover anything GAIA has a skill of its own for."
            )
        entry.replaces = list(entry.overlaps) if chosen else []
        for other in lock.entries.values():
            if chosen and other.name != name:
                other.replaces = [s for s in other.replaces if s not in entry.replaces]
        lock.save()
        return entry


__all__ = ["SERVICES", "overlaps_with", "use_instead"]
