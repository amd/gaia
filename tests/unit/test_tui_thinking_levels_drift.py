# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The TUI's thinking-level lists mirror Python's MODELS.

``tui/internal/lemonade/sampling.go`` keeps its own copy of which local models
offer graded thinking levels (``registeredEfforts``) and which small models must
keep thinking off (``ThinkingLevels``). Both come from ``MODELS`` in
``src/gaia/llm/lemonade_client.py`` (``thinking_levels`` and ``thinking=False``).
"""

import re
from pathlib import Path

import pytest

from gaia.llm.lemonade_client import MODELS

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLING_GO = "tui/internal/lemonade/sampling.go"

_EFFORT_BRANCH_RE = re.compile(
    r"if\s+(?P<cond>[^{]+)\{\s*return\s+\[\]string\{(?P<levels>[^}]*)\}\s*\}"
)
_SAME_LOCAL_ID_RE = re.compile(
    r'SameLocalID\(\s*(?:[A-Za-z_]\w*\s*,\s*"([^"]*)"|"([^"]*)"\s*,\s*[A-Za-z_]\w*)\s*\)'
)
_OFF_LOOP_RE = re.compile(
    r"for\s+_,\s*(?P<var>[A-Za-z_]\w*)\s*:=\s*range\s+\[\]string\{(?P<ids>[^}]*)\}\s*\{\s*"
    r"if\s+SameLocalID\(\s*(?:(?P=var)\s*,\s*model|model\s*,\s*(?P=var))\s*\)\s*\{\s*"
    r'return\s+ThinkingOptions\{Levels:\s*\[\]string\{"off"\},\s*Binary:\s*true\},\s*nil\s*'
    r"\}\s*\}",
    re.S,
)


def _norm_local_id(model_id: str) -> str:
    # Mirrors Go's SameLocalID: lowercase + strip leading "user.", without trimming spaces.
    return model_id.lower().removeprefix("user.")


def _between(text: str, start: str, end: str) -> str:
    assert start in text, f"{SAMPLING_GO} no longer holds {start!r}: update this test"
    rest = text.split(start, 1)[1]
    assert end in rest, f"{SAMPLING_GO} block after {start!r} missing {end!r}"
    return rest.split(end, 1)[0]


def _parse_tui_registered_efforts(source: str) -> dict[str, tuple[str, ...]]:
    sig_and_body = _between(source, "func registeredEfforts(", "\n}")
    assert "{" in sig_and_body, f"{SAMPLING_GO} registeredEfforts missing opening brace"
    body = sig_and_body.split("{", 1)[1]
    efforts: dict[str, tuple[str, ...]] = {}
    branches = list(_EFFORT_BRANCH_RE.finditer(body))
    assert len(branches) == len(re.findall(r"\[\]string\s*\{", body)), (
        f"{SAMPLING_GO} registeredEfforts has an unparsed []string literal; "
        "update _parse_tui_registered_efforts"
    )
    for branch in branches:
        levels = tuple(re.findall(r'"([^"]*)"', branch["levels"]))
        assert levels and all(
            levels
        ), f"{SAMPLING_GO} registeredEfforts lists an empty thinking-level slice"
        raw_ids = [a or b for a, b in _SAME_LOCAL_ID_RE.findall(branch["cond"])]
        assert raw_ids and all(
            raw_ids
        ), f"{SAMPLING_GO} registeredEfforts branch has no SameLocalID literal"
        for raw_id in raw_ids:
            key = _norm_local_id(raw_id)
            assert (
                key not in efforts
            ), f"{SAMPLING_GO} registeredEfforts lists {raw_id!r} more than once"
            efforts[key] = levels
    assert len(efforts) == len(re.findall(r"\bSameLocalID\s*\(", body)), (
        f"{SAMPLING_GO} registeredEfforts has an unparsed SameLocalID call; "
        "update _parse_tui_registered_efforts"
    )
    return efforts


def _parse_tui_thinking_off_models(source: str) -> set[str]:
    body = _between(source, "func (c *Client) ThinkingLevels(", "\n}")
    before_health = _between(body, "{", '"/health"')
    matches = list(_OFF_LOOP_RE.finditer(before_health))
    assert len(matches) == 1, (
        f"{SAMPLING_GO} ThinkingLevels off-only guard before /health moved or changed; "
        "update _parse_tui_thinking_off_models"
    )
    assert len(re.findall(r"\bSameLocalID\s*\(", before_health)) == 1, (
        f"{SAMPLING_GO} ThinkingLevels has an extra SameLocalID guard before /health; "
        "update _parse_tui_thinking_off_models"
    )
    raw_ids = re.findall(r'"([^"]*)"', matches[0]["ids"])
    assert raw_ids and all(
        raw_ids
    ), f"{SAMPLING_GO} ThinkingLevels off-only model slice is empty"
    normalized = [_norm_local_id(raw_id) for raw_id in raw_ids]
    assert len(normalized) == len(
        set(normalized)
    ), f"{SAMPLING_GO} ThinkingLevels lists duplicate off-only models"
    return set(normalized)


def _python_thinking_levels() -> dict[str, tuple[str, ...]]:
    levels: dict[str, tuple[str, ...]] = {}
    for req in MODELS.values():
        key = _norm_local_id(req.model_id)
        if req.thinking_levels:
            known = levels.setdefault(key, tuple(req.thinking_levels))
            assert known == tuple(
                req.thinking_levels
            ), f"MODELS lists {req.model_id} with two thinking_levels values"
    for req in MODELS.values():
        if not req.thinking_levels:
            assert (
                _norm_local_id(req.model_id) not in levels
            ), f"MODELS lists {req.model_id} both with and without thinking_levels"
    return levels


def _python_thinking_off_models() -> set[str]:
    flags: dict[str, bool] = {}
    for req in MODELS.values():
        key = _norm_local_id(req.model_id)
        is_off = req.thinking is False
        known = flags.setdefault(key, is_off)
        assert (
            known == is_off
        ), f"MODELS lists {req.model_id} with conflicting thinking=False values"
    return {key for key, is_off in flags.items() if is_off}


def test_tui_registered_thinking_levels_match_python():
    source = (REPO_ROOT / SAMPLING_GO).read_text(encoding="utf-8")
    python = _python_thinking_levels()
    assert (
        python
    ), "MODELS defines no thinking_levels; update registeredEfforts and this test"
    tui = _parse_tui_registered_efforts(source)
    assert tui == python, (
        f"{SAMPLING_GO} registeredEfforts {tui} differs from "
        f"MODELS thinking_levels {python} in src/gaia/llm/lemonade_client.py; "
        "change both together."
    )


def test_tui_thinking_off_models_match_python():
    source = (REPO_ROOT / SAMPLING_GO).read_text(encoding="utf-8")
    python = _python_thinking_off_models()
    assert (
        python
    ), "MODELS sets thinking=False on no model; update ThinkingLevels and this test"
    tui = _parse_tui_thinking_off_models(source)
    assert tui == python, (
        f"{SAMPLING_GO} ThinkingLevels off-only models {sorted(tui)} differ from "
        f"MODELS thinking=False models {sorted(python)} in src/gaia/llm/lemonade_client.py; "
        "change both together."
    )


def test_no_thinking_off_model_also_lists_thinking_levels():
    overlap = _python_thinking_off_models() & set(_python_thinking_levels())
    assert not overlap, (
        f"MODELS sets both thinking=False and thinking_levels on {sorted(overlap)}; "
        "ThinkingLevels returns off-only before registeredEfforts can run."
    )


def test_parsers_detect_drift_and_match_user_prefix_semantics():
    assert _norm_local_id("user.Qwen3.5-2B-Text-GGUF") == _norm_local_id(
        "Qwen3.5-2B-Text-GGUF"
    )
    assert _norm_local_id(" Qwen3.5-2B-GGUF") != _norm_local_id("Qwen3.5-2B-GGUF")

    fixture = """
func registeredEfforts(model string) []string {
\tif SameLocalID(model, "Alpha-7B-GGUF") || SameLocalID("Beta-8B-GGUF", model) {
\t\treturn []string{"low", "medium", "high"}
\t}
\treturn nil
}

func (c *Client) ThinkingLevels(model string) (ThinkingOptions, error) {
\tfor _, id := range []string{"Small-1B-GGUF", "Tiny-2B-GGUF"} {
\t\tif SameLocalID(id, model) {
\t\t\treturn ThinkingOptions{Levels: []string{"off"}, Binary: true}, nil
\t\t}
\t}
\treturn c.fetch("/health")
}
"""
    assert _parse_tui_registered_efforts(fixture) == {
        "alpha-7b-gguf": ("low", "medium", "high"),
        "beta-8b-gguf": ("low", "medium", "high"),
    }
    assert _parse_tui_thinking_off_models(fixture) == {
        "small-1b-gguf",
        "tiny-2b-gguf",
    }

    unparsed_switch = fixture.replace(
        'if SameLocalID(model, "Alpha-7B-GGUF")',
        'switch { case SameLocalID(model, "Alpha-7B-GGUF")',
    )
    with pytest.raises(AssertionError, match="unparsed"):
        _parse_tui_registered_efforts(unparsed_switch)
