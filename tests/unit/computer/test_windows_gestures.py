# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Physical Win32 mouse delivery, including partial input and takeover."""

import ctypes
from ctypes import wintypes
from unittest.mock import Mock

import pytest

from gaia.computer.errors import Cancelled, ComputerError, Refused, UserInterrupted
from gaia.computer.providers.windows import gestures as g
from gaia.computer.providers.windows.controls import _Win32
from gaia.computer.providers.windows.input_guard import InputGuard


@pytest.mark.parametrize("extent", [1, 1366, 1920, 2560, 3440, 7680, 65536])
def test_virtual_desktop_round_trip(extent):
    for i in range(extent):
        assert g.absolute(i - 2000, -2000, extent) * extent // 65536 == i
    for i in (-1, extent):
        with pytest.raises(Refused):
            g.absolute(i, 0, extent)


@pytest.fixture
def mouse(monkeypatch):
    win = object.__new__(_Win32)
    win.ctypes, win.wt = ctypes, wintypes
    u = win.user32 = Mock()
    u.GetSystemMetrics.side_effect = lambda k: (0, 0, 1920, 1080)[k - 76]
    u.WindowFromPoint.return_value = 42
    u.GetAncestor.side_effect = lambda hwnd, flag: hwnd
    u.GetForegroundWindow.return_value = 42
    u.GetAsyncKeyState.return_value = 0
    emitted = []
    pos = [0, 0]

    def send(n, ptr, size):
        event = ptr._obj.u.mi
        emitted.append(event.dwFlags)
        if event.dwFlags == g.MOVE:
            pos[:] = event.dx * 1920 // 65536, event.dy * 1080 // 65536
        return 1

    def cursor(ptr):
        ptr._obj.x, ptr._obj.y = pos
        return 1

    u.SendInput.side_effect = send
    u.GetCursorPos.side_effect = cursor
    monkeypatch.setattr(g.time, "sleep", lambda delay: None)

    def sample():
        return len(emitted), 2.0

    monkeypatch.setattr(g, "last_input", sample)
    guard = InputGuard(lambda: False, sample=sample)
    return win, guard, emitted


def test_drag_one_press_release(mouse):
    win, guard, events = mouse
    g.drag(win, 42, lambda: (9, 3, 500, 600), (200, 405), (1, 1), guard)
    assert events[:2] == [g.MOVE, g.DOWN]
    assert events[-1] == g.UP
    assert 10 <= len(events[2:-1]) <= 48
    assert set(events[2:-1]) == {g.MOVE}


@pytest.mark.parametrize("case", ["focus", "covered", "held", "outside", "short"])
def test_no_drag_on_invalid_target(mouse, case):
    win, guard, events = mouse
    if case == "focus":
        win.user32.GetForegroundWindow.return_value = 99
    if case == "covered":
        win.user32.WindowFromPoint.side_effect = lambda point: (
            42 if point.x < 70 else 99
        )
    if case == "held":
        win.user32.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key == 1 else 0
    end = {"outside": (100, 50), "short": (2, 2)}.get(case, (90, 90))
    with pytest.raises(ComputerError):
        g.drag(win, 42, lambda: (0, 0, 100, 100), (0, 0), end, guard)
    assert events == []


@pytest.mark.parametrize("case", ["focus", "bounds", "cancel", "human", "failure"])
def test_interrupted_drag_releases_once(mouse, case):
    win, guard, events = mouse

    def surface():
        if len(events) == 4:
            if case == "focus":
                win.user32.GetForegroundWindow.return_value = 81
            if case == "bounds":
                return (5, 0, 100, 100)
            if case == "cancel":
                guard.cancelled = lambda: True
            if case == "human":
                guard.sample = lambda: (123, 0)
            if case == "failure":
                raise OSError("lost window")
        return (0, 0, 100, 100)

    expected = {"cancel": Cancelled, "human": UserInterrupted, "failure": OSError}.get(
        case, Refused
    )
    with pytest.raises(expected):
        g.drag(win, 42, surface, (0, 0), (80, 40), guard)
    assert events == [g.MOVE, g.DOWN, g.MOVE, g.MOVE, g.UP]


@pytest.mark.parametrize("count", [0, 1, 2])
def test_partial_click_releases_only_after_accepted_press(mouse, count, monkeypatch):
    # Non-Windows ctypes has no Win32 last-error accessor.
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    win, _, _ = mouse
    send = win.user32.SendInput
    send.side_effect = [count, 1]
    message = "Partial click" if count == 2 else rf"accepted {count} of 3 .*error 5"
    with pytest.raises(ComputerError, match=message):
        win.click(40, 30, 42)
    assert send.call_count == (2 if count == 2 else 1)
    if count == 2:
        assert send.call_args.args[1]._obj.u.mi.dwFlags == g.UP


@pytest.mark.parametrize("oval", [False, True])
@pytest.mark.parametrize(
    "case", ["correct", "unchanged", "wrong", "moved", "partial", "unrelated"]
)
def test_confirm_paint_outline_pixels(oval, case):
    from PIL import Image, ImageDraw

    from gaia.computer.providers.windows.paint import endpoints, verified

    a, b = endpoints("20,20 80,80", (-300, 50, 100, 350))
    assert (a, b) == ((80, 60), (320, 240))
    before = Image.new("RGB", (400, 300), "white")
    after = before.copy()
    draw = ImageDraw.Draw(after)
    if case == "partial":
        draw.line((a, b), fill="black", width=3)
    elif case != "unchanged":
        shape = draw.ellipse if oval != (case == "wrong") else draw.rectangle
        shape((a, b), outline="black", width=3)
        if case == "unrelated":
            draw.point((5, 5), fill="black")
        if case == "moved":
            after = after.resize((350, 250))
    assert verified(before, after, b, a, oval) == (case == "correct")


@pytest.mark.parametrize(
    "value",
    [None, "12,40", "80,20 110,20", "10,10 10,30", "0,20 70,90", "5,6 20,90 extra"],
)
def test_reject_invalid_canvas_drag(value):
    from gaia.computer.providers.windows.paint import endpoints

    with pytest.raises(Refused):
        endpoints(value, (0, 0, 500, 400))


def test_paint_rotation_handle_and_oval_selection_box():
    from PIL import Image, ImageDraw

    from gaia.computer.providers.windows.paint import verified

    before = Image.new("RGB", (400, 300), "white")
    a, b = (80, 60), (320, 240)
    after = before.copy()
    draw = ImageDraw.Draw(after)
    draw.rectangle((a, b), outline="black", width=3)
    draw.ellipse((187, 24, 213, 50), outline="black", width=2)
    assert verified(before, after, a, b, False)
    draw.ellipse((a, b), outline="black", width=3)
    assert not verified(before, after, a, b, False)
    assert verified(before, after, a, b, True)


def test_device_input_during_drag_releases_button(mouse):
    win, guard, events = mouse

    def interrupted():
        if len(events) >= 3:
            raise UserInterrupted("stop")

    with pytest.raises(UserInterrupted):
        g.drag(
            win,
            42,
            lambda: (0, 0, 400, 400),
            (10, 10),
            (140, 140),
            guard,
            activity=interrupted,
        )
    assert events == [g.MOVE, g.DOWN, g.MOVE, g.UP]


@pytest.mark.parametrize(
    "case", ["ok", "covered", "source", "destination", "foreign", "lost_focus"]
)
def test_pointer_handoff_requires_both_endpoints(mouse, case):
    win, guard, events = mouse
    user = win.user32

    def window(p):
        if case == "covered" and 40 < p.x < 65:
            return 99
        if case == "source" and p.x == 10:
            return 84
        if case == "destination" and p.x == 95:
            return 42
        if case == "foreign" and len(events) > 3:
            return 99
        return 42 if p.x < 50 else 84

    user.WindowFromPoint.side_effect = window
    user.GetForegroundWindow.side_effect = lambda: (
        (99 if case == "lost_focus" else 84) if len(events) > 4 else 42
    )

    def transfer():
        g.drag(
            win, 42, lambda: (0, 0, 100, 100), (10, 20), (95, 80), guard, destination=84
        )

    if case == "ok":
        transfer()
        assert events.count(g.DOWN) == events.count(g.UP) == 1
    else:
        with pytest.raises(Refused):
            transfer()
        if case in ("foreign", "lost_focus"):
            assert events[-1] == g.UP and events.count(g.UP) == 1
        else:
            assert not events
