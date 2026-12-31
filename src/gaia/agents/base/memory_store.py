# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
MemoryStore: Unified data layer for agent memory.

Agent-agnostic. Pure SQLite + FTS5. Zero imports from gaia.agents.

Single database (``~/.gaia/memory.db`` by default; ``GAIA_MEMORY_DB`` or
``GAIA_HOME`` relocate it) with three tables:
- conversations: Every conversation turn, persistent across sessions
- knowledge: Persistent facts, preferences, learnings — the "second brain"
- tool_history: Every tool call the agent makes, auto-logged

Features:
- FTS5 search with AND default, OR fallback, BM25 ranking
- Knowledge deduplication (restatements and refinements only; a changed
  value is a new row that consolidation retires)
- Confidence scoring with decay (0.9x after 30 days of no access)
- Context scoping (work, personal, global, project-specific)
- Sensitivity classification (excluded from default search)
- Entity linking (person:X, app:Y, service:Z)
- Temporal awareness (due_at, reminded_at, get_upcoming)
- Thread-safe via threading.Lock
- Dashboard aggregate queries
"""

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
    Union,
    cast,
)
from uuid import uuid4

from gaia.credential_shapes import redact_credentials, redact_credentials_in
from gaia.home import default_gaia_home, make_private_dir, make_private_sqlite
from gaia.utils.sqlite_wal import enable_wal

logger = logging.getLogger(__name__)


class ForgetOutcome(NamedTuple):
    """What ``MemoryStore.forget_with_copies`` erased.

    ``content`` is the memory's text as it read when it was deleted.
    ``sensitive`` is true when any erased row, a copy or an older version
    included, was sensitive.
    """

    ids: List[str]
    content: str
    sensitive: bool


class SkillOutcomeRecord(NamedTuple):
    """A procedure's record after ``MemoryStore.record_skill_outcome``.

    ``success_count`` / ``attempt_count`` are the row's totals: birth counts in
    tool calls plus one per outcome.  ``outcomes`` / ``outcome_successes`` count
    turns since the lineage was learned, and ``learned_from`` the sessions it
    was distilled from — the two numbers in the same unit.
    ``unscored_outcomes`` are outcomes counted before approvals were (an RC
    row), so whether each was an approval is unknown.
    """

    success_count: int
    attempt_count: int
    outcomes: int
    outcome_successes: int
    learned_from: int
    unscored_outcomes: int = 0

    @property
    def scored_outcomes(self) -> int:
        """Outcomes whose approvals are in ``outcome_successes``."""
        return self.outcomes - self.unscored_outcomes


# ============================================================================
# FTS5 Query Sanitization
# ============================================================================


def _sanitize_fts5_query(query: str, use_and: bool = True) -> Optional[str]:
    """Sanitize a query string for FTS5 MATCH.

    FTS5 treats characters like . : - @ as special syntax.
    Replace them with spaces so the query works as plain word search.

    Args:
        query: Raw search string.
        use_and: If True (default), join words with AND for tighter matching.
                 If False, join with OR for broader matching.

    Returns:
        Sanitized FTS5 query string, or None if query is empty/invalid.
    """
    if not query or not query.strip():
        return None

    # Cap length to bound regex work — FTS5 queries beyond MAX_FTS_QUERY_LENGTH
    # chars are pathologically long and signal bad input rather than a real search.
    query = query[:MAX_FTS_QUERY_LENGTH]

    # Replace FTS5 special chars with spaces, keep alphanumeric and underscores
    sanitized = re.sub(r"[^\w\s]", " ", query)
    # Collapse multiple spaces
    sanitized = re.sub(r"\s+", " ", sanitized).strip()

    if not sanitized:
        return None

    # Quote each token so words such as AND/OR/NOT stay literal FTS5 terms.
    # FTS5's unicode61 tokenizer treats "_" as a separator, so a token of only
    # underscores would quote to an empty phrase and zero out an AND query —
    # drop it rather than let it silently empty the whole search.
    words = [f'"{word}"' for word in sanitized.split() if word.strip("_")]
    if not words:
        return None
    if len(words) > 1:
        operator = " AND " if use_and else " OR "
        return operator.join(words)

    return words[0]


# ============================================================================
# Public constants — imported by memory.py and ui/routers/memory.py so that
# category validation and content limits stay in sync across all layers without
# any of them needing to hard-code the same values independently.
# ============================================================================

#: Valid knowledge categories.  The single source of truth — import this
#: rather than redefining the set in tool closures or REST validators.
#: Goals and tasks are NOT stored here — they live in GoalStore
#: (src/gaia/agents/base/goal_store.py) which provides proper hierarchy,
#: state machines, and relational integrity.
VALID_CATEGORIES: frozenset = frozenset(
    {
        "fact",
        "preference",
        "error",
        "skill",
        "note",
        "reminder",
        "system",
        "profile",
        # Permission grants for agent-inferred goals (autonomous mode).
        # Stored as natural-language descriptions and matched via semantic
        # search so users can express broad approvals ("always accept
        # maintenance tasks") without explicit rule lists.
        "permission",
    }
)

#: Privileged categories that only the system / an explicit admin path may
#: write — never a chat turn. These rows lead the system prompt, so minting one
#: from conversation is persistent prompt injection (and ``permission`` is a
#: self-granted autonomy approval). ``store()`` and ``update()`` REJECT these
#: unless the caller passes ``allow_privileged=True``; the paths that may are
#: onboarding (``bootstrap.py``), system-context collection, ``gaia memory``,
#: ``seed_bulk`` and the reviewed dashboard commits. The LLM extractor, the
#: consolidation pass and the ``remember`` tool use EXTRACTABLE_CATEGORIES.
_PRIVILEGED_CATEGORIES: frozenset = frozenset({"system", "profile", "permission"})

#: Categories the LLM conversation extractor and consolidation pass may emit.
#: Subset of VALID_CATEGORIES; mirrors the set advertised in _EXTRACTION_PROMPT.
EXTRACTABLE_CATEGORIES: frozenset = VALID_CATEGORIES - _PRIVILEGED_CATEGORIES

#: Categories a human-reviewed admin surface may write (the memory dashboard and
#: the ``gaia memory`` review prompts): the chat-turn set plus ``profile``, which
#: discovery and inference exist to build. Never ``system`` (collected, not
#: typed) or ``permission`` (no review flow grants autonomy).
USER_REVIEWED_CATEGORIES: frozenset = EXTRACTABLE_CATEGORIES | {"profile"}

#: Minimum turns before a session is worth consolidating. Lives here rather
#: than in memory.py because prune() needs the same threshold to decide which
#: old turns are still queued for distillation.
CONSOLIDATION_MIN_TURNS: int = 5

#: Maximum stored content length (chars).  Longer content is truncated by
#: callers before reaching store() so the database stays compact.
MAX_CONTENT_LENGTH: int = 2000

# Chat-template special tokens: Gemma ``<|tool_call>``/``<channel|>``/``<|"|>``,
# Harmony/ChatML ``<|channel|>``/``<|im_end|>``, DeepSeek ``<｜…｜>``. No one
# types these; in memory text they mean raw model output leaked into a write.
_MODEL_SENTINEL = re.compile(
    r"<\|[^\s<>]{1,40}>|<[A-Za-z_][\w-]{0,39}\|>|<｜[^\s<>]{0,40}>?"
)
_MODEL_TOOL_CALL_OPENER = re.compile(r"<\|tool_call>|<｜tool[▁_]call[▁_]begin")


def _without_code_spans(text: str) -> str:
    """*text* with closed fenced and inline code blanked, in linear time.

    An unclosed fence or backtick is ordinary text, so it cannot hide markup.
    """
    parts: List[str] = []
    unclosed: set = set()
    i = start = 0
    n = len(text)
    next_newline = -1
    while i < n:
        ch = text[i]
        if ch not in "`~":
            i += 1
            continue
        fence = ch * 3
        if text.startswith(fence, i):
            end = -1 if fence in unclosed else text.find(fence, i + 3)
            if end == -1:
                # No later closer, so no later opener of this kind can close.
                unclosed.add(fence)
                i += 3
                continue
            parts.append(text[start:i] + " ")
            i = start = end + 3
            continue
        if ch == "~":
            i += 1
            continue
        if next_newline < i:
            next_newline = text.find("\n", i)
            if next_newline == -1:
                next_newline = n
        # Each search stops at the next backtick or newline, so scans are disjoint.
        end = text.find("`", i + 1, next_newline)
        if end > i + 1:
            parts.append(text[start:i] + " ")
            i = start = end + 1
        else:
            i += 1
    parts.append(text[start:])
    return "".join(parts)


class MemoryContentError(ValueError):
    """Memory text carries the model's own tool-call markup or reasoning.

    Attributes:
        markers: The distinct special tokens found (at most five).
        unrun_tool_calls: Tool calls embedded in the text that never ran.
    """

    def __init__(self, markers: List[str], unrun_tool_calls: int):
        self.markers = markers
        self.unrun_tool_calls = unrun_tool_calls
        calls = (
            f", and {unrun_tool_calls} more tool call(s) inside it never ran"
            if unrun_tool_calls
            else ""
        )
        super().__init__(
            "memory content contains the model's own tool-call markup or "
            f"reasoning ({', '.join(markers)}), not the user's words{calls}. "
            "Nothing was stored. Store each fact separately, as plain text."
        )


def check_memory_content(content: str) -> None:
    """Raise if *content* carries model-internal markup; code spans are exempt.

    Raises:
        MemoryContentError: A chat-template special token is outside code.
    """
    prose = _without_code_spans(content)
    found = _MODEL_SENTINEL.findall(prose)
    if not found:
        return
    markers = list(dict.fromkeys(found))[:5]
    raise MemoryContentError(markers, len(_MODEL_TOOL_CALL_OPENER.findall(prose)))


#: Maximum conversation turn length (chars) stored / injected into prompts.
MAX_TURN_LENGTH: int = 4000

#: How far from the end of its turn a deleted message's stored turn may be.
TURN_MATCH_WINDOW_S: float = 120.0
MAX_EXTRACTION_TURN_LENGTH: int = 256000

#: Maximum FTS5 query length (chars).  Longer queries are pathological input.
MAX_FTS_QUERY_LENGTH: int = 500

#: Minimum word-overlap ratio (Szymkiewicz-Simpson) to treat two entries as
#: duplicates in the same category+context+subject scope.
DEDUP_OVERLAP_THRESHOLD: float = 0.8

#: Categories the extractor files one statement under interchangeably, so the
#: same words in either are one memory.
INTERCHANGEABLE_CATEGORIES: frozenset = frozenset({"fact", "preference"})

RECONCILE_LABELS = ("update", "correction")

#: Share of the *larger* word set two memories must share to be the same
#: memory, so "prefers dark roast coffee" is not "prefers dark mode".
FORGOTTEN_OVERLAP_THRESHOLD: float = 0.7

#: Share of a forgotten memory's words a longer text (a session summary) must
#: contain to count as repeating it.
FORGOTTEN_MENTION_THRESHOLD: float = 0.75

#: Source of the tool lessons the agent writes for itself.
LESSON_SOURCE = "tool_lesson"

#: Categories that can hold something about the user, as opposed to the
#: agent's own records (``error``) or collected ``system`` facts.
ABOUT_USER_CATEGORIES: frozenset = frozenset(
    {"fact", "preference", "profile", "skill", "reminder", "note"}
)

#: Sources where the user (or the model at their request) teaches a memory on
#: purpose; storing a forgotten memory from one of these un-forgets it.
TEACHING_SOURCES: frozenset = frozenset({"user", "tool"})

#: Sources that put what a chat said into their own words, so a row from one
#: can be a rewording of a fact saved another way.
_REWORDING_SOURCES: frozenset = frozenset({"llm_extract", "consolidation"})

#: Words too common to tell two memories apart.
_STEM_STOPWORDS = frozenset(
    "the and for are was were has have had not but with this that from they "
    "their them you your yours our its his her she him who what when where "
    "which why how all any can could would should will about into than then "
    "there here also just like user users user's".split()
)

# Signs and language suffixes carry meaning in a memory: ``-5`` is not ``5``,
# and ``C++`` / ``C#`` are not ``C``.  Separators inside dates, phone numbers,
# and ranges remain word separators, so their historical format-insensitive
# matching is preserved (``1990-05-14`` still matches ``1990/05/14``).
_MEMORY_TOKEN_RE = re.compile(
    r"""
    (?<![a-z0-9_])[+-][0-9]+
    | [a-z][a-z0-9]*[+#]+(?![a-z0-9_])
    | [a-z0-9']+
    """,
    re.IGNORECASE | re.VERBOSE,
)
_MEMORY_SYMBOL_RE = re.compile(
    r"(?<![a-z0-9_])[+-][0-9]+|[a-z][a-z0-9]*[+#]+(?![a-z0-9_])",
    re.IGNORECASE,
)
#: Whether ``_MEMORY_SYMBOL_RE.search`` would match, anchored on the last letter
#: before the suffix so no start position rescans a long alphanumeric run.
_HAS_MEMORY_SYMBOL_RE = re.compile(
    r"(?<![a-z0-9_])[+-][0-9]|[a-z][0-9]*[+#](?:[+#]|(?![a-z0-9_]))",
    re.IGNORECASE,
)


def _memory_tokens(text: str) -> list[str]:
    """Tokens for memory identity comparisons, preserving meaningful symbols."""
    return _MEMORY_TOKEN_RE.findall(text.lower())


def _symbol_base(token: str) -> str | None:
    """Return the plain value of a signed number or language suffix token."""
    if not _MEMORY_SYMBOL_RE.fullmatch(token):
        return None
    return token[1:] if token[0] in "+-" else token.rstrip("+#")


def _has_symbol_conflict(words1: set[str], words2: set[str]) -> bool:
    """Whether matching plain values carry different meaningful symbols."""
    variants: list[dict[str, set[str]]] = []
    for words in (words1, words2):
        by_base: dict[str, set[str]] = {}
        for word in words:
            base = _symbol_base(word) or word
            by_base.setdefault(base, set()).add(word)
        variants.append(by_base)

    for base in variants[0].keys() & variants[1].keys():
        left, right = variants[0][base], variants[1][base]
        if left != right and any(
            _symbol_base(word) is not None for word in left | right
        ):
            return True
    return False


def content_stems(text: str) -> set:
    """Content words of *text*, cut to a 4-letter stem so "works" meets "working".

    Numeric and symbolic tokens are kept whole, however short: ``-5`` and
    ``5`` are different memories, as are ``C`` and ``C++``.
    """
    return {stem for w in _memory_tokens(text) if (stem := _stem(w)) is not None}


def _stem(word: str) -> Optional[str]:
    """One token's ``content_stems`` entry, or None for a word that has none."""
    if any(ch.isdigit() for ch in word) or word.endswith(("+", "#")):
        return word
    if len(word) >= 3 and word not in _STEM_STOPWORDS:
        return word[:4]
    return None


#: Punctuation and symbols between words outside a-z; gaiacpp's
#: ``wordCodePoint`` holds the same ranges.
_SCRIPT_BREAK = (
    "\\x00-/:-@\\[-`{-\u00bf\u00d7\u00f7\u05be\u060c\u060d\u061b-\u061f\u066a-\u066d"
    "\u06d4\u0964\u0965\u2000-\u2bff\u3000-\u3004\u3008-\u3030\u30fb\ue000-\uf8ff"
    "\ufe00-\ufe6f\uff00-\uff0f\ufff0-\uffff\U0001f000-\U0001faff"
)
#: Scripts written without spaces between words.
_UNSPACED = (
    "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005-\u3007\u3040-\u30fa\u30fc-\u30ff"
    "\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff"
)
_SCRIPT_RUN_RE = re.compile(f"([{_UNSPACED}]+)|([^{_SCRIPT_BREAK}{_UNSPACED}]+)")
#: Separate accents, Arabic vowel marks, joiners and soft hyphens.
_INNER_MARKS_RE = re.compile(
    "[\u00ad\u0300-\u036f\u0640\u064b-\u065f\u0670\u200b-\u200d\u2060\ufeff]"
)


# Match the letter variants in gaiacpp's searchFold and gaia.rag.normalize
# without loading the document SDK when reading a memory.
_SCRIPT_LETTERS = str.maketrans(
    {"\u0671": "\u0627", "\u06a9": "\u0643", "\u06aa": "\u0643", "\u06cc": "\u064a"}
)


def _script_stems(text: str) -> set:
    """The stems ``content_stems`` leaves out: words with a letter outside a-z.

    Kept with a forgotten sensitive memory so gaiacpp can tell the old turns
    that state it in any language. Its ``scriptStems`` is the same rule.
    """
    if text.isascii():
        return set()
    # Composed before the marks go, so a separately typed accent stays on its letter.
    text = unicodedata.normalize("NFKC", text).translate(_SCRIPT_LETTERS)
    folded = _INNER_MARKS_RE.sub("", text).casefold()
    folded = "".join(str(int(c)) if c.isdecimal() else c for c in folded)
    stems = content_stems(folded)
    for pairs, word in _SCRIPT_RUN_RE.findall(folded):
        if pairs:
            stems |= {pairs[i : i + 2] for i in range(max(1, len(pairs) - 1))}
        elif len(word) >= 3 and not word.isascii():
            stems.add(word[:4])
    return stems


def _all_stems(text: str) -> set:
    """Stems of *text* in every script, to compare with what was forgotten."""
    return content_stems(text) | _script_stems(text)


# Only fold the Latin range handled by gaiacpp's withoutAccents. Decomposing
# an entire string would also separate letters of other scripts, such as Hangul.
_LATIN_BASE = {
    cp: _INNER_MARKS_RE.sub("", unicodedata.normalize("NFD", chr(cp)))
    for cp in range(0xC0, 0x180)
}


def _comparison_stems(stems: set) -> set:
    """Compare Latin accents as gaiacpp does. Leave stored private stems intact."""
    return {s.translate(_LATIN_BASE) if not s.isascii() else s for s in stems}


def _forgotten_stems(kept: str, sensitive: bool) -> set:
    """Stems of a ``forgotten`` row; a sensitive one holds nothing else."""
    if sensitive:
        # A private row can predate the common spelling. Never stem it twice.
        return _comparison_stems(set(kept.translate(_SCRIPT_LETTERS).split()))
    return _comparison_stems(_all_stems(kept))


def _as_datetime(iso: str) -> datetime:
    """Parse a stored timestamp; a naive one is taken as local time."""
    dt = datetime.fromisoformat(iso)
    return dt if dt.tzinfo is not None else dt.astimezone()


_CORRECTION_CLOCK = re.compile(
    r"(?:(?:[01]?[0-9]|2[0-3]):[0-5][0-9]|(?:0?[1-9]|1[0-2]):[0-5][0-9][ap]m)"
)


def _correction_words(text: str) -> list[str]:
    """Keep the full words in order, including short names, signs and codes."""
    words = []
    for raw in text.lower().split():
        word = raw.strip(".,:;!?")
        if not word or word in {"the", "my", "user", "user's", "now"}:
            continue
        if not words and word in {"actually", "correction", "update", "remember"}:
            continue
        if word in {"am", "pm"} and words and words[-1][-1].isdigit():
            words[-1] += word
        else:
            words.append(word)
    return words


def _trailing_subject(words: list[str]) -> list[str]:
    """Keep the complete qualifier in 'liked by Sam' or 'for Dr Pat'."""
    start = len(words)
    for i in range(len(words) - 2, -1, -1):
        if words[i] in {"is", "are", "uses", "runs", "moved", "lives"}:
            break
        if words[i] in {"by", "for", "with", "about"}:
            start = i
    return words[start:]


def _changed_value(new: list[str], old: list[str], ordinary: bool) -> bool:
    """Require the same ordered context up to the changed value."""
    if not new or not old:
        return False
    if ordinary and "moved" in new:
        i = new.index("moved")
        if i and new[i : i + 2] == ["moved", "to"] and new[i + 2 :]:
            if old[0] == "next":
                old = old[1:]
            if _trailing_subject(new) != _trailing_subject(old):
                return False
            return old[:i] == new[:i] and (
                old[i : i + 2] == ["lives", "in"]
                or (
                    len(old) > i + 1
                    and old[i] == "is"
                    and old[i + 1][0].isdigit()
                    and new[i + 2][0].isdigit()
                )
            )
    left, right = [w for w in new if w != "is"], [w for w in old if w != "is"]
    if len(left) == len(right) and len(left) > 1:
        differences = [i for i, word in enumerate(left) if word != right[i]]
        if len(differences) == 1:
            i = differences[0]
            a, b = left[i], right[i]
            # A changed clock time can leave just one shared stem ("standup").
            if ":" in a or ":" in b:
                return bool(
                    _CORRECTION_CLOCK.fullmatch(a)
                    and _CORRECTION_CLOCK.fullmatch(b)
                    and a.lstrip("0") != b.lstrip("0")
                    and a.endswith("m") == b.endswith("m")
                    and content_stems(" ".join(left[:i]))
                )
            if not ordinary:
                return False
            if i == len(left) - 1:
                return not (_trailing_subject(new) or _trailing_subject(old))
            return (
                a.isdigit()
                and b.isdigit()
                and left[i + 1] == "with"
                and ("uses" in left[:i] or "runs" in left[:i])
            )
    # A named value can span two words ("default editor is VS Code").
    if ordinary and "is" in new and "is" in old:
        i = new.index("is")
        return (
            i > 0
            and old[: i + 1] == new[: i + 1]
            and {len(new) - i, len(old) - i} == {2, 3}
            and not (_trailing_subject(new) or _trailing_subject(old))
            and not (_NEGATION_WORDS & set(new[i + 1 :] + old[i + 1 :]))
        )
    return False


def _denies_same_fact(new: list[str], old: list[str]) -> bool:
    """A denial must identify the old wording, even when the value came first."""
    before = [w for w in old if w != "is"]
    after = [w for w in new if w != "is"]
    if len(after) >= 4 and after[-2] == "not":
        subject, denied = after[:-3], after[-1:]
        return before in (subject + denied, denied + subject)
    return before == [w for w in after if w not in {"not", "no", "longer", "anymore"}]


def _correction_stems(text: str) -> set:
    """An hour and its minutes are one value when ranking a changed appointment."""
    return content_stems(re.sub(r"(?<=[0-9]):(?=[0-9]{2})", "h", text))


def correction_score(fact: str, existing: str) -> Optional[Tuple[int, float]]:
    """Rank only replacements with the same subject, as in gaiacpp's correctionScore."""
    # Correction cues like "actually" and "now" must not break a tie.
    after, before = _correction_words(fact), _correction_words(existing)
    new, old = _correction_stems(" ".join(after)), _correction_stems(" ".join(before))
    shared = new & old
    if not shared:
        return None
    overlap = len(shared) >= 2 and 2 * len(shared) >= min(len(new), len(old))
    if not overlap and not (":" in fact and ":" in existing):
        return None
    ordinary = overlap and not (new <= old or old <= new)
    if not _changed_value(after, before, ordinary) and not (
        overlap
        and old < new
        and _negates(fact, shared)
        and not _negates(existing, shared)
        and _denies_same_fact(after, before)
    ):
        return None
    return len(shared), len(shared) / max(len(new), len(old))


def _same_memory(a: set, b: set) -> bool:
    """Whether two ``content_stems`` sets say the same thing."""
    shared = a & b
    larger = max(len(a), len(b))
    return (
        bool(shared)
        and len(shared) >= min(2, len(a), len(b))
        and len(shared) / larger >= FORGOTTEN_OVERLAP_THRESHOLD
    )


_NUMBER_WITH_UNIT = re.compile(r"([+-]?[0-9]+)[a-z]+")


def _same_forgotten_fact(stems: set, forgotten: set, *, restoring=False) -> bool:
    """A different number can leave nearly all the surrounding words unchanged."""

    def match_units(words: set, other: set) -> set:
        # Compare "20mg" with "20 mg" as 20. When both sides attach a unit,
        # keep it: 3pm in room 3 is different from 3am in room 3.
        # If a new value appeared, only match against that difference. A
        # second, unchanged "3" must not make "4 pm in room 3" match either.
        added = other - words
        bare = added if any(c.isdigit() for w in added for c in w) else other
        result = set()
        for word in words:
            unit = _NUMBER_WITH_UNIT.fullmatch(word)
            result.add(unit[1] if unit and unit[1] in bare else word)
        return result

    old = match_units(forgotten, stems)
    new = match_units(stems, forgotten)
    if not _same_memory(new, old):
        return False
    # A summary may omit a number, but that must never clear the marker.
    missing = any(c.isdigit() for word in old - new for c in word)
    if not missing:
        return True
    return not restoring and not any(c.isdigit() for word in new - old for c in word)


def _mentions(text: set, memory: set) -> bool:
    """Whether a longer text's stems contain most of one memory's stems."""
    shared = text & memory
    return (
        bool(memory)
        and len(shared) >= min(2, len(memory))
        and len(shared) / len(memory) >= FORGOTTEN_MENTION_THRESHOLD
    )


_NEGATION_WORDS = frozenset("not no never none neither nor without".split())


def _negates(text: str, shared: set) -> bool:
    """Whether *text* denies the fact its *shared* stems state.

    A negation counts only before those stems have all been said: "is not
    allergic to mango" denies the allergy, "allergic to mango, so no mango
    lassi" does not.
    """
    left = set(shared)
    for word in _memory_tokens(text.replace("’", "'")):
        if not left:
            return False
        if word in _NEGATION_WORDS or word.endswith("n't"):
            return True
        left.discard(_stem(word))
    return False


#: Words that can label a memory sensitive ("(private health info, marked
#: sensitive)"). Compounds such as "case-sensitive" are not that.
_SENSITIVE_WORDS_RE = re.compile(
    r"""
    (?<![\w-])(?:sensitive|confidential)(?![\w-])(?!\s+to\b)
    | \b(?:private|secret)\s+(?:\w+\s+){0,2}(?:info|information|data|details?|matter)\b
    | \b(?:mark(?:ed)?|flag(?:ged)?|treat(?:ed)?|keep|kept|keeping)\s+
      (?:(?:it|this|that|as)\s+)*(?:private|secret)\b
    | \bdo(?:n['’]t|\s+not)\s+share\b
    | \bhandle\s+with\s+care\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

#: Where one clause of a memory ends: brackets, sentence marks, dashes, commas.
_CLAUSE_SPLIT_RE = re.compile(r"[()\[\];:,]|[.!?](?=\s|$)|\s[-–—]+\s|[–—]")


#: Stems a clause may hold and still be only a note that the memory is sensitive.
_NOTE_STEMS = frozenset(
    "sens conf priv secr info data deta medi heal fina pers mark flag trea "
    "keep kept hand care shar matt".split()
)

#: A clause that ends by calling what came before it sensitive ("... and it's
#: sensitive"); "it's sensitive to light" states something instead.
_PRONOUN_NOTE_RE = re.compile(
    r"""
    \b(?:it|this|that)(?:['’]s|\s+is)\s+(?:\w+\s+)?
    (?:sensitive|confidential|private|secret)
    (?:\s+(?:info|information|data|details?|matter))?\s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_BARE_NOTES = frozenset({"sensitive", "confidential"})
_BARE_STEMS = frozenset(word[:4] for word in _BARE_NOTES)

_BRACKETED_RE = re.compile(r"\([^()]*\)")

#: A request to keep what follows private ("Remember privately: ..."); the
#: adverb alone ("a privately owned school") says nothing about a memory.
_PRIVATE_REQUEST_RE = re.compile(
    r"""
    \b(?:remember|note|save|store|record|memori[sz]e)\s+(?:(?:this|that|it)\s+)?
      (?:privately|secretly|in\s+private|in\s+confidence)\b
    | \b(?:privately|secretly)\s+(?:remember|note|save|store|record|memori[sz]e)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _is_sensitivity_note(clause: str) -> bool:
    """Whether *clause* only says the memory is sensitive ("private health
    info"), unlike one that also states something ("sensitive skin")."""
    return (
        bool(_SENSITIVE_WORDS_RE.search(clause))
        and content_stems(clause) <= _NOTE_STEMS
    )


def says_sensitive(text: str) -> bool:
    """Whether *text* carries a note that the memory is sensitive or private.

    The word must be about the memory ("marked sensitive", "(private health
    info)", "Confidential: ..."), not part of what it states ("sensitive
    skin", "confidential projects").
    """
    if _PRIVATE_REQUEST_RE.search(text):
        return True
    if any(_is_sensitivity_note(m.group()) for m in _BRACKETED_RE.finditer(text)):
        return True
    start, listed = 0, False
    for split in [*_CLAUSE_SPLIT_RE.finditer(text), None]:
        clause = text[start : split.start() if split else len(text)]
        if _PRONOUN_NOTE_RE.search(clause):
            return True
        if _is_sensitivity_note(clause):
            # The word alone is a note only as its own clause, outside a
            # list: "Confidential." yes; "has sensitive", "dry, sensitive" no.
            if not content_stems(clause) <= _BARE_STEMS:
                return True
            if not listed and clause.strip().lower() in _BARE_NOTES:
                return True
        if split:
            start, listed = split.end(), split.group() in (",", ":")
    return False


def _without_sensitivity_notes(text: str) -> str:
    """*text* minus the clauses that only say it is sensitive.

    "Allergic to mango (private health info, marked sensitive)" is the fact
    "Allergic to mango". A text that is one such clause is returned whole.
    """
    # A bracketed aside that says so goes whole: "(health, sensitive)".
    plain = _BRACKETED_RE.sub(
        lambda m: " " if _is_sensitivity_note(m.group()) else m.group(), text
    )
    spans = [m.span() for m in _CLAUSE_SPLIT_RE.finditer(plain)]
    edges = [0, *[edge for span in spans for edge in span], len(plain)]
    kept = "".join(
        " " if _is_sensitivity_note(plain[start:end]) else plain[start:end]
        for start, end in zip(edges, edges[1:])
    )
    return kept if content_stems(kept) else text


_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


@lru_cache(maxsize=4096)
def fact_key(text: str) -> frozenset:
    """The stems that say what a memory is about, sensitivity notes aside.

    A date is one stem, so two memories from one day don't share three.
    """
    return frozenset(
        content_stems(_ISO_DATE_RE.sub(r"\1\2\3", _without_sensitivity_notes(text)))
    )


#: Words that give a sentence its shape without saying what it is about:
#: common verbs, time and frequency, amounts. "Takes ... every morning" fits
#: fluoxetine and magnesium alike, so these never identify a fact. A word
#: missing here only makes matching stricter.
_FRAME_WORDS = frozenset("""
    be am is are was were been being have has had having do does did doing done
    get got gotten go goes went gone going take took taken make made see saw
    seen use need want like love prefer hate enjoy work live stay keep kept
    give gave given put say said tell told know knew known think thought feel
    felt find found come came call name mean let try tried start begin began
    stop finish end plan hope wait help ask look seem become became move run
    ran bring brought buy bought pay paid meet met eat ate drink drank sleep
    slept wake woke read write wrote play watch listen visit talk speak spoke
    walk drive drove attend meeting appointment session
    time day daily today tonight tomorrow yesterday week weekly weekday
    weekend month monthly year yearly annual hour minute morning afternoon
    evening night nightly noon midnight monday tuesday wednesday thursday
    friday saturday sunday january february march april may june july august
    september october november december spring summer autumn fall winter
    always usually often sometimes rarely never once twice again still already
    now currently recently lately soon later early late ago since before after
    during until while every each per next last past first second third
    one two three four five six seven eight nine ten dozen half couple few
    several many much more most less least some lot number amount around
    approximately roughly nearly almost over under only too very really quite
    thing something anything everything nothing someone anyone everyone person
    people way kind sort part new old good bad big small little long short own
    same other another different current main sure able because out off down
    near between through within myself mine yes
""".split())

#: Words for another person or a pet: whose fact a memory is.
_RELATION_WORDS = frozenset("""
    mother mom mum father dad parent sister brother sibling wife husband spouse
    partner girlfriend boyfriend fiance fiancee son daughter child children kid
    baby grandmother grandma grandfather grandpa aunt uncle cousin niece nephew
    friend roommate neighbor neighbour boss manager coworker colleague dog cat
    pet
""".split())

#: Stems that never name a forgotten sensitive fact: its kept stems lose
#: which words were distinctive, so the frame, relation and note words go.
_PLAIN_STEMS = (
    frozenset(
        stem
        for word in (*_FRAME_WORDS, *_RELATION_WORDS)
        if (stem := _stem(word)) is not None
    )
    | _NOTE_STEMS
)


def _plain_stem(stem: str) -> bool:
    """Whether a stem says nothing alone: a common word, a short number or a year."""
    digits = sum(c.isdigit() for c in stem)
    if not digits:
        return stem in _PLAIN_STEMS
    year = len(stem) == digits == 4 and "1900" <= stem <= "2100"
    return len(stem) <= 4 and (digits <= 3 or year)


_ACKNOWLEDGMENTS = frozenset(
    content_stems(
        "it's that's i've we've i'll we'll okay yes saved noted stored recorded "
        "remembered got forgotten erased"
    )
)


def _gives_value(text: set, memory: set) -> bool:
    """Whether *text* gives a memory's value without its subject: "It's violet-otter-92".

    Ordinary words never count alone. gaiacpp's ``givesValue`` is the same rule
    for one sentence.
    """
    shared = text & memory
    mostly = 2 * len(shared) >= len(text)
    telling = sum(not _plain_stem(w) for w in shared)
    for word in shared:
        digits = sum(c.isdigit() for c in word)
        if not digits:
            continue
        if mostly and len(shared) >= 3 and telling:
            return True
        # Between letters and digits: many in a code like B7K2X9, one in "python3".
        switches = sum(a.isdigit() != b.isdigit() for a, b in zip(word, word[1:]))
        # Two digits can identify A7BX3 or 7CX3, unlike a name with longer words.
        if (
            digits == 2
            and len(word) >= 4
            and switches >= 2
            and word.isascii()
            and word.isalnum()
            and not re.search(r"[a-z]{3}", word)
        ):
            return True
        if _plain_stem(word):
            continue
        if digits == len(word) and mostly:
            return True
        # "Saved: ABC123" gives only the value. "Install python311" is a different topic.
        if (
            text - shared <= _ACKNOWLEDGMENTS
            or (digits >= 3 and switches >= 2)
            or (digits >= 2 and telling >= 2)
        ):
            return True
    return False


#: Two capitals that are not an acronym naming something ("MS", "IQ" are).
_COMMON_CAPS = frozenset("AM PM OK TV ID IT US UK EU".split())

_TERM_RE = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")
_CLOCK_SUFFIX_RE = re.compile(r"(?<=\d)\s*([ap])\.?\s*m\b", re.IGNORECASE)
_FIGURE_RE = re.compile(r"(?<![\w.,])\d{1,3}(?:[.,]\d{3})+(?![\w,])|(?<!\w)\d+(?!\w)")


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith(("oes", "ses", "xes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _in(words: frozenset, word: str) -> bool:
    """Whether *word*, or the word it is a form of ("taking", "liked"), is in *words*."""
    forms = {word, _singular(word)}
    for ending in ("d", "ed", "ing", "ly"):
        if word.endswith(ending):
            forms |= {word[: -len(ending)], word[: -len(ending)] + "e"}
    return not words.isdisjoint(forms)


#: Words that make a row talk about a word rather than state a fact with it:
#: "Fluoxetine is spelled with an x", "Definition of fluoxetine".
_ABOUT_THE_WORD_RE = re.compile(
    r"""\b(?:
      spell(?:s|ed|t|ing)? | pronounc\w* | pronunciation\w* | defin(?:e|es|ed|ition\w*)
      | meaning | synonyms? | abbreviat\w* | acronyms? | translat\w* | etymolog\w*
      | words? | dictionar\w* | wikipedia | research\w* | stud(?:y|ies) | articles?
      | essays? | thesis | documentar\w* | podcasts? | lectures? | trivia | quiz\w*
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)


class _Terms(NamedTuple):
    """What a memory's text says, for telling one sensitive fact from another."""

    #: Every content word in order, cut to six letters so "allergic" meets
    #: "allergy"; numbers whole.
    order: Tuple[str, ...]
    said: frozenset
    #: The distinctive ones: what the fact is about ("fluoxetine").
    key: frozenset
    #: Exact figures of four or more digits ("92,000"), years and dates aside.
    figures: frozenset
    people: frozenset
    #: Words that talk about a word ("spelled", "definition").
    talk: frozenset


@lru_cache(maxsize=4096)
def _fact_terms(text: str) -> _Terms:
    # A bracketed label ("(health info)") files the fact; it adds no detail.
    plain = _BRACKETED_RE.sub(
        lambda m: " " if content_stems(m.group()) <= _NOTE_STEMS else m.group(),
        _without_sensitivity_notes(text),
    )
    plain = _ISO_DATE_RE.sub(" ", plain)
    figures = set()
    for found in _FIGURE_RE.finditer(plain):
        digits = re.sub(r"\D", "", found.group())
        if len(digits) > 4 or (len(digits) == 4 and not 1900 <= int(digits) <= 2100):
            figures.add(digits)
    order, key, people = [], set(), set()
    # A clock suffix belongs to the number even when written separately.
    for raw in _TERM_RE.findall(_CLOCK_SUFFIX_RE.sub(r"\1m", plain)):
        word = re.sub(r"['’]s$", "", raw.lower())
        if word[0].isdigit():
            order.append(word)
            continue
        acronym = len(raw) == 2 and raw.isupper() and raw not in _COMMON_CAPS
        if word in _STEM_STOPWORDS or (len(word) < 3 and not acronym):
            continue
        term = _singular(word)[:6]
        order.append(term)
        if _in(_RELATION_WORDS, word):
            people.add(term)
        elif not _in(_FRAME_WORDS, word):
            key.add(term)
    return _Terms(
        tuple(order),
        frozenset(order),
        frozenset(key),
        frozenset(figures),
        frozenset(people),
        frozenset(m.lower() for m in _ABOUT_THE_WORD_RE.findall(plain)),
    )


def _names(text: str, fact: _Terms) -> bool:
    """Whether *text* names the sensitive *fact*: one of its exact figures,
    or at least half of its distinctive words."""
    said = _fact_terms(text)
    if fact.figures & said.figures:
        return True
    return bool(fact.key) and 2 * len(fact.key & said.said) >= len(fact.key)


def _split_by_another_word(row: _Terms, fact: _Terms) -> bool:
    """Whether a distinctive word of the row's own sits inside the fact's
    words wherever they appear: "allergic to green mango" is not "allergic
    to mango"."""
    spots = [i for i, term in enumerate(row.order) if term in fact.key]
    for start in spots:
        seen: set = set()
        for end in range(start, len(row.order)):
            term = row.order[end]
            if term in fact.key:
                seen.add(term)
            elif term in row.key:
                break
            if seen == fact.key:
                return False
    return True


def _same_terms(a: _Terms, b: _Terms) -> bool:
    """The same distinctive words, exact figures and people, and no number
    one says that the other contradicts ("20mg" and "40mg")."""
    a_numbers = {term for term in a.order if term[0].isdigit()}
    b_numbers = {term for term in b.order if term[0].isdigit()}
    return (
        a.key == b.key
        and a.figures == b.figures
        and a.people == b.people
        and (not a_numbers or not b_numbers or a_numbers == b_numbers)
    )


def _states(row: _Terms, fact: _Terms) -> str:
    """Whether a row with *row*'s words states the sensitive *fact*.

    ``_COPY`` only when it is the same fact: the same distinctive words and
    exact figures, worded any way ("User takes fluoxetine" for "Takes
    fluoxetine every morning"). A row that holds the fact and says more
    ("takes sertraline and lithium" for "takes sertraline"), says part of
    it, shares only a figure ("rent is 92,000 euros" for "salary is 92,000
    euros"), or may be about something else ("allergic to green mango",
    "fluoxetine is spelled with an x") is ``_NEAR``: hidden, never forgotten
    with it. A shared sentence shape is no relation at all.
    """
    if not (fact.key or fact.figures) or not fact.figures <= row.figures:
        return ""
    held = fact.key & row.said
    if held != fact.key:
        figures = bool(fact.figures) and 2 * len(held) >= len(fact.key)
        return _NEAR if figures else ""
    if (
        not _same_terms(row, fact)
        or _split_by_another_word(row, fact)
        or row.talk - fact.talk
    ):
        return _NEAR
    return _COPY


def is_about_user(item: Dict) -> bool:
    """Whether a knowledge row is about the user, not the agent's own records.

    Tool lessons and per-session summaries are notes the agent keeps for
    itself; deleting one is housekeeping, not the user forgetting something.
    """
    if item.get("category") not in ABOUT_USER_CATEGORIES:
        return False
    if item.get("source") == LESSON_SOURCE:
        return False
    return not (
        item.get("source") == "consolidation"
        and (item.get("domain") or "").startswith("session:")
    )


#: Confidence bump applied to a knowledge entry each time it is recalled.
CONFIDENCE_BUMP_PER_RECALL: float = 0.02

#: Entries below this confidence are eligible for pruning.
LOW_CONFIDENCE_PRUNE_THRESHOLD: float = 0.1


_SAME_WORDS_RE = re.compile(_MEMORY_SYMBOL_RE.pattern + r"|[^\W_]+", re.IGNORECASE)
_DEDUP_TOKEN_RE = re.compile(
    r"(?:(?<![a-z0-9_])[+-])?\d[\d.,:/-]*\d(?:[ap]m\b)?|"
    + _MEMORY_SYMBOL_RE.pattern
    + r"|\w+"
)


def _identity_words(pattern: re.Pattern[str], text: str) -> list[str]:
    """Keep combining marks, including vowel signs that distinguish names."""
    if text.isascii():
        return pattern.findall(text)
    text = unicodedata.normalize("NFC", text).replace("−", "-")
    # Python's \w excludes marks. Match word boundaries on a same-length mask.
    mask = "".join(
        "x" if unicodedata.category(ch).startswith("M") else ch for ch in text
    )
    return [text[m.start() : m.end()] for m in pattern.finditer(mask)]


def _same_words(text: str) -> str:
    """*text*'s words in order, ignoring case and punctuation but not signs."""
    return " ".join(_identity_words(_SAME_WORDS_RE, text.lower()))


def _word_overlap(text1: str, text2: str) -> float:
    """Calculate word overlap ratio using Szymkiewicz-Simpson coefficient.

    |intersection| / min(|A|, |B|)

    A subset of a longer text still counts as a match — appropriate for dedup.
    Filler words don't count, so "I am ..." and "User is ..." overlap fully.
    """
    if _HAS_MEMORY_SYMBOL_RE.search(text1) or _HAS_MEMORY_SYMBOL_RE.search(text2):
        words1 = set(_memory_tokens(text1))
        words2 = set(_memory_tokens(text2))
    else:
        words1 = set(re.sub(r"[^\w\s]", " ", text1.lower()).split())
        words2 = set(re.sub(r"[^\w\s]", " ", text2.lower()).split())

    if _has_symbol_conflict(words1, words2):
        return 0.0
    words1 = {w.removesuffix("'s") for w in words1} - _DEDUP_FILLER_WORDS
    words2 = {w.removesuffix("'s") for w in words2} - _DEDUP_FILLER_WORDS
    if not words1 or not words2:
        return 0.0

    intersection = words1 & words2
    min_size = min(len(words1), len(words2))

    return len(intersection) / min_size if min_size > 0 else 0.0


#: Words that never change what a memory says, so two memories that differ only
#: in these are the same memory. Negations and pronouns are deliberately absent.
_DEDUP_FILLER_WORDS = frozenset(
    "a an the is are was were am be been s my i me user users".split()
)


def _dedup_tokens(text: str) -> List[str]:
    """Words of *text* in order, lowercased, without punctuation or filler.

    A number keeps its inner punctuation, so "10" is not a prefix of "10:30".
    """
    # Keep "8 am" together before dropping the verb in "I am".
    text = _CLOCK_SUFFIX_RE.sub(r"\1m", text.lower())
    words = _identity_words(_DEDUP_TOKEN_RE, text)
    return [w for w in words if w not in _DEDUP_FILLER_WORDS]


def fact_words(text: str) -> Tuple[str, ...]:
    """The words two copies of one fact share: ``_dedup_tokens`` of *text*."""
    return tuple(_dedup_tokens(text))


def _merged_duplicate(new: str, existing: str) -> Optional[str]:
    """The content to keep if *new* repeats *existing*, else None.

    Two memories are the same only when one's words, in order, start the
    other's: a restatement, or a refinement that adds to the end ("... is
    Elena" -> "... is Elena Petrova"). The fuller one is kept. A swapped,
    inserted or reordered word ("mother" -> "mother-in-law", "18" -> "19",
    "is" -> "is not") makes a different fact, which must not overwrite this one.
    """
    new_tokens, old_tokens = _dedup_tokens(new), _dedup_tokens(existing)
    if not new_tokens or not old_tokens:
        return None
    if new_tokens[: len(old_tokens)] == old_tokens:
        return new
    if old_tokens[: len(new_tokens)] == new_tokens:
        return existing
    return None


@lru_cache(maxsize=4096)
def _plain_fact_words(text: str) -> Tuple[str, ...]:
    """``fact_words`` of *text* without bracketed asides or sensitivity notes."""
    return fact_words(re.sub(r"\([^()]*\)", " ", _without_sensitivity_notes(text)))


def _same_fact(new: str, existing: str) -> Optional[str]:
    """The content to keep if the two texts state one fact, else None."""
    if _word_overlap(new, existing) < DEDUP_OVERLAP_THRESHOLD:
        return None
    return _merged_duplicate(new, existing)


#: ``MemoryStore.turn_kin`` verdicts: drop the restatement, store it flagged
#: as a copy of the row's fact, or store it flagged on its own.
TURN_COVERED, TURN_LINKED, TURN_FLAGGED = "covered", "linked", "flagged"

#: How two texts relate when at least one is sensitive.
_SAME, _COPY, _NEAR = "same", "copy", "near"


class _Relation(NamedTuple):
    kind: str
    #: The content to keep for ``_SAME``.
    kept: Optional[str]
    #: The first text states the second's fact, and the other way round.
    first_states: bool
    second_states: bool


_UNRELATED = _Relation("", None, False, False)


def _copy_qualifiers(text: str) -> list[str]:
    """Names, signs and suffixes the ASCII stems can miss in a sensitive fact."""
    return [
        word
        for word in _plain_fact_words(text)
        if not word.isascii()
        or word.startswith(("-", "+"))
        or word.endswith(("+", "#"))
    ]


def _apart(a: str, b: str) -> bool:
    """Whether two texts with shared words are still two facts: one denies
    what the other says, or they are about different people."""
    shared = fact_key(a) & fact_key(b)
    return (
        _copy_qualifiers(a) != _copy_qualifiers(b)
        or _negates(a, shared) != _negates(b, shared)
        or _fact_terms(a).people != _fact_terms(b).people
    )


def _one_fact(a: str, b: str) -> bool:
    """Whether two wordings name the same fact (``_same_terms``)."""
    return _same_terms(_fact_terms(a), _fact_terms(b))


def _relate(
    a: str,
    b: str,
    a_sensitive: bool,
    b_sensitive: bool,
    a_entity: Optional[str] = None,
    b_entity: Optional[str] = None,
) -> _Relation:
    """How *a* relates to *b*; only a sensitive text is a fact to be a copy of.

    ``_SAME``: one fact, and one wording starts the other, so one row is
    enough. ``_COPY``: the same fact worded another way (``_states``).
    ``_NEAR``: too close to leave readable, never close enough to forget
    together: it denies the fact, is about another person, says more or
    less than the sensitive text, or may be about something else
    (``_states``). Only rows with the same distinctive words and figures
    are one fact: "Takes sertraline and lithium" holds "Takes sertraline"
    but is not it. A shared sentence shape is no relation, and neither is
    anything between rows about different people (``_same_subject``).
    """
    if not _same_subject(a, a_entity, b, b_entity):
        return _UNRELATED
    a_terms, b_terms = _fact_terms(a), _fact_terms(b)
    a_words, b_words = _plain_fact_words(a), _plain_fact_words(b)
    shorter = min(len(a_words), len(b_words))
    start = a_terms if len(a_words) <= len(b_words) else b_terms
    starts = (
        bool(shorter)
        and a_words[:shorter] == b_words[:shorter]
        and bool(start.key or start.figures)
    )
    a_states = _states(a_terms, b_terms) if b_sensitive else ""
    b_states = _states(b_terms, a_terms) if a_sensitive else ""
    if starts or _COPY in (a_states, b_states):
        if _apart(a, b):
            return _Relation(_NEAR, None, False, False)
        if starts and _one_fact(a, b):
            return _Relation(_SAME, a if len(a_words) > len(b_words) else b, True, True)
        if _COPY in (a_states, b_states):
            return _Relation(_COPY, None, a_states == _COPY, b_states == _COPY)
        # One wording starts the other and says more: never one fact.
        return _Relation(_NEAR, None, False, False)
    part = (b_sensitive and a_terms.key and a_terms.said <= b_terms.said) or (
        a_sensitive and b_terms.key and b_terms.said <= a_terms.said
    )
    near = part or _NEAR in (a_states, b_states)
    return _Relation(_NEAR, None, False, False) if near else _UNRELATED


def _person_tag(entity: Optional[str]) -> Optional[str]:
    """The name in a ``person:Sam`` tag; None for the user or any other tag."""
    if not entity or _is_user_tag(entity):
        return None
    kind, _, name = entity.lower().partition(":")
    return name.strip() or None if kind == "person" else None


def _same_subject(
    a: str, a_entity: Optional[str], b: str, b_entity: Optional[str]
) -> bool:
    """Whether two rows can be about the same one.

    Only a ``person:`` tag naming someone else sets a row apart, and only
    from a row that neither carries the tag nor names that person. Topic tags
    (``medication:fluoxetine``, ``health``) say what, not who.
    """
    a_name, b_name = _person_tag(a_entity), _person_tag(b_entity)
    if a_name == b_name:
        return True
    if a_name and b_name:
        return False
    name, text = (a_name, b) if a_name else (b_name, a)
    words = set(re.findall(r"[a-z0-9]+", text.lower()))
    return set(re.findall(r"[a-z0-9]+", cast(str, name))) <= words


#: Names a ``type:name`` tag gives the user themselves ("person:user").
_USER_TAG_NAMES = ("user", "me", "self", "myself")


def _same_subject_sql(entity: Optional[str]) -> Tuple[str, tuple]:
    """SQL condition on ``k.entity`` for rows about the same subject as *entity*.

    No tag, a bare label ("user", "health"), a ``user:`` tag or a tag that
    names the user (``person:user``) is the user, so those are one subject:
    the remember tool tags, extraction often doesn't. Any other ``type:name``
    tag (``person:Sam``, ``app:slack``) is its own subject and matches only
    itself.
    """
    if entity is not None and not _is_user_tag(entity):
        return "k.entity = ?", (entity,)
    return (
        "(k.entity IS NULL OR instr(k.entity, ':') = 0 "
        "OR lower(k.entity) LIKE 'user:%' "
        "OR lower(trim(substr(k.entity, instr(k.entity, ':') + 1))) IN "
        f"({','.join('?' * len(_USER_TAG_NAMES))}))"
    ), _USER_TAG_NAMES


def _is_user_tag(entity: str) -> bool:
    kind, sep, name = entity.lower().partition(":")
    return not sep or kind == "user" or name.strip() in _USER_TAG_NAMES


def _same_tag(a: Optional[str], b: Optional[str]) -> bool:
    """``_same_subject_sql`` for two rows already read."""
    if a is None or _is_user_tag(a):
        return b is None or _is_user_tag(b)
    return a == b


def _review_words(text: str) -> Tuple[str, ...]:
    """Equivalent phrasings for review only. Never used to group or erase rows."""
    words = fact_words(re.sub(r"\bi['’]m\b", "I am", text, flags=re.IGNORECASE))
    if words[:2] in {
        ("live", "in"),
        ("lives", "in"),
        ("reside", "in"),
        ("resides", "in"),
        ("based", "in"),
    }:
        return ("live", *words[1:])
    subject = words[1:] if words and words[0] in {"have", "has"} else words
    if len(subject) >= 3 and subject[1] in {"called", "named"}:
        return (subject[0], "name", *subject[2:])
    return words


def _with_region(text: str, other: Tuple[str, ...]) -> bool:
    """A place can have a region after the comma, but not another clause."""
    place, _, region = text.partition(",")
    return (
        _review_words(place) == other
        and bool(re.fullmatch(r"[^\W\d_]+(?:[- ][^\W\d_]+){0,2}\.?", region.strip()))
        and not set(_memory_tokens(region)) & (_FRAME_WORDS | _NEGATION_WORDS)
    )


def _review_match(first: Dict, other: Dict) -> bool:
    """Whether two plain entries warrant asking the user about the second."""
    a, b = first["content"], other["content"]
    if not _same_tag(first["entity"], other["entity"]) or _apart(a, b):
        return False
    left, right = _fact_terms(a), _fact_terms(b)
    if not left.key & right.key or left.talk or right.talk:
        return False
    tokens_a, tokens_b = set(_memory_tokens(a)), set(_memory_tokens(b))
    if _has_symbol_conflict(tokens_a, tokens_b) or (
        (tokens_a ^ tokens_b) & {"was", "were", "former", "formerly", "previously"}
    ):
        return False
    x, y = _review_words(a), _review_words(b)
    if x == y:
        return True
    if x[:2] == y[:2] == ("live", "in"):
        return _with_region(a, y) or _with_region(b, x)

    # A vector alone cannot tell a shared topic from a shared fact.
    if (
        len(left.key) < 2
        or left.order != right.order
        or len(x) != len(y)
        or not _same_terms(left, right)
    ):
        return False
    p, q = first["embedding"], other["embedding"]
    if (
        not isinstance(p, bytes)
        or not isinstance(q, bytes)
        or not p
        or len(p) != len(q)
        or len(p) % 4
    ):
        return False
    u, v = memoryview(p).cast("f"), memoryview(q).cast("f")
    norm = math.hypot(*u) * math.hypot(*v)
    return bool(norm) and sum(i * j for i, j in zip(u, v)) / norm >= 0.85


def _review_revision(row: Dict) -> str:
    """Bind a click to the reviewed row without putting its text in a URL."""
    fields = (
        "id",
        "content",
        "category",
        "context",
        "entity",
        "domain",
        "due_at",
        "source",
        "updated_at",
    )
    return hashlib.sha256(json.dumps([row[key] for key in fields]).encode()).hexdigest()


# ============================================================================
# Timestamp helper
# ============================================================================


def _now_iso() -> str:
    """Return current local time in ISO 8601 with timezone offset."""
    return datetime.now().astimezone().isoformat()


def _safe_json_loads(value) -> object:
    """Deserialize a JSON string, returning None on failure.

    Guards against corrupt data in metadata/args columns crashing entire
    list queries — a single bad row should not prevent the rest from loading.
    """
    if not value:
        return None
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        logger.warning("[MemoryStore] corrupt JSON column value ignored: %.80r", value)
        return None


def _bounded_args_json(args: dict | None) -> str | None:
    """Tool args as JSON that always parses and fits MAX_FTS_QUERY_LENGTH.

    Cutting the serialized text left every large write_file/edit_file call
    unreadable in tool history. Long values are shortened instead, keeping
    short ones like file_path, and ``_truncated`` marks a partial result.
    """
    if not args:
        return None
    text = json.dumps(args, default=str)
    if len(text) <= MAX_FTS_QUERY_LENGTH:
        return text
    for limit in (200, 60, 0):
        shrunk: dict = {}
        for k, v in args.items():
            # Nested lists/dicts are shortened as their JSON text.
            v_text = v if isinstance(v, str) else json.dumps(v, default=str)
            shrunk[k] = v_text[:limit] + "..." if len(v_text) > limit else v
        shrunk["_truncated"] = True
        text = json.dumps(shrunk, default=str)
        if len(text) <= MAX_FTS_QUERY_LENGTH:
            return text
    keys: list[str] = []
    for key in sorted(str(k) for k in args):
        if (
            len(json.dumps({"_truncated": True, "keys": keys + [key]}))
            > MAX_FTS_QUERY_LENGTH
        ):
            break
        keys.append(key)
    return json.dumps({"_truncated": True, "keys": keys})


# ============================================================================
# Schema SQL
# ============================================================================

_SCHEMA_SQL = """
-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER NOT NULL,
    migrated_at TEXT NOT NULL
);

-- Conversations
CREATE TABLE IF NOT EXISTS conversations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    context     TEXT DEFAULT 'global',
    timestamp   TEXT NOT NULL,
    consolidated_at TEXT,
    asked_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_conv_session ON conversations(session_id);
CREATE INDEX IF NOT EXISTS idx_conv_ts ON conversations(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_conv_context ON conversations(context);

-- Conversations FTS5 (external content, porter stemmer for morphological matching)
CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(
    content,
    content=conversations,
    content_rowid=id,
    tokenize='porter unicode61'
);

-- Knowledge
CREATE TABLE IF NOT EXISTS knowledge (
    id          TEXT PRIMARY KEY,
    category    TEXT NOT NULL,
    content     TEXT NOT NULL,
    domain      TEXT,
    source      TEXT NOT NULL DEFAULT 'tool',
    confidence  REAL DEFAULT 0.5,
    metadata    TEXT,
    use_count   INTEGER DEFAULT 0,
    context     TEXT DEFAULT 'global',
    sensitive   INTEGER DEFAULT 0,
    entity      TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    last_used   TEXT,
    due_at      TEXT,
    reminded_at TEXT,
    embedding   BLOB,
    superseded_by TEXT,
    decayed_at  TEXT,
    fact_id     TEXT
);
-- knowledge.fact_id (v9): rows that state one fact share it, so forgetting or
-- flagging one reaches them all without comparing their wording again.
-- knowledge.decayed_at (v7): when confidence decay last ran on the row, kept
-- apart from updated_at, which the agent shows as "last confirmed".
CREATE INDEX IF NOT EXISTS idx_knowledge_due ON knowledge(due_at)
    WHERE due_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_knowledge_context ON knowledge(context);
CREATE INDEX IF NOT EXISTS idx_knowledge_entity ON knowledge(entity)
    WHERE entity IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_knowledge_sensitive ON knowledge(sensitive)
    WHERE sensitive = 1;

-- Knowledge FTS5 (standalone, manually synced, porter stemmer for morphological matching)
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(content, domain, category, tokenize='porter unicode61');

-- Key/value metadata (e.g. the embedder id that produced stored vectors).
-- Lives in the DB (not a sidecar file) so it is atomic with the data it
-- describes and visible to every connection — the agent and the UI memory
-- router open the same DB from different code paths (#1744).
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Tool history
CREATE TABLE IF NOT EXISTS tool_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    tool_name   TEXT NOT NULL,
    args        TEXT,
    result_summary TEXT,
    success     INTEGER NOT NULL,
    executed    INTEGER NOT NULL DEFAULT 1,
    error       TEXT,
    duration_ms INTEGER,
    timestamp   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_name ON tool_history(tool_name);
CREATE INDEX IF NOT EXISTS idx_tool_session ON tool_history(session_id);
CREATE INDEX IF NOT EXISTS idx_tool_success ON tool_history(success);
CREATE INDEX IF NOT EXISTS idx_tool_ts ON tool_history(timestamp DESC);

-- Procedures (v3 — procedural memory, #887)
-- A distilled, reusable SKILL.md-shaped procedure synthesized from clusters of
-- successful tool sequences.  Its own table (not knowledge): different origin,
-- unit, quality signal, removal semantics, and embedding corpus.  A brand-new
-- table, so it is created here via CREATE TABLE IF NOT EXISTS for both fresh
-- and migrating databases; the v2->v3 step only advances the version marker.
CREATE TABLE IF NOT EXISTS procedures (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,              -- kebab-case (-> SKILL.md name)
    when_to_use     TEXT NOT NULL,              -- trigger; embedded for recall (-> description)
    markdown_body   TEXT NOT NULL,              -- full procedure incl. edge cases inline
    tools_required  TEXT,                       -- JSON array — the tool-loader recipe contract
    tool_sequence   TEXT,                       -- JSON — the distilled step pattern
    success_count   INTEGER NOT NULL DEFAULT 0,
    attempt_count   INTEGER NOT NULL DEFAULT 0, -- success_count / attempt_count = success rate
    provenance      TEXT,                       -- JSON {source:'synthesized', from_sessions:[...]}
    version         TEXT NOT NULL DEFAULT '1.0.0',
    enabled         INTEGER NOT NULL DEFAULT 1, -- disable without delete (blocks recall)
    embedding       BLOB,                       -- over when_to_use; its OWN vector index
    superseded_by   TEXT,                       -- set on supersede (higher success rate)
    created_at      TEXT NOT NULL,
    last_used_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_proc_name ON procedures(name);
CREATE INDEX IF NOT EXISTS idx_proc_enabled ON procedures(enabled)
    WHERE enabled = 1;
CREATE INDEX IF NOT EXISTS idx_proc_superseded ON procedures(superseded_by)
    WHERE superseded_by IS NOT NULL;

-- Source request vectors are for recall only. Keep rowids for gaia repair memory.
CREATE TABLE IF NOT EXISTS procedure_goals (
    procedure_id TEXT NOT NULL,
    embedding    BLOB NOT NULL,
    PRIMARY KEY (procedure_id, embedding)
);

-- Learned overlay on an AUTHORED skill (v4 — adaptive skills, #2674).
-- A sibling of `procedures`, not a subtype: a procedure is standalone and
-- recallable, a delta is an *attachment* keyed by (base identity, section
-- anchor). It also cannot live in `procedures` mechanically — that table's
-- when_to_use/markdown_body are NOT NULL, and the synthesis reconciler would
-- treat a fragment as a supersede target for a whole procedure.
CREATE TABLE IF NOT EXISTS skill_deltas (
    id             TEXT PRIMARY KEY,
    base_name      TEXT NOT NULL,           -- authored skill name (== its directory)
    base_root      TEXT,                    -- discovery root that supplied the base
    base_version   TEXT,                    -- base `version` at write time (may be NULL)
    scope          TEXT NOT NULL,           -- namespaced agent id, or 'user' when shared
    kind           TEXT NOT NULL,           -- replace_section | replace_snippet | drop_section
    learn_tier     INTEGER NOT NULL DEFAULT 3,  -- NOT the security tier; see skills/tiers.py
    anchor_section TEXT NOT NULL,           -- section slug in the authored body
    anchor_digest  TEXT NOT NULL,           -- sha256 of that section at write time
    payload        TEXT NOT NULL,           -- JSON, shape per `kind`
    provenance     TEXT NOT NULL,           -- JSON {source, turns:[...]} — trust class
    status         TEXT NOT NULL DEFAULT 'staged',  -- staged|active|archived|orphaned
    success_count  INTEGER NOT NULL DEFAULT 0,
    attempt_count  INTEGER NOT NULL DEFAULT 0,
    embedding      BLOB,                    -- reserved for retrieval-gated kinds
    superseded_by  TEXT,                    -- lineage; the row is KEPT, never deleted
    created_at     TEXT NOT NULL,
    approved_at    TEXT,                    -- consent-gate stamp; NULL while staged
    last_used_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_delta_base ON skill_deltas(base_name, scope);
CREATE INDEX IF NOT EXISTS idx_delta_active ON skill_deltas(status)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_delta_superseded ON skill_deltas(superseded_by)
    WHERE superseded_by IS NOT NULL;

-- Synthesis marks (v5 — procedural memory, #887).
-- One row per session a synthesis pass already handed to the distiller, with
-- the outcome. The `meta` watermark alone cannot express this: it is a single
-- timestamp, so a handled session that sits ABOVE an unhandled older one would
-- re-enter the window and be distilled again every pass.
CREATE TABLE IF NOT EXISTS synthesis_marks (
    session_id  TEXT PRIMARY KEY,
    outcome     TEXT NOT NULL,   -- distilled | unusable
    goal        TEXT,
    detail      TEXT,            -- why, for the unusable case
    marked_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_synthesis_marks_outcome
    ON synthesis_marks(outcome);

-- Forgotten memories (v6, #4730). What the user asked GAIA to forget, kept so
-- consolidation, which re-reads old conversations, does not learn it again.
-- A sensitive row keeps only its word stems, never its text.
CREATE TABLE IF NOT EXISTS forgotten (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    content      TEXT NOT NULL,
    category     TEXT,
    sensitive    INTEGER NOT NULL DEFAULT 0,
    forgotten_at TEXT NOT NULL,
    origin_session TEXT
);

-- Agent UI chats the user deleted (#5931). A stopped turn can finish after its
-- chat is gone, in another process; its writes check here and file nothing.
CREATE TABLE IF NOT EXISTS deleted_sessions (
    session_id  TEXT PRIMARY KEY,
    deleted_at  TEXT NOT NULL
);
"""

# The first two triggers sync conversations_fts (external-content FTS5 table).
# Only INSERT and DELETE triggers are defined because conversation turns are
# append-only — store_turn() only ever INSERTs, never UPDATEs existing rows.
# If UPDATE support is added in the future, a corresponding AFTER UPDATE
# trigger must be added here to keep the FTS index in sync.
_TRIGGER_SQL = [
    """
    CREATE TRIGGER IF NOT EXISTS conv_fts_ai AFTER INSERT ON conversations BEGIN
        INSERT INTO conversations_fts(rowid, content) VALUES (new.id, new.content);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS conv_fts_ad AFTER DELETE ON conversations BEGIN
        INSERT INTO conversations_fts(conversations_fts, rowid, content)
        VALUES ('delete', old.id, old.content);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS proc_goals_ad AFTER DELETE ON procedures BEGIN
        DELETE FROM procedure_goals WHERE procedure_id = old.id;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS proc_goals_au AFTER UPDATE OF embedding ON procedures
    WHEN old.embedding IS NOT new.embedding BEGIN
        DELETE FROM procedure_goals WHERE procedure_id = old.id;
    END
    """,
]

# v2-specific indexes that reference columns added in the v1 → v2 migration.
# Created AFTER migration in _init_schema() so the columns are guaranteed to
# exist.  IF NOT EXISTS makes them idempotent.
_V2_INDEX_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_knowledge_no_embedding "
    "ON knowledge(id) WHERE embedding IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_knowledge_superseded "
    "ON knowledge(superseded_by) WHERE superseded_by IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_conv_not_consolidated "
    "ON conversations(session_id) WHERE consolidated_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_knowledge_reconcile "
    "ON knowledge(updated_at DESC, category) "
    "WHERE superseded_by IS NULL AND embedding IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_knowledge_fact "
    "ON knowledge(fact_id) WHERE fact_id IS NOT NULL",
]

_SCHEMA_VERSION = 11

# Every table, index and trigger the schema creates, to tell a complete database
# from one that still needs creating or migrating.
_SCHEMA_OBJECTS = frozenset(
    re.findall(
        r"CREATE\s+(?:VIRTUAL\s+)?(?:TABLE|INDEX|TRIGGER)\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)",
        re.sub(
            r"--[^\n]*", "", "\n".join([_SCHEMA_SQL, *_TRIGGER_SQL, *_V2_INDEX_SQL])
        ),
        re.IGNORECASE,
    )
)


# ============================================================================
# MemoryStore
# ============================================================================


def _validate_category(category: str, *, allow_privileged: bool, where: str) -> None:
    """Reject a privileged category from a caller that did not opt in.

    Unknown categories are left alone: hub agents keep their own (the email
    agent's ``reply_behavior``), and they never render into the system prompt.

    Args:
        category: The category the caller wants to write.
        allow_privileged: True only for admin/system callers (onboarding,
            system-context collection, ``gaia memory``, reviewed dashboard
            commits).
        where: Method name, used in the error message.

    Raises:
        ValueError: The category is privileged and the caller did not opt in.
    """
    if category in _PRIVILEGED_CATEGORIES and not allow_privileged:
        raise ValueError(
            f"MemoryStore.{where}(): category={category!r} is privileged and "
            f"the caller did not pass allow_privileged=True. Privileged rows "
            f"lead every system prompt, so only onboarding, system-context "
            f"collection and the memory admin paths may write them. Chat-turn "
            f"callers (LLM extraction, consolidation, the remember tool) must "
            f"use one of {sorted(EXTRACTABLE_CATEGORIES)}."
        )


MEMORY_DB_ENV = "GAIA_MEMORY_DB"
GAIA_HOME_ENV = "GAIA_HOME"


def resolve_memory_db_path() -> Path:
    """Resolve the default memory DB path from the environment.

    Precedence:

    1. ``GAIA_MEMORY_DB`` — an explicit path to the database FILE. This is the
       isolation switch: a test harness points it at a throwaway file so a test
       drive never writes into the user's real second brain.
    2. ``GAIA_HOME`` — relocates the whole ``~/.gaia`` tree; the DB lands at
       ``$GAIA_HOME/memory.db``.
    3. ``~/.gaia/memory.db``.

    An override that names an unusable path raises. Falling back to the real
    store on a bad override is exactly the failure this function exists to
    prevent — a harness that thinks it is isolated but is not.

    Raises:
        ValueError: an override is set but blank, or names an existing
            directory.
        OSError: the override's parent directory cannot be created.
    """
    for env_var in (MEMORY_DB_ENV, GAIA_HOME_ENV):
        raw = os.environ.get(env_var)
        if raw is None:
            continue
        if not raw.strip():
            raise ValueError(
                f"{env_var} is set but empty. Point it at a writable path "
                f"(e.g. {env_var}=/tmp/gaia-test/memory.db) or unset it to use "
                f"the default ~/.gaia/memory.db."
            )
        resolved = Path(os.path.expandvars(os.path.expanduser(raw.strip())))
        candidate = resolved / "memory.db" if env_var == GAIA_HOME_ENV else resolved
        if candidate.is_dir():
            raise ValueError(
                f"{env_var}={raw!r} resolves to a directory ({candidate}), not a "
                f"database file. Point it at a file path such as "
                f"{candidate / 'memory.db'}."
            )
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise OSError(
                f"{env_var}={raw!r}: cannot create the parent directory "
                f"{candidate.parent} for the memory database: {e}"
            ) from e
        logger.info("[MemoryStore] using %s override: %s", env_var, candidate)
        return candidate

    gaia_dir = make_private_dir(default_gaia_home())
    return gaia_dir / "memory.db"


class MemoryStoreClosedError(RuntimeError):
    """A store call arrived after ``close()``."""


class MemoryCountChanged(RuntimeError):
    """An erase was refused because the total changed after confirmation."""

    def __init__(self, current_count: int):
        self.current_count = current_count
        super().__init__("The number of saved memories changed. Nothing was deleted.")


class MemoryScrubError(RuntimeError):
    """Memory was erased, but the deleted text may still be readable in the file."""


class MemoryStore:
    """Pure SQLite storage for agent memory. No agent dependencies."""

    def __init__(self, db_path: Path | None = None):
        """Open/create DB at db_path.

        When ``db_path`` is None the location comes from
        :func:`resolve_memory_db_path` — ``GAIA_MEMORY_DB``, then ``GAIA_HOME``,
        then ``~/.gaia/memory.db``.

        Uses WAL mode. Thread-safe via threading.Lock.
        """
        if db_path is None:
            db_path = resolve_memory_db_path()
        else:
            db_path = Path(db_path)
            db_path.parent.mkdir(parents=True, exist_ok=True)

        self._db_path = db_path
        if str(db_path) != ":memory:":
            make_private_sqlite(db_path)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._lock = threading.Lock()
        self._closed = False

        try:
            self._init_schema()
        except BaseException:
            # Left open, it keeps a damaged file from being moved on Windows.
            self._conn.close()
            raise
        logger.debug("[MemoryStore] initialized at %s", db_path)

    # ------------------------------------------------------------------
    # Schema initialization
    # ------------------------------------------------------------------

    def _init_schema(self):
        """Create tables, indexes, triggers, and set WAL mode.

        Existing databases migrate automatically. Version 10 adds the optional
        request time for the forget filter while keeping the stored end time.
        Version 11 records which native chat requested a deletion, when known.
        """
        with self._locked():
            enable_wal(self._conn)
            # Allow up to 5 s of retries before raising SQLITE_BUSY.  This
            # prevents spurious errors when the dashboard REST singleton and
            # the ChatAgent instance share the same WAL file concurrently.
            self._conn.execute("PRAGMA busy_timeout=5000")
            # Forgotten memories are zeroed in the file, not left in free pages.
            self._conn.execute("PRAGMA secure_delete=ON")
            if self._schema_is_current_locked():
                return
            # One write transaction, not one per statement: another process
            # creating the same database then waits for a single commit
            # instead of losing the write lock to ~40 back-to-back ones.
            try:
                self._conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA_SQL)
                for trigger_sql in _TRIGGER_SQL:
                    self._conn.execute(trigger_sql)

                cursor = self._conn.execute("SELECT COUNT(*) FROM schema_version")
                if cursor.fetchone()[0] == 0:
                    self._conn.execute(
                        "INSERT INTO schema_version VALUES (?, ?)",
                        (_SCHEMA_VERSION, _now_iso()),
                    )
                else:
                    self._migrate_schema_locked()

                # After migration, which adds the columns these index.
                for idx_sql in _V2_INDEX_SQL:
                    self._conn.execute(idx_sql)

                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise

    def _schema_is_current_locked(self) -> bool:
        """True when every schema object exists at the current version (read-only).

        Lets an existing database open without taking the write lock, so a
        process writing to it cannot hold the open up.
        """
        names = {r[0] for r in self._conn.execute("SELECT name FROM sqlite_master")}
        if not _SCHEMA_OBJECTS <= names:
            return False
        row = self._conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        return row[0] == _SCHEMA_VERSION

    def _migrate_schema_locked(self):
        """Run schema migrations if needed. Must hold self._lock.

        Migrations are additive — ALTER TABLE ADD COLUMN (v1->v2) and new
        CREATE TABLEs (v2->v3, v3->v4, v4->v5), both of which SQLite applies
        without rewriting existing rows.  Each step is guarded so a partial
        prior migration re-runs cleanly, and the steps chain (a v1 database is
        taken to v5).
        """
        cursor = self._conn.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        )
        row = cursor.fetchone()
        current_version = row[0] if row else 1

        if current_version < 2:
            logger.info("[MemoryStore] migrating schema v%d -> v2", current_version)

            # v1 -> v2: add embedding, superseded_by to knowledge;
            #           add consolidated_at to conversations.
            #           Indexes are created by _init_schema() after this returns.
            _v2_alter_statements = [
                "ALTER TABLE knowledge ADD COLUMN embedding BLOB",
                "ALTER TABLE knowledge ADD COLUMN superseded_by TEXT",
                "ALTER TABLE conversations ADD COLUMN consolidated_at TEXT",
            ]
            for stmt in _v2_alter_statements:
                try:
                    self._conn.execute(stmt)
                except sqlite3.OperationalError as e:
                    # "duplicate column name" — column already exists from
                    # a partial prior migration.  Safe to ignore.
                    if "duplicate column" in str(e).lower():
                        logger.debug("[MemoryStore] migration column exists: %s", e)
                    else:
                        raise

            self._conn.execute(
                "UPDATE schema_version SET version = 2, migrated_at = ?",
                (_now_iso(),),
            )
            logger.info("[MemoryStore] schema migration to v2 complete")
            current_version = 2

        if current_version < 3:
            logger.info("[MemoryStore] migrating schema v%d -> v3", current_version)

            # v2 -> v3: add the procedures table (procedural memory).
            # The table and its indexes are created by _SCHEMA_SQL's
            # CREATE TABLE IF NOT EXISTS, which already ran in _init_schema(),
            # so this step only advances the version marker.  Additive only —
            # no knowledge / tool_history / conversations row is touched.
            self._conn.execute(
                "UPDATE schema_version SET version = 3, migrated_at = ?",
                (_now_iso(),),
            )
            logger.info("[MemoryStore] schema migration to v3 complete")
            current_version = 3

        if current_version < 4:
            logger.info("[MemoryStore] migrating schema v%d -> v4", current_version)

            # v3 -> v4: add the skill_deltas table (adaptive skills).
            # Same shape as the v2 -> v3 step: _SCHEMA_SQL's CREATE TABLE IF NOT
            # EXISTS already ran in _init_schema(), so this only advances the
            # marker. Additive — no existing row or read path is touched, and an
            # older GAIA opening a v4 file still sees every table it knows.
            self._conn.execute(
                "UPDATE schema_version SET version = 4, migrated_at = ?",
                (_now_iso(),),
            )
            logger.info("[MemoryStore] schema migration to v4 complete")
            current_version = 4

        if current_version < 5:
            logger.info("[MemoryStore] migrating schema v%d -> v5", current_version)

            # v4 -> v5: add the synthesis_marks table (procedural memory).
            # Same shape as the two steps above — _SCHEMA_SQL's CREATE TABLE IF
            # NOT EXISTS already ran in _init_schema(), so this only advances the
            # marker.  A store written before this build has no marks and no
            # watermark: synthesis reads that as "nothing consumed yet" and
            # distils its history once, then records both.
            self._conn.execute(
                "UPDATE schema_version SET version = 5, migrated_at = ?",
                (_now_iso(),),
            )
            logger.info("[MemoryStore] schema migration to v5 complete")
            current_version = 5

        if current_version < 6:
            # v5 -> v6: add the forgotten table. Same shape as above:
            # the table already exists, so this only advances the marker.
            self._conn.execute(
                "UPDATE schema_version SET version = 6, migrated_at = ?",
                (_now_iso(),),
            )
            logger.info("[MemoryStore] schema migration to v6 complete")
            current_version = 6

        if current_version < 7:
            # v6 -> v7: knowledge.decayed_at, so confidence decay stops
            # stamping updated_at ("last confirmed") on every idle memory.
            try:
                self._conn.execute("ALTER TABLE knowledge ADD COLUMN decayed_at TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
            self._conn.execute(
                "UPDATE schema_version SET version = 7, migrated_at = ?",
                (_now_iso(),),
            )
            logger.info("[MemoryStore] schema migration to v7 complete")
            current_version = 7

        if current_version < 8:
            # v7 -> v8: distinguish a pre-execution denial from a real failure.
            try:
                self._conn.execute(
                    "ALTER TABLE tool_history ADD COLUMN executed INTEGER NOT NULL DEFAULT 1"
                )
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
            self._conn.execute("""
                UPDATE tool_history
                SET executed = 0
                WHERE success = 0 AND executed = 1
                  AND (result_summary LIKE '%"status": "denied%'
                       OR result_summary LIKE '%''status'': ''denied''%')
                """)
            self._conn.execute(
                "UPDATE schema_version SET version = 8, migrated_at = ?", (_now_iso(),)
            )
            logger.info("[MemoryStore] schema migration to v8 complete")
            current_version = 8

        if current_version < 9:
            # v8 -> v9: knowledge.fact_id, and flag the rows an older build
            # stored plain although their own text says they are sensitive or
            # they state a fact the user marked sensitive.
            try:
                self._conn.execute("ALTER TABLE knowledge ADD COLUMN fact_id TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
            kinds = sorted(EXTRACTABLE_CATEGORIES - {"error"})
            labelled = [
                (kid,)
                for kid, content in self._conn.execute(
                    "SELECT id, content FROM knowledge WHERE sensitive = 0 "
                    f"AND category IN ({','.join('?' * len(kinds))})",
                    kinds,
                ).fetchall()
                if says_sensitive(content)
            ]
            self._conn.executemany(
                "UPDATE knowledge SET sensitive = 1 WHERE id = ?", labelled
            )
            for (kid,) in self._conn.execute(
                "SELECT id FROM knowledge WHERE sensitive = 1 "
                "AND superseded_by IS NULL ORDER BY created_at, rowid"
            ).fetchall():
                self._settle_sensitive_locked(kid)
            self._conn.execute(
                "UPDATE schema_version SET version = 9, migrated_at = ?", (_now_iso(),)
            )
            logger.info(
                "[MemoryStore] schema migration to v9 complete (%d rows flagged)",
                len(labelled),
            )
            current_version = 9

        if current_version < 10:
            # gaiacpp may already have added the column without changing the stamp.
            columns = self._conn.execute("PRAGMA table_info(conversations)")
            if not any(row[1] == "asked_at" for row in columns):
                self._conn.execute("ALTER TABLE conversations ADD COLUMN asked_at TEXT")
            self._conn.execute(
                "UPDATE schema_version SET version = 10, migrated_at = ?", (_now_iso(),)
            )
            logger.info("[MemoryStore] schema migration to v10 complete")
            current_version = 10

        if current_version < 11:
            # Older rows and deletions outside a native chat have no known origin.
            columns = self._conn.execute("PRAGMA table_info(forgotten)")
            if not any(row[1] == "origin_session" for row in columns):
                self._conn.execute(
                    "ALTER TABLE forgotten ADD COLUMN origin_session TEXT"
                )
            self._conn.execute(
                "UPDATE schema_version SET version = 11, migrated_at = ?", (_now_iso(),)
            )
            logger.info("[MemoryStore] schema migration to v11 complete")

    # ------------------------------------------------------------------
    # Low-level helpers
    # ------------------------------------------------------------------

    def _execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        """Execute SQL with lock. Commits automatically."""
        with self._locked():
            cursor = self._conn.execute(sql, params)
            self._conn.commit()
            return cursor

    def _row_to_knowledge_dict(self, row) -> Dict:
        """Convert a knowledge row tuple to a dict.

        Maps the standard 17-column SELECT (``_KNOWLEDGE_COLS``) to a dict.
        Does NOT include ``embedding`` — that BLOB is large and only fetched
        by dedicated methods (``get_items_with_embeddings``, etc.).
        """
        return {
            "id": row[0],
            "category": row[1],
            "content": row[2],
            "domain": row[3],
            "source": row[4],
            "confidence": row[5],
            "metadata": _safe_json_loads(row[6]),
            "use_count": row[7],
            "context": row[8],
            "sensitive": bool(row[9]),
            "entity": row[10],
            "created_at": row[11],
            "updated_at": row[12],
            "last_used": row[13],
            "due_at": row[14],
            "reminded_at": row[15],
            "superseded_by": row[16],
        }

    _KNOWLEDGE_COLS = (
        "id, category, content, domain, source, confidence, metadata, "
        "use_count, context, sensitive, entity, created_at, updated_at, "
        "last_used, due_at, reminded_at, superseded_by"
    )

    #: Extended column list that includes the embedding BLOB.  Only used by
    #: methods that need to return embeddings to the caller (e.g. to build the
    #: vector index, or for reconciliation).
    _KNOWLEDGE_COLS_WITH_EMBEDDING = (
        "id, category, content, domain, source, confidence, metadata, "
        "use_count, context, sensitive, entity, created_at, updated_at, "
        "last_used, due_at, reminded_at, superseded_by, embedding"
    )

    #: Procedure column list (v3).  Excludes the ``embedding`` BLOB so routine
    #: queries stay light; ``_PROCEDURE_COLS_WITH_EMBEDDING`` appends it for the
    #: vector-index builder.  Order matches ``_row_to_procedure_dict``.
    _PROCEDURE_COLS = (
        "id, name, when_to_use, markdown_body, tools_required, tool_sequence, "
        "success_count, attempt_count, provenance, version, enabled, "
        "superseded_by, created_at, last_used_at"
    )

    _PROCEDURE_COLS_WITH_EMBEDDING = (
        "id, name, when_to_use, markdown_body, tools_required, tool_sequence, "
        "success_count, attempt_count, provenance, version, enabled, "
        "superseded_by, created_at, last_used_at, embedding"
    )

    def _row_to_knowledge_dict_with_embedding(self, row) -> Dict:
        """Convert an 18-column row (including embedding) to a dict."""
        d = self._row_to_knowledge_dict(row)
        d["embedding"] = row[17]  # bytes or None
        return d

    # ==================================================================
    # Conversations
    # ==================================================================

    def store_turn(
        self,
        session_id: str,
        role: str,
        content: str,
        context: str = "global",
        *,
        preserve_full: bool = False,
        erase_count: int | None = None,
    ) -> None:
        """Store one conversation turn.

        Truncates content to 4000 chars. Code-generation agents can produce
        very long responses; storing the full text would bloat the FTS index
        and slow down conversation queries without adding search value.
        Extraction inventories can opt into preserve_full: retain one canonical
        turn up to 256000 characters, or fail explicitly above that bound.
        Empty or whitespace-only turns are silently skipped — they add no
        signal to conversation history and pollute FTS5 with empty entries.
        A turn that began before all of memory was erased (``erase_count`` as
        read then, see :meth:`erase_count`) is dropped, so a turn still
        finishing does not refill the log.
        """
        if not content or not content.strip():
            return  # Skip empty turns
        if preserve_full and len(content) > MAX_EXTRACTION_TURN_LENGTH:
            raise ValueError(
                "Extraction conversation exceeds the 256000-character memory limit"
            )
        if not preserve_full and len(content) > MAX_TURN_LENGTH:
            content = content[:MAX_TURN_LENGTH]
        now = _now_iso()
        with self._locked():
            if self._erased_since_for_write_locked(erase_count):
                logger.info(
                    "[MemoryStore] turn not stored: all memory was erased after "
                    "it began"
                )
                return
            try:
                self._conn.execute(
                    "INSERT INTO conversations (session_id, role, content, context, timestamp) "
                    "SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS "
                    "(SELECT 1 FROM deleted_sessions WHERE session_id = ?)",
                    (session_id, role, content, context, now, session_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def get_history(
        self,
        session_id: str | None = None,
        context: str | None = None,
        limit: int = 20,
    ) -> List[Dict]:
        """Retrieve recent conversation turns, ordered oldest-first."""
        conditions = []
        params: list = []

        if session_id is not None:
            conditions.append("session_id = ?")
            params.append(session_id)
        if context is not None:
            conditions.append("context = ?")
            params.append(context)

        where = ""
        if conditions:
            where = "WHERE " + " AND ".join(conditions)

        params.append(limit)

        sql = f"""
            SELECT id, session_id, role, content, context, timestamp
            FROM (
                SELECT id, session_id, role, content, context, timestamp
                FROM conversations
                {where}
                ORDER BY id DESC
                LIMIT ?
            ) sub ORDER BY id ASC
        """

        with self._locked():
            cursor = self._conn.execute(sql, tuple(params))
            rows = cursor.fetchall()

        return [
            {
                "id": r[0],
                "session_id": r[1],
                "role": r[2],
                "content": r[3],
                "context": r[4],
                "timestamp": r[5],
            }
            for r in rows
        ]

    def search_conversations(
        self,
        query: str,
        context: str | None = None,
        limit: int = 10,
    ) -> List[Dict]:
        """FTS5 keyword search across conversation content.

        Filterable by context. AND semantics with OR fallback.
        """
        safe_query = _sanitize_fts5_query(query, use_and=True)
        if not safe_query:
            return []

        with self._locked():
            results = self._fts5_search_conversations_locked(safe_query, context, limit)
            if not results:
                safe_query_or = _sanitize_fts5_query(query, use_and=False)
                if safe_query_or and safe_query_or != safe_query:
                    results = self._fts5_search_conversations_locked(
                        safe_query_or, context, limit
                    )

        return results

    @staticmethod
    def _turn_with_timing(row) -> Dict:
        """Keep the public end time. A native turn can start before a forget."""
        turn = {
            "id": row[0],
            "session_id": row[1],
            "role": row[2],
            "content": row[3],
            "context": row[4],
            "timestamp": row[5],
        }
        if row[6]:
            turn["asked_at"] = row[6]
        return turn

    def _fts5_search_conversations_locked(
        self, fts_query: str, context: Optional[str], limit: int
    ) -> List[Dict]:
        """Execute FTS5 search on conversations. Must hold self._lock."""
        try:
            if context is not None:
                cursor = self._conn.execute(
                    """
                    SELECT c.id, c.session_id, c.role, c.content, c.context, c.timestamp, c.asked_at
                    FROM conversations c
                    JOIN conversations_fts f ON c.id = f.rowid
                    WHERE conversations_fts MATCH ? AND c.context = ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (fts_query, context, limit),
                )
            else:
                cursor = self._conn.execute(
                    """
                    SELECT c.id, c.session_id, c.role, c.content, c.context, c.timestamp, c.asked_at
                    FROM conversations c
                    JOIN conversations_fts f ON c.id = f.rowid
                    WHERE conversations_fts MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (fts_query, limit),
                )
            return [self._turn_with_timing(r) for r in cursor.fetchall()]
        except sqlite3.OperationalError as e:
            logger.debug("[MemoryStore] FTS5 conversation search error: %s", e)
            return []

    def get_recent_conversations(
        self,
        days: int = 7,
        context: str | None = None,
        limit: int = 50,
    ) -> List[Dict]:
        """Get conversations from the last N days (timestamp-based).

        Returns turns ordered oldest-first.
        """
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat()

        conditions = ["timestamp >= ?"]
        params: list = [cutoff]

        if context is not None:
            conditions.append("context = ?")
            params.append(context)

        where = "WHERE " + " AND ".join(conditions)
        params.append(limit)

        sql = f"""
            SELECT id, session_id, role, content, context, timestamp, asked_at
            FROM conversations
            {where}
            ORDER BY id ASC
            LIMIT ?
        """

        with self._locked():
            cursor = self._conn.execute(sql, tuple(params))
            rows = cursor.fetchall()

        return [self._turn_with_timing(r) for r in rows]

    def count_conversation_turns(self, exclude_session: str | None = None) -> int:
        """Number of stored turns, optionally leaving out one session's."""
        sql = "SELECT COUNT(*) FROM conversations"
        params: tuple = ()
        if exclude_session is not None:
            sql += " WHERE session_id != ?"
            params = (exclude_session,)
        with self._locked():
            return int(self._conn.execute(sql, params).fetchone()[0])

    # ==================================================================
    # Knowledge — Store (with dedup)
    # ==================================================================

    @staticmethod
    def _refuse_model_markup(content: str, where: str) -> None:
        """The one write-side check every knowledge write goes through."""
        try:
            check_memory_content(content)
        except MemoryContentError as e:
            logger.warning(
                "[MemoryStore] %s refused model markup %s (%d unrun call(s))",
                where,
                e.markers,
                e.unrun_tool_calls,
            )
            raise

    def store(
        self,
        category: str,
        content: str,
        domain: str | None = None,
        metadata: dict | None = None,
        confidence: float = 0.5,
        due_at: str | None = None,
        source: str = "tool",
        context: str = "global",
        sensitive: bool = False,
        entity: str | None = None,
        allow_privileged: bool = False,
    ) -> str:
        """Store a knowledge entry with deduplication.

        Restating an entry in the same category+context+subject merges into it
        and keeps the fuller wording; a different fact that shares most of its
        words is stored as a new entry (see ``_merged_duplicate``).
        Validates due_at is a valid ISO 8601 string if provided.

        Args:
            allow_privileged: Opt-in required to write a category in
                ``_PRIVILEGED_CATEGORIES`` (system/profile/permission). Only
                onboarding, system-context collection, ``gaia memory`` and the
                reviewed dashboard commits pass it; anything reachable from a
                chat turn must not.

        Returns the knowledge ID (existing if deduped, new UUID if created).

        Storing from a ``TEACHING_SOURCES`` source also un-forgets a matching
        forgotten memory (see ``forget``).

        Raises:
            ValueError: If the category is privileged without
                ``allow_privileged``, content is empty, or due_at is not valid
                ISO 8601.
            MemoryContentError: Content carries the model's own tool-call
                markup or reasoning tokens.
        """
        _validate_category(category, allow_privileged=allow_privileged, where="store")

        # Reject empty content early — FTS5 indexes empty strings, wasting space
        # and polluting search results with no-op entries.
        if not content or not content.strip():
            raise ValueError("MemoryStore.store(): content must be non-empty")

        # Before truncation, so markup past the cap cannot slip through.
        self._refuse_model_markup(content, where="store")

        # Truncate very long content to prevent context overflow when injected
        # into the system prompt. MAX_CONTENT_LENGTH chars ≈ 500 tokens — enough for any fact.
        if len(content) > MAX_CONTENT_LENGTH:
            content = content[:MAX_CONTENT_LENGTH]

        # Clamp confidence to [0.0, 1.0].  Programmatic callers (e.g. scripts
        # running eval or migration) can accidentally pass values outside this
        # range; unclamped values corrupt avg_confidence stats.
        confidence = max(0.0, min(1.0, float(confidence)))

        # Normalize empty strings to None for optional text fields.
        # Empty strings break dedup and indexing:
        # - _find_similar_locked() uses `k.entity IS NULL` for entity=None and
        #   `k.entity = ?` for entity="", so "" and NULL are treated as different
        #   scopes, allowing duplicates across the two.
        # - The `WHERE entity IS NOT NULL` index also counts "" as an entity.
        domain = domain or None
        entity = entity or None

        # Validate and normalize due_at to timezone-aware ISO 8601.
        # If the caller provides a naive datetime (no offset), localize it to
        # the local timezone so that SQL string comparisons remain consistent.
        if due_at is not None:
            dt = datetime.fromisoformat(due_at)
            if dt.tzinfo is None:
                dt = dt.astimezone()  # attach local tz
            due_at = dt.isoformat()

        metadata_json = json.dumps(metadata) if metadata else None
        now = _now_iso()

        with self._locked():
            # Write lock before the dedup read: every chat has its own connection,
            # and two that both read "no match" would each insert the fact.
            if not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                if source in TEACHING_SOURCES:
                    # Taught again on purpose, so it is no longer forgotten.
                    self._unforget_locked(content)

                # Check for dedup match (scoped to category + context + subject)
                match = self._find_similar_locked(content, category, context, entity)
                links: List[str] = []
                if category in EXTRACTABLE_CATEGORIES:
                    # A memory that calls itself sensitive is never stored plain.
                    if category != "error" and says_sensitive(content):
                        sensitive = True
                    match, sensitive, links = self._fold_same_locked(
                        content, context, entity, sensitive, match
                    )
            except BaseException:
                self._conn.rollback()
                raise

            if match:
                existing_id, content = match
                # Update existing with the fuller wording, take max confidence.
                # Set embedding = NULL because the old embedding is now stale
                # (it was computed for the previous content).  This forces the
                # item into get_items_without_embeddings() for re-embedding.
                #
                # Never downgrade a user-edited item to a machine source: a
                # discovery re-run that merges into a source='user' item must keep
                # 'user', or a later delete_by_source('discovery') would wipe the
                # user's edit (spec: user-edited memories are preserved).
                try:
                    before = self._conn.execute(
                        "SELECT content FROM knowledge WHERE id = ?", (existing_id,)
                    ).fetchone()
                    if before is not None and not _one_fact(before[0], content):
                        # Merged into a fuller wording, it is a copy only of
                        # what it still states (_settle_sensitive_locked).
                        self._conn.execute(
                            "UPDATE knowledge SET fact_id = NULL WHERE id = ?",
                            (existing_id,),
                        )
                    self._conn.execute(
                        """
                        UPDATE knowledge SET
                            content = ?,
                            confidence = MAX(confidence, ?),
                            domain = COALESCE(?, domain),
                            metadata = COALESCE(?, metadata),
                            source = CASE WHEN source = 'user' THEN 'user'
                                          WHEN source = 'tool' AND ? THEN 'tool'
                                          ELSE COALESCE(?, source) END,
                            entity = COALESCE(?, entity),
                            sensitive = MAX(sensitive, ?),
                            due_at = COALESCE(?, due_at),
                            updated_at = ?,
                            embedding = NULL
                        WHERE id = ?
                        """,
                        (
                            content,
                            confidence,
                            domain,
                            metadata_json,
                            # An explicit save is not relabelled as picked up.
                            source in _REWORDING_SOURCES,
                            source,
                            entity,
                            int(sensitive),
                            due_at,
                            now,
                            existing_id,
                        ),
                    )
                    # Update FTS5 index
                    self._update_knowledge_fts_locked(existing_id)
                    self._link_locked([existing_id, *links])
                    self._settle_sensitive_locked(existing_id)
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
                logger.info(
                    "[MemoryStore] knowledge deduped id=%s category=%s",
                    existing_id,
                    category,
                )
                return existing_id

            # No dedup — create new entry
            knowledge_id = str(uuid4())
            try:
                self._conn.execute(
                    f"""
                    INSERT INTO knowledge ({self._KNOWLEDGE_COLS})
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        knowledge_id,
                        category,
                        content,
                        domain,
                        source,
                        confidence,
                        metadata_json,
                        0,  # use_count
                        context,
                        int(sensitive),
                        entity,
                        now,  # created_at
                        now,  # updated_at
                        now,  # last_used
                        due_at,
                        None,  # reminded_at
                        None,  # superseded_by
                    ),
                )
                self._insert_knowledge_fts_locked(knowledge_id)
                self._settle_sensitive_locked(knowledge_id)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        logger.info(
            "[MemoryStore] knowledge stored id=%s category=%s context=%s",
            knowledge_id,
            category,
            context,
        )
        return knowledge_id

    def _find_similar_locked(
        self, content: str, category: str, context: str, entity: str | None = None
    ) -> Optional[Tuple[str, str]]:
        """Find an active entry that *content* duplicates in the same scope.

        Returns ``(id, content_to_keep)`` or None. A candidate in the same
        category needs ``DEDUP_OVERLAP_THRESHOLD`` word overlap and must pass
        ``_merged_duplicate``; across ``INTERCHANGEABLE_CATEGORIES`` only the
        same words match.

        Must be called with self._lock held and SQLite's write lock taken
        (``BEGIN IMMEDIATE``): self._lock only covers this one connection, so
        without the write lock another connection — another chat, the Memory
        page, another process — can insert the same fact between this read and
        the caller's insert.
        """
        safe_query = _sanitize_fts5_query(content, use_and=False)
        if not safe_query:
            return None
        same_subject, subject_params = _same_subject_sql(entity)

        try:
            # Scope dedup by category + context + subject
            cursor = self._conn.execute(
                f"""
                SELECT k.id, k.content
                FROM knowledge k
                JOIN knowledge_fts f ON k.rowid = f.rowid
                WHERE knowledge_fts MATCH ? AND k.category = ? AND k.context = ?
                      AND {same_subject} AND k.superseded_by IS NULL
                ORDER BY rank
                LIMIT 25
                """,
                (safe_query, category, context, *subject_params),
            )
            for row in cursor.fetchall():
                existing_id, existing_content = row[0], row[1]
                kept = _same_fact(content, existing_content)
                if kept is None:
                    continue
                logger.debug("[MemoryStore] dedup match: id=%s", existing_id)
                return cast(str, existing_id), kept
            if category in INTERCHANGEABLE_CATEGORIES:
                kinds = sorted(INTERCHANGEABLE_CATEGORIES)
                cursor = self._conn.execute(
                    f"""
                    SELECT k.id, k.content
                    FROM knowledge k
                    JOIN knowledge_fts f ON k.rowid = f.rowid
                    WHERE knowledge_fts MATCH ? AND k.context = ?
                          AND {same_subject} AND k.superseded_by IS NULL
                          AND k.category IN ({",".join("?" * len(kinds))})
                    ORDER BY rank
                    LIMIT 25
                    """,
                    (safe_query, context, *subject_params, *kinds),
                )
                words = _same_words(content)
                for existing_id, existing_content in cursor.fetchall():
                    if words and _same_words(existing_content) == words:
                        logger.debug(
                            "[MemoryStore] dedup match across categories: id=%s",
                            existing_id,
                        )
                        return cast(str, existing_id), content
        except sqlite3.OperationalError as e:
            # A failed dedup search means store() falls through to inserting a
            # duplicate -- debug level hid exactly that for as long as this
            # query could raise.
            logger.warning("[MemoryStore] FTS5 dedup search failed: %s", e)

        return None

    def _fold_same_locked(
        self,
        content: str,
        context: str,
        entity: Optional[str],
        sensitive: bool,
        match: Optional[Tuple[str, str]],
    ) -> Tuple[Optional[Tuple[str, str]], bool, List[str]]:
        """Merge a write with the rows that say the same sensitive thing.

        A write that says nothing more or less than a sensitive row in its
        context (``_SAME``), or a sensitive write and such a plain row, is one
        row whatever the category. Returns the row to merge into, the flag
        to store, and the fact-group mates of any row folded away. A dedup
        *match* that is not the same fact ("takes sertraline" and "takes
        sertraline and lithium") is dropped when either side is sensitive,
        so forgetting one never takes the other. Same locking as
        ``_find_similar_locked``; writes without committing.
        """
        if match is not None:
            existing = self._conn.execute(
                "SELECT content, sensitive FROM knowledge WHERE id = ?", (match[0],)
            ).fetchone()
            if (
                existing is not None
                and (sensitive or existing[1])
                and not _one_fact(content, existing[0])
            ):
                match = None
        kinds = sorted(EXTRACTABLE_CATEGORIES)
        rows = self._conn.execute(
            "SELECT id, content, sensitive, entity FROM knowledge "
            "WHERE context = ? AND superseded_by IS NULL "
            f"AND category IN ({','.join('?' * len(kinds))})"
            # Only a sensitive write needs the unflagged rows read too.
            + ("" if sensitive else " AND sensitive = 1"),
            (context, *kinds),
        ).fetchall()
        links: List[str] = []
        for kid, other, flagged, row_entity in rows:
            found = _relate(
                content, other, sensitive, bool(flagged), entity, row_entity
            )
            if found.kind != _SAME:
                continue
            sensitive = True
            if match is None:
                match = (kid, cast(str, found.kept))
            elif kid != match[0]:
                # Dropped only when the kept wording holds all it says.
                again = _relate(match[1], other, True, True)
                if again.kind != _SAME:
                    continue
                match = (match[0], cast(str, again.kept))
                # Its group moves to the kept row.
                links += [
                    r[0]
                    for r in self._conn.execute(
                        "SELECT id FROM knowledge WHERE id != ? AND fact_id = "
                        "(SELECT fact_id FROM knowledge WHERE id = ?)",
                        (kid, kid),
                    )
                ]
                self._conn.execute(
                    "DELETE FROM knowledge_fts WHERE rowid = "
                    "(SELECT rowid FROM knowledge WHERE id = ?)",
                    (kid,),
                )
                self._conn.execute("DELETE FROM knowledge WHERE id = ?", (kid,))
        return match, sensitive, links

    def _settle_sensitive_locked(self, knowledge_id: str, near: bool = True) -> None:
        """Apply the sensitive-fact rule around one row; every write ends here.

        A plain row that states a sensitive fact (``_relate``) is flagged and
        joins that fact's group, and a sensitive row does the same to every
        row that states it, whatever their entity tags or sources. A row
        already in another fact's group is flagged but stays there, so two
        facts one row happens to state are never made one. With *near*, a
        ``_NEAR`` row is flagged and left out of the group. Must hold
        self._lock; writes without committing.
        """
        cols = "id, content, sensitive, entity, fact_id"
        row = self._conn.execute(
            f"SELECT {cols}, category FROM knowledge "
            "WHERE id = ? AND superseded_by IS NULL",
            (knowledge_id,),
        ).fetchone()
        if row is None or row[5] not in EXTRACTABLE_CATEGORIES:
            return
        kid, content, flagged, entity, fact, category = row
        flagged = bool(flagged) or (category != "error" and says_sensitive(content))

        def others(only_sensitive: bool) -> List[tuple]:
            kinds = sorted(EXTRACTABLE_CATEGORIES)
            return self._conn.execute(
                f"SELECT {cols} FROM knowledge WHERE id != ? "
                "AND superseded_by IS NULL "
                f"AND category IN ({','.join('?' * len(kinds))})"
                + (" AND sensitive = 1" if only_sensitive else ""),
                (kid, *kinds),
            ).fetchall()

        def join(member: str, of: str, group: Optional[str]) -> str:
            """Put *member* in the group of the fact row *of*."""
            group = group or of
            self._conn.execute(
                "UPDATE knowledge SET fact_id = ? WHERE id IN (?, ?)",
                (group, member, of),
            )
            return group

        def flag(row_id: str) -> None:
            self._conn.execute(
                "UPDATE knowledge SET sensitive = 1 WHERE id = ?", (row_id,)
            )

        if not flagged:
            close = False
            for oid, other, _, tag, other_fact in others(only_sensitive=True):
                kind = _relate(content, other, False, True, entity, tag).kind
                if kind in (_SAME, _COPY):
                    flagged = True
                    fact = fact or join(kid, oid, other_fact)
                close = close or kind == _NEAR
            if not flagged:
                if close and near:
                    flag(kid)
                return
        flag(kid)
        for oid, other, other_flagged, tag, other_fact in others(only_sensitive=False):
            found = _relate(content, other, True, bool(other_flagged), entity, tag)
            if found.kind in (_SAME, _COPY):
                if found.second_states and other_fact is None:
                    fact = join(oid, kid, fact)
                elif found.first_states and other_flagged and fact is None:
                    fact = join(kid, oid, other_fact)
            elif not (found.kind == _NEAR and near):
                continue
            if not other_flagged:
                flag(oid)

    def _link_locked(self, ids: Sequence[str]) -> None:
        """Make *ids* one fact: one ``fact_id``, and all sensitive if any is.

        Rows already grouped bring their group along. Must hold self._lock;
        writes without committing.
        """
        ids = list(dict.fromkeys(ids))
        if len(ids) < 2:
            return
        marks = ",".join("?" * len(ids))
        facts = [
            r[0]
            for r in self._conn.execute(
                f"SELECT DISTINCT fact_id FROM knowledge WHERE id IN ({marks}) "
                "AND fact_id IS NOT NULL",
                ids,
            )
        ]
        fact = facts[0] if facts else ids[0]
        where = f"id IN ({marks})"
        args: list = list(ids)
        if facts:
            where += f" OR fact_id IN ({','.join('?' * len(facts))})"
            args += facts
        self._conn.execute(
            f"UPDATE knowledge SET fact_id = ? WHERE {where}", [fact, *args]
        )
        if self._conn.execute(
            "SELECT 1 FROM knowledge WHERE fact_id = ? AND sensitive = 1", (fact,)
        ).fetchone():
            self._conn.execute(
                "UPDATE knowledge SET sensitive = 1 WHERE fact_id = ?", (fact,)
            )

    def link(self, knowledge_id: str, other_id: str) -> None:
        """Record that two rows state one fact, so they are forgotten and
        flagged together (see ``copies_of``)."""
        with self._locked():
            try:
                self._link_locked([knowledge_id, other_id])
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def sensitive_since(self, since: str) -> List[str]:
        """Ids of current sensitive rows saved, edited or flagged at or after
        *since* (ISO): what a turn that began then may be restating."""
        kinds = sorted(EXTRACTABLE_CATEGORIES)
        with self._locked():
            rows = self._conn.execute(
                "SELECT id, updated_at FROM knowledge WHERE sensitive = 1 "
                "AND superseded_by IS NULL "
                f"AND category IN ({','.join('?' * len(kinds))})",
                kinds,
            ).fetchall()
        start = _as_datetime(since)
        return [kid for kid, updated in rows if _as_datetime(updated) >= start]

    def turn_kin(
        self, content: str, entity: Optional[str], ids: Sequence[str]
    ) -> Tuple[Optional[str], str]:
        """The sensitive row among *ids* that *content* restates, and how.

        *ids* are rows the user's turn saved or flagged. ``TURN_COVERED``
        when *content* says nothing the row doesn't, ``TURN_LINKED`` when it
        states the row's fact (``_relate``), ``TURN_FLAGGED`` when it only
        shares one of the row's distinctive words or figures: in the turn
        that marked the fact, that is reason enough to hide it. ``(None, "")``
        when it shares none (a shared sentence shape is not one) or is about
        someone else.
        """
        if not ids:
            return None, ""
        with self._locked():
            rows = self._conn.execute(
                "SELECT id, content, entity FROM knowledge WHERE sensitive = 1 "
                "AND superseded_by IS NULL "
                f"AND id IN ({','.join('?' * len(ids))})",
                tuple(ids),
            ).fetchall()
        terms = _fact_terms(content)
        best: Tuple[int, int, Optional[str], str] = (0, 0, None, "")
        for kid, other, other_entity in rows:
            if not _same_subject(content, entity, other, other_entity):
                continue
            theirs = _fact_terms(other)
            shared = (terms.said & theirs.key) | (terms.figures & theirs.figures)
            covered = terms.said <= theirs.said and not _apart(content, other)
            kind = _relate(content, other, False, True, entity, other_entity).kind
            if kind in (_SAME, _COPY):
                rank, how = (3, TURN_COVERED) if covered else (2, TURN_LINKED)
            elif covered and terms.key:
                rank, how = 3, TURN_COVERED
            elif shared:
                rank, how = 1, TURN_FLAGGED
            else:
                continue
            best = max(best, (rank, len(shared), kid, how))
        return best[2], best[3]

    def _insert_knowledge_fts_locked(self, knowledge_id: str):
        """Insert a knowledge entry into the FTS5 index. Must hold self._lock.

        knowledge_fts is a STANDALONE FTS5 table (no content= clause).
        We manually sync rowids: knowledge_fts.rowid MUST equal knowledge.rowid
        so that JOIN knowledge_fts f ON k.rowid = f.rowid works correctly.
        NEVER let SQLite auto-assign the rowid here — always supply it explicitly.
        """
        cursor = self._conn.execute(
            "SELECT rowid, content, domain, category FROM knowledge WHERE id = ?",
            (knowledge_id,),
        )
        row = cursor.fetchone()
        if row:
            # A deleted memory's stale search entry can hold this reused rowid.
            self._conn.execute("DELETE FROM knowledge_fts WHERE rowid = ?", (row[0],))
            self._conn.execute(
                "INSERT INTO knowledge_fts (rowid, content, domain, category) "
                "VALUES (?, ?, ?, ?)",
                (row[0], row[1], row[2] or "", row[3]),
            )

    def _update_knowledge_fts_locked(self, knowledge_id: str):
        """Re-sync a knowledge entry in the FTS5 index. Must hold self._lock."""
        # Delete old FTS entry
        self._conn.execute(
            "DELETE FROM knowledge_fts WHERE rowid = "
            "(SELECT rowid FROM knowledge WHERE id = ?)",
            (knowledge_id,),
        )
        # Re-insert
        self._insert_knowledge_fts_locked(knowledge_id)

    # ==================================================================
    # Knowledge — Search (FTS5)
    # ==================================================================

    def search(
        self,
        query: str,
        category: str | None = None,
        context: str | None = None,
        entity: str | None = None,
        include_sensitive: bool = False,
        top_k: int = 5,
        time_from: str | None = None,
        time_to: str | None = None,
        count_as_use: bool = True,
    ) -> List[Dict]:
        """FTS5 search. AND semantics, OR fallback. BM25 ranking.

        Bumps confidence +0.02 and increments use_count on each recalled item,
        unless *count_as_use* is False: a lookup nobody asked for (extraction
        checking what is already known) must not make an old memory look
        more trusted every turn.
        Filters by context/entity if provided. Excludes sensitive by default.
        Only returns active items (superseded_by IS NULL).

        Args:
            time_from: ISO 8601 lower bound on created_at (inclusive).
            time_to: ISO 8601 upper bound on created_at (inclusive).
        """
        safe_query = _sanitize_fts5_query(query, use_and=True)
        if not safe_query:
            return []

        with self._locked():
            results = self._fts5_search_knowledge_locked(
                safe_query,
                category,
                context,
                entity,
                include_sensitive,
                top_k,
                time_from,
                time_to,
            )
            if not results:
                safe_query_or = _sanitize_fts5_query(query, use_and=False)
                if safe_query_or and safe_query_or != safe_query:
                    results = self._fts5_search_knowledge_locked(
                        safe_query_or,
                        category,
                        context,
                        entity,
                        include_sensitive,
                        top_k,
                        time_from,
                        time_to,
                    )

            # Bump confidence +0.02 and update last_used for each result.
            # Use SQL-side arithmetic (MIN(confidence + 0.02, 1.0)) so the
            # UPDATE is atomic: even in multi-process deployments where two
            # processes both query the same item, each bump is applied to the
            # CURRENT DB value rather than a stale Python-side snapshot read
            # before the UPDATE.  The Python dict is updated to the expected
            # post-bump value for the return object.
            # Wrap in try/except so that a failure on any UPDATE rolls back
            # the whole batch — partial confidence bumps committed by a later
            # unrelated commit() would produce inconsistent use_count/confidence.
            if results and count_as_use:
                self._count_use_locked(results)

        return results

    def count_sensitive_matches(
        self,
        query: str = "",
        category: str | None = None,
        context: str | None = None,
        entity: str | None = None,
        domain: str | None = None,
        time_from: str | None = None,
        time_to: str | None = None,
    ) -> int:
        """Count active sensitive rows matching *query* and the filters.

        Returns only a count, never content, so ``recall`` can report how
        many sensitive entries a gated search left out. With a query the
        match is the FTS5 search above (AND, with the OR fallback when AND
        finds nothing); without one it is every active sensitive row the
        filters name.
        """
        conditions = ["k.superseded_by IS NULL", "COALESCE(k.sensitive, 0) = 1"]
        params: list = []
        if category is not None:
            conditions.append("k.category = ?")
            params.append(category)
        if context is not None:
            conditions.append("k.context = ?")
            params.append(context)
        if entity is not None:
            conditions.append("k.entity = ?")
            params.append(entity)
        if domain is not None:
            conditions.append("k.domain = ?")
            params.append(domain)
        if time_from is not None:
            conditions.append("k.created_at >= ?")
            params.append(time_from)
        if time_to is not None:
            conditions.append("k.created_at <= ?")
            params.append(time_to)

        def _count(match: str) -> int:
            where = " AND ".join(conditions + ["knowledge_fts MATCH ?"])
            sql = (
                "SELECT COUNT(*) FROM knowledge k "
                f"JOIN knowledge_fts f ON k.rowid = f.rowid WHERE {where}"
            )
            with self._locked():
                return self._conn.execute(sql, (*params, match)).fetchone()[0]

        if not query:
            where = " AND ".join(conditions)
            sql = f"SELECT COUNT(*) FROM knowledge k WHERE {where}"
            with self._locked():
                return self._conn.execute(sql, tuple(params)).fetchone()[0]
        try:
            safe = _sanitize_fts5_query(query, use_and=True)
            if not safe:
                return 0
            found = _count(safe)
            if found:
                return found
            or_query = _sanitize_fts5_query(query, use_and=False)
            if or_query and or_query != safe:
                return _count(or_query)
            return 0
        except sqlite3.OperationalError as e:
            logger.debug("[MemoryStore] FTS5 sensitive count error: %s", e)
            return 0

    def count_use(self, items: List[Dict]) -> None:
        """Record that *items* were recalled: confidence, use count, last used.

        ``updated_at`` is left alone: being looked up is not being confirmed.
        """
        if items:
            with self._locked():
                self._count_use_locked(items)

    def _count_use_locked(self, items: List[Dict]) -> None:
        # SQL-side arithmetic keeps each bump atomic across processes; one
        # transaction, so a failure leaves no partial use counts.
        now = _now_iso()
        try:
            for r in items:
                self._conn.execute(
                    "UPDATE knowledge SET "
                    "confidence = MIN(confidence + ?, 1.0), "
                    "last_used = ?, "
                    "use_count = use_count + 1 "
                    "WHERE id = ?",
                    (CONFIDENCE_BUMP_PER_RECALL, now, r["id"]),
                )
                r["confidence"] = min(r["confidence"] + CONFIDENCE_BUMP_PER_RECALL, 1.0)
                r["use_count"] = r.get("use_count", 0) + 1
                r["last_used"] = now
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def _fts5_search_knowledge_locked(
        self,
        fts_query: str,
        category: Optional[str],
        context: Optional[str],
        entity: Optional[str],
        include_sensitive: bool,
        top_k: int,
        time_from: Optional[str] = None,
        time_to: Optional[str] = None,
    ) -> List[Dict]:
        """Execute FTS5 search on knowledge. Must hold self._lock.

        Always filters ``superseded_by IS NULL`` (only active items).
        Optional temporal filtering on ``created_at``.
        """
        conditions = ["knowledge_fts MATCH ?", "k.superseded_by IS NULL"]
        params: list = [fts_query]

        if category is not None:
            conditions.append("k.category = ?")
            params.append(category)
        if context is not None:
            conditions.append("k.context = ?")
            params.append(context)
        if entity is not None:
            conditions.append("k.entity = ?")
            params.append(entity)
        if not include_sensitive:
            conditions.append("k.sensitive = 0")
        if time_from is not None:
            conditions.append("k.created_at >= ?")
            params.append(time_from)
        if time_to is not None:
            conditions.append("k.created_at <= ?")
            params.append(time_to)

        where = " AND ".join(conditions)
        params.append(top_k)

        select_cols = ", ".join(
            f"k.{c.strip()}" for c in self._KNOWLEDGE_COLS.split(",")
        )
        sql = f"""
            SELECT {select_cols}
            FROM knowledge k
            JOIN knowledge_fts f ON k.rowid = f.rowid
            WHERE {where}
            ORDER BY bm25(knowledge_fts, 10.0, 1.0, 1.0), k.confidence DESC
            LIMIT ?
        """

        try:
            cursor = self._conn.execute(sql, tuple(params))
            return [self._row_to_knowledge_dict(r) for r in cursor.fetchall()]
        except sqlite3.OperationalError as e:
            logger.debug("[MemoryStore] FTS5 knowledge search error: %s", e)
            return []

    # ==================================================================
    # Knowledge — Category / Entity / Upcoming lookups
    # ==================================================================

    def get_by_category(
        self,
        category: str,
        context: str | None = None,
        domain: str | None = None,
        limit: int = 10,
    ) -> List[Dict]:
        """Get active knowledge entries by category, optionally filtered by context and domain."""
        conditions = ["category = ?", "superseded_by IS NULL"]
        params: list = [category]

        if context is not None:
            conditions.append("context = ?")
            params.append(context)

        if domain is not None:
            conditions.append("domain = ?")
            params.append(domain)

        where = "WHERE " + " AND ".join(conditions)
        params.append(limit)

        sql = f"""
            SELECT {self._KNOWLEDGE_COLS} FROM knowledge
            {where}
            ORDER BY confidence DESC, updated_at DESC
            LIMIT ?
        """

        with self._locked():
            cursor = self._conn.execute(sql, tuple(params))
            return [self._row_to_knowledge_dict(r) for r in cursor.fetchall()]

    def get_by_category_contexts(
        self,
        category: str,
        context: str | None,
        limit: int = 10,
        newest_first: bool = False,
        workspace: Optional[str] = None,
    ) -> List[Dict]:
        """Get non-sensitive knowledge by category for a specific context AND global.

        ``context=None`` reads every context; with *workspace* set, every
        context except another workspace's (``workspace:...``), so their rows
        don't use up *limit*. Single query that replaces two
        sequential get_by_category() calls in _get_context_items() — avoids the
        2-round-trips-per-category overhead during system prompt construction.
        ``newest_first`` orders by when a row was last confirmed instead of by
        confidence.
        """
        order = (
            "updated_at DESC" if newest_first else "confidence DESC, updated_at DESC"
        )
        if context is None:
            only_this_workspace = (
                "AND (context IS NULL OR substr(context, 1, 10) != 'workspace:'"
                " OR context = ?)"
                if workspace is not None
                else ""
            )
            sql = f"""
                SELECT {self._KNOWLEDGE_COLS} FROM knowledge
                WHERE category = ? AND sensitive = 0 AND superseded_by IS NULL
                      {only_this_workspace}
                ORDER BY {order}
                LIMIT ?
            """
            params = (
                (category, limit) if workspace is None else (category, workspace, limit)
            )
        elif context == "global":
            sql = f"""
                SELECT {self._KNOWLEDGE_COLS} FROM knowledge
                WHERE category = ? AND context = ? AND sensitive = 0
                      AND superseded_by IS NULL
                ORDER BY {order}
                LIMIT ?
            """
            params = (category, "global", limit)
        else:
            sql = f"""
                SELECT {self._KNOWLEDGE_COLS} FROM knowledge
                WHERE category = ? AND context IN (?, 'global') AND sensitive = 0
                      AND superseded_by IS NULL
                ORDER BY {order}
                LIMIT ?
            """
            params = (category, context, limit)

        with self._locked():
            cursor = self._conn.execute(sql, params)
            return [self._row_to_knowledge_dict(r) for r in cursor.fetchall()]

    def get_by_entity(self, entity: str, limit: int = 20) -> List[Dict]:
        """Get all active knowledge about a specific entity.

        Example: get_by_entity('person:sarah_chen') → all facts about Sarah.
        """
        sql = f"""
            SELECT {self._KNOWLEDGE_COLS} FROM knowledge
            WHERE entity = ? AND superseded_by IS NULL
            ORDER BY updated_at DESC
            LIMIT ?
        """
        with self._locked():
            cursor = self._conn.execute(sql, (entity, limit))
            return [self._row_to_knowledge_dict(r) for r in cursor.fetchall()]

    def retire_corrected(self, new_id: str) -> List[Dict]:
        """Retire the live entries a correction stored as *new_id* replaces.

        The caller has established that the user corrected a stored fact.
        The best match in the same context can include several wordings of
        one value. If different values tie, they all stay live. Otherwise
        each matching row gets ``superseded_by = new_id``, so
        search, listings and the system prompt stop showing it while
        :meth:`forget` on the new row still reaches it. Facts and preferences
        are one pool, as dedup treats them; every other category corrects
        only its own. Returns the retired rows as they were.

        Raises:
            ValueError: *new_id* is not a knowledge row.
        """
        with self._locked():
            row = self._conn.execute(
                "SELECT content, category, entity, context FROM knowledge WHERE id = ?",
                (new_id,),
            ).fetchone()
            if row is None:
                raise ValueError(
                    f"retire_corrected(): no memory with id {new_id}; pass the "
                    "id store() returned for the correction"
                )
            content, category, entity, context = row
            kinds = (
                sorted(INTERCHANGEABLE_CATEGORIES)
                if category in INTERCHANGEABLE_CATEGORIES
                else [category]
            )
            kinds = [k for k in kinds if k in EXTRACTABLE_CATEGORIES]
            if not kinds:
                return []
            same_subject, subject_params = _same_subject_sql(entity)
            candidates = self._conn.execute(
                f"""
                SELECT {self._KNOWLEDGE_COLS} FROM knowledge k
                WHERE k.id != ? AND k.context = ? AND k.superseded_by IS NULL
                      AND k.category IN ({",".join("?" * len(kinds))})
                      AND {same_subject}
                """,
                (new_id, context, *kinds, *subject_params),
            ).fetchall()
            scored = []
            for cand in candidates:
                item = self._row_to_knowledge_dict(cand)
                score = correction_score(content, item["content"])
                if score is not None:
                    scored.append((score, item))
            if not scored:
                return []
            best = max(score for score, _ in scored)
            retired = [item for score, item in scored if score == best]
            # Several wordings of one value can tie. Distinct values (e.g.
            # two appointments at different times) need clarification.
            if len(retired) > 1:
                wordings = {
                    tuple(
                        sorted(
                            w for w in _correction_words(item["content"]) if w != "is"
                        )
                    )
                    for item in retired
                }
                if len(wordings) > 1:
                    return []
            now = _now_iso()
            try:
                for item in retired:
                    self._conn.execute(
                        "UPDATE knowledge SET superseded_by = ?, updated_at = ? "
                        "WHERE id = ? AND superseded_by IS NULL",
                        (new_id, now, item["id"]),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info(
            "[MemoryStore] correction %s retired %d entr%s",
            new_id,
            len(retired),
            "y" if len(retired) == 1 else "ies",
        )
        return retired

    def get_item(self, knowledge_id: str) -> Optional[Dict]:
        """Fetch a single knowledge item by ID, or None if not found.

        Unlike search-style methods, this returns superseded items too — eval
        and the dashboard need to be able to inspect a row's ``superseded_by``
        chain to verify supersession behavior.

        Returns the same shape as :meth:`_row_to_knowledge_dict` (17 fields,
        embedding excluded).
        """
        with self._locked():
            return self._get_item_locked(knowledge_id)

    def _get_item_locked(
        self, knowledge_id: str, *, with_embedding: bool = False
    ) -> Optional[Dict]:
        cols = (
            self._KNOWLEDGE_COLS_WITH_EMBEDDING
            if with_embedding
            else self._KNOWLEDGE_COLS
        )
        row = self._conn.execute(
            f"SELECT {cols} FROM knowledge WHERE id = ?", (knowledge_id,)
        ).fetchone()
        if row is None:
            return None
        if with_embedding:
            return self._row_to_knowledge_dict_with_embedding(row)
        return self._row_to_knowledge_dict(row)

    def get_upcoming(
        self,
        within_days: int = 7,
        include_overdue: bool = True,
        context: str | None = None,
        limit: int = 10,
        include_sensitive: bool = False,
    ) -> List[Dict]:
        """Get time-sensitive items due within N days (or overdue).

        Returns items where:
        - due_at is within the window (or overdue if include_overdue=True)
        - Either never reminded, or reminded before the due date (needs follow-up)
        - Not marked sensitive, unless include_sensitive=True

        Sensitive rows are filtered in SQL rather than by the caller so they
        cannot consume ``limit`` and leave the visible list empty.
        """
        now_iso = _now_iso()
        future_iso = (
            datetime.now().astimezone() + timedelta(days=within_days)
        ).isoformat()

        conditions = ["due_at IS NOT NULL", "superseded_by IS NULL"]
        params: list = []

        if include_overdue:
            # Due within window OR overdue
            conditions.append("due_at <= ?")
            params.append(future_iso)
        else:
            # Due within window only (not overdue)
            conditions.append("due_at > ?")
            params.append(now_iso)
            conditions.append("due_at <= ?")
            params.append(future_iso)

        # Not reminded since it became due
        conditions.append("(reminded_at IS NULL OR reminded_at < due_at)")

        if context is not None:
            conditions.append("context = ?")
            params.append(context)

        if not include_sensitive:
            conditions.append("sensitive = 0")

        where = "WHERE " + " AND ".join(conditions)

        params.append(limit)
        sql = f"""
            SELECT {self._KNOWLEDGE_COLS} FROM knowledge
            {where}
            ORDER BY due_at ASC
            LIMIT ?
        """

        with self._locked():
            cursor = self._conn.execute(sql, tuple(params))
            return [self._row_to_knowledge_dict(r) for r in cursor.fetchall()]

    # ==================================================================
    # Knowledge — Update / Delete
    # ==================================================================

    def update(
        self,
        knowledge_id: str,
        content: str | None = None,
        category: str | None = None,
        domain: str | None = None,
        metadata: dict | None = None,
        context: str | None = None,
        sensitive: bool | None = None,
        entity: str | None = None,
        due_at: str | None = None,
        reminded_at: str | None = None,
        superseded_by: str | None = None,
        allow_privileged: bool = False,
    ) -> bool:
        """Update an existing knowledge entry. Only provided fields are changed.

        Sets updated_at to now. Returns False if ID not found. Setting
        *sensitive* flags every row that states the fact
        (``_settle_sensitive_locked``); clearing it clears the rows of its
        fact group. A row whose content calls itself sensitive, or states a
        sensitive fact, stays flagged either way. New *content* takes the row
        out of its fact group unless it still states that fact.

        Args:
            superseded_by: ID of the newer knowledge item that replaces this one.
                When set, this item is considered historical/inactive and will be
                excluded from active queries (search, get_by_*, system prompt).
            allow_privileged: Opt-in required to change an existing privileged row
                or move a row into a privileged category — same callers as
                :meth:`store`.

        Raises:
            ValueError: Same category rules as :meth:`store`, plus a
                self-supersede or a malformed timestamp.
            MemoryContentError: Same content rule as :meth:`store`.
        """
        if category is not None:
            _validate_category(
                category, allow_privileged=allow_privileged, where="update"
            )

        # A row may never supersede itself — that would set superseded_by to its
        # own id and hide it from every active query (recall, get_by_category).
        if superseded_by is not None and superseded_by == knowledge_id:
            raise ValueError(
                f"update(): superseded_by ({superseded_by}) must not equal the "
                f"row's own id; a self-supersede makes the row unrecallable. "
                f"Only supersede when a genuinely new row was created."
            )

        # Normalize empty strings to None — same semantics as store().
        # An empty-string entity or domain would differ from NULL in SQL and
        # break entity-scoped dedup, index filtering, and stats queries.
        if entity == "":
            entity = None
        if domain == "":
            domain = None

        # Validate and normalize due_at — same rule as store().
        # Naive datetimes are attached to local timezone so SQL string
        # comparisons against tz-aware timestamps remain consistent.
        if due_at is not None:
            _dt = datetime.fromisoformat(due_at)
            if _dt.tzinfo is None:
                _dt = _dt.astimezone()
            due_at = _dt.isoformat()

        # Validate and normalize reminded_at.
        # Non-ISO strings silently break get_upcoming() SQL string comparisons
        # (reminded_at < due_at), so we validate here as defense-in-depth.
        if reminded_at is not None:
            _rdt = datetime.fromisoformat(reminded_at)
            if _rdt.tzinfo is None:
                _rdt = _rdt.astimezone()
            reminded_at = _rdt.isoformat()

        sets = ["updated_at = ?"]
        params: list = [_now_iso()]

        if content is not None:
            if not content.strip():
                raise ValueError("update(): content must be non-empty")
            self._refuse_model_markup(content, where="update")
            if len(content) > MAX_CONTENT_LENGTH:
                content = content[:MAX_CONTENT_LENGTH]
            sets.append("content = ?")
            params.append(content)
            # Clear embedding — it was computed for the old content and is now
            # stale.  Forces the item into get_items_without_embeddings() for
            # re-embedding by the caller.
            sets.append("embedding = NULL")
        if category is not None:
            sets.append("category = ?")
            params.append(category)
        if domain is not None:
            sets.append("domain = ?")
            params.append(domain)
        if metadata is not None:
            sets.append("metadata = ?")
            params.append(json.dumps(metadata))
        if context is not None:
            sets.append("context = ?")
            params.append(context)
        if sensitive is not None:
            sets.append("sensitive = ?")
            params.append(int(sensitive))
        if entity is not None:
            sets.append("entity = ?")
            params.append(entity)
        if due_at is not None:
            sets.append("due_at = ?")
            params.append(due_at)
        if reminded_at is not None:
            sets.append("reminded_at = ?")
            params.append(reminded_at)
        if superseded_by is not None:
            sets.append("superseded_by = ?")
            params.append(superseded_by)

        params.append(knowledge_id)
        sql = f"UPDATE knowledge SET {', '.join(sets)} WHERE id = ?"

        with self._locked():
            try:
                self._validate_existing_category_locked(
                    knowledge_id, allow_privileged=allow_privileged, where="update"
                )
                rowcount = self._conn.execute(sql, tuple(params)).rowcount
                if rowcount > 0 and content is not None:
                    # Reworded, it is a copy only of what it still states.
                    self._conn.execute(
                        "UPDATE knowledge SET fact_id = NULL WHERE id = ?",
                        (knowledge_id,),
                    )
                if rowcount > 0 and sensitive is not None:
                    self._conn.execute(
                        "UPDATE knowledge SET sensitive = ? WHERE fact_id = "
                        "(SELECT fact_id FROM knowledge WHERE id = ?)",
                        (int(sensitive), knowledge_id),
                    )
                if rowcount > 0 and (sensitive is not None or content is not None):
                    self._after_edit_locked(knowledge_id, cleared=sensitive is False)
                if rowcount > 0:
                    # Re-sync FTS if content/category/domain changed
                    if (
                        content is not None
                        or category is not None
                        or domain is not None
                    ):
                        self._update_knowledge_fts_locked(knowledge_id)
                    self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    def update_confidence(
        self, knowledge_id: str, delta: float, *, confirmed: bool = False
    ) -> None:
        """Adjust confidence by delta, clamped to [0.0, 1.0].

        ``updated_at`` is what the agent shows as "last confirmed", so it only
        moves when *confirmed*: a lesson whose fix just worked again. A
        reconciliation nudge or a recall is not a confirmation.
        """
        with self._locked():
            try:
                self._conn.execute(
                    """
                    UPDATE knowledge SET
                        confidence = MIN(MAX(confidence + ?, 0.0), 1.0),
                        updated_at = CASE WHEN ? THEN ? ELSE updated_at END
                    WHERE id = ?
                    """,
                    (delta, int(confirmed), _now_iso(), knowledge_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _validate_existing_category_locked(
        self, knowledge_id: str, *, allow_privileged: bool, where: str
    ) -> None:
        row = self._conn.execute(
            "SELECT category FROM knowledge WHERE id = ?", (knowledge_id,)
        ).fetchone()
        if row:
            _validate_category(row[0], allow_privileged=allow_privileged, where=where)

    def delete(self, knowledge_id: str, *, allow_privileged: bool = False) -> bool:
        """Delete an entry; privileged rows require an explicit admin opt-in.

        Returns False if not found. Raises ValueError for a privileged row
        unless allow_privileged=True, with the same callers as store().
        """
        with self._locked():
            try:
                self._validate_existing_category_locked(
                    knowledge_id, allow_privileged=allow_privileged, where="delete"
                )
                # Delete from FTS first
                self._conn.execute(
                    "DELETE FROM knowledge_fts WHERE rowid = "
                    "(SELECT rowid FROM knowledge WHERE id = ?)",
                    (knowledge_id,),
                )
                rowcount = self._conn.execute(
                    "DELETE FROM knowledge WHERE id = ?", (knowledge_id,)
                ).rowcount
                self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    def forget(
        self,
        knowledge_id: str,
        *,
        allow_privileged: bool = False,
        sensitive: bool = False,
    ) -> bool:
        """Delete an entry the user asked to forget, and remember that they did.

        Unlike ``delete`` (used when newer information replaces a memory), the
        content is kept in ``forgotten`` in the same transaction, so a pass
        that re-reads conversations from before now can tell not to learn it
        again (``is_forgotten``). A sensitive entry keeps only its word stems;
        *sensitive* treats an unflagged entry as one (a copy of a sensitive fact).
        Older versions it superseded, directly or through a chain, are
        forgotten with it, and as sensitive if any version is.

        Returns False if not found. Same privileged-row rule as ``delete``.
        """
        with self._locked():
            try:
                forgot = self._forget_locked(knowledge_id, allow_privileged, sensitive)
                self._conn.commit()
                return forgot is not None
            except Exception:
                self._conn.rollback()
                raise

    def _after_edit_locked(self, knowledge_id: str, cleared: bool) -> None:
        """After an edit, restore what must hold (``_settle_sensitive_locked``).

        *cleared*: the user just unmarked the row and its fact group. A row
        of the group whose text calls itself sensitive is flagged again, and
        the row is too if it still states a sensitive fact; one that was only
        near a sensitive fact stays unmarked. Must hold self._lock.
        """
        if cleared:
            for kid, content, category in self._conn.execute(
                "SELECT id, content, category FROM knowledge WHERE fact_id = "
                "(SELECT fact_id FROM knowledge WHERE id = ?)",
                (knowledge_id,),
            ).fetchall():
                if category in EXTRACTABLE_CATEGORIES - {"error"} and says_sensitive(
                    content
                ):
                    self._conn.execute(
                        "UPDATE knowledge SET sensitive = 1 WHERE id = ?", (kid,)
                    )
        self._settle_sensitive_locked(knowledge_id, near=not cleared)

    def names_private_fact(self, text: str, since: Optional[str] = None) -> bool:
        """Whether *text*, such as a chat title, names a fact marked sensitive.

        A current sensitive row is named by half its distinctive words or one
        of its exact figures (``_names``). With *since* (ISO time), so is a
        sensitive fact forgotten after it, by half the distinctive stems it
        kept. Errs towards yes: a title wrongly hidden costs a name.
        """
        return self.private_fact_matcher()(text, since)

    def private_fact_matcher(self) -> Callable[[str, Optional[str]], bool]:
        """``names_private_fact`` over one read of the store, for many texts."""
        with self._locked():
            facts = [
                _fact_terms(content)
                for (content,) in self._conn.execute(
                    "SELECT content FROM knowledge WHERE sensitive = 1 "
                    "AND superseded_by IS NULL"
                ).fetchall()
            ]
            forgotten = [
                (words, _as_datetime(when))
                for kept, when in self._conn.execute(
                    "SELECT content, forgotten_at FROM forgotten WHERE sensitive = 1"
                ).fetchall()
                if (words := _forgotten_stems(kept, True) - _PLAIN_STEMS)
            ]

        def names(text: str, since: Optional[str] = None) -> bool:
            if any(_names(text, fact) for fact in facts):
                return True
            if not since:
                return False
            after, stems = _as_datetime(since), _comparison_stems(_all_stems(text))
            return any(
                when >= after and 2 * len(words & stems) >= len(words)
                for words, when in forgotten
            )

        return names

    def _forget_locked(
        self, knowledge_id: str, allow_privileged: bool, sensitive: bool
    ) -> Optional[bool]:
        """``forget``'s writes, uncommitted.

        None when *knowledge_id* is not found, else whether it and its older
        versions were forgotten as sensitive.
        """
        if (
            self._conn.execute(
                "SELECT 1 FROM knowledge WHERE id = ?", (knowledge_id,)
            ).fetchone()
            is None
        ):
            return None
        ids = [
            r[0]
            for r in self._conn.execute(
                """
                WITH RECURSIVE chain(id) AS (
                    SELECT ?
                    UNION
                    SELECT k.id FROM knowledge k
                    JOIN chain c ON k.superseded_by = c.id
                )
                SELECT id FROM chain
                """,
                (knowledge_id,),
            ).fetchall()
        ]
        rows = {}
        for kid in ids:
            self._validate_existing_category_locked(
                kid, allow_privileged=allow_privileged, where="forget"
            )
            rows[kid] = self._conn.execute(
                "SELECT content, category, sensitive FROM knowledge WHERE id = ?",
                (kid,),
            ).fetchone()
        sensitive = sensitive or any(r[2] for r in rows.values())
        now = _now_iso()
        for kid, (content, category, _flagged) in rows.items():
            if sensitive:
                content = " ".join(sorted(_all_stems(content)))
            self._conn.execute(
                "DELETE FROM knowledge_fts WHERE rowid = "
                "(SELECT rowid FROM knowledge WHERE id = ?)",
                (kid,),
            )
            self._conn.execute("DELETE FROM knowledge WHERE id = ?", (kid,))
            self._conn.execute(
                "INSERT INTO forgotten "
                "(content, category, sensitive, forgotten_at) "
                "VALUES (?, ?, ?, ?)",
                (content, category, int(bool(sensitive)), now),
            )
        return sensitive

    def copies_of(
        self, knowledge_id: str, contexts: Optional[Tuple[str, ...]] = None
    ) -> List[str]:
        """Ids of other current rows that store the same fact as *knowledge_id*.

        Rows of its fact group (``fact_id``, set when they were written) are
        copies whatever their wording or context. So is a row about the same
        subject (``_same_subject``) in a chat-writable category with the same
        words bar filler, bracketed asides and sensitivity notes, which for
        a sensitive row must also be the same fact; and, when either row is
        sensitive, one that states the same fact (``_relate``). A row that
        says more or less than the fact is never a copy: a sensitive fact has
        no Undo, so forgetting must not take a fact the user did not pick.
        *contexts* limits the wording match to those contexts; None searches
        all. Forgetting one memory must take these with it.
        """
        with self._locked():
            return self._copies_of_locked(knowledge_id, contexts)

    def _copies_of_locked(
        self, knowledge_id: str, contexts: Optional[Tuple[str, ...]]
    ) -> List[str]:
        cols = "id, content, sensitive, entity, fact_id, context"
        first = self._conn.execute(
            f"SELECT {cols} FROM knowledge WHERE id = ?", (knowledge_id,)
        ).fetchone()
        if first is None:
            return []
        _, content, flagged, entity, fact, _ = first
        kinds = sorted(EXTRACTABLE_CATEGORIES)
        rows = self._conn.execute(
            f"SELECT {cols} FROM knowledge WHERE id != ? "
            "AND superseded_by IS NULL "
            f"AND category IN ({','.join('?' * len(kinds))})",
            (knowledge_id, *kinds),
        ).fetchall()
        words = _plain_fact_words(content)
        found: List[str] = []
        for kid, other, other_flagged, other_entity, other_fact, context in rows:
            if fact is not None and other_fact == fact:
                found.append(kid)
                continue
            if contexts is not None and context not in contexts:
                continue
            # Word for word, a typed tag (app:slack) is still its own subject;
            # and a sensitive row has no Undo, so an aside that adds a detail
            # ("(causes throat swelling)") makes it another fact.
            if (
                words
                and _plain_fact_words(other) == words
                and _same_tag(entity, other_entity)
                and not _has_symbol_conflict(
                    set(_memory_tokens(content)), set(_memory_tokens(other))
                )
                and (not (flagged or other_flagged) or _one_fact(content, other))
            ):
                found.append(kid)
            elif (flagged or other_flagged) and _relate(
                content, other, bool(flagged), bool(other_flagged), entity, other_entity
            ).kind in (_SAME, _COPY):
                found.append(kid)
        return found

    def forget_with_copies(
        self,
        knowledge_id: str,
        contexts: Optional[Tuple[str, ...]] = None,
        *,
        allow_privileged: bool = False,
    ) -> Optional[ForgetOutcome]:
        """``forget`` *knowledge_id* and its ``copies_of`` in one transaction.

        If any of them is sensitive, all are forgotten as sensitive, so an
        unflagged copy can't leave the fact's words in ``forgotten``.
        Returns None when *knowledge_id* is not found.
        """
        return self._forget_group(knowledge_id, contexts, allow_privileged, False)[0]

    def forget_for_review(
        self, knowledge_id: str, *, allow_privileged: bool = False
    ) -> Tuple[Optional[ForgetOutcome], List[Dict], List[Dict]]:
        """Forget a row, returning its plain copies for Undo and possible rewordings."""
        return self._forget_group(knowledge_id, None, allow_privileged, True)

    def _forget_group(
        self,
        knowledge_id: str,
        contexts: Optional[Tuple[str, ...]],
        allow_privileged: bool,
        review: bool,
    ) -> Tuple[Optional[ForgetOutcome], List[Dict], List[Dict]]:
        restore, suggestions = [], []
        with self._locked():
            if not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                head = self._get_item_locked(knowledge_id, with_embedding=review)
                if head is None:
                    self._conn.commit()
                    return None, [], []
                copies = self._copies_of_locked(knowledge_id, contexts)
                group = (knowledge_id, *copies)
                sensitive = (
                    self._conn.execute(
                        "SELECT 1 FROM knowledge WHERE sensitive AND id IN "
                        f"({','.join('?' * len(group))})",
                        group,
                    ).fetchone()
                    is not None
                )
                if review and not sensitive:
                    restore = [
                        row
                        for kid in copies
                        if (row := self._get_item_locked(kid)) is not None
                    ]
                forgot = [
                    self._forget_locked(
                        kid, allow_privileged and kid == knowledge_id, sensitive
                    )
                    for kid in group
                ]
                if review and not any(forgot):
                    suggestions = self._suggestions_locked(head)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        gone = ForgetOutcome(
            ids=[kid for kid, flag in zip(group, forgot) if flag is not None],
            content=head["content"],
            sensitive=any(forgot),
        )
        return gone, [] if gone.sensitive else restore, suggestions

    @staticmethod
    def _reviewable(row: Dict) -> bool:
        return (
            row["category"] in {"fact", "note", "preference"}
            and not row["sensitive"]
            and row["superseded_by"] is None
            and is_about_user(row)
            and redact_credentials(row["content"]) == row["content"]
        )

    def _suggestions_locked(self, head: Dict) -> List[Dict]:
        if not self._reviewable(head):
            return []
        terms = _fact_terms(head["content"])
        words = [
            w for w in _review_words(head["content"]) if _singular(w)[:6] in terms.key
        ]
        query = _sanitize_fts5_query(" ".join(words), use_and=False)
        if not query:
            return []
        rows = self._conn.execute(
            f"SELECT {self._KNOWLEDGE_COLS_WITH_EMBEDDING} FROM knowledge k "
            "WHERE rowid IN (SELECT rowid FROM knowledge_fts WHERE knowledge_fts MATCH ?) "
            "AND context = ? AND sensitive = 0 AND superseded_by IS NULL "
            "AND category IN ('fact','note','preference') "
            "AND NOT EXISTS (SELECT 1 FROM knowledge WHERE superseded_by = k.id) "
            "ORDER BY updated_at DESC, id LIMIT 200",
            (f"content : ({query})", head["context"]),
        )
        suggestions = []
        for raw in rows:
            row = self._row_to_knowledge_dict_with_embedding(raw)
            if self._reviewable(row) and _review_match(head, row):
                suggestions.append(
                    {
                        "id": row["id"],
                        "content": row["content"],
                        "revision": _review_revision(row),
                    }
                )
                if len(suggestions) == 5:
                    break
        return suggestions

    def forget_suggestion(self, knowledge_id: str, revision: str) -> Optional[Dict]:
        """Erase only the reviewed row, or nothing if it or its history changed."""
        with self._locked(), self._conn:
            if not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
            row = self._get_item_locked(knowledge_id)
            if (
                row is None
                or not self._reviewable(row)
                or _review_revision(row) != revision
                or self._conn.execute(
                    "SELECT 1 FROM knowledge WHERE superseded_by = ?", (knowledge_id,)
                ).fetchone()
            ):
                return None
            self._forget_locked(knowledge_id, allow_privileged=False, sensitive=False)
            return row

    def _forgotten_rows(self, said_before: Optional[str]) -> List[tuple]:
        """``(content, sensitive)`` of what was forgotten, newest first.

        With *said_before* (an ISO timestamp), only what was forgotten at or
        after that moment: something said after the user forgot it is the user
        telling GAIA again, not an old conversation resurfacing it.
        """
        with self._locked():
            rows = self._conn.execute(
                "SELECT content, sensitive, forgotten_at FROM forgotten ORDER BY id DESC"
            ).fetchall()
        if said_before is not None:
            said = _as_datetime(said_before)
            # A forget in the same clock tick as the turn still counts.
            rows = [r for r in rows if _as_datetime(r[2]) >= said]
        return [(r[0], bool(r[1])) for r in rows]

    def get_forgotten(
        self, said_before: Optional[str] = None, limit: int = 50
    ) -> List[str]:
        """The text of what the user forgot, newest first, for a model prompt.

        Sensitive entries are left out: only their stems are kept, and those
        are not for a prompt. *said_before* is as in ``_forgotten_rows``.
        """
        return [
            c for c, sensitive in self._forgotten_rows(said_before) if not sensitive
        ][:limit]

    def is_forgotten(self, content: str, said_before: Optional[str] = None) -> bool:
        """Whether *content* is the same memory as one the user forgot.

        Matches on content words, so a reworded copy can slip past it; the
        consolidation prompt is told what was forgotten for that reason.
        """
        stems = _comparison_stems(_all_stems(content))
        return bool(stems) and any(
            _same_forgotten_fact(stems, _forgotten_stems(c, sensitive))
            for c, sensitive in self._forgotten_rows(said_before)
        )

    def mentions_forgotten(self, text: str, said_before: Optional[str] = None) -> bool:
        """Whether a longer *text*, such as a session summary, repeats a forgotten memory."""
        stems = _comparison_stems(_all_stems(text))
        if not stems:
            return False
        forgotten = (
            _forgotten_stems(c, sensitive)
            for c, sensitive in self._forgotten_rows(said_before)
        )
        return any(_mentions(stems, f) or _gives_value(stems, f) for f in forgotten)

    def mentions_sensitive(self, text: str) -> bool:
        """Whether *text*, such as a past turn, repeats a current sensitive memory."""
        stems = content_stems(text)
        if not stems:
            return False
        with self._locked():
            rows = self._conn.execute(
                "SELECT content FROM knowledge WHERE sensitive = 1 "
                "AND superseded_by IS NULL"
            ).fetchall()
        return any(_mentions(stems, content_stems(r[0])) for r in rows)

    def is_current(
        self, content: str, category: str, context: Optional[str] = None
    ) -> bool:
        """Whether a current memory in *category* already says *content*.

        Unlike ``store()``'s dedup, this ignores entity, so a copy without an
        entity tag is recognised as the same memory. *context* limits it to
        that context plus global (None checks every context), matching what
        the caller can read back. It matches on content words against the
        larger of the two, so "User's sister lives in Calgary" is not "User
        lives in Calgary".
        """
        stems = content_stems(content)
        if not stems:
            return False
        sql = (
            "SELECT content FROM knowledge WHERE category = ? "
            "AND superseded_by IS NULL"
        )
        params: tuple = (category,)
        if context is not None:
            sql += " AND context IN (?, 'global')"
            params += (context,)
        with self._locked():
            rows = self._conn.execute(sql, params).fetchall()
        return any(_same_memory(stems, content_stems(r[0])) for r in rows)

    def changed_since(
        self, content: str, since: str, context: Optional[str] = None
    ) -> bool:
        """Whether *content* is a memory replaced by a newer one after *since*.

        Supersession stamps the old row's ``updated_at``, so this finds a value
        the user changed after an old conversation stated it. *context* is as
        in ``is_current``.
        """
        stems = content_stems(content)
        if not stems:
            return False
        moment = _as_datetime(since)
        sql = (
            "SELECT content, updated_at FROM knowledge "
            "WHERE superseded_by IS NOT NULL"
        )
        params: tuple = ()
        if context is not None:
            sql += " AND context IN (?, 'global')"
            params = (context,)
        with self._locked():
            rows = self._conn.execute(sql, params).fetchall()
        return any(
            _as_datetime(updated) >= moment and _same_memory(stems, content_stems(old))
            for old, updated in rows
        )

    def _unforget_locked(self, content: str) -> None:
        """Drop forgotten rows *content* matches. Must hold the lock."""
        stems = _comparison_stems(_all_stems(content))
        if not stems:
            return
        rows = self._conn.execute(
            "SELECT id, content, sensitive FROM forgotten"
        ).fetchall()
        for row_id, kept, sensitive in rows:
            forgotten = _forgotten_stems(kept, bool(sensitive))
            if _same_forgotten_fact(stems, forgotten, restoring=True):
                self._conn.execute("DELETE FROM forgotten WHERE id = ?", (row_id,))

    # ==================================================================
    # Knowledge — Embeddings (v2)
    # ==================================================================

    def store_embedding(self, knowledge_id: str, embedding: bytes) -> bool:
        """Store an embedding BLOB for a knowledge item.

        Args:
            knowledge_id: UUID of the knowledge item.
            embedding: Raw bytes (float32 vector, e.g. 768-dim × 4 bytes = 3072 bytes).

        Returns:
            True if the row was found and updated, False if knowledge_id not found.
        """
        with self._locked():
            try:
                rowcount = self._conn.execute(
                    "UPDATE knowledge SET embedding = ? WHERE id = ?",
                    (embedding, knowledge_id),
                ).rowcount
                self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    def clear_all_embeddings(self) -> int:
        """Null out every stored embedding so they get re-embedded on backfill.

        Used when the active embedder changes: vectors from a different model
        live in a different vector space (and possibly a different dimension),
        so reusing them would silently corrupt similarity search. Clears
        knowledge, procedure, and skill-delta embeddings. Returns the total rows
        cleared.
        """
        with self._locked():
            try:
                knowledge = self._conn.execute(
                    "UPDATE knowledge SET embedding = NULL WHERE embedding IS NOT NULL"
                ).rowcount
                procedures = self._conn.execute(
                    "UPDATE procedures SET embedding = NULL WHERE embedding IS NOT NULL"
                ).rowcount
                # A delta vector left behind here would keep answering from the
                # old embedder's space long after every other table moved.
                deltas = self._conn.execute(
                    "UPDATE skill_deltas SET embedding = NULL WHERE embedding IS NOT NULL"
                ).rowcount
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info(
            "[MemoryStore] cleared embeddings (embedder change): "
            "knowledge=%d procedures=%d skill_deltas=%d",
            knowledge,
            procedures,
            deltas,
        )
        return knowledge + procedures + deltas

    #: ``meta`` key recording which embedder produced the stored vectors.
    _EMBEDDER_META_KEY = "embedder_id"

    def get_embedder_id(self) -> Optional[str]:
        """Return the embedder model id that produced the stored embeddings.

        ``None`` when nothing has been stamped yet: a fresh DB, or one written
        before the marker existed (see ``reconcile_embedder``). Read from the
        ``meta`` table so every connection (agent + UI router) sees the same
        value.
        """
        with self._locked():
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?", (self._EMBEDDER_META_KEY,)
            ).fetchone()
        return row[0] if row else None

    def set_embedder_id(self, model_id: str) -> None:
        """Record the embedder model id that produced the stored embeddings."""
        with self._locked():
            try:
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (self._EMBEDDER_META_KEY, model_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def reconcile_embedder(self, model_id: str) -> int:
        """Stamp ``model_id`` as the embedder, clearing vectors from any other.

        Vectors from a different model live in a different space (even at the
        same dim), so reusing them silently corrupts similarity search. A store
        with vectors but no stamp predates the marker — those came from the
        retired nomic default — so they are cleared too. Returns the number of
        embeddings cleared; backfill re-embeds them with ``model_id``.
        """
        prior = self.get_embedder_id()
        cleared = 0
        if prior != model_id:
            cleared = self.clear_all_embeddings()
            if cleared:
                logger.warning(
                    "[MemoryStore] embedder changed (%s -> %s); cleared %d stored "
                    "embedding(s) for re-embedding",
                    prior or "unrecorded, pre-2026-07 memory",
                    model_id,
                    cleared,
                )
        self.set_embedder_id(model_id)
        return cleared

    def _iter_rows_by_rowid(
        self,
        table: str,
        cols: str,
        conditions: List[str],
        params: list,
        batch_size: int,
    ) -> Iterator[tuple]:
        """Yield every matching row in rowid order, one locked batch at a time."""
        if batch_size < 1:
            raise ValueError(f"batch_size must be >= 1, got {batch_size}")
        where = " AND ".join(conditions + ["rowid > ?"])
        sql = f"""
            SELECT rowid, {cols} FROM {table}
            WHERE {where}
            ORDER BY rowid
            LIMIT ?
        """
        last_rowid = 0
        while True:
            with self._locked():
                rows = self._conn.execute(
                    sql, (*params, last_rowid, batch_size)
                ).fetchall()
            for row in rows:
                yield row[1:]
            if len(rows) < batch_size:
                return
            last_rowid = rows[-1][0]

    @staticmethod
    def _embedded_item_filters(
        category: str | None,
        context: str | None,
        entity: str | None,
        include_sensitive: bool,
        time_from: str | None,
        time_to: str | None,
    ) -> tuple[List[str], list]:
        conditions = ["superseded_by IS NULL", "embedding IS NOT NULL"]
        params: list = []
        if category is not None:
            conditions.append("category = ?")
            params.append(category)
        if context is not None:
            conditions.append("context = ?")
            params.append(context)
        if entity is not None:
            conditions.append("entity = ?")
            params.append(entity)
        if not include_sensitive:
            conditions.append("sensitive = 0")
        if time_from is not None:
            conditions.append("created_at >= ?")
            params.append(time_from)
        if time_to is not None:
            conditions.append("created_at <= ?")
            params.append(time_to)
        return conditions, params

    def iter_items_with_embeddings(
        self, *, include_sensitive: bool, batch_size: int = 500
    ) -> Iterator[Dict]:
        """Stream EVERY active knowledge item that has a stored embedding.

        Unbounded by design: this is the read the vector index is built from,
        so any cap here makes the items past it unfindable by meaning. Rows are
        fetched in ``batch_size`` pages so a large store is never held in
        memory at once and the store lock is released between pages.

        Raises:
            ValueError: if ``batch_size`` is less than 1.
        """
        conditions, params = self._embedded_item_filters(
            None, None, None, include_sensitive, None, None
        )
        for row in self._iter_rows_by_rowid(
            "knowledge",
            self._KNOWLEDGE_COLS_WITH_EMBEDDING,
            conditions,
            params,
            batch_size,
        ):
            yield self._row_to_knowledge_dict_with_embedding(row)

    def get_items_with_embeddings(
        self,
        category: str | None = None,
        context: str | None = None,
        entity: str | None = None,
        include_sensitive: bool = False,
        top_k: int = 100,
        time_from: str | None = None,
        time_to: str | None = None,
        ids: Sequence[str] | None = None,
    ) -> List[Dict]:
        """Return active knowledge items that have stored embeddings.

        Filters: superseded_by IS NULL, embedding IS NOT NULL, plus optional
        category, context, entity, sensitive, and time-range filters.

        With ``ids``, returns exactly those of the given items that pass the
        filters and ``top_k`` is ignored. Without ``ids``, returns at most
        ``top_k`` items by confidence — never use that form to build an index;
        use ``iter_items_with_embeddings`` instead.

        Returns items with ALL fields INCLUDING the embedding BLOB.
        """
        conditions, params = self._embedded_item_filters(
            category, context, entity, include_sensitive, time_from, time_to
        )
        if ids is not None:
            return self._get_embedded_items_by_ids(conditions, params, list(ids))

        where = "WHERE " + " AND ".join(conditions)
        params.append(top_k)

        sql = f"""
            SELECT {self._KNOWLEDGE_COLS_WITH_EMBEDDING} FROM knowledge
            {where}
            ORDER BY confidence DESC, updated_at DESC
            LIMIT ?
        """

        with self._locked():
            cursor = self._conn.execute(sql, tuple(params))
            return [
                self._row_to_knowledge_dict_with_embedding(r) for r in cursor.fetchall()
            ]

    # Stays well under SQLite's default 999 bound-parameter limit.
    _ID_CHUNK = 500

    def _get_embedded_items_by_ids(
        self, conditions: List[str], params: list, ids: List[str]
    ) -> List[Dict]:
        items: List[Dict] = []
        for start in range(0, len(ids), self._ID_CHUNK):
            chunk = ids[start : start + self._ID_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            where = " AND ".join(conditions + [f"id IN ({placeholders})"])
            sql = f"""
                SELECT {self._KNOWLEDGE_COLS_WITH_EMBEDDING} FROM knowledge
                WHERE {where}
            """
            with self._locked():
                rows = self._conn.execute(sql, (*params, *chunk)).fetchall()
            items.extend(self._row_to_knowledge_dict_with_embedding(r) for r in rows)
        return items

    def get_items_without_embeddings(self, limit: int = 100) -> List[Dict]:
        """Return knowledge items where embedding IS NULL.

        Used for backfill on startup — items created before v2 migration
        or items whose embedding failed on initial store.

        Returns standard dicts (no embedding field — it's NULL by definition).
        """
        sql = f"""
            SELECT {self._KNOWLEDGE_COLS} FROM knowledge
            WHERE embedding IS NULL AND superseded_by IS NULL
            ORDER BY created_at ASC
            LIMIT ?
        """
        with self._locked():
            cursor = self._conn.execute(sql, (limit,))
            return [self._row_to_knowledge_dict(r) for r in cursor.fetchall()]

    def get_embedding_coverage(self) -> Dict:
        """Return embedding coverage stats for all active knowledge items.

        Returns:
            {total_items, with_embedding, without_embedding, coverage_pct}
        """
        with self._locked():
            row = self._conn.execute("""
                SELECT
                    COUNT(*) AS total_items,
                    SUM(CASE WHEN embedding IS NOT NULL THEN 1 ELSE 0 END) AS with_embedding,
                    SUM(CASE WHEN embedding IS NULL THEN 1 ELSE 0 END) AS without_embedding
                FROM knowledge
                WHERE superseded_by IS NULL
                """).fetchone()
        total = row[0] or 0
        with_emb = row[1] or 0
        without_emb = row[2] or 0
        coverage_pct = round(with_emb / total * 100, 1) if total > 0 else 0.0
        return {
            "total_items": total,
            "with_embedding": with_emb,
            "without_embedding": without_emb,
            "coverage_pct": coverage_pct,
        }

    def backfill_embeddings(
        self, embed_fn: Callable[[str], bytes], limit: int = 500
    ) -> Dict:
        """Embed items that are missing embeddings using the provided function.

        Args:
            embed_fn: Callable that takes a text string and returns embedding
                bytes (float32 vector as raw bytes).
            limit: Maximum number of items to process in one call.

        Returns:
            {backfilled: int, total_without: int}
        """
        items = self.get_items_without_embeddings(limit=limit)
        total_without = len(items)
        backfilled = 0
        for item in items:
            try:
                embedding_bytes = embed_fn(item["content"])
                self.store_embedding(item["id"], embedding_bytes)
                backfilled += 1
            except Exception as exc:
                logger.warning(
                    "[MemoryStore] backfill embedding failed for %s: %s",
                    item["id"],
                    exc,
                )
        return {"backfilled": backfilled, "total_without": total_without}

    def get_reconciliation_matches(
        self, words: Tuple[str, ...] = (), *, limit: int
    ) -> List[Dict]:
        """Read bounded FTS hits for an explicit revision or its topic words.

        Limit the posting list before fetching blobs. The caller still checks
        the exact wording, entity, context and cosine before classification.
        """
        if words:
            query = _sanitize_fts5_query(" ".join(words))
            if not query:
                return []
        else:
            query = " OR ".join(f'^"{label}"' for label in RECONCILE_LABELS)
        categories = sorted(INTERCHANGEABLE_CATEGORIES)
        # Filter before LIMIT too. A burst of notes headed "Updated" can
        # otherwise exhaust every hit for "Update" in the stemmed index.
        types = " OR ".join(f'"{category}"' for category in categories)
        match = f"content : ({query}) AND category : ({types})"
        placeholders = ", ".join("?" for _ in categories)
        sql = f"""
            SELECT {self._KNOWLEDGE_COLS_WITH_EMBEDDING} FROM knowledge
            WHERE rowid IN (
                SELECT rowid FROM knowledge_fts
                WHERE knowledge_fts MATCH ? ORDER BY rowid DESC LIMIT ?
            ) AND superseded_by IS NULL AND embedding IS NOT NULL
            AND sensitive = 0 AND category IN ({placeholders})
        """
        with self._locked():
            rows = self._conn.execute(sql, (match, limit, *categories))
            return [self._row_to_knowledge_dict_with_embedding(row) for row in rows]

    def get_items_for_reconciliation(
        self, context: str | None = None, limit: int = 100
    ) -> List[Dict]:
        """Get active knowledge items with embeddings for pairwise comparison.

        Used by the reconciliation pipeline to find near-duplicates and
        contradictions via cosine similarity on stored embeddings.

        Filters: superseded_by IS NULL, embedding IS NOT NULL, and only
        EXTRACTABLE_CATEGORIES. Model reconciliation must not alter trusted rows.
        Returns items with ALL fields including the embedding BLOB.
        """
        categories = sorted(EXTRACTABLE_CATEGORIES)
        placeholders = ", ".join("?" for _ in categories)
        conditions = [
            "superseded_by IS NULL",
            "embedding IS NOT NULL",
            f"category IN ({placeholders})",
        ]
        params: list = list(categories)

        if context is not None:
            conditions.append("context = ?")
            params.append(context)

        where = "WHERE " + " AND ".join(conditions)
        params.append(limit)

        sql = f"""
            SELECT {self._KNOWLEDGE_COLS_WITH_EMBEDDING} FROM knowledge
            {where}
            ORDER BY updated_at DESC
            LIMIT ?
        """

        with self._locked():
            cursor = self._conn.execute(sql, tuple(params))
            return [
                self._row_to_knowledge_dict_with_embedding(r) for r in cursor.fetchall()
            ]

    # ==================================================================
    # Consolidation (v2)
    # ==================================================================

    def get_unconsolidated_sessions(
        self, older_than_days: int = 14, min_turns: int = 5, limit: int = 5
    ) -> List[str]:
        """Find session_ids eligible for consolidation.

        A session is eligible when:
        - ALL its turns are older than ``older_than_days``
        - It has at least ``min_turns`` turns
        - At least one turn has ``consolidated_at IS NULL``

        Returns a list of session_id strings (oldest first), up to ``limit``.
        """
        cutoff = (
            datetime.now().astimezone() - timedelta(days=older_than_days)
        ).isoformat()

        sql = """
            SELECT session_id
            FROM conversations
            GROUP BY session_id
            HAVING COUNT(*) >= ?
               AND MAX(timestamp) < ?
               AND SUM(CASE WHEN consolidated_at IS NULL THEN 1 ELSE 0 END) > 0
            ORDER BY MAX(timestamp) ASC
            LIMIT ?
        """

        with self._locked():
            cursor = self._conn.execute(sql, (min_turns, cutoff, limit))
            return [row[0] for row in cursor.fetchall()]

    def get_unconsolidated_turns(self, session_id: str, limit: int = 20) -> List[Dict]:
        """Oldest-first turns of *session_id* that have not been consolidated.

        This is the window a consolidation pass distils. It is deliberately not
        :meth:`get_history`, which returns the NEWEST ``limit`` turns — using
        that for consolidation leaves the oldest turns of a long session
        unconsolidated forever while the session is re-summarised on every
        startup (and the raw turns are then pruned undistilled).

        Args:
            session_id: Session to read.
            limit: Window size — how many turns one pass distils.

        Returns:
            Up to ``limit`` turn dicts, oldest first. Empty when the session is
            fully consolidated.
        """
        sql = """
            SELECT id, session_id, role, content, context, timestamp, asked_at
            FROM conversations
            WHERE session_id = ? AND consolidated_at IS NULL
            ORDER BY id ASC
            LIMIT ?
        """
        with self._locked():
            rows = self._conn.execute(sql, (session_id, limit)).fetchall()

        return [self._turn_with_timing(r) for r in rows]

    def mark_turns_consolidated(self, turn_ids: List[int]) -> int:
        """Set ``consolidated_at`` to now on the specified conversation turn IDs.

        Returns the number of rows actually updated.
        """
        if not turn_ids:
            return 0

        now = _now_iso()
        placeholders = ", ".join("?" for _ in turn_ids)
        sql = f"""
            UPDATE conversations
            SET consolidated_at = ?
            WHERE id IN ({placeholders}) AND consolidated_at IS NULL
        """

        with self._locked():
            try:
                rowcount = self._conn.execute(sql, (now, *turn_ids)).rowcount
                self._conn.commit()
                return rowcount
            except Exception:
                self._conn.rollback()
                raise

    # ==================================================================
    # Tool History
    # ==================================================================

    def log_tool_call(
        self,
        session_id: str,
        tool_name: str,
        args: dict,
        result_summary: str,
        success: bool,
        error: str | None = None,
        duration_ms: int | None = None,
        executed: bool = True,
        erase_count: int | None = None,
    ) -> None:
        """Log a tool call to tool_history.

        Dropped when all of memory was erased after its turn began
        (``erase_count`` as read then).
        """
        now = _now_iso()
        # Masked before truncation, so a cut can't leave part of a token behind.
        args_json = _bounded_args_json(redact_credentials_in(args))
        result_summary = redact_credentials(result_summary)
        error = redact_credentials(error)
        # Truncate the text columns to MAX_FTS_QUERY_LENGTH chars. Tool args,
        # results, and error messages can all be arbitrarily large (e.g.
        # write_file called with 100 KB content).
        if result_summary and len(result_summary) > MAX_FTS_QUERY_LENGTH:
            result_summary = result_summary[:MAX_FTS_QUERY_LENGTH]
        if error and len(error) > MAX_FTS_QUERY_LENGTH:
            error = error[:MAX_FTS_QUERY_LENGTH]

        with self._locked():
            if self._erased_since_for_write_locked(erase_count):
                logger.info(
                    "[MemoryStore] %s call not logged: all memory was erased "
                    "after its turn began",
                    tool_name,
                )
                return
            try:
                self._conn.execute(
                    """
                    INSERT INTO tool_history
                        (session_id, tool_name, args, result_summary, success, executed, error, duration_ms, timestamp)
                    SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?
                    WHERE NOT EXISTS
                        (SELECT 1 FROM deleted_sessions WHERE session_id = ?)
                    """,
                    (
                        session_id,
                        tool_name,
                        args_json,
                        result_summary,
                        int(success),
                        int(executed),
                        error,
                        duration_ms,
                        now,
                        session_id,
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def get_tool_errors(
        self, tool_name: str | None = None, limit: int = 10
    ) -> List[Dict]:
        """Get recent failed tool calls, newest first."""
        if tool_name is not None:
            sql = """
                SELECT id, session_id, tool_name, args, result_summary,
                       success, error, duration_ms, timestamp
                FROM tool_history
                WHERE executed = 1 AND success = 0 AND tool_name = ?
                ORDER BY timestamp DESC
                LIMIT ?
            """
            params: tuple[Any, ...] = (tool_name, limit)
        else:
            sql = """
                SELECT id, session_id, tool_name, args, result_summary,
                       success, error, duration_ms, timestamp
                FROM tool_history
                WHERE executed = 1 AND success = 0
                ORDER BY timestamp DESC
                LIMIT ?
            """
            params = (limit,)

        with self._locked():
            cursor = self._conn.execute(sql, params)
            return [self._row_to_tool_dict(r) for r in cursor.fetchall()]

    def get_tool_stats(self, tool_name: str) -> Dict:
        """Executed-call stats plus the separately visible denial count."""
        with self._locked():
            cursor = self._conn.execute(
                """
                SELECT SUM(CASE WHEN executed = 1 THEN 1 ELSE 0 END) as total,
                       SUM(CASE WHEN executed = 1 AND success = 1 THEN 1 ELSE 0 END) as successes,
                       AVG(CASE WHEN executed = 1 THEN duration_ms END) as avg_ms
                FROM tool_history
                WHERE tool_name = ?
                """,
                (tool_name,),
            )
            row = cursor.fetchone()
            total = row[0] or 0
            successes = row[1] or 0
            avg_ms = row[2]

            # Get last error
            cursor = self._conn.execute(
                """
                SELECT error FROM tool_history
                WHERE tool_name = ? AND executed = 1 AND success = 0 AND error IS NOT NULL
                ORDER BY timestamp DESC LIMIT 1
                """,
                (tool_name,),
            )
            err_row = cursor.fetchone()
            last_error = err_row[0] if err_row else None
            denied_row = self._conn.execute(
                "SELECT COUNT(*) FROM tool_history WHERE tool_name = ? AND executed = 0",
                (tool_name,),
            ).fetchone()
            denied_count = denied_row[0] if denied_row else 0

        return {
            "total_calls": total,
            "success_rate": (successes / total) if total > 0 else 0.0,
            "avg_duration_ms": round(avg_ms) if avg_ms is not None else None,
            "last_error": last_error,
            "denied_count": denied_count,
        }

    def _row_to_tool_dict(self, row) -> Dict:
        """Convert a tool_history row to dict."""
        return {
            "id": row[0],
            "session_id": row[1],
            "tool_name": row[2],
            "args": _safe_json_loads(row[3]),
            "result_summary": row[4],
            "success": row[5],
            "error": row[6],
            "duration_ms": row[7],
            "timestamp": row[8],
        }

    # ==================================================================
    # Dashboard / Observability
    # ==================================================================

    def get_stats(self) -> Dict:
        """Aggregate statistics across all tables."""
        with self._locked():
            # Knowledge stats
            k_total = self._conn.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0]

            k_by_cat = {}
            for row in self._conn.execute(
                "SELECT category, COUNT(*) FROM knowledge GROUP BY category"
            ).fetchall():
                k_by_cat[row[0]] = row[1]

            k_by_ctx = {}
            for row in self._conn.execute(
                "SELECT context, COUNT(*) FROM knowledge GROUP BY context"
            ).fetchall():
                k_by_ctx[row[0]] = row[1]

            k_sensitive = self._conn.execute(
                "SELECT COUNT(*) FROM knowledge WHERE sensitive = 1"
            ).fetchone()[0]

            k_entities = self._conn.execute(
                "SELECT COUNT(DISTINCT entity) FROM knowledge WHERE entity IS NOT NULL"
            ).fetchone()[0]

            k_avg_conf_row = self._conn.execute(
                "SELECT AVG(confidence) FROM knowledge"
            ).fetchone()
            k_avg_conf = k_avg_conf_row[0] if k_avg_conf_row[0] is not None else 0.0

            k_oldest_row = self._conn.execute(
                "SELECT MIN(created_at) FROM knowledge"
            ).fetchone()
            k_oldest = k_oldest_row[0] if k_oldest_row else None

            k_newest_row = self._conn.execute(
                "SELECT MAX(created_at) FROM knowledge"
            ).fetchone()
            k_newest = k_newest_row[0] if k_newest_row else None

            k_total_retrievals = self._conn.execute(
                "SELECT COALESCE(SUM(use_count), 0) FROM knowledge"
            ).fetchone()[0]

            # Conversation stats
            c_total = self._conn.execute(
                "SELECT COUNT(*) FROM conversations"
            ).fetchone()[0]

            c_sessions = self._conn.execute(
                "SELECT COUNT(DISTINCT session_id) FROM conversations"
            ).fetchone()[0]

            c_first_row = self._conn.execute(
                "SELECT MIN(timestamp) FROM conversations"
            ).fetchone()
            c_first = c_first_row[0] if c_first_row else None

            c_last_row = self._conn.execute(
                "SELECT MAX(timestamp) FROM conversations"
            ).fetchone()
            c_last = c_last_row[0] if c_last_row else None

            # Tool stats
            t_total = self._conn.execute(
                "SELECT COUNT(*) FROM tool_history WHERE executed = 1"
            ).fetchone()[0]

            t_unique = self._conn.execute(
                "SELECT COUNT(DISTINCT tool_name) FROM tool_history WHERE executed = 1"
            ).fetchone()[0]

            t_successes = self._conn.execute(
                "SELECT COUNT(*) FROM tool_history WHERE executed = 1 AND success = 1"
            ).fetchone()[0]

            t_errors = self._conn.execute(
                "SELECT COUNT(*) FROM tool_history WHERE executed = 1 AND success = 0"
            ).fetchone()[0]

            # Temporal stats
            now_iso = _now_iso()
            future_7d = (datetime.now().astimezone() + timedelta(days=7)).isoformat()

            upcoming_count = self._conn.execute(
                """
                SELECT COUNT(*) FROM knowledge
                WHERE due_at IS NOT NULL AND due_at <= ? AND due_at > ?
                AND (reminded_at IS NULL OR reminded_at < due_at)
                AND superseded_by IS NULL
                """,
                (future_7d, now_iso),
            ).fetchone()[0]

            overdue_count = self._conn.execute(
                """
                SELECT COUNT(*) FROM knowledge
                WHERE due_at IS NOT NULL AND due_at <= ?
                AND (reminded_at IS NULL OR reminded_at < due_at)
                AND superseded_by IS NULL
                """,
                (now_iso,),
            ).fetchone()[0]

            # Procedures (procedural memory / skills). COUNT(*) instead of
            # fetching rows so a large procedure table never loads into memory.
            p_total = self._conn.execute("SELECT COUNT(*) FROM procedures").fetchone()[
                0
            ]
            p_active = self._conn.execute(
                "SELECT COUNT(*) FROM procedures "
                "WHERE enabled = 1 AND superseded_by IS NULL"
            ).fetchone()[0]
            p_last_recalled = self._conn.execute(
                "SELECT MAX(last_used_at) FROM procedures"
            ).fetchone()[0]

        # DB size
        try:
            db_size = os.path.getsize(str(self._db_path))
        except OSError:
            db_size = 0

        return {
            "knowledge": {
                "total": k_total,
                "total_retrievals": k_total_retrievals,
                "by_category": k_by_cat,
                "by_context": k_by_ctx,
                "sensitive_count": k_sensitive,
                "entity_count": k_entities,
                "avg_confidence": round(k_avg_conf, 4),
                "oldest": k_oldest,
                "newest": k_newest,
            },
            "conversations": {
                "total_turns": c_total,
                "total_sessions": c_sessions,
                "first_session": c_first,
                "last_session": c_last,
            },
            "tools": {
                "total_calls": t_total,
                "unique_tools": t_unique,
                "overall_success_rate": (
                    round(t_successes / t_total, 4) if t_total > 0 else 0.0
                ),
                "total_errors": t_errors,
                "denied_calls": self._conn.execute(
                    "SELECT COUNT(*) FROM tool_history WHERE executed = 0"
                ).fetchone()[0],
            },
            "temporal": {
                "upcoming_count": upcoming_count,
                "overdue_count": overdue_count,
            },
            "procedures": {
                "total": p_total,
                "active": p_active,
                "last_recalled": p_last_recalled,
            },
            "db_size_bytes": db_size,
        }

    def get_all_knowledge(
        self,
        category: Optional[Union[str, List[str]]] = None,
        context: str | None = None,
        entity: str | None = None,
        sensitive: bool | None = None,
        search: str | None = None,
        sort_by: str = "updated_at",
        order: str = "desc",
        offset: int = 0,
        limit: int = 50,
        include_superseded: bool = False,
        time_from: str | None = None,
        time_to: str | None = None,
        about_user: bool = False,
    ) -> Dict:
        """Paginated knowledge browser with full filtering.

        ``about_user`` keeps only rows ``is_about_user`` accepts, filtered in
        SQL so paging is over those rows alone.

        By default excludes superseded items.  Set ``include_superseded=True``
        to see the full history including superseded entries (their
        ``superseded_by`` field will be non-None in the returned dicts).
        ``time_from`` / ``time_to`` bound ``created_at`` (ISO 8601, inclusive).

        Returns: {"items": [...], "total": N, "offset": N, "limit": N}
        """
        # Whitelist sort columns — map caller input to our own literal column
        # names so no external string is ever interpolated into the SQL.
        allowed_sort = {
            "updated_at": "updated_at",
            "created_at": "created_at",
            "confidence": "confidence",
            "category": "category",
            "context": "context",
            "content": "content",
            "use_count": "use_count",
        }
        sort_col = allowed_sort.get(sort_by)
        if sort_col is None:
            raise ValueError(
                f"Invalid sort_by {sort_by!r}; must be one of: "
                f"{', '.join(sorted(allowed_sort))}"
            )
        order_dir = "DESC" if order.lower() == "desc" else "ASC"

        conditions: list = []
        params: list = []

        if not include_superseded:
            conditions.append("k.superseded_by IS NULL")

        if category is not None:
            if isinstance(category, list):
                if len(category) == 1:
                    conditions.append("k.category = ?")
                    params.append(category[0])
                elif len(category) > 1:
                    placeholders = ",".join("?" * len(category))
                    conditions.append(f"k.category IN ({placeholders})")
                    params.extend(category)
                # empty list → no category filter
            else:
                conditions.append("k.category = ?")
                params.append(category)
        if context is not None:
            conditions.append("k.context = ?")
            params.append(context)
        if entity is not None:
            conditions.append("k.entity = ?")
            params.append(entity)
        if sensitive is not None:
            conditions.append("k.sensitive = ?")
            params.append(int(sensitive))
        if time_from is not None:
            conditions.append("k.created_at >= ?")
            params.append(time_from)
        if time_to is not None:
            conditions.append("k.created_at <= ?")
            params.append(time_to)
        if about_user:
            placeholders = ",".join("?" * len(ABOUT_USER_CATEGORIES))
            conditions.append(f"k.category IN ({placeholders})")
            params.extend(sorted(ABOUT_USER_CATEGORIES))
            conditions.append("k.source != ?")
            params.append(LESSON_SOURCE)
            conditions.append(
                "NOT (k.source = 'consolidation' AND COALESCE(k.domain, '') LIKE 'session:%')"
            )

        # FTS5 search filter
        fts_join = ""
        if search:
            safe_q = _sanitize_fts5_query(search, use_and=True)
            if safe_q:
                fts_join = "JOIN knowledge_fts f ON k.rowid = f.rowid"
                conditions.append("knowledge_fts MATCH ?")
                params.append(safe_q)
            else:
                # Search was provided but consists entirely of special chars
                # that sanitize to nothing (e.g. "@@@", "---").  Returning all
                # items would be surprising — return empty instead.
                return {"items": [], "total": 0, "offset": offset, "limit": limit}

        where = ""
        if conditions:
            where = "WHERE " + " AND ".join(conditions)

        with self._locked():
            # Total count
            count_sql = f"SELECT COUNT(*) FROM knowledge k {fts_join} {where}"
            total = self._conn.execute(count_sql, tuple(params)).fetchone()[0]

            # Paginated results. Rows written in the same clock tick tie on
            # their timestamp; insertion order breaks it, so newest-first holds.
            select_cols = ", ".join(
                f"k.{c.strip()}" for c in self._KNOWLEDGE_COLS.split(",")
            )
            data_sql = f"""
                SELECT {select_cols} FROM knowledge k {fts_join}
                {where}
                ORDER BY k.{sort_col} {order_dir}, k.rowid {order_dir}
                LIMIT ? OFFSET ?
            """
            data_params = tuple(params) + (limit, offset)
            cursor = self._conn.execute(data_sql, data_params)
            items = [self._row_to_knowledge_dict(r) for r in cursor.fetchall()]

        return {
            "items": items,
            "total": total,
            "offset": offset,
            "limit": limit,
        }

    def get_tool_summary(self, limit: int = 200) -> List[Dict]:
        """Per-tool stats for the tool activity table.

        Success and failure metrics include only calls that reached a tool;
        pre-execution denials are reported separately. Uses a single LEFT JOIN
        to retrieve the last error per tool — no N+1 queries. Capped at
        `limit` rows (default 200) to prevent unbounded payloads when many
        distinct tool names are recorded.
        """
        sql = """
            SELECT t.tool_name,
                   t.total,
                   t.successes,
                   t.failures,
                   t.denied,
                   t.avg_ms,
                   t.last_used,
                   e.error AS last_error
            FROM (
                SELECT tool_name,
                       SUM(CASE WHEN executed = 1 THEN 1 ELSE 0 END) AS total,
                       SUM(CASE WHEN executed = 1 AND success = 1 THEN 1 ELSE 0 END) AS successes,
                       SUM(CASE WHEN executed = 1 AND success = 0 THEN 1 ELSE 0 END) AS failures,
                       SUM(CASE WHEN executed = 0 THEN 1 ELSE 0 END) AS denied,
                       AVG(CASE WHEN executed = 1 THEN duration_ms END) AS avg_ms,
                       MAX(timestamp) AS last_used
                FROM tool_history
                GROUP BY tool_name
                ORDER BY total DESC
                LIMIT ?
            ) t
            LEFT JOIN (
                SELECT tool_name, error,
                       ROW_NUMBER() OVER (
                           PARTITION BY tool_name ORDER BY timestamp DESC
                       ) AS rn
                FROM tool_history
                WHERE executed = 1 AND success = 0 AND error IS NOT NULL
            ) e ON t.tool_name = e.tool_name AND e.rn = 1
        """
        with self._locked():
            cursor = self._conn.execute(sql, (limit,))
            rows = cursor.fetchall()

        return [
            {
                "tool_name": r[0],
                "total_calls": r[1],
                "success_count": r[2],
                "failure_count": r[3],
                "denied_count": r[4],
                "success_rate": round(r[2] / r[1], 4) if r[1] > 0 else 0.0,
                "avg_duration_ms": round(r[5]) if r[5] is not None else None,
                "last_used": r[6],
                "last_error": r[7],
            }
            for r in rows
        ]

    def get_activity_timeline(self, days: int = 30) -> List[Dict]:
        """Daily activity counts for the activity chart."""
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat()

        with self._locked():
            # Conversation turns per day
            conv_rows = self._conn.execute(
                """
                SELECT SUBSTR(timestamp, 1, 10) as day, COUNT(*)
                FROM conversations
                WHERE timestamp >= ?
                GROUP BY day
                """,
                (cutoff,),
            ).fetchall()
            conv_map = {r[0]: r[1] for r in conv_rows}

            # Tool calls per day
            tool_rows = self._conn.execute(
                """
                SELECT SUBSTR(timestamp, 1, 10) as day, COUNT(*)
                FROM tool_history
                WHERE timestamp >= ? AND executed = 1
                GROUP BY day
                """,
                (cutoff,),
            ).fetchall()
            tool_map = {r[0]: r[1] for r in tool_rows}

            # Knowledge added per day
            knowledge_rows = self._conn.execute(
                """
                SELECT SUBSTR(created_at, 1, 10) as day, COUNT(*)
                FROM knowledge
                WHERE created_at >= ?
                GROUP BY day
                """,
                (cutoff,),
            ).fetchall()
            knowledge_map = {r[0]: r[1] for r in knowledge_rows}

            # Errors per day
            error_rows = self._conn.execute(
                """
                SELECT SUBSTR(timestamp, 1, 10) as day, COUNT(*)
                FROM tool_history
                WHERE timestamp >= ? AND executed = 1 AND success = 0
                GROUP BY day
                """,
                (cutoff,),
            ).fetchall()
            error_map = {r[0]: r[1] for r in error_rows}

        # Build timeline for each day in range
        all_days: set[str] = set()
        all_days.update(conv_map.keys())
        all_days.update(tool_map.keys())
        all_days.update(knowledge_map.keys())
        all_days.update(error_map.keys())

        # Also include days with no activity in the range
        now = datetime.now().astimezone()
        for i in range(days + 1):
            day_str = (now - timedelta(days=i)).strftime("%Y-%m-%d")
            all_days.add(day_str)

        timeline = []
        for day in sorted(all_days):
            if day < cutoff[:10]:
                continue
            timeline.append(
                {
                    "date": day,
                    "conversations": conv_map.get(day, 0),
                    "tool_calls": tool_map.get(day, 0),
                    "knowledge_added": knowledge_map.get(day, 0),
                    "errors": error_map.get(day, 0),
                }
            )

        return timeline

    def get_recent_errors(self, limit: int = 20) -> List[Dict]:
        """Recent tool errors for the error log view.

        Returns executed tool_history rows where success=0, newest first.
        """
        sql = """
            SELECT id, session_id, tool_name, args, result_summary,
                   success, error, duration_ms, timestamp
            FROM tool_history
            WHERE executed = 1 AND success = 0
            ORDER BY timestamp DESC
            LIMIT ?
        """
        with self._locked():
            cursor = self._conn.execute(sql, (limit,))
            return [self._row_to_tool_dict(r) for r in cursor.fetchall()]

    # ==================================================================
    # Housekeeping
    # ==================================================================

    def get_source_counts(self) -> Dict[str, int]:
        """Return knowledge entry counts grouped by source (tool, user, discovery, …)."""
        with self._locked():
            rows = self._conn.execute(
                "SELECT source, COUNT(*) FROM knowledge GROUP BY source"
            ).fetchall()
        return {row[0]: row[1] for row in rows}

    def delete_by_source(self, source: str) -> int:
        """Delete all knowledge entries with the given source. Returns deleted count.

        Atomically cleans up the FTS5 index and knowledge table in a single
        transaction — avoids the knowledge/FTS divergence that manual per-ID
        deletion without a wrapping transaction would risk.
        """
        with self._locked():
            try:
                # FTS cleanup: delete all FTS entries for matching knowledge rows
                self._conn.execute(
                    """
                    DELETE FROM knowledge_fts
                    WHERE rowid IN (SELECT rowid FROM knowledge WHERE source = ?)
                    """,
                    (source,),
                )
                deleted = self._conn.execute(
                    "DELETE FROM knowledge WHERE source = ?", (source,)
                ).rowcount
                self._conn.commit()
                return deleted
            except Exception:
                self._conn.rollback()
                raise

    def delete_by_category(self, category: str) -> int:
        """Delete all knowledge entries with the given category. Returns deleted count.

        Atomically cleans FTS5 index and knowledge table in one transaction.
        """
        with self._locked():
            try:
                self._conn.execute(
                    """
                    DELETE FROM knowledge_fts
                    WHERE rowid IN (SELECT rowid FROM knowledge WHERE category = ?)
                    """,
                    (category,),
                )
                deleted = self._conn.execute(
                    "DELETE FROM knowledge WHERE category = ?", (category,)
                ).rowcount
                self._conn.commit()
                return deleted
            except Exception:
                self._conn.rollback()
                raise

    def get_entities(self, limit: int = 100) -> List[Dict]:
        """List unique entities with knowledge counts and last_updated.

        Capped at `limit` rows (default 100) to prevent unbounded payloads.
        """
        with self._locked():
            cursor = self._conn.execute(
                """
                SELECT entity, COUNT(*) as count, MAX(updated_at) as last_updated
                FROM knowledge
                WHERE entity IS NOT NULL
                GROUP BY entity
                ORDER BY count DESC
                LIMIT ?
                """,
                (limit,),
            )
            return [
                {"entity": row[0], "count": row[1], "last_updated": row[2]}
                for row in cursor.fetchall()
            ]

    def get_contexts(self, limit: int = 100) -> List[Dict]:
        """List contexts with their knowledge counts.

        Capped at `limit` rows (default 100) to prevent unbounded payloads.
        """
        with self._locked():
            cursor = self._conn.execute(
                """
                SELECT context, COUNT(*) as count
                FROM knowledge
                GROUP BY context
                ORDER BY count DESC
                LIMIT ?
                """,
                (limit,),
            )
            return [{"context": row[0], "count": row[1]} for row in cursor.fetchall()]

    def get_tool_history(self, tool_name: str, limit: int = 50) -> List[Dict]:
        """Recent call history for a specific tool."""
        with self._locked():
            cursor = self._conn.execute(
                """
                SELECT tool_name, args, result_summary, success, executed, error, duration_ms, timestamp
                FROM tool_history
                WHERE tool_name = ?
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (tool_name, limit),
            )
            return [
                {
                    "tool_name": row[0],
                    "args": _safe_json_loads(row[1]),
                    "result_summary": row[2],
                    "success": bool(row[3]),
                    "executed": bool(row[4]),
                    "error": row[5],
                    "duration_ms": row[6],
                    "timestamp": row[7],
                }
                for row in cursor.fetchall()
            ]

    def get_sessions(self, limit: int = 20) -> List[Dict]:
        """List conversation sessions with turn counts and first message preview.

        Uses a single-pass query with a LEFT JOIN to the minimum user-turn ID
        per session, avoiding an N+1 correlated subquery.
        """
        with self._locked():
            cursor = self._conn.execute(
                """
                SELECT c.session_id,
                       COUNT(*) as turn_count,
                       MIN(c.timestamp) as started_at,
                       MAX(c.timestamp) as last_activity,
                       first_user.content as first_message
                FROM conversations c
                LEFT JOIN (
                    SELECT session_id, content
                    FROM conversations
                    WHERE id IN (
                        SELECT MIN(id) FROM conversations
                        WHERE role = 'user'
                        GROUP BY session_id
                    )
                ) first_user ON first_user.session_id = c.session_id
                GROUP BY c.session_id
                ORDER BY last_activity DESC
                LIMIT ?
                """,
                (limit,),
            )
            return [
                {
                    "session_id": row[0],
                    "turn_count": row[1],
                    "started_at": row[2],
                    "last_activity": row[3],
                    "first_message": (row[4] or "")[:100],
                }
                for row in cursor.fetchall()
            ]

    # ==================================================================
    # Procedures (v3 — procedural memory)
    # ==================================================================

    def _row_to_procedure_dict(self, row) -> Dict:
        """Convert a procedures row (``_PROCEDURE_COLS`` order) to a dict.

        Does NOT include the ``embedding`` BLOB — only callers that pass
        ``with_embedding=True`` to ``search_skills`` get it (via
        ``_row_to_procedure_dict_with_embedding``).
        """
        return {
            "id": row[0],
            "name": row[1],
            "when_to_use": row[2],
            "markdown_body": row[3],
            "tools_required": _safe_json_loads(row[4]),
            "tool_sequence": _safe_json_loads(row[5]),
            "success_count": row[6],
            "attempt_count": row[7],
            "provenance": _safe_json_loads(row[8]),
            "version": row[9],
            "enabled": bool(row[10]),
            "superseded_by": row[11],
            "created_at": row[12],
            "last_used_at": row[13],
        }

    def _row_to_procedure_dict_with_embedding(self, row) -> Dict:
        """Convert a 15-column procedures row (trailing embedding BLOB) to a dict."""
        d = self._row_to_procedure_dict(row)
        d["embedding"] = row[14]  # bytes or None
        return d

    def put_skill(
        self,
        name: str,
        when_to_use: str,
        markdown_body: str,
        tools_required: list | None = None,
        tool_sequence: list | None = None,
        success_count: int = 0,
        attempt_count: int = 0,
        provenance: dict | None = None,
        version: str = "1.0.0",
        enabled: bool = True,
        embedding: bytes | None = None,
        skill_id: str | None = None,
        *,
        goal_embeddings: Sequence[bytes] = (),
        erase_count: int | None = None,
    ) -> str | None:
        """Insert or update a procedure row (procedural memory).

        With ``skill_id`` None a new ``proc_<uuid>`` id is generated and a row
        is inserted (Mem0 ADD).  With ``skill_id`` referring to an existing row,
        that row is updated in place (Mem0 UPDATE).  A ``skill_id`` that does not
        match any row raises — callers update only ids they read back from
        ``search_skills`` and insert with ``skill_id=None``.  No row is ever
        deleted by this method; reconciliation only ADDs, UPDATEs, or supersedes.

        Args:
            name: kebab-case procedure name (→ SKILL.md frontmatter ``name``).
            when_to_use: trigger text; embedded for recall (→ ``description``).
            markdown_body: full procedure body, edge cases inline.
            tools_required: tool names the procedure uses (stored as JSON).
            tool_sequence: distilled ordered step pattern (stored as JSON).
            success_count: successful runs behind this procedure.
            attempt_count: total runs (success_count / attempt_count = rate).
            provenance: audit dict, e.g.
                ``{"source": "synthesized", "from_sessions": [...]}``.
            version: SemVer string; freshly synthesized procedures are "1.0.0".
            enabled: False disables recall without deleting the row.
            embedding: 768-float32 BLOB over ``when_to_use`` (its own vector index).
            skill_id: existing procedure id to update; None inserts a new row.
            goal_embeddings: Source request vectors from the same embedder.
                An unchanged trigger vector retains earlier requests. Replacing or
                clearing the trigger vector drops them.
            erase_count: :meth:`erase_count` when the work producing this
                procedure began; if all memory was erased since, nothing is
                written.

        Returns:
            The procedure id (existing on update, new ``proc_<uuid>`` on
            insert), or None when an erase since ``erase_count`` dropped it.

        Raises:
            ValueError: if ``name``, ``when_to_use``, or ``markdown_body`` is
                empty, or if ``skill_id`` is given but matches no existing row.
        """
        if not name or not name.strip():
            raise ValueError("MemoryStore.put_skill(): name must be non-empty")
        if not when_to_use or not when_to_use.strip():
            raise ValueError("MemoryStore.put_skill(): when_to_use must be non-empty")
        if not markdown_body or not markdown_body.strip():
            raise ValueError("MemoryStore.put_skill(): markdown_body must be non-empty")

        tools_json = json.dumps(tools_required) if tools_required is not None else None
        seq_json = json.dumps(tool_sequence) if tool_sequence is not None else None
        prov_json = json.dumps(provenance) if provenance is not None else None
        now = _now_iso()

        with self._locked():
            if self._erased_since_for_write_locked(erase_count):
                logger.info(
                    "[MemoryStore] procedure not stored: all memory was erased "
                    "after it began"
                )
                return None
            try:
                # existing_id is the str id only when skill_id was provided AND
                # matches a row — keeping it a narrowed str (not str | None) so
                # the UPDATE branch and the return value are provably typed.
                existing_id: str | None = None
                if skill_id is not None:
                    row = self._conn.execute(
                        "SELECT id FROM procedures WHERE id = ?", (skill_id,)
                    ).fetchone()
                    if row is None:
                        raise ValueError(
                            f"MemoryStore.put_skill(): skill_id {skill_id!r} not "
                            "found; pass skill_id=None to insert a new procedure"
                        )
                    existing_id = skill_id

                if existing_id is not None:
                    self._conn.execute(
                        """
                        UPDATE procedures SET
                            name = ?, when_to_use = ?, markdown_body = ?,
                            tools_required = ?, tool_sequence = ?,
                            success_count = ?, attempt_count = ?, provenance = ?,
                            version = ?, enabled = ?, embedding = ?
                        WHERE id = ?
                        """,
                        (
                            name,
                            when_to_use,
                            markdown_body,
                            tools_json,
                            seq_json,
                            int(success_count),
                            int(attempt_count),
                            prov_json,
                            version,
                            int(enabled),
                            embedding,
                            existing_id,
                        ),
                    )
                    result_id = existing_id
                    action = "updated"
                else:
                    # Reached only when skill_id is None (a provided-but-missing
                    # id raised above), so the id is always freshly generated.
                    result_id = f"proc_{uuid4().hex}"
                    self._conn.execute(
                        """
                        INSERT INTO procedures
                            (id, name, when_to_use, markdown_body, tools_required,
                             tool_sequence, success_count, attempt_count, provenance,
                             version, enabled, embedding, superseded_by, created_at,
                             last_used_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            result_id,
                            name,
                            when_to_use,
                            markdown_body,
                            tools_json,
                            seq_json,
                            int(success_count),
                            int(attempt_count),
                            prov_json,
                            version,
                            int(enabled),
                            embedding,
                            None,  # superseded_by
                            now,  # created_at
                            None,  # last_used_at
                        ),
                    )
                    action = "stored"
                if embedding and goal_embeddings:
                    self._conn.executemany(
                        "INSERT INTO procedure_goals (procedure_id, embedding) "
                        "VALUES (?, ?) ON CONFLICT DO NOTHING",
                        ((result_id, blob) for blob in goal_embeddings),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        logger.info("[MemoryStore] procedure %s id=%s name=%s", action, result_id, name)
        return result_id

    def search_skills(
        self,
        skill_id: str | None = None,
        name: str | None = None,
        enabled_only: bool = True,
        include_superseded: bool = False,
        with_embedding: bool = False,
        limit: int = 100,
    ) -> List[Dict]:
        """Query procedures by id / name / enabled flag.

        Args:
            skill_id: exact procedure id to fetch.  The ``enabled_only`` and
                ``include_superseded`` filters still apply, so an exact-id lookup
                of a disabled or superseded row returns nothing unless those
                flags are relaxed (pass ``enabled_only=False,
                include_superseded=True`` to fetch any row by id).
            name: exact procedure name to fetch.
            enabled_only: when True (default) exclude ``enabled = 0`` rows — the
                recall path passes this so a disabled procedure is never returned.
            include_superseded: when False (default) exclude superseded rows.
            with_embedding: when True include the ``embedding`` BLOB in each dict
                (used to build the procedures vector index); otherwise omit it.
            limit: maximum rows to return.

        Returns:
            A list of procedure dicts, newest-first.
        """
        cols = (
            self._PROCEDURE_COLS_WITH_EMBEDDING
            if with_embedding
            else self._PROCEDURE_COLS
        )
        conditions: list = []
        params: list = []
        if skill_id is not None:
            conditions.append("id = ?")
            params.append(skill_id)
        if name is not None:
            conditions.append("name = ?")
            params.append(name)
        if enabled_only:
            conditions.append("enabled = 1")
        if not include_superseded:
            conditions.append("superseded_by IS NULL")

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        params.append(limit)
        sql = f"""
            SELECT {cols} FROM procedures
            {where}
            ORDER BY created_at DESC
            LIMIT ?
        """
        with self._locked():
            rows = self._conn.execute(sql, tuple(params)).fetchall()

        if with_embedding:
            return [self._row_to_procedure_dict_with_embedding(r) for r in rows]
        return [self._row_to_procedure_dict(r) for r in rows]

    def iter_skills_with_embeddings(self, batch_size: int = 500) -> Iterator[Dict]:
        """Stream EVERY enabled, non-superseded procedure that has an embedding.

        Unbounded by design: the procedures vector index is built from this, so
        a cap would make the procedures past it unfindable by meaning.

        Raises:
            ValueError: if ``batch_size`` is less than 1.
        """
        for row in self._iter_rows_by_rowid(
            "procedures",
            self._PROCEDURE_COLS_WITH_EMBEDDING,
            ["enabled = 1", "superseded_by IS NULL", "embedding IS NOT NULL"],
            [],
            batch_size,
        ):
            yield self._row_to_procedure_dict_with_embedding(row)

    def iter_procedure_goals(self, batch_size: int = 500) -> Iterator[Dict]:
        """Stream distinct source vectors for active procedures in bounded batches."""
        if batch_size < 1:
            raise ValueError(f"batch_size must be >= 1, got {batch_size}")
        # A live cursor between batches would prevent an erasure from scrubbing the file.
        last = ("", b"")
        while True:
            with self._locked():
                rows = self._conn.execute(
                    "SELECT g.procedure_id, g.embedding FROM procedure_goals g "
                    "WHERE (g.procedure_id, g.embedding) > (?, ?) "
                    "AND EXISTS (SELECT 1 FROM procedures p WHERE p.id = g.procedure_id "
                    "AND p.enabled = 1 AND p.superseded_by IS NULL AND p.embedding <> g.embedding) "
                    "ORDER BY g.procedure_id, g.embedding LIMIT ?",
                    (*last, batch_size),
                ).fetchall()
            for procedure_id, blob in rows:
                yield {"id": procedure_id, "embedding": blob}
            if len(rows) < batch_size:
                return
            last = rows[-1]

    def supersede_skill(self, skill_id: str, superseded_by: str) -> bool:
        """Mark ``skill_id`` as superseded by ``superseded_by`` (Zep-style lineage).

        The superseded row is kept, never deleted; recall excludes it via the
        ``superseded_by IS NULL`` filter in ``search_skills``.

        Returns:
            True if a row was updated, False if ``skill_id`` was not found.
        """
        with self._locked():
            try:
                rowcount = self._conn.execute(
                    "UPDATE procedures SET superseded_by = ? WHERE id = ?",
                    (superseded_by, skill_id),
                ).rowcount
                # Move the lineage's request vectors once, coalescing repeats.
                self._conn.execute(
                    "UPDATE OR REPLACE procedure_goals SET procedure_id = ? "
                    "WHERE procedure_id = ? AND EXISTS "
                    "(SELECT 1 FROM procedures WHERE id = ? AND embedding IS NOT NULL)",
                    (superseded_by, skill_id, superseded_by),
                )
                self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    def record_skill_outcome(
        self,
        skill_ids: List[str],
        success: bool,
        *,
        erase_count: int | None = None,
    ) -> dict[str, SkillOutcomeRecord]:
        """Count one outcome on each procedure that was in context for it.

        Adds one to ``attempt_count``, and to ``success_count`` when *success*,
        on top of the counts the row was born with, and one to
        ``provenance.outcomes`` (and ``provenance.outcome_successes`` when
        *success*), the outcomes recorded since it was learned.  A row that
        counted outcomes before approvals were counted gets those outcomes
        recorded as ``provenance.unscored_outcomes`` on its first update.
        What makes an outcome is the caller's definition
        (``ProceduralMemoryMixin._record_procedure_outcome``).

        Args:
            skill_ids: procedures recalled into the turn; duplicates count once.
            success: whether the turn's outcome was a success.
            erase_count: :meth:`erase_count` when the turn began; if all memory
                was erased since, nothing is written.

        Returns:
            ``{skill_id: SkillOutcomeRecord}`` after the update, for the ids
            that still exist (one forgotten since recall is skipped).
        """
        ids = list(dict.fromkeys(skill_ids))
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._locked():
            if self._erased_since_for_write_locked(erase_count):
                logger.info(
                    "[MemoryStore] procedure outcome not stored: all memory was "
                    "erased after the turn began"
                )
                return {}
            try:
                self._conn.execute(
                    "UPDATE procedures SET attempt_count = attempt_count + 1, "
                    "success_count = success_count + ?, "
                    "provenance = json_set("
                    "CASE WHEN json_extract(provenance, '$.outcomes') IS NOT NULL "
                    "AND json_extract(provenance, '$.outcome_successes') IS NULL "
                    "THEN json_set(provenance, '$.unscored_outcomes', "
                    "json_extract(provenance, '$.outcomes')) "
                    "ELSE COALESCE(provenance, '{}') END, "
                    "'$.outcomes', "
                    "COALESCE(json_extract(provenance, '$.outcomes'), 0) + 1, "
                    "'$.outcome_successes', "
                    "COALESCE(json_extract(provenance, '$.outcome_successes'), 0) + ?) "
                    f"WHERE id IN ({placeholders})",
                    (int(bool(success)), int(bool(success)), *ids),
                )
                rows = self._conn.execute(
                    "SELECT id, success_count, attempt_count, "
                    "json_extract(provenance, '$.outcomes'), "
                    "json_extract(provenance, '$.outcome_successes'), "
                    "COALESCE(json_array_length(provenance, '$.from_sessions'), 0), "
                    "COALESCE(json_extract(provenance, '$.unscored_outcomes'), 0) "
                    f"FROM procedures WHERE id IN ({placeholders})",
                    ids,
                ).fetchall()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return {row[0]: SkillOutcomeRecord(*(int(v) for v in row[1:])) for row in rows}

    def disable_skill(self, skill_id: str) -> bool:
        """Stop recalling ``skill_id`` (``enabled = 0``); the row is kept.

        Returns:
            True if a row was updated, False if ``skill_id`` was not found.
        """
        with self._locked():
            try:
                rowcount = self._conn.execute(
                    "UPDATE procedures SET enabled = 0 WHERE id = ?", (skill_id,)
                ).rowcount
                self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    def touch_skills(self, skill_ids: List[str], when: str | None = None) -> int:
        """Stamp ``last_used_at`` on the given procedures (recall telemetry).

        Called when ``recall_skill`` surfaces procedures for a goal so
        ``gaia memory status`` can report when a skill was last reused.

        Args:
            skill_ids: procedure ids that were just recalled.
            when: ISO 8601 timestamp to record; defaults to now.

        Returns:
            Number of rows updated.
        """
        if not skill_ids:
            return 0
        stamp = when or _now_iso()
        placeholders = ",".join("?" for _ in skill_ids)
        with self._locked():
            try:
                rowcount = self._conn.execute(
                    f"UPDATE procedures SET last_used_at = ? WHERE id IN ({placeholders})",
                    (stamp, *skill_ids),
                ).rowcount
                self._conn.commit()
                return rowcount
            except Exception:
                self._conn.rollback()
                raise

    # ------------------------------------------------------------------
    # Skill deltas — the learned overlay on an authored skill (v4)
    # ------------------------------------------------------------------

    def put_delta(
        self,
        base_name: str,
        scope: str,
        kind: str,
        anchor_section: str,
        anchor_digest: str,
        payload: dict,
        provenance: dict,
        base_root: str | None = None,
        base_version: str | None = None,
        learn_tier: int = 3,
        status: str = "staged",
        delta_id: str | None = None,
    ) -> str:
        """Insert one learned delta and return its id.

        Insert-only, like ``put_skill``'s reconcile path: a revised lesson is a
        new row plus ``supersede_delta`` on the old one, so the history of what
        an agent believed stays inspectable.

        Deltas are written ``staged`` by default — stored, inert, and invisible
        to resolution until :meth:`approve_delta` records the user's consent.
        """
        if not base_name or not base_name.strip():
            raise ValueError("base_name is required")
        if not scope or not scope.strip():
            raise ValueError("scope is required")
        if not anchor_section or not anchor_section.strip():
            raise ValueError("anchor_section is required")

        payload_json = json.dumps(payload or {})
        provenance_json = json.dumps(provenance or {})
        result_id = delta_id or f"delta_{uuid4().hex}"
        now = _now_iso()

        with self._locked():
            try:
                self._conn.execute(
                    """
                    INSERT INTO skill_deltas (
                        id, base_name, base_root, base_version, scope, kind,
                        learn_tier, anchor_section, anchor_digest, payload,
                        provenance, status, success_count, attempt_count,
                        embedding, superseded_by, created_at, approved_at,
                        last_used_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0,
                              NULL, NULL, ?, NULL, NULL)
                    """,
                    (
                        result_id,
                        base_name,
                        base_root,
                        base_version,
                        scope,
                        kind,
                        int(learn_tier),
                        anchor_section,
                        anchor_digest,
                        payload_json,
                        provenance_json,
                        status,
                        now,
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        logger.info(
            "[MemoryStore] skill delta stored id=%s base=%s section=%s kind=%s",
            result_id,
            base_name,
            anchor_section,
            kind,
        )
        return result_id

    def search_deltas(
        self,
        base_name: str | None = None,
        scope: str | Sequence[str] | None = None,
        status: str | None = None,
        delta_id: str | None = None,
        include_superseded: bool = False,
        limit: int | None = 200,
    ) -> List[Dict]:
        """Return delta rows as dicts, oldest first.

        *scope* may name several scopes; rows from any of them come back in
        one chronological list.

        Chronological because resolution replays them in order: the last write
        to a section is the one that wins.

        ``include_superseded=False`` is the resolution view: a superseded row is
        retained forever but never applies.

        ``limit=None`` lifts the ceiling. Hitting the ceiling is logged rather
        than passed off as a complete result: the order is oldest-first, so
        truncation drops the *newest* deltas — the ones that win resolution.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if delta_id:
            clauses.append("id = ?")
            params.append(delta_id)
        if base_name:
            clauses.append("base_name = ?")
            params.append(base_name)
        if isinstance(scope, str):
            scope = [scope]
        if scope:
            clauses.append(f"scope IN ({', '.join('?' for _ in scope)})")
            params.extend(scope)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if not include_superseded:
            clauses.append("superseded_by IS NULL")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        # rowid, not the random id: writes in one clock tick share created_at.
        sql = (
            "SELECT id, base_name, base_root, base_version, scope, kind, "
            "learn_tier, anchor_section, anchor_digest, payload, provenance, "
            "status, success_count, attempt_count, superseded_by, created_at, "
            "approved_at, last_used_at FROM skill_deltas "
            f"{where} ORDER BY created_at ASC, rowid ASC"
        )
        if limit is not None:
            # Fetch one extra so "exactly at the ceiling" and "truncated" are
            # distinguishable — otherwise the warning cries wolf on every
            # result that happens to land on the limit.
            sql += " LIMIT ?"
            params.append(limit + 1)

        with self._locked():
            rows = self._conn.execute(sql, params).fetchall()
        if limit is not None and len(rows) > limit:
            rows = rows[:limit]
            logger.warning(
                "[MemoryStore] search_deltas hit its %d-row ceiling for "
                "base_name=%r scope=%r status=%r — newer deltas are missing "
                "from this result. Pass limit=None for the full set.",
                limit,
                base_name,
                scope,
                status,
            )
        return [self._row_to_delta_dict(row) for row in rows]

    @staticmethod
    def _row_to_delta_dict(row) -> Dict:
        """Map a ``skill_deltas`` row to a dict, JSON columns decoded."""
        return {
            "id": row[0],
            "base_name": row[1],
            "base_root": row[2],
            "base_version": row[3],
            "scope": row[4],
            "kind": row[5],
            "learn_tier": row[6],
            "anchor_section": row[7],
            "anchor_digest": row[8],
            "payload": json.loads(row[9]) if row[9] else {},
            "provenance": json.loads(row[10]) if row[10] else {},
            "status": row[11],
            "success_count": row[12],
            "attempt_count": row[13],
            "superseded_by": row[14],
            "created_at": row[15],
            "approved_at": row[16],
            "last_used_at": row[17],
        }

    def approve_delta(self, delta_id: str, when: str | None = None) -> bool:
        """Record the user's consent: ``staged`` -> ``active``.

        The consent gate. Until this runs, nothing the delta contains has ever
        reached the model.
        """
        stamp = when or _now_iso()
        with self._locked():
            try:
                # superseded_by IS NULL: a retired row can never resolve, so
                # activating one would report consent for a change that is
                # structurally incapable of applying.
                rowcount = self._conn.execute(
                    "UPDATE skill_deltas SET status = 'active', approved_at = ? "
                    "WHERE id = ? AND status = 'staged' "
                    "AND superseded_by IS NULL",
                    (stamp, delta_id),
                ).rowcount
                self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    def supersede_delta(self, delta_id: str, superseded_by: str) -> bool:
        """Retire *delta_id* in favour of *superseded_by*. The row is kept.

        This is what keeps repeated learning flat: a revised correction to the
        same section retires the previous one instead of stacking with it.

        Already-retired rows are left alone and return ``False``: overwriting an
        existing ``superseded_by`` would rewrite the lineage the audit trail is
        for.
        """
        with self._locked():
            try:
                rowcount = self._conn.execute(
                    "UPDATE skill_deltas SET superseded_by = ? "
                    "WHERE id = ? AND superseded_by IS NULL",
                    (superseded_by, delta_id),
                ).rowcount
                self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    def archive_delta(
        self,
        delta_id: str,
        base_name: str | None = None,
        scope: str | None = None,
    ) -> bool:
        """Retire a delta without a replacement (``gaia skill deltas --revert``).

        Archive, never delete — the row stays inspectable. User-initiated
        *erasure* is a separate path and genuinely deletes; this is not it.

        Pass *base_name* / *scope* to bind the id to the object the user named,
        so an id belonging to another skill cannot be archived under it. Returns
        ``False`` when nothing changed — an already-archived row included, so no
        caller can print a receipt for a retirement that had already happened.

        A superseded row is refused for the same reason: it already cannot
        apply, and archiving it would only move it out of the views that list
        it — so the receipt would point at nothing.
        """
        clauses = ["id = ?", "status != 'archived'", "superseded_by IS NULL"]
        params: List[Any] = [delta_id]
        if base_name:
            clauses.append("base_name = ?")
            params.append(base_name)
        if scope:
            clauses.append("scope = ?")
            params.append(scope)
        with self._locked():
            try:
                rowcount = self._conn.execute(
                    "UPDATE skill_deltas SET status = 'archived' "
                    f"WHERE {' AND '.join(clauses)}",
                    params,
                ).rowcount
                self._conn.commit()
                return rowcount > 0
            except Exception:
                self._conn.rollback()
                raise

    @staticmethod
    def _learned_delta_filter(
        agent: str | None, skill: str | None
    ) -> tuple[str, List[Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if agent:
            clauses.append("scope = ?")
            params.append(agent)
        if skill:
            clauses.append("base_name = ?")
            params.append(skill)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def _scrub_deleted_pages_locked(self, previous_secure_delete: int) -> None:
        """Vacuum and truncate the WAL so deleted rows cannot be read from disk."""
        try:
            self._conn.execute("VACUUM")
            busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        except sqlite3.OperationalError as e:
            raise MemoryScrubError(
                f"Memory at {self._db_path} was erased, but the deleted text "
                f"could not be scrubbed from the file ({e}). Close other GAIA "
                "windows and erase again."
            ) from e
        finally:
            self._conn.execute(f"PRAGMA secure_delete={previous_secure_delete}")
        if busy:
            raise MemoryScrubError(
                f"Memory at {self._db_path} was erased, but another connection "
                "kept its write-ahead log from being cleared, so deleted text "
                "may remain there. Close other GAIA windows and erase again."
            )

    def count_learned(
        self,
        *,
        agent: str | None = None,
        skill: str | None = None,
    ) -> Dict[str, int]:
        """Count learned ``skill_deltas`` and ``procedures`` matching the filters."""
        delta_where, delta_params = self._learned_delta_filter(agent, skill)
        with self._locked():
            delta_count = self._conn.execute(
                f"SELECT COUNT(*) FROM skill_deltas {delta_where}",
                delta_params,
            ).fetchone()[0]
            proc_count = 0
            if not agent:
                if skill:
                    proc_count = self._conn.execute(
                        "SELECT COUNT(*) FROM procedures WHERE name = ?",
                        (skill,),
                    ).fetchone()[0]
                else:
                    proc_count = self._conn.execute(
                        "SELECT COUNT(*) FROM procedures"
                    ).fetchone()[0]
            return {
                "skill_deltas": int(delta_count or 0),
                "procedures": int(proc_count or 0),
            }

    def forget_learned(
        self,
        *,
        agent: str | None = None,
        skill: str | None = None,
    ) -> Dict[str, int]:
        """Hard-delete learned rows and their embeddings for user-initiated erasure.

        Unlike ``archive_delta`` or ``supersede_delta`` (learning retirement,
        which archives rows for lineage and keeps content on disk), this
        permanently deletes matching ``skill_deltas`` rows (and ``procedures``
        rows when *agent* is omitted) along with their stored embedding blobs,
        then vacuums and truncates the WAL so deleted text cannot be read back.
        """
        delta_where, delta_params = self._learned_delta_filter(agent, skill)

        with self._locked():
            secure_delete = self._conn.execute("PRAGMA secure_delete").fetchone()[0]
            self._conn.execute("PRAGMA secure_delete=ON")
            try:
                if delta_where:
                    self._conn.execute(
                        "UPDATE skill_deltas SET superseded_by = NULL "
                        f"WHERE superseded_by IN (SELECT id FROM skill_deltas {delta_where})",
                        delta_params,
                    )
                deleted_deltas = self._conn.execute(
                    f"DELETE FROM skill_deltas {delta_where}",
                    delta_params,
                ).rowcount

                deleted_procs = 0
                if not agent:
                    if skill:
                        # Leave predecessors' superseded_by dangling: they are matched
                        # by meaning, can carry another name, and must stay retired.
                        deleted_procs = self._conn.execute(
                            "DELETE FROM procedures WHERE name = ?",
                            (skill,),
                        ).rowcount
                    else:
                        deleted_procs = self._conn.execute(
                            "DELETE FROM procedures"
                        ).rowcount

                self._conn.commit()
            except Exception:
                self._conn.rollback()
                self._conn.execute(f"PRAGMA secure_delete={secure_delete}")
                raise
            self._scrub_deleted_pages_locked(secure_delete)
            return {
                "skill_deltas": int(deleted_deltas or 0),
                "procedures": int(deleted_procs or 0),
            }

    def touch_deltas(self, delta_ids: List[str], when: str | None = None) -> int:
        """Stamp ``last_used_at`` on deltas that applied this session."""
        if not delta_ids:
            return 0
        stamp = when or _now_iso()
        placeholders = ",".join("?" for _ in delta_ids)
        with self._locked():
            try:
                rowcount = self._conn.execute(
                    f"UPDATE skill_deltas SET last_used_at = ? WHERE id IN ({placeholders})",
                    (stamp, *delta_ids),
                ).rowcount
                self._conn.commit()
                return rowcount
            except Exception:
                self._conn.rollback()
                raise

    def iter_sessions(self, since: str | None = None, min_steps: int = 3) -> List[Dict]:
        """Return per-session successful tool spans + the session goal (DETECT).

        Walks ``tool_history`` grouped by ``session_id`` and returns, for each
        session whose successful tool calls number at least ``min_steps``, the
        ordered successful tool sequence together with the goal — derived with
        plain SQL as the first ``role='user'`` turn of that session
        (``tool_history`` has no goal column).  This is the DETECT primitive for
        skill synthesis: it runs no LLM and issues a single query (the heavy
        per-session eligibility filter runs in SQL, not as N per-session reads).

        Args:
            since: ISO 8601 watermark; only tool calls strictly newer are
                considered.  None scans all history.
            min_steps: minimum successful tool calls for a session to qualify.

        Returns:
            A list of dicts, oldest session first, each shaped
            ``{session_id, goal, tools, tool_sequence, success_count,
            attempt_count, declined_count, started_at, last_at}``.  ``goal`` is
            None when the session has no user turn.  ``declined_count`` counts
            the calls in the window denied before they ran (a declined or
            unanswered prompt, a refused folder or file access, or an effect
            declined earlier in the request); they are in neither count.
        """
        sql = """
            WITH eligible AS (
                SELECT session_id
                FROM tool_history
                WHERE (:since IS NULL OR timestamp > :since)
                  AND executed = 1
                GROUP BY session_id
                HAVING SUM(success) >= :min_steps
            ),
            declined AS (
                SELECT session_id, COUNT(*) AS n
                FROM tool_history
                WHERE (:since IS NULL OR timestamp > :since)
                  AND executed = 0
                  AND (result_summary LIKE '%"status": "denied%'
                       OR result_summary LIKE '%''status'': ''denied''%'
                       -- A refused folder or file access prompt.
                       OR error LIKE 'Access denied: %'
                       OR result_summary LIKE '%Access denied: %')
                GROUP BY session_id
            )
            SELECT th.session_id, th.tool_name, th.args, th.success, th.timestamp,
                   g.content AS goal, COALESCE(d.n, 0) AS declined
            FROM tool_history th
            JOIN eligible e ON e.session_id = th.session_id
            LEFT JOIN declined d ON d.session_id = th.session_id
            LEFT JOIN (
                SELECT session_id, content
                FROM conversations
                WHERE id IN (
                    SELECT MIN(id) FROM conversations
                    WHERE role = 'user'
                    GROUP BY session_id
                )
            ) g ON g.session_id = th.session_id
            WHERE (:since IS NULL OR th.timestamp > :since)
              AND th.executed = 1
            ORDER BY th.session_id, th.id
        """
        params = {"since": since, "min_steps": min_steps}
        with self._locked():
            rows = self._conn.execute(sql, params).fetchall()

        # Group the ordered rows into per-session spans.  The eligible CTE has
        # already pre-filtered to sessions with >= min_steps successes, so this
        # pass is cheap (no further DB reads).
        sessions: Dict[str, Dict] = {}
        order: List[str] = []
        for session_id, tool_name, args, success, timestamp, goal, declined in rows:
            sess = sessions.get(session_id)
            if sess is None:
                sess = {
                    "session_id": session_id,
                    "goal": goal,
                    "tools": [],
                    "tool_sequence": [],
                    "success_count": 0,
                    "attempt_count": 0,
                    "declined_count": int(declined),
                    "started_at": timestamp,
                    "last_at": timestamp,
                }
                sessions[session_id] = sess
                order.append(session_id)
            sess["attempt_count"] += 1
            sess["last_at"] = timestamp
            if success:
                sess["success_count"] += 1
                sess["tools"].append(tool_name)
                sess["tool_sequence"].append(
                    {"tool": tool_name, "args": _safe_json_loads(args)}
                )

        # The CTE guarantees the floor, but keep it explicit so callers can rely
        # on every returned session having >= min_steps successful steps.
        return [
            sessions[sid]
            for sid in order
            if sessions[sid]["success_count"] >= min_steps
        ]

    # ------------------------------------------------------------------
    # Synthesis progress — what the distiller has already consumed
    # ------------------------------------------------------------------

    #: ``meta`` key holding the newest tool-history timestamp synthesis consumed.
    _SYNTHESIS_WATERMARK_META_KEY = "skill_synthesis_watermark"

    #: The outcomes ``mark_sessions_synthesized`` accepts.
    SYNTHESIS_OUTCOMES = ("distilled", "unusable")

    #: SQLite caps bound parameters per statement; chunk id lists below it.
    _MARK_QUERY_CHUNK = 400

    def get_synthesis_watermark(self) -> Optional[str]:
        """Return the newest tool-history timestamp skill synthesis consumed.

        ``None`` on a store that has never completed a pass — including one
        written by a build without this column, which reads as "nothing
        consumed yet" and gets its history distilled once.  Callers pass the
        value straight to :meth:`iter_sessions` as ``since``.
        """
        with self._locked():
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = ?",
                (self._SYNTHESIS_WATERMARK_META_KEY,),
            ).fetchone()
        return row[0] if row else None

    def set_synthesis_watermark(self, watermark: str) -> None:
        """Record the newest tool-history timestamp skill synthesis consumed.

        Args:
            watermark: ISO 8601 timestamp of the last fully consumed session.

        Raises:
            ValueError: ``watermark`` is empty — an empty marker would silently
                re-distil the whole history on the next pass.
        """
        if not watermark or not str(watermark).strip():
            raise ValueError(
                "MemoryStore.set_synthesis_watermark(): watermark is empty. "
                "Pass the ISO timestamp of the last consumed session, or leave "
                "the existing watermark in place."
            )
        with self._locked():
            try:
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (self._SYNTHESIS_WATERMARK_META_KEY, str(watermark)),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def mark_sessions_synthesized(
        self,
        session_ids: List[str],
        outcome: str,
        goal: str | None = None,
        detail: str | None = None,
        *,
        erase_count: int | None = None,
    ) -> int:
        """Record that synthesis already handed these sessions to the distiller.

        Marked sessions are excluded from the next pass's DETECT window, so a
        cluster is distilled once — including a cluster the distiller could not
        turn into a procedure, which would otherwise be retried on every
        session start forever.  ``reset_synthesis_progress`` clears the marks
        for a deliberate retry.

        Args:
            session_ids: Sessions the pass consumed.
            outcome: ``"distilled"`` (a procedure was produced) or
                ``"unusable"`` (SKIP / unparseable / truncated output).
            goal: The cluster goal, kept for the log trail.
            detail: Why, for the ``unusable`` case.
            erase_count: :meth:`erase_count` when the pass began; if all memory
                was erased since, nothing is written (``goal`` is the user's
                own first message).

        Returns:
            Number of sessions marked (0 when an erase dropped the write).

        Raises:
            ValueError: ``outcome`` is not one of ``SYNTHESIS_OUTCOMES`` —
                an unknown outcome would make the skip trail unreadable.
        """
        if outcome not in self.SYNTHESIS_OUTCOMES:
            raise ValueError(
                f"MemoryStore.mark_sessions_synthesized(): outcome={outcome!r} "
                f"is not one of {list(self.SYNTHESIS_OUTCOMES)}."
            )
        ids = [sid for sid in (session_ids or []) if sid]
        if not ids:
            return 0
        now = _now_iso()
        rows = [(sid, outcome, goal, detail, now) for sid in ids]
        with self._locked():
            if self._erased_since_for_write_locked(erase_count):
                logger.info(
                    "[MemoryStore] synthesis marks not stored: all memory was "
                    "erased after the pass began"
                )
                return 0
            try:
                self._conn.executemany(
                    "INSERT INTO synthesis_marks "
                    "(session_id, outcome, goal, detail, marked_at) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(session_id) DO UPDATE SET "
                    "outcome = excluded.outcome, goal = excluded.goal, "
                    "detail = excluded.detail, marked_at = excluded.marked_at",
                    rows,
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return len(ids)

    def get_synthesis_marks(
        self, session_ids: List[str] | None = None
    ) -> Dict[str, Dict]:
        """Return the synthesis marks, keyed by session id.

        Args:
            session_ids: Restrict to these sessions; None returns every mark.

        Returns:
            ``{session_id: {outcome, goal, detail, marked_at}}``.
        """
        marks: Dict[str, Dict] = {}

        def _collect(sql: str, params: tuple) -> None:
            with self._locked():
                rows = self._conn.execute(sql, params).fetchall()
            for session_id, outcome, goal, detail, marked_at in rows:
                marks[session_id] = {
                    "outcome": outcome,
                    "goal": goal,
                    "detail": detail,
                    "marked_at": marked_at,
                }

        cols = "session_id, outcome, goal, detail, marked_at"
        if session_ids is None:
            _collect(f"SELECT {cols} FROM synthesis_marks", ())
            return marks

        ids = [sid for sid in session_ids if sid]
        for start in range(0, len(ids), self._MARK_QUERY_CHUNK):
            chunk = ids[start : start + self._MARK_QUERY_CHUNK]
            placeholders = ",".join("?" for _ in chunk)
            _collect(
                f"SELECT {cols} FROM synthesis_marks "
                f"WHERE session_id IN ({placeholders})",
                tuple(chunk),
            )
        return marks

    def reset_synthesis_progress(self) -> Dict:
        """Forget what synthesis has consumed, so the next pass re-reads it all.

        The deliberate-retry lever behind ``_synthesize_skills(force=True)``:
        drops every mark and the watermark, which is what a user wants after
        fixing the model or the thresholds that made a cluster undistillable.

        Returns:
            ``{"marks_cleared": int, "watermark_cleared": bool}``.
        """
        with self._locked():
            try:
                cursor = self._conn.execute("DELETE FROM synthesis_marks")
                marks_cleared = cursor.rowcount or 0
                cursor = self._conn.execute(
                    "DELETE FROM meta WHERE key = ?",
                    (self._SYNTHESIS_WATERMARK_META_KEY,),
                )
                watermark_cleared = bool(cursor.rowcount)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info(
            "[MemoryStore] synthesis progress reset: %d mark(s) cleared, "
            "watermark cleared=%s",
            marks_cleared,
            watermark_cleared,
        )
        return {"marks_cleared": marks_cleared, "watermark_cleared": watermark_cleared}

    def apply_confidence_decay(
        self, days_threshold: int = 30, decay_factor: float = 0.9
    ) -> int:
        """Decay confidence for items not used in N days.

        Returns the number of items decayed.
        """
        cutoff = (
            datetime.now().astimezone() - timedelta(days=days_threshold)
        ).isoformat()
        now = _now_iso()

        with self._locked():
            try:
                cursor = self._conn.execute(
                    """
                    UPDATE knowledge SET
                        confidence = confidence * ?,
                        decayed_at = ?
                    WHERE last_used IS NOT NULL AND last_used < ?
                          AND updated_at < ?
                          AND (decayed_at IS NULL OR decayed_at < ?)
                          AND superseded_by IS NULL
                    """,
                    (decay_factor, now, cutoff, cutoff, cutoff),
                )
                rowcount = cursor.rowcount
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

        logger.info(
            "[MemoryStore] confidence decay: %d items decayed (threshold=%d days, factor=%.2f)",
            rowcount,
            days_threshold,
            decay_factor,
        )
        return rowcount

    def prune(self, days: int = 90, keep_unconsolidated: bool = True) -> Dict:
        """Prune old tool_history and conversation entries.

        Args:
            days: Retention window. Rows older than this are eligible.
            keep_unconsolidated: Keep old turns that a session is still queued
                to distil — i.e. the session is long enough to consolidate
                (``CONSOLIDATION_MIN_TURNS``) and has turns with
                ``consolidated_at IS NULL``. Deleting those loses the
                conversation before anything was learned from it. Sessions too
                short to ever be consolidated are pruned normally. All turns
                older than twice ``days`` are deleted even if consolidation
                never succeeds. Pass False only for an explicit purge.

        Returns counts of deleted rows, plus ``conversations_retained`` — old
        turns kept because their session is still awaiting consolidation.
        """
        now = datetime.now().astimezone()
        cutoff = (now - timedelta(days=days)).isoformat()
        absolute_cutoff = (now - timedelta(days=2 * days)).isoformat()

        # Sessions still queued for consolidation. The whole session is held:
        # deleting only its consolidated turns could drop it below the min-turn
        # threshold and strand the rest undistilled.
        _pending_sessions_sql = """
            SELECT session_id FROM conversations
            GROUP BY session_id
            HAVING COUNT(*) >= ?
               AND SUM(CASE WHEN consolidated_at IS NULL THEN 1 ELSE 0 END) > 0
        """

        with self._locked():
            try:
                # Prune tool_history
                tool_deleted = self._conn.execute(
                    "DELETE FROM tool_history WHERE timestamp < ?", (cutoff,)
                ).rowcount

                # Prune conversations (delete FTS entries via trigger)
                conv_retained = 0
                if keep_unconsolidated:
                    conv_retained = self._conn.execute(
                        f"""
                        SELECT COUNT(*) FROM conversations
                        WHERE timestamp < ? AND timestamp >= ?
                          AND session_id IN ({_pending_sessions_sql})
                        """,
                        (cutoff, absolute_cutoff, CONSOLIDATION_MIN_TURNS),
                    ).fetchone()[0]
                    conv_deleted = self._conn.execute(
                        f"""
                        DELETE FROM conversations
                        WHERE timestamp < ?
                          AND (timestamp < ?
                               OR session_id NOT IN ({_pending_sessions_sql}))
                        """,
                        (cutoff, absolute_cutoff, CONSOLIDATION_MIN_TURNS),
                    ).rowcount
                else:
                    conv_deleted = self._conn.execute(
                        "DELETE FROM conversations WHERE timestamp < ?", (cutoff,)
                    ).rowcount

                # Prune low-confidence knowledge
                knowledge_deleted = self._conn.execute(
                    """
                    DELETE FROM knowledge
                    WHERE confidence < ? AND last_used IS NOT NULL AND last_used < ?
                    """,
                    (LOW_CONFIDENCE_PRUNE_THRESHOLD, cutoff),
                ).rowcount

                # Clean up FTS for pruned knowledge
                # Re-sync by rebuilding if any knowledge was pruned
                if knowledge_deleted > 0:
                    self._rebuild_knowledge_fts_locked()

                self._conn.commit()

                # WAL checkpoint inside the lock so it doesn't race with
                # concurrent writes on self._conn. TRUNCATE mode may fail
                # with SQLITE_BUSY if a reader holds a snapshot — best-effort.
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.OperationalError as e:
                    logger.debug("[MemoryStore] prune: WAL checkpoint skipped: %s", e)
            except Exception:
                # Roll back the whole prune transaction so that a failure in
                # _rebuild_knowledge_fts_locked() (e.g. disk full) does not
                # leave an uncommitted DELETE that the next unrelated commit()
                # could pick up — which would wipe the FTS index.
                self._conn.rollback()
                raise

        logger.info(
            "[MemoryStore] prune: tool_history=%d conversations=%d knowledge=%d",
            tool_deleted,
            conv_deleted,
            knowledge_deleted,
        )
        if conv_retained:
            # Loud, not silent: a growing number here means consolidation is
            # not keeping up (LLM unreachable, or more backlog than the
            # per-startup budget), and the turns are being kept instead of
            # distilled.
            logger.warning(
                "[MemoryStore] prune: kept %d conversation turn(s) older than "
                "%d days because their session has not been consolidated yet; "
                "they are retained rather than lost undistilled",
                conv_retained,
                days,
            )
        return {
            "tool_history_deleted": tool_deleted,
            "conversations_deleted": conv_deleted,
            "knowledge_deleted": knowledge_deleted,
            "conversations_retained": conv_retained,
        }

    def rebuild_fts(self) -> None:
        """Rebuild all FTS5 indexes from source tables.

        Call from dashboard if search results seem wrong.

        Atomic: if the rebuild fails (e.g. disk full), rolls back so the
        pending DELETE is not committed by the next unrelated operation.
        """
        with self._locked():
            try:
                self._rebuild_knowledge_fts_locked()
                self._rebuild_conversations_fts_locked()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info("[MemoryStore] FTS5 indexes rebuilt")

    _ERASE_COUNT_KEY = "erase_count"

    def erase_count(self) -> int:
        """How many times all of memory has been erased.

        Work that started before an erase holds the count it saw and drops its
        writes once the count moves. A counter, not a time, so a clock set
        ahead or back cannot drop or let through every later write.
        """
        with self._locked():
            return self._erase_count_locked()

    def _erase_count_locked(self) -> int:
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key = ?", (self._ERASE_COUNT_KEY,)
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def _erased_since_for_write_locked(self, erase_count: Optional[int]) -> bool:
        """Check *erase_count* under SQLite's write lock, ahead of a write.

        The process lock alone misses an erase still uncommitted on another
        connection. ``BEGIN IMMEDIATE`` waits for it, so the count read here is
        final until this write commits. On True the transaction it began is
        rolled back.
        """
        if erase_count is None:
            return False
        began = not self._conn.in_transaction
        if began:
            self._conn.execute("BEGIN IMMEDIATE")
        try:
            erased = self._erase_count_locked() != erase_count
        except Exception:
            if began:
                self._conn.rollback()
            raise
        if erased and began:
            self._conn.rollback()
        return erased

    def erased_since(self, erase_count: Optional[int]) -> bool:
        """Whether memory was erased after *erase_count* was read (None: no)."""
        if erase_count is None:
            return False
        with self._locked():
            return self._erase_count_locked() != erase_count

    def clear_all(self, *, expected_count: int | None = None) -> Dict:
        """Permanently delete all knowledge, tool history, and conversation data.

        Wipes every knowledge entry, tool call log, and conversation turn
        from the database.  FTS5 indexes are reset to empty in the same
        transaction so search stays consistent, then the file is vacuumed and
        its WAL truncated so the deleted text can't be read back from disk.

        Args:
            expected_count: Optional total of all knowledge entries the user
                confirmed, including entries hidden by filters.

        Raises:
            MemoryCountChanged: the total changed and nothing was deleted.
            MemoryScrubError: the rows were deleted but another connection kept
                the file from being scrubbed.

        Returns:
            Dict with counts of deleted rows per table:
            ``{knowledge: int, tool_history: int, conversations: int}``
        """
        with self._locked():
            # Deleted rows otherwise stay readable in free pages, the WAL and
            # the FTS index segments of the database file.
            secure_delete = self._conn.execute("PRAGMA secure_delete").fetchone()[0]
            self._conn.execute("PRAGMA secure_delete=ON")
            try:
                if expected_count is not None:
                    # Reserve the write before counting so another chat cannot
                    # insert a memory between the comparison and the delete.
                    self._conn.execute("BEGIN IMMEDIATE")
                    current_count = self._conn.execute(
                        "SELECT COUNT(*) FROM knowledge"
                    ).fetchone()[0]
                    if current_count != expected_count:
                        raise MemoryCountChanged(current_count)

                knowledge_deleted = self._conn.execute("DELETE FROM knowledge").rowcount
                self._rebuild_knowledge_fts_locked()
                tool_deleted = self._conn.execute("DELETE FROM tool_history").rowcount
                conv_deleted = self._conn.execute("DELETE FROM conversations").rowcount
                self._rebuild_conversations_fts_locked()
                # A plain FTS5 delete only tombstones; merging drops the old tokens.
                for fts in ("knowledge_fts", "conversations_fts"):
                    self._conn.execute(f"INSERT INTO {fts}({fts}) VALUES('optimize')")
                # No conversation is left to relearn from.
                self._conn.execute("DELETE FROM forgotten")
                # A suggestion nobody approved is still the user's own words.
                self._conn.execute("DELETE FROM skill_deltas WHERE status = 'staged'")
                # Session goals are the user's own first message; the marks
                # stay so learned procedures are not distilled again.
                self._conn.execute(
                    "UPDATE synthesis_marks SET goal = NULL, detail = NULL"
                )
                # Also erase the vectors derived from those messages. Learned
                # procedures remain searchable by their descriptions.
                self._conn.execute("DELETE FROM procedure_goals")
                # Work begun before this must not refill memory.
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (self._ERASE_COUNT_KEY, str(self._erase_count_locked() + 1)),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                self._conn.execute(f"PRAGMA secure_delete={secure_delete}")
                raise
            self._scrub_deleted_pages_locked(secure_delete)
        logger.info(
            "[MemoryStore] cleared all: knowledge=%d tool_history=%d conversations=%d",
            knowledge_deleted,
            tool_deleted,
            conv_deleted,
        )
        return {
            "knowledge": knowledge_deleted,
            "tool_history": tool_deleted,
            "conversations": conv_deleted,
        }

    def clear_knowledge(self) -> Dict:
        """Delete all knowledge rows and rebuild the knowledge FTS index.

        Leaves tool_history and conversations untouched.  Used by eval to
        reset structural state between scenarios while keeping conversation
        history (or vice versa) for cross-session tests.
        """
        with self._locked():
            try:
                deleted = self._conn.execute("DELETE FROM knowledge").rowcount
                self._rebuild_knowledge_fts_locked()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info("[MemoryStore] cleared knowledge: %d rows", deleted)
        return {"knowledge": deleted}

    def clear_conversations(self) -> Dict:
        """Delete all conversation turns and rebuild the conversations FTS index.

        Leaves knowledge and tool_history untouched.
        """
        with self._locked():
            try:
                deleted = self._conn.execute("DELETE FROM conversations").rowcount
                self._rebuild_conversations_fts_locked()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info("[MemoryStore] cleared conversations: %d rows", deleted)
        return {"conversations": deleted}

    def delete_session(self, session_id: str) -> Dict:
        """Delete *session_id*'s conversation turns and tool calls.

        Both hold the chat's own words: tool args and result summaries can
        quote files, searches and pages. What was learned from the session
        (knowledge, procedures) is kept. The FTS index follows through the
        delete trigger. The id is recorded as deleted, so a turn still
        finishing under it files nothing. Returns the deleted row counts.
        """
        with self._locked():
            try:
                self._conn.execute(
                    "INSERT OR IGNORE INTO deleted_sessions (session_id, deleted_at) "
                    "VALUES (?, ?)",
                    (session_id, _now_iso()),
                )
                conv_deleted = self._conn.execute(
                    "DELETE FROM conversations WHERE session_id = ?", (session_id,)
                ).rowcount
                tool_deleted = self._conn.execute(
                    "DELETE FROM tool_history WHERE session_id = ?", (session_id,)
                ).rowcount
                # A suggestion from this chat that nobody approved quotes it.
                self._conn.execute(
                    "DELETE FROM skill_deltas WHERE status = 'staged' AND "
                    "CASE WHEN json_valid(provenance) "
                    "THEN json_extract(provenance, '$.session') END = ?",
                    (session_id,),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if busy:
            logger.warning(
                "[MemoryStore] the deleted chat %s may stay in %s-wal until the "
                "next checkpoint: another connection kept the log from being cleared.",
                session_id,
                self._db_path,
            )
        logger.info(
            "[MemoryStore] deleted session %s: %d conversation turns, %d tool calls",
            session_id,
            conv_deleted,
            tool_deleted,
        )
        return {"conversations": conv_deleted, "tool_history": tool_deleted}

    def delete_turns(
        self, session_id: str, turns: List[Tuple[str, List[str], datetime]]
    ) -> int:
        """Delete the stored turns matching messages deleted from a chat.

        Each of *turns* is ``(role, texts, ended_at)``, *ended_at* being when
        that message's turn finished, which is when memory stored it. A turn
        matches only when stored within ``TURN_MATCH_WINDOW_S`` of it and its
        content is one of *texts* (cut to the stored length), or for an answer
        starts with one, since an answer may carry an appended note; of the
        matches the closest in time goes. A message whose turn was never
        stored (a private or memory-off turn) matches nothing, so an earlier
        "yes" is never taken in its place. Returns how many were deleted.
        """
        with self._locked():
            rows = self._conn.execute(
                "SELECT id, role, content, timestamp FROM conversations "
                "WHERE session_id = ?",
                (session_id,),
            ).fetchall()
            doomed: List[int] = []
            for role, texts, ended_at in turns:
                probes = [t[:MAX_TURN_LENGTH] for t in texts if t and t.strip()]
                matches = []
                for r in rows:
                    if r[0] in doomed or r[1] != role:
                        continue
                    gap = abs((_as_datetime(r[3]) - ended_at).total_seconds())
                    # An answer may carry an appended note; a question never does.
                    same = (
                        (lambda c, p: c.startswith(p))
                        if role == "assistant"
                        else (lambda c, p: c == p)
                    )
                    if gap <= TURN_MATCH_WINDOW_S and any(
                        same(r[2], p) for p in probes
                    ):
                        matches.append((gap, r[0]))
                if matches:
                    doomed.append(min(matches)[1])
            if not doomed:
                return 0
            try:
                self._conn.executemany(
                    "DELETE FROM conversations WHERE id = ?", [(i,) for i in doomed]
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info(
            "[MemoryStore] deleted %d conversation turn(s) of session %s",
            len(doomed),
            session_id,
        )
        return len(doomed)

    def seed_bulk(self, items: List[Dict]) -> List[str]:
        """Bulk-insert knowledge rows, bypassing dedup.

        Eval-only helper for stress scenarios that need a known cluttered
        memory state (e.g. "200 prior facts — does proactive surfacing still
        find the relevant one?").  Each item is a dict with the same keys
        accepted by :meth:`store`.

        Bypassing dedup is the whole point — we want exact rows, not
        merged-by-similarity rows.  In return, callers are responsible for
        not seeding contradictory clusters they then expect to find via
        normal search.

        Returns the list of generated knowledge IDs in input order.

        Raises ValueError on the FIRST malformed item, before any rows are
        inserted (atomic-or-nothing).
        """
        if not items:
            return []
        normalized = self._normalize_bulk_items(items, where="seed_bulk")
        with self._locked():
            try:
                ids = self._insert_bulk_locked(normalized)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info("[MemoryStore] seed_bulk: inserted %d items", len(ids))
        return ids

    def replace_by_source(
        self, source: str, items: List[Dict], *, allow_privileged: bool = False
    ) -> List[str]:
        """Replace every row from *source* with *items*, in one transaction.

        A failure part-way leaves the old rows in place rather than a partial
        new set. Each item takes the keys ``store`` takes; its ``source`` is
        forced to *source*. Bypasses dedup, like ``seed_bulk``.
        """
        for idx, item in enumerate(items):
            _validate_category(
                item.get("category", "fact") if isinstance(item, dict) else "fact",
                allow_privileged=allow_privileged,
                where=f"replace_by_source item[{idx}]",
            )
        normalized = self._normalize_bulk_items(
            [{**item, "source": source} for item in items],
            where="replace_by_source",
        )
        with self._locked():
            try:
                self._conn.execute(
                    "DELETE FROM knowledge_fts WHERE rowid IN "
                    "(SELECT rowid FROM knowledge WHERE source = ?)",
                    (source,),
                )
                self._conn.execute("DELETE FROM knowledge WHERE source = ?", (source,))
                ids = self._insert_bulk_locked(normalized)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        logger.info(
            "[MemoryStore] replace_by_source(%s): now %d items", source, len(ids)
        )
        return ids

    @staticmethod
    def _normalize_bulk_items(items: List[Dict], where: str) -> List[Dict]:
        """Validate a whole batch up front, so a bad item inserts nothing."""
        normalized: List[Dict] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"{where}: item[{idx}] must be a dict")
            content = item.get("content", "")
            if not isinstance(content, str) or not content.strip():
                raise ValueError(
                    f"{where}: item[{idx}].content must be a non-empty string"
                )
            check_memory_content(content)
            category = item.get("category", "fact")
            if category not in VALID_CATEGORIES:
                raise ValueError(
                    f"{where}: item[{idx}].category={category!r} is not in "
                    f"{sorted(VALID_CATEGORIES)}"
                )
            confidence = float(item.get("confidence", 0.7))
            confidence = max(0.0, min(1.0, confidence))
            normalized.append(
                {
                    "id": str(uuid4()),
                    "category": category,
                    "content": content[:MAX_CONTENT_LENGTH],
                    "domain": item.get("domain") or None,
                    "source": item.get("source", "seed"),
                    "confidence": confidence,
                    "metadata": (
                        json.dumps(item["metadata"]) if item.get("metadata") else None
                    ),
                    "context": item.get("context", "global"),
                    "sensitive": int(bool(item.get("sensitive", False))),
                    "entity": item.get("entity") or None,
                    "due_at": item.get("due_at") or None,
                }
            )
        return normalized

    def _insert_bulk_locked(self, normalized: List[Dict]) -> List[str]:
        """Insert pre-validated rows with their FTS entries. Must hold the lock."""
        now = _now_iso()
        ids: List[str] = []
        for n in normalized:
            self._conn.execute(
                """
                INSERT INTO knowledge (
                    id, category, content, domain, source, confidence,
                    metadata, use_count, context, sensitive, entity,
                    created_at, updated_at, last_used, due_at,
                    reminded_at, superseded_by
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, NULL, ?,
                    NULL, NULL
                )
                """,
                (
                    n["id"],
                    n["category"],
                    n["content"],
                    n["domain"],
                    n["source"],
                    n["confidence"],
                    n["metadata"],
                    n["context"],
                    n["sensitive"],
                    n["entity"],
                    now,
                    now,
                    n["due_at"],
                ),
            )
            self._insert_knowledge_fts_locked(n["id"])
            ids.append(n["id"])
        for kid in ids:
            self._settle_sensitive_locked(kid)
        return ids

    def _rebuild_knowledge_fts_locked(self):
        """Rebuild knowledge FTS5 index. Must hold self._lock."""
        self._conn.execute("DELETE FROM knowledge_fts")
        self._conn.execute("""
            INSERT INTO knowledge_fts (rowid, content, domain, category)
            SELECT rowid, content, COALESCE(domain, ''), category
            FROM knowledge
            """)

    def _rebuild_conversations_fts_locked(self):
        """Rebuild conversations FTS5 index. Must hold self._lock."""
        # For external-content FTS5, use the rebuild command
        self._conn.execute(
            "INSERT INTO conversations_fts(conversations_fts) VALUES('rebuild')"
        )

    def close(self) -> None:
        """Close the database connection.

        Takes ``self._lock``: extraction runs on a background thread, and
        sqlite3 frees a connection closed underneath a running statement —
        the process segfaults rather than raising. Idempotent.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()

    @contextmanager
    def _locked(self):
        """Hold the connection lock, refusing a call that lost the race to close().

        Every DB method goes through this rather than ``self._lock`` directly,
        so a thread that blocks while ``close()`` runs finds the store shut
        instead of executing on a freed sqlite3 connection.
        """
        with self._lock:
            if self._closed:
                raise MemoryStoreClosedError(
                    f"memory store at {self._db_path} is closed; the call "
                    "arrived after close(), most likely from the background "
                    "extraction thread. Drain it with "
                    "drain_memory_extraction(agent) before closing the agent."
                )
            yield
