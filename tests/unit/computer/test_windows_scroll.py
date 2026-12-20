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
