# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import pytest

from gaia.ui._chat_helpers import _desktop_observation
from gaia.ui.models import AgentStepResponse


@pytest.mark.parametrize(
    "data,label",
    [
        ({"calendar": {"lowest_first": ["private"]}}, "prices"),
        ({"calendar_status": "loading"}, "pending"),
        ({"app": "app:managedchrome", "status": "loading"}, "pending"),
        ({"flight_search": {"from": "private"}}, "search"),
        ({"app": "app:other", "status": "loading"}, None),
        ("private", None),
    ],
)
def test_saved_observation_retains_only_the_activity_kind(data, label):
    event = dict(tool="pc_app", success=True, data=data)
    step = AgentStepResponse(
        id=1,
        type="tool",
        label="Desktop",
        desktopObservation=_desktop_observation(event),
    )
    assert step.desktopObservation == label
    assert "private" not in step.model_dump_json()
    assert _desktop_observation(dict(event, success=False)) is None
    assert _desktop_observation(dict(event, tool="other")) is None
