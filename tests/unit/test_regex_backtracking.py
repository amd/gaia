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
from gaia.ui import _chat_helpers, chat_search
from gaia.ui.utils import UPLOAD_LINK_RE
from gaia.utils.markdown_text import strip_markdown_links

REPO_ROOT = Path(__file__).resolve().parents[2]
PERIODS = (
    REPO_ROOT
    / "hub"
    / "skills"
    / "report-from-sources"
    / "report_from_sources_lib"
    / "periods.py"
)

# Generous: the old patterns took seconds to minutes on these inputs, and a
# busy runner can be several times slower than the machine that caught it.
BUDGET_S = 1.5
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


def _elapsed_once(fn, *args):
    start = time.perf_counter()
    fn(*args)
    return time.perf_counter() - start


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
        strip_markdown_links, lambda n: unit * (n // len(unit)), 50000
    )


def test_markdown_link_strip_matches_before_without_nested_brackets():
    rng = random.Random(2)
    alphabet = "a !]()["
    for _ in range(20000):
        text = _random_text(rng, alphabet, rng.randint(0, 12))
        if text.count("[") > 1:
            continue
        assert strip_markdown_links(text) == OLD_MARKDOWN_LINK_RE.sub(r"\1", text), text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("see [text](https://x.y/a_b) now", "see text now"),
        ("![alt](p.png)", "alt"),
        ("[Foo](https://en.wikipedia.org/wiki/Foo_(bar))", "Foo)"),
        ("[a [b](u)", "[a b"),
        ("[a [b](x) c](y", "[a b c](y"),
        ("[report[1].pdf](u)", "report[1].pdf"),
        ("[[a]](u)", "[a]"),
        ("[a](u)[b](v)", "ab"),
        ("[!](u)[x](v)", "!x"),
        ("![!](u)[x](v)", "!x"),
        ("[!](u)![x](v)", "!x"),
        ("!![x](v)", "!x"),
    ],
    ids=[
        "link",
        "image",
        "paren-in-target",
        "innermost",
        "innermost-unclosed-target",
        "bracketed-label",
        "nested-label",
        "adjacent",
        "bang-label-before-link",
        "image-bang-before-link",
        "bang-label-before-image",
        "literal-bang-before-image",
    ],
)
def test_markdown_link_strip_results(text, expected):
    assert strip_markdown_links(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("[", "["),
        ("[](", "[]("),
        ("[a](b", "[a](b"),
        ("![alt](", "![alt]("),
        ("[a](b)[", "a["),
        ("[[a]]", "[[a]]"),
    ],
    ids=[
        "open",
        "no-close",
        "unclosed-target",
        "unclosed-image",
        "trailing-open",
        "nested",
    ],
)
def test_markdown_link_strip_leaves_malformed_links_alone(text, expected):
    assert strip_markdown_links(text) == expected


def test_markdown_link_strip_keeps_an_ipv6_target():
    assert strip_markdown_links("[IPv6](http://[::1]/)") == "IPv6"


def test_chat_search_link_stops_at_whitespace():
    assert chat_search.plain_text("see [a](b c)") == "see [a](b c)"
    assert chat_search.plain_text("see [a](b)") == "see a"
    assert chat_search.plain_text("[!](u)[x](v)") == "!x"
    assert chat_search.plain_text("[a [b](x) c](y z)") == "[a b c](y z)"


@pytest.mark.parametrize(
    "unit",
    ["[", "[a", "[]("],
    ids=["open-brackets", "unclosed-links", "empty-links"],
)
def test_markdown_link_strip_is_fast_on_a_realistic_message(unit):
    text = unit * (100_000 // len(unit))
    started = time.perf_counter()
    strip_markdown_links(text)
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S, f"{elapsed:.3f}s on {len(text)} characters"


def test_markdown_link_strip_is_fast_when_the_bracket_closes_late():
    text = "[" * 90_000 + "]" + "x" * 10
    started = time.perf_counter()
    assert strip_markdown_links(text) == text
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S, f"{elapsed:.3f}s on {len(text)} characters"


def test_chat_search_plain_text_uses_the_linear_link_scan():
    text = "[](" * 33_000
    started = time.perf_counter()
    chat_search.plain_text(text)
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S, f"{elapsed:.3f}s on {len(text)} characters"


def test_chat_search_link_stays_linear_when_targets_hold_whitespace():
    text = "[a]( " * 20_000
    started = time.perf_counter()
    assert chat_search.plain_text(text) == text
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S, f"{elapsed:.3f}s on {len(text)} characters"


@pytest.mark.parametrize(
    "unit",
    ["[", "[a", "[](", "!["],
    ids=["open-brackets", "unclosed-links", "empty-links", "images"],
)
def test_upload_link_scan_scales_linearly(unit):
    small = _elapsed_once(lambda text: UPLOAD_LINK_RE.sub(" ", text), unit * 10_000)
    big = _elapsed_once(lambda text: UPLOAD_LINK_RE.sub(" ", text), unit * 40_000)
    assert big < BUDGET_S, f"{big:.3f}s at 40K characters"
    growth = big / max(small, TIMING_FLOOR_S)
    assert growth < MAX_GROWTH, f"{growth:.1f}x slower on 4x input"


def test_upload_link_scan_is_fast_on_a_realistic_message():
    text = "[" * 90_000 + " the actual question"
    started = time.perf_counter()
    assert UPLOAD_LINK_RE.sub(" ", text).endswith(" the actual question")
    elapsed = time.perf_counter() - started
    assert elapsed < BUDGET_S, f"{elapsed:.3f}s on {len(text)} characters"


def test_upload_link_keeps_a_bracketed_file_name():
    match = UPLOAD_LINK_RE.search(
        "read [report[1].pdf](/api/files/uploads/report%5B1%5D.pdf) now"
    )
    assert match is not None
    assert match.group("label") == "report[1].pdf"
    assert match.group("name") == "report%5B1%5D.pdf"


@pytest.mark.parametrize(
    "unit",
    ["[a](b", "[a](", "[]("],
    ids=["unclosed-target", "no-target", "empty-links"],
)
def test_turn_summary_upload_scan_scales_linearly(unit):
    from gaia.ui.turn_summary import upload_display_names

    _assert_scales_linearly(
        upload_display_names,
        lambda n: unit * (n // len(unit)),
        20000,
    )


def test_turn_summary_upload_scan_is_fast_on_120k_open_links():
    from gaia.ui.turn_summary import upload_display_names

    # Warm lazy imports before timing the scan itself.
    upload_display_names("[warm](u)")
    for text in (
        "[a](" * 40_000,
        "[a](" * 40_000 + ")",
        "[" * 30_000 + "]( " * 30_000 + ")",
    ):
        started = time.perf_counter()
        assert upload_display_names(text) == {}
        elapsed = time.perf_counter() - started
        assert elapsed < BUDGET_S, f"{elapsed:.3f}s on {len(text)} characters"


@pytest.mark.parametrize(
    "unit",
    ["[", "[a", "[]("],
    ids=["open-brackets", "unclosed-links", "empty-links"],
)
def test_citation_link_scales_linearly(unit):
    from gaia.web.citations import _MD_LINK

    _assert_scales_linearly(
        lambda text: _MD_LINK.sub(" ", text), lambda n: unit * (n // len(unit)), 20000
    )


def test_citation_link_keeps_a_bracketed_label():
    from gaia.web.citations import _MD_LINK

    match = _MD_LINK.search("[report[1].pdf](https://x.test/a)")
    assert match is not None
    assert match.group(1) == "report[1].pdf"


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
