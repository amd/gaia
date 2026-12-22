# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The saved chat history masks the same text in both harnesses.

gaiacpp runs the same table in cpp/tests/test_secrets.cpp
(CredentialMaskParityTest), so a pattern added on one side fails the other.
"""

import json
from pathlib import Path

import pytest

from gaia.agents.base.memory import MemoryMixin

_CASES = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures" / "credential_mask_cases.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", _CASES["same"], ids=lambda c: c["input"][:40])
def test_both_harnesses_mask_a_turn_the_same_way(case):
    assert MemoryMixin._mask_credentials(case["input"]) == case["masked"]


@pytest.mark.parametrize("case", _CASES["differ"], ids=lambda c: c["input"][:40])
def test_a_known_difference_stays_as_recorded(case):
    assert case["python"] != case["gaiacpp"], "a case both agree on belongs in 'same'"
    assert MemoryMixin._mask_credentials(case["input"]) == case["python"], case["why"]


def test_the_table_covers_what_a_user_states_in_chat():
    inputs = " ".join(c["input"] for c in _CASES["same"]).lower()
    for kind in ("pin", "password", "4111 1111 1111 1111", "cvv", "sk-ant-"):
        assert kind in inputs
