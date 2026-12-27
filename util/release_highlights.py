#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Turn a release's notes into the short "What's new" list the Agent UI shows.

Reads the bold clause that opens each ``## What's New`` and ``## Bug Fixes``
bullet of ``docs/releases/v<version>.mdx`` and adds them, with a link to the
full notes, to ``src/gaia/ui/release_highlights.json``. The file keeps the last
``HISTORY`` final releases, newest first, so an update that skips releases can
list each one it skipped. The Terminal UI embeds an identical copy
(``TUI_HIGHLIGHTS_JSON``). Both apps read it offline after an update.
``util/release_versions.py --stamp`` writes both and ``--check`` (lint) fails
when either no longer matches the notes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

HIGHLIGHTS_JSON = "src/gaia/ui/release_highlights.json"
TUI_HIGHLIGHTS_JSON = "tui/internal/whatsnew/release_highlights.json"
HIGHLIGHTS_FILES = (HIGHLIGHTS_JSON, TUI_HIGHLIGHTS_JSON)
NOTES_DIR = "docs/releases"
NOTES_URL = "https://amd-gaia.ai/docs/releases/v{version}"

MAX_NEW = 5
MAX_FIXED = 3
# Final releases kept, so an update that skipped several can still list them.
HISTORY = 10

_SECTIONS = {"What's New": "new", "Bug Fixes": "fixed"}
_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_BOLD_LEAD = re.compile(r"^\*\*(.+?)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_FINAL = re.compile(r"^\d+(?:\.\d+)*$")


class HighlightsError(Exception):
    """The notes can't be turned into highlights."""


def notes_path(version: str) -> str:
    return f"{NOTES_DIR}/v{version}.mdx"


def _plain(text: str) -> str:
    text = _LINK.sub(r"\1", text).replace("`", "").replace("\\<", "<")
    text = text.replace("\\{", "{").strip()
    return text[:-1].rstrip() if text.endswith(".") else text


def _bullets(mdx: str) -> dict[str, list[str]]:
    """Each section's bullets, continuation lines joined on."""
    found: dict[str, list[str]] = {}
    section = None
    for line in mdx.splitlines():
        heading = _HEADING.match(line)
        if heading:
            section = _SECTIONS.get(heading.group(1))
            if section:
                found[section] = []
            continue
        if section is None:
            continue
        if line.startswith("- "):
            found[section].append(line[2:].strip())
        elif line.startswith(" ") and line.strip() and found[section]:
            found[section][-1] += " " + line.strip()
    return found


def highlights(mdx: str, version: str, source: str = "") -> dict:
    """The JSON object the app shows for *version*, from its notes text."""
    where = source or notes_path(version)
    found = _bullets(mdx)
    if not found:
        raise HighlightsError(
            f"{where} has neither a '## What's New' nor a '## Bug Fixes' section, "
            "so there is nothing to show after the update. Add them (see the "
            "gaia-release skill's Notes format)."
        )
    clauses: dict[str, list[str]] = {}
    for section, bullets in found.items():
        clauses[section] = []
        for bullet in bullets:
            m = _BOLD_LEAD.match(bullet)
            if not m:
                raise HighlightsError(
                    f"{where}: a bullet does not open with a bold clause, which "
                    f"the What's new list shows: '- {bullet[:80]}'. Start it with "
                    "**what the user can now do** (gaia-release Notes format)."
                )
            clauses[section].append(_plain(m.group(1)))
    new, fixed = clauses.get("new", []), clauses.get("fixed", [])
    return {
        "version": version,
        "url": NOTES_URL.format(version=version),
        "new": new[:MAX_NEW],
        "fixed": fixed[:MAX_FIXED],
        "more": max(0, len(new) - MAX_NEW) + max(0, len(fixed) - MAX_FIXED),
    }


def render(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def releases(data: object, source: str) -> list[dict]:
    """Every release a highlights file lists, in either shape it has had.

    Before the history was kept, the file held one release's object.
    """
    if isinstance(data, dict) and isinstance(data.get("releases"), list):
        items = data["releases"]
    elif isinstance(data, dict) and "version" in data:
        items = [data]
    else:
        raise HighlightsError(
            f"{source} holds neither a 'releases' list nor a single release. "
            "Restore it from git, or delete it and run `python util/release_versions.py --stamp`."
        )
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("version"), str):
            raise HighlightsError(
                f"{source} lists an entry without a version: {item!r}. Delete it "
                "and run `python util/release_versions.py --stamp`."
            )
    return items


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def merge(existing: list[dict], entry: dict) -> dict:
    """*entry* added to *existing*: finals only, newest first, ``HISTORY`` kept."""
    kept = [
        r
        for r in existing
        if r["version"] != entry["version"] and _FINAL.match(r["version"])
    ]
    kept.append(entry)
    kept.sort(key=lambda r: _key(r["version"]), reverse=True)
    return {"releases": kept[:HISTORY]}


def expected_text(root: Path, version: str) -> str:
    """What every ``HIGHLIGHTS_FILES`` must hold for *version*: the committed
    history with *version*'s list from its notes added. Raises HighlightsError."""
    rel = notes_path(version)
    try:
        mdx = (root / rel).read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise HighlightsError(
            f"{rel}: file not found. The release notes land with the version bump "
            "(gaia-release skill, Phase 1)."
        ) from e
    entry = highlights(mdx, version, rel)
    try:
        raw = (root / HIGHLIGHTS_JSON).read_text(encoding="utf-8")
    except FileNotFoundError:
        return render(merge([], entry))
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise HighlightsError(
            f"{HIGHLIGHTS_JSON} is not valid JSON ({e}). Restore it from git; "
            "deleting it drops the earlier releases' lists."
        ) from e
    return render(merge(releases(data, HIGHLIGHTS_JSON), entry))
