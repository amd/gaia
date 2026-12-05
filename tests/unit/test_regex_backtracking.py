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
# Input grows 4x between the two timings: linear work grows ~4x, quadratic ~16x.
# 12x leaves room for a slow, busy runner and still catches quadratic growth.
SCALE = 4
MAX_GROWTH = 12
# Below this, timer noise swamps the ratio.
TIMING_FLOOR_S = 0.002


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


def _reference_clean_label(text):
    text = str(text).replace(" ", " ").replace("–", "-").replace("—", "-")
    text = re.sub(r"\s+", " ", text).strip()
    while match := ONE_TRAILING_MARKER.search(text):
        text = text[: match.start()]
    return text.strip()


def _elapsed(fn, *args):
    best = float("inf")
    for _ in range(3):
        start = time.perf_counter()
        fn(*args)
        best = min(best, time.perf_counter() - start)
    return best


def _assert_scales_linearly(fn, make, n):
    small = _elapsed(fn, make(n))
    big = _elapsed(fn, make(n * SCALE))
    assert big < BUDGET_S, f"{big:.3f}s at {SCALE}x input"
    growth = big / max(small, TIMING_FLOOR_S)
    assert growth < MAX_GROWTH, f"{growth:.1f}x slower on {SCALE}x input"


def _random_text(rng, alphabet, n):
    return "".join(rng.choice(alphabet) for _ in range(n))


@pytest.mark.parametrize(
    "unit, end",
    [("*", "x"), (" *", "x"), ("(p)", "x"), (" (r) [a]¹", "x"), (" *", "")],
    ids=["stars", "spaced-stars", "flags", "mixed", "all-markers"],
)
def test_trailing_marker_strip_scales_linearly(unit, end):
    _assert_scales_linearly(
        periods.clean_label, lambda n: "2026" + unit * (n // len(unit)) + end, 50000
    )


def test_trailing_marker_strip_matches_the_reference():
    rng = random.Random(0)
    alphabet = [
        "*",
        "†",
        "¹",
        " ",
        "  ",
        "\t*",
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
    for _ in range(5000):
        text = "2026" + "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 8)))
        assert periods.clean_label(text) == _reference_clean_label(text), text


@pytest.mark.parametrize(
    "label", ["2026Q2(p)", "Jun-2026*", "2025 (r)", "2026¹", "FY26 Q1 (prelim) [e]†"]
)
def test_trailing_marker_still_strips_real_markers(label):
    assert not periods._TRAILING_MARKER.search(periods.clean_label(label))


@pytest.mark.parametrize(
    "unit, end",
    [("a", ""), ("a1", ""), ("x", "+"), ("9", "c++")],
    ids=["letters", "letter-digit", "trailing-plus", "digits-then-symbol"],
)
def test_memory_symbol_check_scales_linearly(unit, end):
    _assert_scales_linearly(
        lambda text: memory_store._word_overlap(text, "c++ rocks"),
        lambda n: unit * (n // len(unit)) + end,
        50000,
    )


def test_memory_symbol_check_agrees_with_the_tokenizer_pattern():
    rng = random.Random(1)
    alphabet = "aZ9_+-# .cÉ'"
    for _ in range(20000):
        text = _random_text(rng, alphabet, rng.randint(0, 10))
        assert bool(memory_store._HAS_MEMORY_SYMBOL_RE.search(text)) == bool(
            memory_store._MEMORY_SYMBOL_RE.search(text)
        ), text


@pytest.mark.parametrize(
    "unit",
    ["[", "[](", "](", "[a](", "!["],
    ids=["open-brackets", "empty-links", "closers", "unclosed-links", "images"],
)
def test_markdown_link_strip_scales_linearly(unit):
    _assert_scales_linearly(
        lambda text: _chat_helpers._MARKDOWN_LINK_RE.sub(r"\1", text),
        lambda n: unit * (n // len(unit)),
        50000,
    )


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


@pytest.mark.parametrize(
    "text, expected",
    [
        ("see [text](https://x.y/a_b) now", "see text now"),
        ("![alt](p.png)", "alt"),
        ("[Foo](https://en.wikipedia.org/wiki/Foo_(bar))", "Foo)"),
        ("[a [b](u)", "[a b"),
    ],
    ids=["link", "image", "paren-in-target", "innermost"],
)
def test_markdown_link_strip_results(text, expected):
    assert _chat_helpers._MARKDOWN_LINK_RE.sub(r"\1", text) == expected


@pytest.mark.parametrize(
    "unit",
    ["a", "x/a", "“", "«", "!"],
    ids=["word", "path", "quote", "guillemet", "bang"],
)
def test_language_hint_scales_linearly(unit):
    _assert_scales_linearly(
        _chat_helpers._wrote_english, lambda n: unit * (n // len(unit)), 50000
    )


def test_language_hint_reads_the_opening():
    assert _chat_helpers._wrote_english("what is the weather " + "x" * 5000)
