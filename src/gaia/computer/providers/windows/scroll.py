# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One physical wheel notch on a named window, verified by its viewport."""

import time
from dataclasses import replace

from gaia.computer.errors import ComputerError, NotConfirmed, Refused


def _select(candidates, pane):
    if not candidates:
        raise Refused("No visible vertical scroll area in this window.")
    if not pane:
        if len(candidates) != 1:
            raise Refused("More than one visible area can scroll in that window.")
        return candidates[0]
    if pane not in ("left", "right", "top", "bottom"):
        raise Refused("Choose the left, right, top or bottom pane.")
    # Require spatial separation along the requested axis. Do not guess
    # between nested panes, or substitute the only remaining scroll area.
    axis = 0 if pane in ("left", "right") else 1
    reverse = pane in ("right", "bottom")
    ordered = sorted(candidates, key=lambda row: row[1].rect[axis], reverse=reverse)
    el, target, state = ordered[0]
    peers = [item for _, item, _ in ordered[1:]]
    if not peers or any(
        (
            target.rect[axis] < item.rect[axis + 2]
            if reverse
            else target.rect[axis + 2] > item.rect[axis]
        )
        for item in peers
    ):
        raise Refused("Cannot identify a separate scroll area on that side.")
    return (
        el,
        replace(
            target,
            name=pane.title() + " scroll area",
            scroll_pane=pane,
            scroll_peers=tuple(
                sorted((item.runtime_id, item.scroll_position) for item in peers)
            ),
        ),
        state,
    )


def _hit_belongs(ui, el, point):
    # List rows and text can be the deepest hit. Never wheel through
    # another scroll pane or a field that might change its value.
    u = ui.U
    hit = ui.auto.ElementFromPoint(u.tagPOINT(*point))
    for _ in range(12):
        if not hit:
            return False
        if ui.auto.CompareElements(hit, el):
            return True
        if hit.CurrentControlType in (
            u.UIA_ComboBoxControlTypeId,
            u.UIA_EditControlTypeId,
            u.UIA_SpinnerControlTypeId,
        ) or hit.GetCurrentPropertyValue(u.UIA_IsRangeValuePatternAvailablePropertyId):
            return False
        if hit.GetCurrentPropertyValue(u.UIA_IsScrollPatternAvailablePropertyId):
            nested = hit.GetCurrentPattern(u.UIA_ScrollPatternId).QueryInterface(
                u.IUIAutomationScrollPattern
            )
            if nested.CurrentVerticallyScrollable:
                return False
        hit = ui.auto.ControlViewWalker.GetParentElement(hit)
    return False


def locate(ui, hwnd, *, pane="", hit_test=False):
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
    el, target, state = _select(candidates, pane)
    if hit_test and not _hit_belongs(ui, el, target.centre()):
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
        live = provider._com(lambda ui: locate(ui, hwnd, pane=target.scroll_pane)[1])
        if (
            live.scroll_peers != target.scroll_peers
            or live.runtime_id != target.runtime_id
            or live.scroll_position != before
        ):
            raise Refused("The scroll area changed.")
        return {
            "confirmed": True,
            "moved": False,
            **({"pane": target.scroll_pane} if target.scroll_pane else {}),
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
        item = provider._com(
            lambda ui: locate(ui, hwnd, pane=target.scroll_pane, hit_test=aiming)[1]
        )
        if (
            item.scroll_peers != target.scroll_peers
            or item.runtime_id != target.runtime_id
            or (aiming and item.scroll_position != before)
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
                    **({"pane": target.scroll_pane} if target.scroll_pane else {}),
                    "direction": direction,
                    "before_percent": before,
                    "after_percent": after,
                }
            previous = after
    except ComputerError as exc:
        raise NotConfirmed("window", "scroll", direction, str(exc)) from exc
    raise NotConfirmed("window", "scroll", direction, "no verified movement")
