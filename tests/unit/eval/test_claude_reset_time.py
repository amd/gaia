# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The eval runner and the CI account picker read a quota reset time the same way."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from gaia.eval.claude_outage import QUOTA, classify_driver_failure

SELECTOR = Path(__file__).resolve().parents[3] / "util" / "select_claude_account.py"


@pytest.fixture(scope="module")
def selector():
    spec = importlib.util.spec_from_file_location("select_claude_account", SELECTOR)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "text, resets",
    [
        (
            "You've hit your weekly limit \u00b7 resets 3pm (UTC) \u00b7 /upgrade to increase",
            "3pm (UTC)",
        ),
        ("You've hit your weekly limit \u00b7 resets 3pm (UTC)", "3pm (UTC)"),
        ("You've hit your limit \u00b7 resets at 3pm (UTC).", "3pm (UTC)"),
        ("Session limit reached \u2219 resets 11am \u2219 /upgrade", "11am"),
        ("Claude AI usage limit reached|1761062400", "2025-10-21 16:00 UTC"),
        ("API Error: 429 You've hit your weekly limit", None),
    ],
)
def test_eval_and_account_picker_agree_on_reset_time(selector, text, resets):
    outage = classify_driver_failure({"is_error": True, "result": text}, 1)
    assert outage is not None and outage.kind == QUOTA
    assert outage.resets == resets
    assert selector.reset_time(text) == resets
