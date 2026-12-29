# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Scroll discovery, pointer delivery and viewport verification."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from gaia.computer.errors import NotConfirmed, Refused
from gaia.computer.providers.windows import scroll
from gaia.computer.providers.windows.controls import Identity


def pane(position=40):
    return Identity(
        name="Vertical scroll area",
        runtime_id=(42, 7),
        scroll_position=position,
        rect=(-200, 20, -20, 300),
    )


@pytest.mark.parametrize(
    "case", ["unique", "covered", "small", "duplicate", "password", "invalid", "hidden"]
)
def test_only_single_visible_pane_under_pointer(case):
    ui = Mock()
    root = ui.auto.ElementFromHandle.return_value
    found = root.FindAllBuildCache.return_value
    found.Length = 2 if case == "duplicate" else 1
    el = found.GetElement.return_value
    pattern = el.GetCurrentPattern.return_value.QueryInterface.return_value
    pattern.CurrentVerticalScrollPercent = -1 if case == "invalid" else 40
    pattern.CurrentVerticallyScrollable = True
    item = replace(pane(), is_password=case == "password")
    if case == "small":
        item = replace(item, rect=(0, 0, 14, 640))
    ui.read.return_value = (item, {"offscreen": case == "hidden", "enabled": True})
    ui.auto.CompareElements.return_value = case != "covered"
    if case == "unique":
        target = scroll.locate(ui, 10, hit_test=True)[1]
        assert target.actions == ["scroll"] and target.scroll_position == 40
    else:
        with pytest.raises(Refused):
            scroll.locate(ui, 10, hit_test=True)


@pytest.mark.parametrize(
    "case",
    [
        "down",
        "up",
        "top",
        "bottom",
        "stale",
        "replaced",
        "wrong",
        "stuck",
        "lost",
        "bad",
    ],
)
def test_wheel_is_sent_once_and_requires_settled_motion(monkeypatch, case):
    provider = Mock()
    provider._entry.return_value = (10, 1, 0, None)
    provider.win.foreground.return_value = 9 if case == "lost" else 10
    provider._com.side_effect = lambda fn: fn(None)
    wheel = Mock()
    monkeypatch.setattr(scroll, "wheel", wheel)
    monkeypatch.setattr(scroll.time, "sleep", lambda t: None)
    start = pane({"top": 0, "bottom": 100}.get(case, 40))
    end = 30 if case in ("up", "wrong") else 50
    reads = iter([pane(38 if case == "up" else 42), pane(end), pane(end)])

    def locate(*args, **kwargs):
        item = start
        if case == "stale":
            item = pane(37)
        elif wheel.called and case == "replaced":
            item = replace(pane(50), runtime_id=(42, 8))
        elif wheel.called and case != "stuck":
            item = next(reads)
        return None, item, {}

    monkeypatch.setattr(scroll, "locate", locate)
    direction = "up" if case in ("up", "top") else "down"
    if case == "bad":
        direction = "sideways"

    def run():
        return scroll.perform(provider, "address", start, direction, None)

    if case in ("stale", "bad", "lost"):
        with pytest.raises(Refused):
            run()
        wheel.assert_not_called()
    elif case in ("top", "bottom"):
        assert run() == {"confirmed": True, "moved": False, "edge": case}
        wheel.assert_not_called()
    else:
        if case in ("up", "down"):
            assert run()["after_percent"] == end
        else:
            with pytest.raises(NotConfirmed):
                run()
        wheel.assert_called_once()


@pytest.mark.parametrize(
    "case", ["down", "up", "covered", "modifier", "partial", "interrupt"]
)
def test_wheel_sends_move_and_one_notch_without_clicking(monkeypatch, case):
    import ctypes
    from ctypes import wintypes

    from gaia.computer.errors import ComputerError
    from gaia.computer.providers.windows import controls, input_guard

    win = object.__new__(controls._Win32)
    win.ctypes, win.wt = ctypes, wintypes
    win.foreground = lambda: 10
    user = win.user32 = Mock()
    user.GetSystemMetrics.side_effect = {76: -800, 77: 0, 78: 1600, 79: 900}.__getitem__
    user.GetAsyncKeyState.side_effect = lambda key: (
        0x8000 if case == "modifier" and key == 17 else 0
    )
    user.GetAncestor.return_value = 11 if case == "covered" else 10
    user.SendInput.return_value = 1 if case == "partial" else 2
    monkeypatch.setattr(scroll.time, "sleep", lambda t: None)
    ticks = iter([1, 2 if case == "interrupt" else 1])
    monkeypatch.setattr(input_guard, "last_input", lambda: (next(ticks), 0))

    def run():
        scroll.wheel(win, 10, (0, 0), "up" if case == "up" else "down", lambda: None)

    if case in ("covered", "modifier"):
        with pytest.raises(Refused):
            run()
        user.SendInput.assert_not_called()
        return
    if case == "partial":
        with pytest.raises(ComputerError):
            run()
    else:
        run()
    user.SendInput.assert_called_once()
    count, buf, _ = user.SendInput.call_args.args
    assert count == 2
    move, tick = buf._obj
    assert move.u.mi.dwFlags == 0xC001
    assert tick.u.mi.dwFlags == 0x0800
    assert ctypes.c_int32(tick.u.mi.mouseData).value == (120 if case == "up" else -120)
    assert user.SetCursorPos.called == (case in ("up", "down"))


def area(rid, rect, pos=0):
    return None, replace(pane(pos), runtime_id=(42, rid), rect=rect), {}


@pytest.mark.parametrize(
    "side,rid", [("left", 1), ("right", 2), ("top", 1), ("bottom", 2)]
)
def test_pane_selection_uses_geometry_not_traversal_order(side, rid):
    items = [area(2, (20, 300, 230, 510)), area(1, (-420, 40, -10, 290))]
    first = scroll._select(items, side)[1]
    assert first.runtime_id == (42, rid)
    assert first.scroll_pane == side
    assert first.scroll_peers == (((42, 3 - rid), 0),)
    moved = [area(1, (10, 30, 110, 130)), area(2, (110, 130, 210, 230))]
    assert scroll._select(moved, side)[1].runtime_id == first.runtime_id


@pytest.mark.parametrize("side", ["left", "right", "top", "bottom", "middle", ""])
def test_no_guess_when_panes_overlap_or_disappear(side):
    a = area(1, (0, 0, 400, 500))
    b = area(2, (50, 50, 350, 490))
    with pytest.raises(Refused):
        scroll._select([a, b], side)
    if side:
        with pytest.raises(Refused):
            scroll._select([a], side)


def test_table_keeps_old_pane_and_position_evidence():
    from gaia.computer.providers.windows.controls import SnapshotTable

    table = SnapshotTable()
    before = replace(pane(), scroll_pane="left")
    gen, (n,) = table.register(10, 1, "app", [before])
    for changed in (
        replace(before, scroll_position=41),
        replace(before, scroll_pane="right"),
        replace(before, scroll_peers=(((42, 123), 52),)),
    ):
        _, (m,) = table.register(10, 1, "app", [changed])
        assert n != m
        assert table.get(10, gen, n) == before


@pytest.mark.parametrize("kind", ["text", "unrelated", "slider", "nested", "combo"])
def test_child_hit_must_belong_to_scroll_area(kind):
    ui, el, child = Mock(), Mock(), Mock()
    child.CurrentControlType = (
        ui.U.UIA_ComboBoxControlTypeId if kind == "combo" else 50020
    )
    ui.auto.ElementFromPoint.return_value = child
    ui.auto.CompareElements.side_effect = lambda a, b: a is b
    ui.auto.ControlViewWalker.GetParentElement.return_value = (
        None if kind == "unrelated" else el
    )
    props = {
        ui.U.UIA_IsRangeValuePatternAvailablePropertyId: kind == "slider",
        ui.U.UIA_IsScrollPatternAvailablePropertyId: kind == "nested",
    }
    child.GetCurrentPropertyValue.side_effect = props.__getitem__
    child.GetCurrentPattern.return_value.QueryInterface.return_value.CurrentVerticallyScrollable = (
        True
    )
    assert scroll._hit_belongs(ui, el, (10, 20)) is (kind == "text")


@pytest.mark.parametrize("changed", ["before", "after"])
def test_peer_scroll_invalidation(monkeypatch, changed):
    provider = Mock()
    provider._entry.return_value = (10, 1, 0, None)
    provider.win.foreground.return_value = 10
    provider._com.side_effect = lambda fn: fn(None)
    wheel = Mock()
    monkeypatch.setattr(scroll, "wheel", wheel)
    monkeypatch.setattr(scroll.time, "sleep", lambda _: None)
    target = replace(pane(), scroll_pane="left", scroll_peers=(((42, 8), 0),))

    def locate(ui, hwnd, *, pane, hit_test=False):
        assert pane == "left"
        item = target
        if wheel.called or changed == "before":
            item = replace(
                target,
                scroll_position=50 if wheel.called else 40,
                scroll_peers=(((42, 8), 2),),
            )
        return None, item, {}

    monkeypatch.setattr(scroll, "locate", locate)
    with pytest.raises(Refused if changed == "before" else NotConfirmed):
        scroll.perform(provider, "address", target, "down", None)
    assert wheel.call_count == int(changed == "after")


@pytest.mark.parametrize("app", ["systemsettings", "code", "chrome"])
def test_scroll_grant_is_only_for_verified_viewport(monkeypatch, app):
    from gaia.computer.engine import Computer
    from gaia.computer.errors import AppNotGranted
    from gaia.computer.gate import Gate, PersonApproval
    from gaia.computer.model import ActionSpec, Level
    from gaia.computer.providers.windows.controls import ControlProvider

    approval = PersonApproval("test prompt")
    gate = Gate()
    gate.set_level(Level.APPS, approval, keep=False)
    pc = Computer([], gate=gate)
    provider = Mock(level=Level.APPS)
    provider.app_of.return_value = app
    provider._entry.return_value = (10, 1, 0, pane())
    provider.action_spec.return_value = ControlProvider.action_spec(
        provider, "control:1", "scroll"
    )
    provider.act.return_value = {"confirmed": True}
    monkeypatch.setattr(pc, "_lookup", lambda address: provider)
    monkeypatch.setattr(pc, "_resolve", lambda address: (provider, None))
    with pytest.raises(AppNotGranted):
        pc.act("control:1", "scroll", {"value": "down"})
    gate.grant_app(app, approval)
    if app == "chrome":
        with pytest.raises(AppNotGranted):
            pc.act("control:1", "scroll", {"value": "up"})
        provider.act.assert_not_called()
        return
    args = {"address": "control:1", "action": "scroll", "value": "down"}
    assert not pc.needs_person("act", args)
    assert pc.act("control:1", "scroll", {"value": "down"})["confirmed"]
    if app == "code":
        for value in ({"value": "text"}, {"value": "up", "extra": "text"}):
            with pytest.raises(AppNotGranted):
                pc.act("control:1", "scroll", value)
    else:
        for spec in (
            ActionSpec("scroll"),
            ActionSpec("click"),
            ActionSpec("toggle"),
            ActionSpec("type", typing=True),
        ):
            provider.action_spec.return_value = spec
            assert pc.needs_person("act", dict(args, action=spec.name))
    provider.act.assert_called_once()
