# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One physical wheel notch on a named window, verified by its viewport."""

import time

from gaia.computer.errors import ComputerError, NotConfirmed, Refused


def locate(ui, hwnd, *, hit_test=False):
    from .controls import Identity

    u = ui.U
    root = ui.auto.ElementFromHandle(hwnd)
    condition = ui.auto.CreatePropertyCondition(
        u.UIA_IsScrollPatternAvailablePropertyId, True
    )
    found = root.FindAllBuildCache(u.TreeScope_Descendants, condition, ui.req)
    candidates = []
    for i in range(found.Length):
        ui.cancel.check()
        el = found.GetElement(i)
        item, state = ui.read(el)
        if (
            not item.runtime_id
            or item.is_password
            or state.get("offscreen") is not False
            or state.get("enabled") is not True
        ):
            continue
        pattern = el.GetCurrentPattern(u.UIA_ScrollPatternId).QueryInterface(
            u.IUIAutomationScrollPattern
        )
        if not pattern.CurrentVerticallyScrollable:
            continue
        position = pattern.CurrentVerticalScrollPercent
        if not 0 <= position <= 100:
            raise Refused("The vertical scroll position is unavailable.")
        left, top, right, bottom = item.rect
        # Notepad also exposes a narrow ScrollViewer for the scrollbar.
        # Only aim inside content-sized panes, away from the edges.
        if right - left < 48 or bottom - top < 48:
            continue
        candidates.append(
            (
                el,
                Identity(
                    name="Vertical scroll area",
                    runtime_id=item.runtime_id,
                    rect=item.rect,
                    control_type=item.control_type,
                    scroll_position=position,
                ),
                state,
            )
        )
        if len(candidates) > 1:
            raise Refused("More than one visible area can scroll in that window.")
    if not candidates:
        raise Refused("No visible vertical scroll area in this window.")
    el, target, state = candidates[0]
    if hit_test:
        hit = ui.auto.ElementFromPoint(u.tagPOINT(*target.centre()))
        if not hit or not ui.auto.CompareElements(hit, el):
            raise Refused("The pointer is not over the scroll area.")
    return el, target, state


def wheel(win, hwnd, point, direction, check):
    from .gestures import absolute
    from .input_guard import last_input

    user = win.user32
    event = win._input_type()
    events = (event * 2)()
    move = events[0].u.mi
    move.dwFlags = 0x0001 | 0x8000 | 0x4000
    move.dx = absolute(point[0], user.GetSystemMetrics(76), user.GetSystemMetrics(78))
    move.dy = absolute(point[1], user.GetSystemMetrics(77), user.GetSystemMetrics(79))
    events[1].u.mi.dwFlags = 0x0800  # MOUSEEVENTF_WHEEL
    events[1].u.mi.mouseData = 120 if direction == "up" else -120
    old = win.wt.POINT()
    if not user.GetCursorPos(win.ctypes.byref(old)):
        raise Refused("Could not check the pointer position.")
    check()
    if any(user.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 16, 17, 18, 91, 92)):
        raise Refused("Release the mouse buttons and modifier keys before scrolling.")
    under = user.WindowFromPoint(win.wt.POINT(*point))
    if win.foreground() != hwnd or (user.GetAncestor(under, 2) or under) != hwnd:
        raise Refused("The scroll area is covered or lost focus.")
    if user.SendInput(2, win.ctypes.byref(events), win.ctypes.sizeof(event)) != 2:
        raise ComputerError("Windows did not accept the wheel input.")
    marker = last_input()[0]
    time.sleep(0.09)
    current = win.wt.POINT()
    if (
        user.GetCursorPos(win.ctypes.byref(current))
        and abs(current.x - point[0]) <= 1
        and abs(current.y - point[1]) <= 1
        and last_input()[0] == marker
    ):
        user.SetCursorPos(old.x, old.y)
    return marker


def perform(provider, address, target, direction, guard):
    from .controls import _preview_click

    if direction not in ("up", "down"):
        raise Refused("Choose up or down for scrolling.")
    before = target.scroll_position
    if before == (0 if direction == "up" else 100):
        hwnd = provider._entry(address)[0]
        live = provider._com(lambda ui: locate(ui, hwnd)[1])
        if live.runtime_id != target.runtime_id or live.scroll_position != before:
            raise Refused("The scroll area changed.")
        return {
            "confirmed": True,
            "moved": False,
            "edge": "top" if direction == "up" else "bottom",
        }
    hwnd = provider._entry(address)[0]
    win = provider.win
    check = guard[1] if guard else lambda: None
    if not win.ensure_dpi_aware() or not provider.focus_window(hwnd, check):
        raise Refused("Could not focus the scroll area.")

    def current(aiming):
        provider._entry(address)
        provider._require_visible(hwnd)
        provider._check_window(hwnd)
        if win.foreground() != hwnd:
            raise Refused("The scroll area lost focus.")
        item = provider._com(lambda ui: locate(ui, hwnd, hit_test=aiming)[1])
        if item.runtime_id != target.runtime_id or (
            aiming and item.scroll_position != before
        ):
            raise Refused("The scroll area changed.")
        return item

    def aim():
        return current(True).centre()

    point = (
        _preview_click(
            aim,
            lambda x, y: provider._pointer.show(x, y, guard[0], label="Scroll"),
            check,
            lambda: False,
        )
        if guard
        else aim()
    )
    provider.step_check = None
    marker = wheel(win, hwnd, point, direction, check)
    try:

        def watch():
            if guard:
                provider.input_guard.check_since(marker)

        watch()
        if guard:
            provider.input_guard.note_click(marker)
        previous = None
        for delay in (0.12, 0.13, 0.10, 0.15, 0.20, 0.25):
            time.sleep(delay)
            watch()
            after = current(False).scroll_position
            watch()
            moved = after > before if direction == "down" else after < before
            if not moved and after != before:
                break
            if moved and after == previous:
                return {
                    "confirmed": True,
                    "moved": True,
                    "direction": direction,
                    "before_percent": before,
                    "after_percent": after,
                }
            previous = after
    except ComputerError as exc:
        raise NotConfirmed("window", "scroll", direction, str(exc)) from exc
    raise NotConfirmed("window", "scroll", direction, "no verified movement")
