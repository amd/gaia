#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Turn a release's notes into the short "What's new" list the Agent UI shows.

Reads the bold clause that opens each ``## What's New`` and ``## Bug Fixes``
bullet of ``docs/releases/v<version>.mdx`` and writes them, with a link to the
full notes, to ``src/gaia/ui/release_highlights.json``. The app reads that file
offline after an update. ``util/release_versions.py --stamp`` writes it and
``--check`` (lint) fails when it no longer matches the notes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

HIGHLIGHTS_JSON = "src/gaia/ui/release_highlights.json"
NOTES_DIR = "docs/releases"
NOTES_URL = "https://amd-gaia.ai/docs/releases/v{version}"

MAX_NEW = 5
MAX_FIXED = 3

_SECTIONS = {"What's New": "new", "Bug Fixes": "fixed"}
_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_BOLD_LEAD = re.compile(r"^\*\*(.+?)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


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


def expected_text(root: Path, version: str) -> str:
    """What ``HIGHLIGHTS_JSON`` must hold for *version*. Raises HighlightsError."""
    rel = notes_path(version)
    try:
        mdx = (root / rel).read_text(encoding="utf-8")
    except FileNotFoundError as e:
        raise HighlightsError(
            f"{rel}: file not found. The release notes land with the version bump "
            "(gaia-release skill, Phase 1)."
        ) from e
    return render(highlights(mdx, version, rel))
