# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What gaiacpp and the TUI copy from Python, pinned in one table.

The native agent and the TUI can't import Python, so each keeps its own copy of
a list or a limit, linked only by a comment. Every row of ``MIRRORS`` reads one
copy from source and compares it with the value it was copied from, so the two
change together. Pinning a new copy is one more row.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pytest

from gaia.agents.base.denied_effects import (
    _NEUTRAL_PROGRAMS,
    _PATH_DELETERS,
    _PATH_MUTATORS,
)
from gaia.agents.base.memory_store import (
    CONFIDENCE_BUMP_PER_RECALL,
    MAX_FTS_QUERY_LENGTH,
)
from gaia.security import STARTUP_EXECUTION_FILE_NAMES
from gaia.web.client import _DDG_CHALLENGE_MARKERS, SEARCH_BLOCK_STATUSES

REPO = Path(__file__).resolve().parents[2]

# gaiacpp's changesItsOperands is the Python agent's _PATH_MUTATORS and
# _PATH_DELETERS together, plus these. The Python agent reads every operand of
# a listed program as a path, so the mode in ``chmod 644 f`` would count as one.
GAIACPP_ONLY_MUTATORS = frozenset({"chmod", "chown", "chgrp"})

_STRING = r'"((?:[^"\\]|\\.)*)"'


def _strings(body: str) -> list:
    return [s.replace('\\"', '"') for s in re.findall(_STRING, body)]


def string_set(body: str) -> frozenset:
    return frozenset(_strings(body))


def string_tuple(body: str) -> tuple:
    return tuple(_strings(body))


def int_set(body: str) -> frozenset:
    return frozenset(int(n) for n in re.findall(r"\d+", body))


def _source(rel: str, pattern: str) -> str:
    """The one place *pattern* matches in *rel*; its single group."""
    text = (REPO / rel).read_text(encoding="utf-8")
    found = re.findall(pattern, text, re.DOTALL)
    assert len(found) == 1, (
        f"{rel}: expected one match for {pattern!r}, found {len(found)}. "
        "If the line moved or was reworded, update the pattern here."
    )
    return found[0]


@dataclass(frozen=True)
class Mirror:
    """One copy: where it is, how to read it, and what it must equal."""

    name: str
    file: str
    pattern: str  # one group holding the copy
    read: Callable[[str], Any]
    source: str  # what it was copied from, for the failure message
    expected: Callable[[], Any]


MIRRORS = [
    Mirror(
        "neutral programs",
        "cpp/src/tool_registry.cpp",
        r"bool isNeutralProgram\(.*?neutral = \{(.*?)\};",
        string_set,
        "gaia.agents.base.denied_effects._NEUTRAL_PROGRAMS",
        lambda: _NEUTRAL_PROGRAMS,
    ),
    Mirror(
        "commands that change their operands",
        "cpp/src/tool_registry.cpp",
        r"bool changesItsOperands\(.*?changing = \{(.*?)\};",
        string_set,
        "gaia.agents.base.denied_effects._PATH_MUTATORS | _PATH_DELETERS, "
        "plus GAIACPP_ONLY_MUTATORS (in this file)",
        lambda: _PATH_MUTATORS | _PATH_DELETERS | GAIACPP_ONLY_MUTATORS,
    ),
    Mirror(
        "startup file names",
        "cpp/src/file_tools.cpp",
        r"startupFileNames\(\) \{.*?names = \{(.*?)\};",
        string_set,
        "gaia.security.STARTUP_EXECUTION_FILE_NAMES",
        lambda: frozenset(STARTUP_EXECUTION_FILE_NAMES),
    ),
    Mirror(
        "search block statuses",
        "cpp/src/web_tools.cpp",
        r"bool isSearchBlockStatus\(int status\) \{\s*return (.*?);",
        int_set,
        "gaia.web.client.SEARCH_BLOCK_STATUSES",
        lambda: SEARCH_BLOCK_STATUSES,
    ),
    Mirror(
        "DuckDuckGo bot-check markers",
        "cpp/src/web_tools.cpp",
        r"isDuckDuckGoChallenge\(.*?const char\* marker : \{(.*?)\}\) \{",
        string_tuple,
        "gaia.web.client._DDG_CHALLENGE_MARKERS",
        lambda: tuple(_DDG_CHALLENGE_MARKERS),
    ),
    Mirror(
        "tool-history field length",
        "cpp/src/memory_store.cpp",
        r"constexpr size_t kMaxToolField = (\d+);",
        int,
        "gaia.agents.base.memory_store.MAX_FTS_QUERY_LENGTH",
        lambda: MAX_FTS_QUERY_LENGTH,
    ),
    Mirror(
        "confidence bump per recall",
        "cpp/src/memory_store.cpp",
        r"constexpr double kConfidenceBumpPerRecall = ([\d.]+);",
        float,
        "gaia.agents.base.memory_store.CONFIDENCE_BUMP_PER_RECALL",
        lambda: CONFIDENCE_BUMP_PER_RECALL,
    ),
    Mirror(
        "TUI untested-backend tag",
        "tui/internal/lemonade/backends.go",
        r'const UntestedBackendTag = "([^"]+)"',
        str,
        "setup.label.untestedBackend in src/gaia/apps/webui/src/i18n/locales/en.ts",
        lambda: _source(
            "src/gaia/apps/webui/src/i18n/locales/en.ts",
            r"'setup\.label\.untestedBackend': '([^']+)'",
        ),
    ),
    Mirror(
        "TUI setup's untested-backend label",
        "tui/internal/ui/modelsetup/copy.go",
        r"labelUntestedBackend = (\S+)",
        str,
        "the one Go constant, so the TUI keeps a single copy of the text",
        lambda: "lemonade.UntestedBackendTag",
    ),
]


@pytest.mark.parametrize("mirror", MIRRORS, ids=[m.name for m in MIRRORS])
def test_the_copy_matches_what_it_was_copied_from(mirror):
    copy = mirror.read(_source(mirror.file, mirror.pattern))
    expected = mirror.expected()
    assert copy == expected, (
        f"{mirror.file} ({mirror.name}) differs from {mirror.source}; "
        "change both together."
    )


def test_the_named_mutator_differences_are_real():
    """A name listed as one side's only must not have reached the other."""
    python = _PATH_MUTATORS | _PATH_DELETERS
    assert not GAIACPP_ONLY_MUTATORS & python
