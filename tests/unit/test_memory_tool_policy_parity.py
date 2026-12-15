# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The memory tools make the same decisions in both harnesses.

gaiacpp runs the same table in cpp/tests/test_memory_store.cpp
(MemoryToolPolicyParityTest), so a rule changed on one side fails the other.
"""

import json
from pathlib import Path

import pytest

from gaia.agents.base.memory import MemoryMixin, _saved_despite, _user_declined
from gaia.agents.base.memory_store import (
    EXTRACTABLE_CATEGORIES,
    MemoryContentError,
    check_memory_content,
)

_CASES = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "fixtures"
        / "memory_tool_policy_cases.json"
    ).read_text(encoding="utf-8")
)


def _mixin(**state) -> MemoryMixin:
    """A MemoryMixin holding only the turn state a decision reads."""
    mixin = object.__new__(MemoryMixin)
    for name, value in state.items():
        setattr(mixin, name, value)
    return mixin


@pytest.mark.parametrize(
    "case", _CASES["sensitive_recall"], ids=lambda c: c["user_text"][:40]
)
def test_only_the_users_own_words_list_sensitive_memories(case):
    mixin = _mixin(_memory_turn_query=case["user_text"])
    assert mixin._user_asked_for_sensitive() is case["listed"]
    # "tier" is optional for backward compatibility: listed cases without
    # it are explicit-word asks, unlisted ones open no tier at all.
    expected_tier = case.get("tier", "explicit" if case["listed"] else "none")
    assert mixin._sensitive_gate_tier() == expected_tier


@pytest.mark.parametrize(
    "case", _CASES["request_secret"], ids=lambda c: f"{c['request']} / {c['fact']}"[:60]
)
def test_a_secret_from_this_turns_request_is_refused(case):
    mixin = _mixin(_original_user_input=case["request"])
    assert mixin._holds_request_secret(case["fact"]) is case["refused"]


@pytest.mark.parametrize(
    "case",
    _CASES["declined_detail"],
    ids=lambda c: f"{c['fact']} / {c['user_text']}"[:60],
)
def test_a_detail_the_user_said_to_leave_out_is_refused(case):
    assert _user_declined(case["fact"], case["user_text"]) is case["refused"]


@pytest.mark.parametrize(
    "case", _CASES["model_markup"], ids=lambda c: c["content"][:40]
)
def test_model_tool_call_markup_is_refused(case):
    if not case["markers"]:
        check_memory_content(case["content"])
        return
    with pytest.raises(MemoryContentError) as refused:
        check_memory_content(case["content"])
    assert refused.value.markers == case["markers"]
    assert refused.value.unrun_tool_calls == case["unrun_tool_calls"]
    assert str(refused.value) == case["message"]


@pytest.mark.parametrize(
    "case",
    _CASES["unasked_material"],
    ids=lambda c: f"{c['user_text']} / {c['fact']}"[:60],
)
def test_text_the_chat_read_is_not_saved_unasked(case):
    mixin = _mixin(
        _original_user_input=case["user_text"],
        _session_tool_record=[case["material"]] if case["material"] else [],
    )
    refused = mixin._unrequested_material(case["fact"], prior=case["prior"])
    assert refused is case["refused"]


@pytest.mark.parametrize("case", _CASES["category"], ids=lambda c: repr(c["category"]))
def test_a_label_a_chat_cannot_use_is_saved_as_a_fact(case):
    label = case["category"]
    writable = label in EXTRACTABLE_CATEGORIES
    assert (label if writable else "fact") == case["saved_as"]
    if writable:
        assert case["note"] == ""
    else:
        assert _saved_despite({"category": label}, "id") == f"Saved. {case['note']}"


def test_the_table_covers_every_decision():
    for section in (
        "sensitive_recall",
        "request_secret",
        "declined_detail",
        "unasked_material",
    ):
        outcomes = {case.get("refused", case.get("listed")) for case in _CASES[section]}
        assert outcomes == {True, False}, section
    assert {c["saved_as"] for c in _CASES["category"]} >= {"fact", "preference"}
    assert any(c["markers"] for c in _CASES["model_markup"])
    assert any(not c["markers"] for c in _CASES["model_markup"])
