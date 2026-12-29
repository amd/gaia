# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Physical pointer gestures inside a provider-resolved Windows surface."""

import math
import time

from gaia.computer.errors import ComputerError, Refused, UserInterrupted
from gaia.computer.providers.windows.input_guard import last_input

MOVE = 0xC001  # absolute coordinates across the virtual desktop
DOWN = 2
UP = 4


def absolute(pixel, origin, extent):
    """Aim at pixel centres, including monitors left of the primary display."""
    if not 0 <= pixel - origin < extent <= 65536:
        raise Refused("Pointer target outside the virtual desktop.")
    return ((2 * (pixel - origin) + 1) * 32768) // extent


def release(win, event_type):
    event = event_type()
    event.u.mi.dwFlags = UP
    if (
        win.user32.SendInput(1, win.ctypes.byref(event), win.ctypes.sizeof(event_type))
        != 1
    ):
        raise ComputerError(
            "Windows blocked the mouse release. Release the left button manually."
        )


def path(bounds, start, end):
    """Both endpoints are offsets in physical pixels on the same surface."""
    left, top, right, bottom = bounds
    for x, y in (start, end):
        if not (0 <= x < right - left and 0 <= y < bottom - top):
            raise Refused("The drag would leave the selected surface.")
    dx, dy = end[0] - start[0], end[1] - start[1]
    distance = math.hypot(dx, dy)
    if distance < 8:
        raise Refused("The drag is too short to distinguish from a click.")
    steps = min(48, max(10, math.ceil(distance / 12)))
    points = []
    for i in range(steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)
        point = left + start[0] + round(dx * t), top + start[1] + round(dy * t)
        if not points or points[-1] != point:
            points.append(point)
    return points


def drag(
    win,
    hwnd,
    surface,
    start,
    end,
    guard,
    *,
    check=None,
    activity=None,
    destination=None,
):
    """Move within a surface or between two provider-verified windows. Never replay or claim an application effect.

    The caller resolves the surface from the app, supplies a cheap live bounds
    check, and verifies the resulting state. No model-supplied screen coordinates.
    """
    check = check or guard.begin()
    bounds = surface()
    points = path(bounds, start, end)
    event_type = win._input_type()
    user = win.user32
    vx, vy, width, height = (user.GetSystemMetrics(i) for i in range(76, 80))

    held = False

    def target(point):
        under = user.WindowFromPoint(win.wt.POINT(*point))
        root = win.root(under) if under else 0
        # A transfer may cross between the two windows, but it must start
        # on the source and finish on the destination. No third app.
        allowed = (hwnd,)
        if destination is not None and point != points[0]:
            allowed = (destination,) if point == points[-1] else (hwnd, destination)
        front = win.foreground()
        if (
            not root
            or root not in allowed
            or (front != hwnd and not (held and front == destination))
        ):
            raise Refused("The drag target is covered or lost focus.")

    # The foreground handle switches before the compositor has finished
    # raising the window. Only wait before sending the first input.
    for attempt in range(6):
        check()
        try:
            for point in points:
                target(point)
            break
        except Refused:
            if attempt == 5 or win.foreground() != hwnd:
                raise
            time.sleep(0.04)
    events = []
    for x, y in points:
        event = event_type()
        mouse = event.u.mi
        mouse.dwFlags = MOVE
        mouse.dx = absolute(x, vx, width)
        mouse.dy = absolute(y, vy, height)
        events.append(event)

    def send(event):
        if (
            user.SendInput(1, win.ctypes.byref(event), win.ctypes.sizeof(event_type))
            != 1
        ):
            raise ComputerError(
                "Windows blocked the gesture. Check the result before retrying."
            )
        return last_input()[0]

    def ready(point):
        if surface() != bounds:
            raise Refused("The selected surface moved during the drag.")
        target(point)
        if any(user.GetAsyncKeyState(k) & 0x8000 for k in (2, 4, 16, 17, 18, 91, 92)):
            raise UserInterrupted("A mouse button or modifier is held. Drag stopped.")

    def unchanged(marker, expected):
        cursor = win.wt.POINT()
        if (
            not user.GetCursorPos(win.ctypes.byref(cursor))
            or (cursor.x, cursor.y) != expected
        ):
            raise UserInterrupted("User input interrupted the drag. Check the result.")
        if activity is None:
            guard.check_since(marker)
        else:
            activity()
            guard.check_cancelled()

    def settle(point, marker):
        # WinUI needs time to initiate the tab handoff and display its
        # insertion preview. Check for takeover on every frame.
        for _ in range(14 if destination is not None else 1):
            time.sleep(0.018 if destination is not None else 0.025)
            ready(point)
            unchanged(marker, point)

    ready(points[0])
    check()
    if user.GetAsyncKeyState(1) & 0x8000:
        raise UserInterrupted("The left mouse button is held.")
    marker = send(events[0])
    settle(points[0], marker)
    down = event_type()
    down.u.mi.dwFlags = DOWN
    try:
        if user.GetAsyncKeyState(1) & 0x8000:
            raise UserInterrupted("The left mouse button is held.")
        if (
            user.SendInput(1, win.ctypes.byref(down), win.ctypes.sizeof(event_type))
            != 1
        ):
            raise ComputerError("Windows blocked the mouse press.")
        held = True
        marker = last_input()[0]
        for i, event in enumerate(events[1:]):
            time.sleep(1 / 55 if destination is not None else 1 / 90)
            ready(points[i + 1])
            unchanged(marker, points[i])
            marker = send(event)
        settle(points[-1], marker)
    finally:
        if held:
            release(win, event_type)
    guard.note_click(last_input()[0])
