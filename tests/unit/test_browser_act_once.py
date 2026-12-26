# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A step the page already got never comes back as a failure, or the model does it twice."""

import pytest

from .browser_pane_fake import fixture
from .test_browser_pane_boxes import (  # noqa: F401 — fixtures
    _isolated,
    agent,
    bridge,
    tool,
)

pytestmark = pytest.mark.allow_network

STEPS = [
    ("browser_click", {"ref": "g1e2"}),
    ("browser_type", {"ref": "g1e1", "text": "Ada", "press_enter": True}),
    ("browser_press", {"key": "Enter"}),
]


def _error(code, message="Report.", **data):
    return 409, {"error": {"code": code, "message": message, "data": data}}


def _no_reply(_body):
    raise ConnectionAbortedError("the reply is lost")


@pytest.mark.parametrize("name,args", STEPS)
@pytest.mark.parametrize(
    "act,read,says",
    [
        ({"after": ["It opened a new tab (tab-2)."]}, None, "opened a new tab (tab-2)"),
        ({}, _error("off_scope", origin="https://shop.example"), "shop.example"),
        ({}, _error("no_such_tab"), "tab is gone"),
        ({}, _error("timeout"), "took too long"),
        ({}, _error("internal"), "not responding"),
        (
            {},
            _error("dialog_open", dialog={"type": "confirm", "message": "Sure?"}),
            "Sure?",
        ),
        ({}, _no_reply, "could not be read afterwards"),
        ({"did": "The field was clicked."}, None, "Only part of the step was done."),
        (_no_reply, None, "may have been done"),
    ],
)
def test_trouble_after_a_step_says_the_step_was_done(
    agent, bridge, name, args, act, read, says  # noqa: F811
):
    bridge.replies["act"] = act if callable(act) else {**fixture("act.json"), **act}
    if read:
        bridge.replies["evaluate"] = read
    out = tool(agent, name)(**args)
    assert bridge.ops().count("act") == 1
    assert says in out
    assert (
        "Don't do it again" in out or "don't do it again" in out or "Don't start" in out
    )
    assert "try again" not in out
    assert "Nothing was done" not in out


def test_the_address_the_page_was_stopped_from_is_fenced(agent, bridge):  # noqa: F811
    bridge.replies["act"] = fixture("act_after.json")
    out = tool(agent, "browser_click")(ref="g1e2")
    assert "tried to go to https://shop.example" in out
    assert "https://shop.example/pay?id=7" in out
    assert "The step is done; don't do it again." in out


def test_a_batch_marks_the_step_done_and_stops(agent, bridge):  # noqa: F811
    bridge.replies["act"] = fixture("act_after.json")
    step = {"tool": "browser_type", "ref": "g1e1", "text": "Ada"}
    out = tool(agent, "browser_batch")(steps=[step, step])
    assert bridge.ops().count("act") == 1
    assert "Ran 1 of 2 steps:" in out
    assert "1. Typed into g1e1." in out
    assert "don't do it again" in out


def test_answering_a_box_counts_even_if_the_page_cannot_be_read(
    agent, bridge  # noqa: F811
):
    bridge.replies["dialog"] = fixture("dialog_answered.json")
    bridge.replies["evaluate"] = _error("timeout")
    out = tool(agent, "browser_dialog")(accept=True)
    assert "could not be read afterwards" in out
    assert "don't do it again" in out


def test_a_step_the_page_never_got_is_still_a_failure(agent, bridge):  # noqa: F811
    bridge.replies["act"] = _error("not_actionable")
    assert "Nothing was done" in tool(agent, "browser_click")(ref="g1e2")


TABLE_STEPS = {
    "click": ("browser_click", {"ref": "g1e2"}),
    "type": ("browser_type", {"ref": "g1e1", "text": "Ada"}),
    "type and press Enter": (
        "browser_type",
        {"ref": "g1e1", "text": "Ada", "press_enter": True},
    ),
    "choose an option": ("browser_type", {"ref": "g1e1", "text": "Pro"}),
    "press a key": ("browser_press", {"key": "Enter"}),
}


@pytest.mark.parametrize(
    "row",
    [r for r in fixture("step_outcomes.json") if r["step"] in TABLE_STEPS],
    ids=lambda r: f"{r['step']} at {r['breaks_at']}",
)
def test_what_the_page_got_is_what_the_model_hears(agent, bridge, row):  # noqa: F811
    """The same table the pane's own tests and gaiacpp run."""
    busy = {"after": ["The page was still busy when GAIA stopped waiting for it."]}
    did = {"did": row["did"]} if "did" in row else {}
    nothing = row["sent"] == "nothing"
    bridge.replies["act"] = (
        _error("not_actionable") if nothing else {**fixture("act.json"), **busy, **did}
    )
    name, args = TABLE_STEPS[row["step"]]
    out = tool(agent, name)(**args)
    assert bridge.ops().count("act") == 1
    assert ("The step is done; don't do it again." in out) == (row["sent"] == "all")
    assert ("Only part of the step was done." in out) == (row["sent"] == "part")
    assert row.get("did", "") in out
