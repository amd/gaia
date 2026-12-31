# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Keep a skill someone added from their own files from being shared by accident.

An added skill may belong to the person or their organization, so it is private
until they say otherwise (``gaia skill private <name> --off``). Export and publish
refuse a private skill, and the diagnostics bundle leaves out every log line that
names one, its files or its commands.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Optional

from gaia.skills.errors import SkillError, SkillNotFoundError
from gaia.skills.format import SKILL_FILENAME
from gaia.skills.human_only import require_user_terminal
from gaia.skills.lock import SOURCE_CAPTURED, LockEntry, SkillLock

MASKED = "[about a private skill, left out]"

_CODE_SUFFIXES = {".py", ".sh", ".ps1", ".bat", ".cmd", ".js", ".mjs", ".ts", ".exe"}


class SkillPrivateError(SkillError):
    """A private skill was about to be exported or published."""


def is_private(entry: LockEntry) -> bool:
    """The person's own choice, else yes for a skill added from their files or a link."""
    if entry.private is not None:
        return entry.private
    return entry.captured or entry.source == SOURCE_CAPTURED


def set_private(skills_root: Path, name: str, private: bool) -> None:
    """Record the person's choice for *name*. Only a person may make it."""
    require_user_terminal("gaia skill private")
    with SkillLock.locked(skills_root) as lock:
        entry = lock.get(name)
        if entry is None:
            raise SkillNotFoundError(
                f"No added skill named '{name}'. 'gaia skill list' shows the skills "
                "on this PC; only an added one can be private."
            )
        entry.private = private
        lock.save()


def refuse_private(
    skills_root: Path, action: str, *, name: str, directory: Path
) -> None:
    """Raise if *directory* is a private skill, or a copy of one under any name."""
    from gaia.skills.audit.findings import content_digest

    entries = [e for e in SkillLock.load(skills_root).entries.values() if is_private(e)]
    if not entries:
        return
    here = Path(directory).resolve()
    digest = content_digest(here)
    for entry in entries:
        home = (Path(skills_root) / entry.name).resolve()
        same = entry.name == name or here == home or home in here.parents
        if same or (entry.content_digest and entry.content_digest == digest):
            raise SkillPrivateError(
                f"Skill '{entry.name}' is private, so GAIA won't {action} it: it was "
                "added from someone's own files and may not be yours to share. If it "
                f"is, run 'gaia skill private {entry.name} --off' first."
            )


class PrivateSkillMask:
    """Takes private skills out of text that is about to leave this PC."""

    def __init__(self, words: Iterable[str]) -> None:
        self._pattern: Optional[re.Pattern[bytes]] = None
        found = sorted({w for w in words if w}, key=len, reverse=True)
        if found:
            self._pattern = re.compile(b"|".join(map(_spelled, found)), re.IGNORECASE)

    def lines(self, data: bytes) -> bytes:
        """*data* with every line that names a private skill replaced whole."""
        if self._pattern is None:
            return data
        out, pos = [], 0
        while (hit := self._pattern.search(data, pos)) is not None:
            start = max(data.rfind(b"\n", 0, hit.start()) + 1, pos)
            end = data.find(b"\n", hit.end())
            out += [data[pos:start], MASKED.encode()]
            pos = len(data) if end == -1 else end
            if end == -1:
                break
        out.append(data[pos:])
        return b"".join(out)

    def json(self, data: bytes) -> bytes:
        """A JSON document with every string that names a private skill replaced."""
        if self._pattern is None or not self._pattern.search(data):
            return data
        try:
            document = json.loads(data)
        except ValueError:
            return self.lines(data)
        return json.dumps(self._value(document), indent=2, ensure_ascii=False).encode()

    def _value(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {self._value(k): self._value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._value(v) for v in value]
        if isinstance(value, str):
            return self.lines(value.encode("utf-8", "replace")).decode("utf-8")
        return value


def private_skill_mask(skills_root: Path) -> PrivateSkillMask:
    """The mask for this PC: names, files, commands and origins, removed skills too."""
    lock = SkillLock.load(skills_root)
    words = list(lock.removed_private())
    for entry in lock.entries.values():
        if not is_private(entry):
            continue
        words.append(entry.name)
        if entry.origin:
            words += [entry.origin, Path(entry.origin.replace("\\", "/")).name]
        words += [c.program for c in entry.commands]
        words += entry.sign_in_files + entry.secret_env
        folder = Path(skills_root) / entry.name
        if folder.is_dir():
            words += [
                f.relative_to(folder).as_posix()
                for f in folder.rglob("*")
                if f.is_file()
                and f.name != SKILL_FILENAME
                and f.suffix.lower() in _CODE_SUFFIXES
            ]
    return PrivateSkillMask(words)


def _spelled(word: str) -> bytes:
    """*word* as a log may write it: ``-``/``_`` and both slashes alike, on its own."""
    parts = []
    for ch in word.replace("\\", "/"):
        if ch == "/":
            parts.append(rb"[\\/]+")
        elif ch in "-_":
            parts.append(rb"[-_ ]")
        else:
            parts.append(re.escape(ch.encode("utf-8")))
    # A script counts only as written: "utils.py" is not GAIA's own "src/gaia/utils.py".
    before = (
        rb"(?<![\w\\/.-])(?:\.[\\/]+)?"
        if Path(word).suffix.lower() in _CODE_SUFFIXES and not Path(word).is_absolute()
        else rb"(?<![A-Za-z0-9])"
    )
    return before + b"".join(parts) + rb"(?![A-Za-z0-9])"
