# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
What each added skill did, and who changed what it may do.

gaiacpp adds a line for every command of an added skill, in whichever app the chat
runs (``appendSkillActivity`` in ``cpp/src/skill_record.cpp``); :func:`note` adds one
for a person's own change, such as a new level, marked with the paired phone it came
from. The list stays on this PC, beside the skills' record.

It is also evidence for the skill's health: a lookup that ran shows the skill works,
and a refused sign-in shows it is signed out, without asking the service again.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from gaia.credential_shapes import redact_credentials
from gaia.logger import get_logger

log = get_logger(__name__)

ACTIVITY_FILENAME = "skill-activity.jsonl"
MAX_LINES = 200
#: A person's change to a skill; gaiacpp's lines are ``read``, ``change`` or ``irreversible``.
KIND_SETTING = "setting"
OUTCOMES = ("ran", "failed", "not_approved", "not_done")

_TEXTS = ("at", "skill", "action", "kind", "text", "outcome", "why", "chat", "by")


def _files(skills_root: Path) -> list[Path]:
    file = Path(skills_root) / ACTIVITY_FILENAME
    return [file.with_name(file.name + ".1"), file]


def _lines(skills_root: Path) -> Iterator[dict[str, Any]]:
    """Every readable line, oldest first. A half-written one is passed over."""
    for file in _files(skills_root):
        try:
            text = file.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        for raw in text.splitlines():
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and isinstance(data.get("skill"), str):
                yield data


def note(skills_root: Path, name: str, text: str, *, by: str) -> None:
    """Add a person's own change to *name*, made from *by* (``desktop``, a phone's id)."""
    line = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "skill": name,
        "kind": KIND_SETTING,
        "text": redact_credentials(text)[:300],
        "outcome": "ran",
        "by": by,
    }
    file = Path(skills_root) / ACTIVITY_FILENAME
    with open(file, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")


def recent(
    skills_root: Path, name: str, limit: int = MAX_LINES
) -> list[dict[str, Any]]:
    """The last things *name* did or had changed, newest first."""
    found = [line for line in _lines(skills_root) if line["skill"] == name]
    out = []
    for line in reversed(found[-max(0, min(limit, MAX_LINES)) :]):
        shown = {
            key: line[key] if isinstance(line.get(key), str) else "" for key in _TEXTS
        }
        shown["signed_out"] = line.get("signed_out") is True
        out.append(shown)
    return out


def forget(skills_root: Path, name: str) -> None:
    """Drop every line about *name*, when the skill is removed."""
    for file in _files(skills_root):
        if not file.is_file():
            continue
        kept = []
        for raw in file.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("skill") != name:
                kept.append(raw)
        # Rewritten in place: gaiacpp may hold it open to add a line.
        with open(file, "w", encoding="utf-8", newline="\n") as handle:
            handle.writelines(line + "\n" for line in kept)


__all__ = ["ACTIVITY_FILENAME", "KIND_SETTING", "OUTCOMES", "forget", "note", "recent"]
