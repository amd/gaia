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

from gaia.agents.base import history, history_compaction
from gaia.agents.base.denied_effects import (
    _NEUTRAL_PROGRAMS,
    _PATH_DELETERS,
    _PATH_MUTATORS,
)
from gaia.agents.base.memory_store import (
    CONFIDENCE_BUMP_PER_RECALL,
    MAX_FTS_QUERY_LENGTH,
)
from gaia.computer import store as computer_store
from gaia.security import STARTUP_EXECUTION_FILE_NAMES
from gaia.ui import whats_new
from gaia.web.client import _DDG_CHALLENGE_MARKERS, SEARCH_BLOCK_STATUSES

REPO = Path(__file__).resolve().parents[2]
_COMPACTION = "src/gaia/agents/base/history_compaction.py"

# gaiacpp's changesItsOperands is the Python agent's _PATH_MUTATORS and
# _PATH_DELETERS together, plus these. The Python agent reads every operand of
# a listed program as a path, so the mode in ``chmod 644 f`` would count as one.
GAIACPP_ONLY_MUTATORS = frozenset({"chmod", "chown", "chgrp"})

_STRING = r'"((?:[^"\\]|\\.)*)"'
_C_LITERALS = r'(?:\s*"(?:[^"\\]|\\.)*")+'


def _strings(body: str) -> list:
    return [s.replace('\\"', '"') for s in re.findall(_STRING, body)]


def string_set(body: str) -> frozenset:
    return frozenset(_strings(body))


def string_tuple(body: str) -> tuple:
    return tuple(_strings(body))


def int_set(body: str) -> frozenset:
    return frozenset(int(n) for n in re.findall(r"\d+", body))


def c_text(body: str) -> str:
    """Adjacent C string literals as the one string they make, \\xNN bytes as UTF-8."""
    joined = "".join(re.findall(_STRING, body))
    raw = joined.encode("latin-1").decode("unicode_escape")
    return raw.encode("latin-1").decode("utf-8")


def numbers(body: str) -> tuple:
    found = re.findall(r"\d+(?:\.\d+)?", re.sub(r"//[^\n]*", "", body))
    return tuple(float(n) if "." in n else int(n) for n in found)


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


def _saved_level_pattern(body: str) -> str:
    """The regex gaiacpp's three words make, as Python spells it."""
    credential, command, verb = _strings(body)
    return re.escape(credential) + "|" + command + r"\s+" + verb


MIRRORS = [
    Mirror(
        "computer use: lines that name the saved level",
        "cpp/src/security.cpp",
        r"(const char kComputerUseCredential\[\].*?const char kComputerUseEnable\[\] = [^;]*;)",
        _saved_level_pattern,
        "gaia.computer.store._TOUCHES_LEVEL",
        lambda: computer_store._TOUCHES_LEVEL.pattern,
    ),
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
    Mirror(
        "chat summary: opening marker",
        "cpp/src/history_summary.cpp",
        r"kSummaryOpen =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history_compaction.SUMMARY_OPEN",
        lambda: history_compaction.SUMMARY_OPEN,
    ),
    Mirror(
        "chat summary: closing marker",
        "cpp/src/history_summary.cpp",
        r"kSummaryClose =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history_compaction.SUMMARY_CLOSE",
        lambda: history_compaction.SUMMARY_CLOSE,
    ),
    Mirror(
        "chat summary: hidden-turns note",
        "cpp/src/history_summary.cpp",
        r"kHiddenTurnsNote =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history.HIDDEN_TURNS_NOTE",
        lambda: history.HIDDEN_TURNS_NOTE,
    ),
    Mirror(
        "chat summary: summarizer system prompt",
        "cpp/src/history_summary.cpp",
        r"kSummarySystem =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history_compaction._SUMMARY_SYSTEM",
        lambda: history_compaction._SUMMARY_SYSTEM,
    ),
    Mirror(
        "chat summary: request quoting limits",
        "cpp/src/history_summary.cpp",
        r"(kRequestsShare = [\d.]+;.*?kClippedRequestChars = \d+;)",
        numbers,
        "history_compaction.REQUESTS_SHARE, REQUEST_CHARS, CLIPPED_REQUEST_CHARS",
        lambda: (
            history_compaction.REQUESTS_SHARE,
            history_compaction.REQUEST_CHARS,
            history_compaction.CLIPPED_REQUEST_CHARS,
        ),
    ),
    Mirror(
        "chat summary: words asked for per token of notes",
        "cpp/src/agent.cpp",
        r"kNotesWordsShare = ([\d.]+);",
        numbers,
        "history_compaction.NOTES_WORDS_SHARE",
        lambda: (history_compaction.NOTES_WORDS_SHARE,),
    ),
    Mirror(
        "chat summary: shortest a shortened note line gets",
        "cpp/src/history_summary.cpp",
        r"kMinNoteLineTokens = (\d+);",
        numbers,
        "history_compaction.MIN_NOTE_LINE_TOKENS",
        lambda: (history_compaction.MIN_NOTE_LINE_TOKENS,),
    ),
    Mirror(
        "chat summary: size bounds",
        "cpp/src/history_summary.cpp",
        r"int summaryCap\(long budgetTokens\)[^;]*budgetTokens / 8, (\d+, \d+)\)",
        numbers,
        "history_compaction.SUMMARY_MIN_TOKENS, SUMMARY_MAX_TOKENS",
        lambda: (
            history_compaction.SUMMARY_MIN_TOKENS,
            history_compaction.SUMMARY_MAX_TOKENS,
        ),
    ),
    Mirror(
        "what's new: the state file both apps share",
        "tui/internal/whatsnew/whatsnew.go",
        r'\bStateFile = "([^"]+)"',
        str,
        "gaia.ui.whats_new.STATE_FILE",
        lambda: whats_new.STATE_FILE,
    ),
    Mirror(
        "what's new: releases shown",
        "tui/internal/whatsnew/whatsnew.go",
        r"\bmaxReleases = (\d+)",
        int,
        "gaia.ui.whats_new.MAX_RELEASES",
        lambda: whats_new.MAX_RELEASES,
    ),
    Mirror(
        "chat summary: requests header",
        "cpp/src/history_summary.cpp",
        r"kRequestsHeader =(" + _C_LITERALS + r");",
        c_text,
        "_REQUESTS_HEADER in history_compaction.py",
        lambda: history_compaction._REQUESTS_HEADER,
    ),
    Mirror(
        "chat summary: notes header",
        "cpp/src/history_summary.cpp",
        r"kNotesHeader =(" + _C_LITERALS + r");",
        c_text,
        "the notes heading in history_compaction.py",
        lambda: _source(_COMPACTION, r'lines \+= \["", "([^"]+)", notes\.strip\(\)'),
    ),
    Mirror(
        "chat summary: empty-notes line",
        "cpp/src/history_summary.cpp",
        r'written\.empty\(\) \? ("[^"]*") : written',
        c_text,
        "the empty-notes line in history_compaction.py",
        lambda: _source(_COMPACTION, r'notes\.strip\(\) or "([^"]+)"\]'),
    ),
    Mirror(
        "chat summary: notes-cut line",
        "cpp/src/history_summary.cpp",
        r'fitNotes\(.*?const std::string cut = ("[^"]*");',
        c_text,
        "_NOTES_CUT in history_compaction.py",
        lambda: history_compaction._NOTES_CUT,
    ),
    Mirror(
        "chat summary: transcript opening fence",
        "cpp/src/history_summary.cpp",
        r"kTranscriptOpen =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history_compaction._TRANSCRIPT_OPEN",
        lambda: history_compaction._TRANSCRIPT_OPEN,
    ),
    Mirror(
        "chat summary: transcript closing fence",
        "cpp/src/history_summary.cpp",
        r"kTranscriptClose =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history_compaction._TRANSCRIPT_CLOSE",
        lambda: history_compaction._TRANSCRIPT_CLOSE,
    ),
    Mirror(
        "chat summary: imitation opening label",
        "cpp/src/history_summary.cpp",
        r"kImitationOpen =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history_compaction._IMITATION_OPEN",
        lambda: history_compaction._IMITATION_OPEN,
    ),
    Mirror(
        "chat summary: imitation closing label",
        "cpp/src/history_summary.cpp",
        r"kImitationClose =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history_compaction._IMITATION_CLOSE",
        lambda: history_compaction._IMITATION_CLOSE,
    ),
    Mirror(
        "memory context header",
        "cpp/src/history_summary.cpp",
        r"kMemoryHeader =(" + _C_LITERALS + r");",
        c_text,
        "gaia.agents.base.history.MEMORY_CONTEXT_HEADER and its line break",
        lambda: history.MEMORY_CONTEXT_HEADER + "\n",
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


def test_both_harnesses_let_a_compact_model_forget():
    """A compact model offered no forget tool answers a deletion request with a
    false "memory cleared" while the facts stay in memory.db (#10933)."""
    from gaia.agents.base.model_features import COMPACT, withheld_tools

    deletion = frozenset({"forget", "forget_everything"})
    cpp_withheld = string_set(
        _source(
            "cpp/src/model_registry.cpp",
            r"compactWithheldTools\(\) \{.*?kWithheld = \{(.*?)\};",
        )
    )
    assert not cpp_withheld & deletion, "gaiacpp withholds a forget tool on compact"
    assert not withheld_tools(COMPACT) & deletion, "gaiapy withholds a forget tool"


def test_both_harnesses_keep_computer_use_from_a_compact_model():
    """The tier comes from one table in Python; gaiacpp gates on the same tier."""
    from gaia.agents.base.model_features import COMPACT, FEATURE_TOOLS, FULL
    from gaia.computer.names import ALL_TOOLS

    assert FULL.computer_use and not COMPACT.computer_use
    assert FEATURE_TOOLS["computer_use"] == frozenset(ALL_TOOLS)
    gate = _source(
        "cpp/agents/gaiacpp/gaia_agent.cpp",
        r"bool GaiaAgent::computerUseFitsModel\(\) const \{ return (.*?); \}",
    )
    assert gate == "!config().compactFeatures()"


def test_the_named_mutator_differences_are_real():
    """A name listed as one side's only must not have reached the other."""
    python = _PATH_MUTATORS | _PATH_DELETERS
    assert not GAIACPP_ONLY_MUTATORS & python


def _cpp_summary_prompt(words: int) -> str:
    """gaiacpp's summaryPrompt for empty notes and an empty transcript, read from source."""
    body = _source(
        "cpp/src/history_summary.cpp",
        r"std::string summaryPrompt\([^)]*\) \{.*?\n    return (.*?);\n\}",
    )
    parts = {
        "kTranscriptOpen": history_compaction._TRANSCRIPT_OPEN,
        "kTranscriptClose": history_compaction._TRANSCRIPT_CLOSE,
        "fence(transcript)": "",
        "std::to_string(words)": str(words),
    }
    rendered = []
    # A term is one run of string literals or one expression, split at top-level "+".
    for term in re.split(r"\s\+\s*", " ".join(body.split())):
        term = term.strip()
        if term.startswith('"'):
            rendered.append(c_text(term))
        elif "notes.empty()" in term:
            rendered.append("(none)")
        else:
            assert (
                term in parts
            ), f"summaryPrompt has a part this test doesn't know: {term!r}"
            rendered.append(parts[term])
    return "".join(rendered)


def test_gaiacpp_summarizer_prompt_is_pythons():
    assert _cpp_summary_prompt(120) == history_compaction._summary_prompt(
        "", "", 120
    ), (
        "cpp/src/history_summary.cpp summaryPrompt differs from "
        "history_compaction._summary_prompt; change both together."
    )


def test_gaiacpp_reads_back_the_empty_notes_line_it_writes():
    text = (REPO / "cpp/src/history_summary.cpp").read_text(encoding="utf-8")
    written = _source(_COMPACTION, r'notes\.strip\(\) or "([^"]+)"\]')
    assert text.count(f'"{written}"') == 2, (
        "history_summary.cpp writes the empty-notes line and compares against it "
        "when reading a summary back; both must be history_compaction's line."
    )
