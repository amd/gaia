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
        ({"action": "reorder", "confirmed": True, "transferred": True}, "transferred"),
        ({"action": "reorder", "confirmed": False, "transferred": True}, None),
        ({"action": "reorder", "confirmed": True, "transferred": False}, None),
        ({"action": "click", "confirmed": True, "now": "selected"}, "clicked_tab"),
        ({"action": "controls", "confirmed": True, "now": "selected"}, None),
        ({"action": "click", "confirmed": False, "now": "selected"}, None),
        (
            {
                "action": "click",
                "confirmed": True,
                "now": "selected",
                "already_selected": True,
            },
            None,
        ),
        ({"action": "expand", "confirmed": True, "now": "expanded"}, "expanded"),
        (
            {
                "action": "click",
                "menu_click": True,
                "confirmed": True,
                "now": "expanded",
            },
            "expanded",
        ),
        ({"action": "click", "confirmed": True, "now": "expanded"}, None),
        (
            {
                "action": "click",
                "menu_click": True,
                "confirmed": False,
                "now": "expanded",
            },
            None,
        ),
        ({"action": "collapse", "confirmed": True, "now": "collapsed"}, "collapsed"),
        ({"action": "collapse", "confirmed": True, "now": "expanded"}, None),
        ({"action": "expand", "confirmed": False, "now": "expanded"}, None),
        ({"action": "expand", "confirmed": 1, "now": "expanded"}, None),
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


def test_unconfirmed_change_takes_precedence_over_listing_and_survives_reload():
    data = {"unconfirmed_change": True, "calendar": ["private"]}
    event = dict(tool="pc_app", success=False, data=data)
    step = AgentStepResponse(
        id=1,
        type="tool",
        label="Desktop",
        desktopObservation=_desktop_observation(event),
    )
    saved = step.model_dump_json()
    assert "private" not in saved
    assert (
        AgentStepResponse.model_validate_json(saved).desktopObservation == "unconfirmed"
    )
    assert _desktop_observation(dict(event, tool="other")) is None
    data["unconfirmed_change"] = "true"
    assert _desktop_observation(event) is None


def test_desktop_step_context_reloads_without_window_data():
    from gaia.ui._chat_helpers import _desktop_step_context

    event = dict(
        tool="pc_app",
        success=True,
        permission_wait_ms=4000,
        data=dict(reused=True, running=True, confirmed=True, window="private"),
    )
    context = _desktop_step_context(event)
    assert context == {"permissionWaitMs": 4000, "reusedWindow": True}
    step = AgentStepResponse(id=1, type="tool", label="Desktop", **context)
    assert step.permissionWaitMs == 4000 and step.reusedWindow is True
    assert _desktop_step_context(dict(event, tool="other")) == {}
    assert _desktop_step_context(dict(event, success=False)) == {
        "permissionWaitMs": 4000
    }
    assert (
        _desktop_step_context(dict(event, data={}, permission_wait_ms=float("nan")))
        == {}
    )


def test_visual_search_keeps_only_one_observed_region():
    from gaia.ui._chat_helpers import _desktop_step_context

    props = {"source": "window image", "window_region": "top left"}
    row = {"name": "private", "properties": props}
    event = {"tool": "pc_app", "success": True, "data": {"results": [row]}}
    context = _desktop_step_context(event)
    assert context == {"windowRegion": 0}
    step = AgentStepResponse(id=1, type="tool", label="Desktop", **context)
    assert step.windowRegion == 0
    assert _desktop_step_context(dict(event, success=False)) == {}
    assert _desktop_step_context(dict(event, data={"results": [row, row]})) == {}
    assert (
        _desktop_step_context(dict(event, data={"results": [row], "more": True})) == {}
    )
    props["window_region"] = "private"
    assert _desktop_step_context(event) == {}
    props.update(source="other", window_region="center")
    assert _desktop_step_context(event) == {}
