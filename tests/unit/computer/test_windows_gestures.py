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
def test_partial_click_releases_only_after_accepted_press(mouse, count):
    win, _, _ = mouse
    send = win.user32.SendInput
    send.side_effect = [count, 1]
    with pytest.raises(ComputerError):
        win.click(40, 30, 42)
    assert send.call_count == (2 if count == 2 else 1)
    if count == 2:
        assert send.call_args.args[1]._obj.u.mi.dwFlags == g.UP
