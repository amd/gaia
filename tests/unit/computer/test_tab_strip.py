# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Pointer navigation when a native application has no runtime or automation IDs."""

from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gaia.computer.errors import ComputerError
from gaia.computer.model import Risk
from gaia.computer.providers.windows import controls as c

INFO = c.WindowInfo(10, 23, "editor", "Work", "NativeForm")


def strip(selected="First"):
    def tab(name, left):
        rect = (left, 120, left + 80, 146)
        item = c.Identity(
            name=name,
            rect=rect,
            control_type=c.TABITEM,
            patterns=frozenset({c.SELECT}),
        )
        state = dict(selected=name == selected, enabled=True, offscreen=False)
        el = SimpleNamespace(
            CurrentProcessId=INFO.pid,
            CurrentIsEnabled=True,
            CurrentControlType=c.TABITEM,
            CurrentName=name,
            CurrentIsPassword=False,
            CurrentIsOffscreen=False,
            CurrentBoundingRectangle=SimpleNamespace(
                left=left, top=120, right=left + 80, bottom=146
            ),
        )
        return item, state, el

    # One shared border pixel is common at 125% scaling.
    return [tab("First", 30), tab("Second", 109), tab("Third", 188)]


@pytest.fixture
def provider(monkeypatch):
    p = c.ControlProvider(defer_uia=True)
    win = p._win = Mock()
    win.pid.return_value = INFO.pid
    win.class_name.return_value = INFO.class_name
    win.foreground.return_value = INFO.hwnd
    p._pointer = Mock()
    p.focus_window = Mock(return_value=True)
    ui = Mock()
    ui.live = {}
    p._com = lambda fn: fn(ui)
    p._require_visible = Mock()
    p._check_window = Mock()
    monkeypatch.setattr(c.time, "sleep", lambda _: None)
    return p, ui


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "partial",
        "automation only",
        "duplicate",
        "disabled",
        "missing state",
        "offscreen",
        "multiple active",
        "none active",
        "overlap",
        "secret",
        "foreign",
        "other pattern",
        "tree item",
        "browser",
        "chromium",
    ],
)
def test_only_one_complete_tab_strip_offers_pointer_input(provider, case):
    p, ui = provider
    rows = strip()
    info = INFO
    item, state, el = rows[1]
    if case == "partial":
        rows.extend([(c.Identity(), {}, None)] * (3 * c.MAX_CONTROLS_PER_WINDOW))
    elif case == "automation only":
        item = replace(item, automation_id="tab12")
    elif case == "duplicate":
        item = replace(item, name="  fIRsT ")
    elif case == "disabled":
        state["enabled"] = False
    elif case == "missing state":
        state.pop("selected")
    elif case == "offscreen":
        state["offscreen"] = True
    elif case == "multiple active":
        state["selected"] = True
    elif case == "none active":
        rows[0][1]["selected"] = False
    elif case == "overlap":
        item = replace(item, rect=(64, 120, 144, 146))
    elif case == "secret":
        item = replace(item, is_password=True)
    elif case == "foreign":
        el.CurrentProcessId = 999
    elif case == "other pattern":
        item = replace(item, patterns=frozenset({c.SELECT, c.EXPAND}))
    elif case == "tree item":
        item = replace(item, control_type=c.TREEITEM)
    elif case == "browser":
        info = replace(info, app="managedchrome")
    elif case == "chromium":
        info = replace(info, class_name="Chrome_WidgetWin_1")
    rows[1] = (item, state, el)
    ui.walk.return_value = rows
    _, listed = p._list(ui, info)
    second = listed[1][1]
    assert ("click" in second.actions) is (case == "valid")
    assert "reorder" not in second.actions
    assert ("select" in second.actions) is (case == "tree item")


@pytest.mark.parametrize(
    "change",
    [
        "stable",
        "sibling replaced",
        "moved",
        "other selection",
        "already selected",
        "different pid",
        "embedded button",
        "caption",
        "bounds",
        "overlay",
        "foreground",
        "user",
        "no effect",
        "unsteady",
        "moved after",
    ],
)
def test_recheck_real_tab_on_both_sides_of_the_preview_and_twice_after_it(
    provider, change
):
    p, ui = provider
    rows = strip()
    ui.walk.return_value = rows
    gen, listed = p._list(ui, INFO)
    index, target, _ = listed[1]
    assert "click" in target.actions
    ui.auto.CompareElements.return_value = True
    ui.auto.ElementFromPoint.return_value = rows[1][2]
    samples = []

    def read(*args, **kwargs):
        if p.win.click.called:
            samples.append(1)
            if change == "no effect" or change == "unsteady" and len(samples) > 1:
                return strip()
            fresh = strip("Second")
            if change == "moved after":
                fresh.pop()
            return fresh
        if p._pointer.show.called:
            if change == "other selection":
                return strip("Third")
            if change == "already selected":
                return strip("Second")
        return rows

    ui.walk.side_effect = read

    def travel(*args, **kwargs):
        item, state, el = rows[1]
        if change == "sibling replaced":
            rows.pop()
        if change == "moved":
            rows[1] = (replace(item, rect=(111, 120, 188, 146)), state, el)
        if change == "different pid":
            el.CurrentProcessId = 999
        if change == "embedded button":
            el.CurrentControlType = c.BUTTON
        if change == "caption":
            el.CurrentName = "First"
        if change == "bounds":
            el.CurrentBoundingRectangle.right += 2
        if change == "foreground":
            p.win.foreground.return_value = 74
        if change == "overlay":
            ui.auto.CompareElements.return_value = False
        arrived = Event()
        arrived.set()
        return arrived

    p._pointer.show.side_effect = travel

    def check():
        if change == "user" and p._pointer.show.called:
            raise ComputerError("interrupted")

    def click():
        return p._click(INFO.hwnd, gen, index, target, Risk.REVERSIBLE, (123, check))

    if change in ("stable", "no effect", "unsteady", "moved after"):
        reply = click()
        assert reply["confirmed"] is (change == "stable")
        assert len(samples) >= 2
        p.win.click.assert_called_once_with(
            149, 133, INFO.hwnd, on_sent=p._pointer.pulse
        )
    else:
        with pytest.raises(ComputerError):
            click()
        p.win.click.assert_not_called()


def test_changed_strip_does_not_retarget_previously_issued_references(provider):
    p, ui = provider
    ui.walk.return_value = strip()
    gen, rows = p._list(ui, INFO)
    n, old, _ = rows[1]
    ui.walk.return_value = strip("Third")
    _, fresh = p._list(ui, INFO)
    assert n != fresh[1][0]
    assert p._table.get(INFO.hwnd, gen, n) == old


def test_no_unguarded_pattern_can_dispatch_for_a_certified_tab(provider):
    p, ui = provider
    ui.walk.return_value = strip()
    gen, rows = p._list(ui, INFO)
    n, target, _ = rows[1]
    assert target.actions == ["click"]
    p._entry = lambda _: (INFO.hwnd, gen, n, target)
    for front, selected in [(INFO.hwnd, "Third"), (INFO.hwnd, "Second"), (77, "First")]:
        ui.walk.return_value = strip(selected)
        p.win.foreground.return_value = front
        with pytest.raises(ComputerError):
            p.act("previously listed tab", "select", {})
    ui.pattern.assert_not_called()
    p.win.click.assert_not_called()


@pytest.mark.parametrize("rect", [(105, 350, 186, 376), (605, 120, 685, 146)])
def test_separate_strips_are_not_siblings(provider, rect):
    p, ui = provider
    rows = strip()
    other = rows.pop()
    rows.append((replace(other[0], rect=rect), *other[1:]))
    ui.walk.return_value = rows
    _, listed = p._list(ui, INFO)
    assert all(not item.actions for _, item, _ in listed)
    for _, ident, _ in listed:
        p._entry = Mock(return_value=(10, 1, 0, ident))
        with pytest.raises(ComputerError):
            p.act("disjoint strip", "select", {})
    ui.pattern.assert_not_called()


@pytest.mark.parametrize("value", [None, object(), "0", 2])
def test_incomplete_selection_cache_cannot_certify_tabs(provider, value):
    p, ui = provider
    api = c._Uia.__new__(c._Uia)
    u = api.U = Mock()
    api.flags = {c.SELECT: "selectable"}
    values = {
        "selectable": True,
        u.UIA_NamePropertyId: "Second",
        u.UIA_ControlTypePropertyId: c.TABITEM,
        u.UIA_IsEnabledPropertyId: True,
        u.UIA_IsOffscreenPropertyId: False,
        u.UIA_IsPasswordPropertyId: False,
        u.UIA_BoundingRectanglePropertyId: (109, 120, 80, 26),
        u.UIA_SelectionItemIsSelectedPropertyId: value,
    }
    rows = strip()
    el = rows[1][2]
    el.GetCachedPropertyValue = values.get
    item, state = api.read(el)
    assert "selected" not in state
    rows[1] = (item, state, el)
    ui.walk.return_value = rows
    _, listed = p._list(ui, INFO)
    assert all("click" not in it.actions for _, it, _ in listed)
