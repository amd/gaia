# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A step the page already got never comes back as a failure, or the model does it twice."""

from unittest.mock import Mock

import pytest

from gaia.browser.driver import PlaywrightDriver
from gaia.browser.errors import InteractionFailed, StepUnanswered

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


def test_what_was_pressed_comes_with_the_page(agent, bridge):  # noqa: F811
    said = 'GAIA pressed "Place order" on example.com once this turn.'
    bridge.replies["evaluate"] = {
        **fixture("evaluate_snapshot.json"),
        "pressed": [said],
    }
    assert said in tool(agent, "browser_click")(ref="g1e2")
    assert said in tool(agent, "browser_snapshot")()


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


def test_a_partial_edit_does_not_claim_enter_was_pressed(agent, bridge):  # noqa: F811
    bridge.replies["act"] = {
        **fixture("act.json"),
        "did": "The edit was sent, but Enter was not pressed.",
    }
    out = tool(agent, "browser_type")(ref="g1e1", text="Ada", press_enter=True)
    assert "Enter was not pressed" in out
    assert "Typed into" not in out
    assert "and pressed Enter" not in out


@pytest.mark.parametrize("unread", [False, True])
def test_an_unconfirmed_click_stays_unconfirmed(agent, bridge, unread):  # noqa: F811
    bridge.replies["act"] = {**fixture("act.json"), "uncertain": True}
    if unread:
        bridge.replies["evaluate"] = _error("timeout")
    out = tool(agent, "browser_click")(ref="g1e2")
    assert "Clicked g1e2" not in out
    assert "may have been done" in out
    assert "Don't do it again unless" in out
    assert ("could not be read afterwards" in out) == unread


def test_a_picker_click_is_not_an_upload(agent, bridge, tmp_path):  # noqa: F811
    doc = tmp_path / "sample.txt"
    doc.write_text("example")
    agent.path_validator = Mock()
    agent.path_validator.validate_read.return_value = True, ""
    bridge.replies["act"] = {
        **fixture("act.json"),
        "did": "The upload button was clicked, but no file was attached.",
        "after": ["The picker accepts only one file."],
    }
    out = tool(agent, "browser_upload")(ref="g1e1", paths=[str(doc)])
    assert "Uploaded" not in out
    assert "no file was attached" in out
    assert "accepts only one file" in out


def test_a_failed_read_is_not_another_batch_step(agent, bridge):  # noqa: F811
    bridge.replies["act"] = fixture("act_after.json")
    bridge.replies["evaluate"] = _error("timeout")
    step = {"tool": "browser_type", "ref": "g1e1", "text": "Ada"}
    out = tool(agent, "browser_batch")(steps=[step, step])
    assert "Ran 1 of 2 steps:" in out
    assert "Could not read the page afterwards" in out
    assert bridge.ops().count("act") == 1


@pytest.mark.parametrize("reply", [_no_reply, {"uncertain": True}, {}])
def test_a_lost_back_reply_is_not_a_failed_navigation(
    agent, bridge, reply  # noqa: F811
):
    bridge.replies["navigate"] = reply
    out = tool(agent, "browser_back")()
    assert "may have been done" in out
    assert "Went back." not in out
    assert bridge.ops().count("navigate") == 1


def test_a_batch_stops_when_back_is_not_confirmed(agent, bridge):  # noqa: F811
    bridge.replies["navigate"] = {"uncertain": True}
    step = {"tool": "browser_back"}
    out = tool(agent, "browser_batch")(steps=[step, step])
    assert "Ran 1 of 2 steps:" in out
    assert "may have been done" in out
    assert "Went back." not in out
    assert bridge.ops().count("navigate") == 1


@pytest.fixture
def mock_driver():
    driver = PlaywrightDriver(headless=True)
    driver._submit = lambda fn, **_: fn()
    driver._page = Mock()
    driver._open_pages = Mock(return_value=[driver._page])
    driver._locator_for = Mock()
    return driver


@pytest.mark.parametrize(
    "log",
    ["reply lost", "waiting for scheduled navigations", "performing click action"],
)
def test_a_lost_click_reply_must_not_trigger_a_retry(mock_driver, log):
    mock_driver._locator_for.return_value.first.click.side_effect = TimeoutError(log)
    mock_driver._covering_element = Mock(return_value="a confirmation")
    with pytest.raises(StepUnanswered):
        mock_driver.click("g1e1")
    mock_driver._covering_element.assert_not_called()


def test_a_blocked_click_was_not_dispatched(mock_driver):
    target = mock_driver._locator_for.return_value.first
    target.click.side_effect = TimeoutError("a banner intercepts pointer events")
    mock_driver._covering_element = Mock(return_value="a banner")
    with pytest.raises(InteractionFailed, match="covered by a banner"):
        mock_driver.click("g1e1")


@pytest.mark.parametrize(
    "tag,method,detail",
    [
        (
            "button",
            "fill",
            "Element is not an <input>, <textarea> or [contenteditable] element",
        ),
        ("input", "fill", 'Input of type "button" cannot be filled'),
        ("input", "fill", "Malformed value"),
        ("input", "fill", "Cannot type text into input[type=number]"),
        (
            "select",
            "select_option",
            "Timeout 30000ms exceeded.\n  - did not find some options",
        ),
    ],
)
def test_a_refused_edit_has_not_been_sent(mock_driver, tag, method, detail):
    target = mock_driver._locator_for.return_value.first
    target.evaluate.return_value = tag
    getattr(target, method).side_effect = TimeoutError(detail)
    with pytest.raises(InteractionFailed) as error:
        mock_driver.type_text("g1e1", "Ada", press_enter=True)
    reason = "did not find some options" if tag == "select" else detail
    assert reason in str(error.value)
    mock_driver._page.keyboard.press.assert_not_called()


@pytest.mark.parametrize(
    "tag,enabled,editable,reason",
    [
        ("input", False, True, "disabled"),
        ("select", False, True, "disabled"),
        ("textarea", True, False, "read-only"),
        ("button", True, ValueError("Not a field"), "Not a field"),
    ],
)
def test_noneditable_target_stops_before_dispatch(
    mock_driver, tag, enabled, editable, reason
):
    target = mock_driver._locator_for.return_value.first
    target.evaluate.return_value = tag
    target.is_enabled.return_value = enabled
    if isinstance(editable, Exception):
        target.is_editable.side_effect = editable
    else:
        target.is_editable.return_value = editable
    with pytest.raises(InteractionFailed, match=reason):
        mock_driver.type_text("g1e1", "Ada", press_enter=True)
    target.fill.assert_not_called()
    target.select_option.assert_not_called()
    mock_driver._page.keyboard.press.assert_not_called()


@pytest.mark.parametrize("tag,method", [("input", "fill"), ("select", "select_option")])
def test_edit_timeout_can_follow_a_change_event(mock_driver, tag, method):
    target = mock_driver._locator_for.return_value.first
    target.evaluate.return_value = tag
    getattr(target, method).side_effect = TimeoutError("reply lost")
    with pytest.raises(StepUnanswered, match="reply lost") as result:
        mock_driver.type_text("g1e1", "Ada", press_enter=True)
    if tag == "input":
        assert "Enter was not pressed" in str(result.value)
    mock_driver._page.keyboard.press.assert_not_called()


def test_back_does_not_run_after_expiring_in_the_queue():
    driver = PlaywrightDriver(headless=True, op_timeout_s=0.001)
    driver._thread = Mock()
    driver._page = Mock()
    driver._open_pages = Mock(return_value=[driver._page])
    with pytest.raises(InteractionFailed):
        driver.back()
    queued, _ = driver._jobs.get_nowait()
    with pytest.raises(InteractionFailed):
        queued()
    driver._page.go_back.assert_not_called()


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
