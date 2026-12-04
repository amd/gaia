# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Regexes that run on user text finish fast on pathological input and still
match exactly what they matched before."""

from __future__ import annotations

import importlib.util
import random
import re
import sys
import time
from pathlib import Path

import pytest

from gaia.agents.base import memory_store
from gaia.ui import _chat_helpers

REPO_ROOT = Path(__file__).resolve().parents[2]
PERIODS = (
    REPO_ROOT
    / "hub"
    / "skills"
    / "report-from-sources"
    / "report_from_sources_lib"
    / "periods.py"
)

# Generous: the old patterns took seconds to minutes on these inputs.
BUDGET_S = 0.5


def _load_periods():
    spec = importlib.util.spec_from_file_location("_periods_under_test", PERIODS)
    module = importlib.util.module_from_spec(spec)
    # dataclasses look their module up in sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


periods = _load_periods()

# One trailing marker, stripped repeatedly: the reference behaviour of the
# old nested pattern, without its exponential backtracking.
ONE_TRAILING_MARKER = re.compile(
    r"(?:\s*\((?:[a-z]|\d{1,2}|est|prelim|rev)\)|\s*\[[a-z0-9]{1,3}\]|"
    r"\s*[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰])$",
    re.IGNORECASE,
)
OLD_MARKDOWN_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def _strip_markers_one_by_one(text):
    while match := ONE_TRAILING_MARKER.search(text):
        text = text[: match.start()]
    return text


def _elapsed(fn, *args):
    start = time.perf_counter()
    fn(*args)
    return time.perf_counter() - start


def _random_text(rng, alphabet, n):
    return "".join(rng.choice(alphabet) for _ in range(n))


@pytest.mark.parametrize(
    "label",
    [
        "2026" + "*" * 40 + "x",
        "2026" + " *" * 40 + "x",
        "2026" + "(p)" * 40 + "x",
        "2026" + " (r) [a]¹" * 40 + "x",
    ],
    ids=["stars", "spaced-stars", "flags", "mixed"],
)
def test_trailing_marker_is_not_exponential(label):
    assert _elapsed(periods.clean_label, label) < BUDGET_S


def test_trailing_marker_matches_what_it_matched_before():
    rng = random.Random(0)
    alphabet = [
        "*",
        "†",
        "¹",
        " ",
        "(p)",
        "(r)",
        "(est)",
        "(12)",
        "[a]",
        "(",
        ")",
        "Q2",
        "x",
    ]
    for _ in range(3000):
        text = "2026" + "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 8)))
        assert periods._TRAILING_MARKER.sub("", text) == _strip_markers_one_by_one(
            text
        ), text


@pytest.mark.parametrize(
    "label", ["2026Q2(p)", "Jun-2026*", "2025 (r)", "2026¹", "FY26 Q1 (prelim) [e]†"]
)
def test_trailing_marker_still_strips_real_markers(label):
    assert not periods._TRAILING_MARKER.search(periods.clean_label(label))


@pytest.mark.parametrize(
    "text",
    ["a" * 30000, "a1" * 15000, "x" * 30000 + "+", "9" * 30000 + "c++"],
    ids=["letters", "letter-digit", "trailing-plus", "digits-then-symbol"],
)
def test_memory_symbol_check_is_linear(text):
    assert _elapsed(memory_store._word_overlap, text, "c++ rocks") < BUDGET_S


def test_memory_symbol_check_agrees_with_the_tokenizer_pattern():
    rng = random.Random(1)
    alphabet = "ab9_+-# .c"
    for _ in range(20000):
        text = _random_text(rng, alphabet, rng.randint(0, 10))
        assert bool(memory_store._HAS_MEMORY_SYMBOL_RE.search(text)) == bool(
            memory_store._MEMORY_SYMBOL_RE.search(text)
        ), text


@pytest.mark.parametrize(
    "text",
    ["[" * 100000, "[](" * 33333, "[a](" * 25000, "![" * 50000 + "]"],
    ids=["open-brackets", "empty-links", "unclosed-links", "images"],
)
def test_markdown_link_strip_is_linear(text):
    assert _elapsed(_chat_helpers._MARKDOWN_LINK_RE.sub, r"\1", text) < BUDGET_S


def test_markdown_link_strip_matches_before_without_nested_brackets():
    rng = random.Random(2)
    alphabet = "a !]()["
    for _ in range(20000):
        text = _random_text(rng, alphabet, rng.randint(0, 12))
        if "[" in text and text.count("[") > 1:
            continue
        assert _chat_helpers._MARKDOWN_LINK_RE.sub(
            r"\1", text
        ) == OLD_MARKDOWN_LINK_RE.sub(r"\1", text), text


def test_markdown_link_strip_takes_the_innermost_link():
    assert _chat_helpers._MARKDOWN_LINK_RE.sub(r"\1", "[a [b](u)") == "[a b"


@pytest.mark.parametrize(
    "text", ["a" * 200000, "x/" + "a" * 200000], ids=["word", "path"]
)
def test_language_hint_is_bounded_on_long_messages(text):
    assert _elapsed(_chat_helpers._wrote_english, text) < BUDGET_S


def test_language_hint_reads_the_opening():
    assert _chat_helpers._wrote_english("what is the weather " + "x" * 5000)
