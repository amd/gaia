# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp behind the Agent UI backend, under load, on this machine's real model.

Its own file and its own workflow step: these cases take longer than the checks
in test_halo_harness_surfaces.py, whose step keeps a short time limit. Each case
lives in gaiacpp_stress.py as a plain function, so it also runs outside pytest.

    python -m pytest tests/hardware/test_halo_gaiacpp_stress.py -v -s
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gaiacpp_stress as stress  # noqa: E402
from test_halo_harness_surfaces import (  # noqa: E402,F401,F811
    GEMMA,
    _section,
    _try,
    evidence,
    installed,
)

pytestmark = [pytest.mark.integration, pytest.mark.real_model]


#: Each case is a fault a person hit, or would, that no scripted model can show.
STRESS_CASES = {
    "several chats at once": lambda app: stress.several_chats_at_once(app),
    "a long chat keeps its first fact": lambda app: (
        stress.a_long_chat_keeps_its_first_fact(app)
    ),
    "a long paste with one fact": lambda app: stress.a_long_paste_with_one_fact(app),
    "a stopped reply, then a question": lambda app: (
        stress.a_stopped_reply_then_a_question(app)
    ),
    "two messages to one chat at once": lambda app: (
        stress.two_messages_to_one_chat_at_once(app)
    ),
    "follow-ups reuse what was read": lambda app: (
        stress.follow_ups_reuse_what_was_read(app, app.work)
    ),
    "the window survives an unload": lambda app: (
        stress.the_window_survives_an_unload(app, GEMMA)
    ),
    # Last: it kills the model program the cases above are using.
    "the model program dies mid-reply": lambda app: (
        stress.the_model_program_dies_mid_reply(app, GEMMA, app.kill_model_program)
    ),
}


#: Cases that fail until the fix they guard reaches main. Strict, so the lane
#: says so the day one starts passing: drop its entry when #9897 lands.
KNOWN_OPEN = {
    "follow-ups reuse what was read": (
        "fails until #9945 (open, targets feat/default-model-qwen4) "
        "reaches main with #9897"
    ),
    "the window survives an unload": (
        "fails until #9948 (merged into feat/default-model-qwen4) "
        "reaches main with #9897"
    ),
    "the model program dies mid-reply": (
        "fails until #9947 and #9948 (merged into feat/default-model-qwen4) "
        "reach main with #9897"
    ),
}


def _stress_params():
    for case in STRESS_CASES:
        if case in KNOWN_OPEN:
            reason = KNOWN_OPEN[case]
            yield pytest.param(
                case, marks=pytest.mark.xfail(reason=reason, strict=True)
            )
        else:
            yield case


@pytest.mark.timeout(900)
@pytest.mark.parametrize("case", list(_stress_params()))
def test_gaiacpp_behind_the_app_under_stress(installed, case):  # noqa: F811
    """gaiacpp through the Agent UI backend, pushed the way a busy person pushes it."""
    _section(f"gaiacpp under stress: {case}")
    installed.choose("gaiacpp")
    found: List[str] = []

    def attempt(_n: int) -> Optional[str]:
        try:
            found.append(STRESS_CASES[case](installed))
        except AssertionError as problem:
            return str(problem)
        return None

    _try(case, attempt)
    evidence(f"  - {found[-1]}")
