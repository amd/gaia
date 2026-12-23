# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The stage a chat app shows while the agent works through its stage list."""

import pytest

from gaia.agents.tools.plan_tools import PLAN_TOOL
from gaia.messaging.bridge import PLAN_TOOL as BRIDGE_PLAN_TOOL
from gaia.messaging.bridge import stage_line


def _items(*pairs):
    return {"items": [{"content": c, "status": s} for c, s in pairs]}


def test_the_bridge_names_the_agents_stage_tool():
    assert BRIDGE_PLAN_TOOL == PLAN_TOOL


@pytest.mark.parametrize(
    "args, want",
    [
        (
            _items(("Find it", "in_progress"), ("Weigh it", "pending")),
            "Stage 1 of 2: Find it",
        ),
        (
            _items(("Find it", "completed"), ("Weigh  it\n", "in_progress")),
            "Stage 2 of 2: Weigh it",
        ),
        # Between stages: the next one is what comes up.
        (
            _items(("Find it", "completed"), ("Weigh it", "pending")),
            "Stage 2 of 2: Weigh it",
        ),
        (_items(("Find it", "completed"), ("Weigh it", "completed")), None),
        ({"items": "Find it, Weigh it"}, None),
        ({"items": [{"content": "", "status": "pending"}]}, None),
        (None, None),
    ],
)
def test_stage_line(args, want):
    assert stage_line(args) == want
