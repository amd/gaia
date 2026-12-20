# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reorder horizontal Windows tabs and confirm the complete visible order."""

import time

from gaia.computer.errors import Cancelled, NotConfirmed, Refused, UserInterrupted
from gaia.computer.providers.windows import device_activity, gestures


def plan(order, source, anchor, side):
    """Aim at the last crossed tab, which need not be the anchor."""
    if (
        side not in ("before", "after")
        or source == anchor
        or source not in order
        or anchor not in order
        or len(set(order)) != len(order)
    ):
        raise Refused("Choose two distinct tabs from the same tab strip.")
    result = list(order)
    result.remove(source)
    index = result.index(anchor) + int(side == "after")
    result.insert(index, source)
    return result, index


def read(ui, hwnd):
    from gaia.computer.providers.windows.controls import TABITEM

    rows = [
        (i, e) for i, _, e in ui.walk(hwnd, listing=True) if i.control_type == TABITEM
    ]
    rows.sort(key=lambda row: row[0].rect[0])
    if len(rows) < 2:
        raise Refused("Two visible tabs are required.")
    walker = ui.auto.ControlViewWalker
    parent = walker.GetParentElement(rows[0][1])
    if not parent:
        raise Refused("Cannot identify the tab strip.")
    previous = None
    for item, el in rows:
        l, t, r, b = item.rect
        owner = walker.GetParentElement(el)
        if (
            not item.runtime_id
            or not owner
            or not ui.auto.CompareElements(parent, owner)
            or r - l < 90
            or b - t < 16
            or abs(item.centre()[1] - rows[0][0].centre()[1]) > 4
            or (previous is not None and not -12 <= l - previous <= 30)
        ):
            raise Refused("The tabs do not form a single visible horizontal strip.")
        previous = r
    return rows


def aim(ui, hwnd, source, anchor, side):
    rows = read(ui, hwnd)
    order = [i.runtime_id for i, _ in rows]
    expected, index = plan(order, source.runtime_id, anchor.runtime_id, side)
    for listed in (source, anchor):
        live = rows[order.index(listed.runtime_id)][0]
        if live.name != listed.name or "reorder" not in live.actions:
            raise Refused("The tabs changed. Inspect them again.")
    if order == expected:
        return expected, None
    old = order.index(source.runtime_id)
    start = rows[old][0].centre()
    item = rows[index][0]
    left, _, right, _ = item.rect
    inset = max(40, (right - left) // 4)
    end = (left + inset if index < old else right - inset, item.centre()[1])
    for point, el in ((start, rows[old][1]), (end, rows[index][1])):
        hit = ui.auto.ElementFromPoint(ui.U.tagPOINT(*point))
        if hit and hit.CurrentControlType == ui.U.UIA_TextControlTypeId:
            hit = ui.auto.ControlViewWalker.GetParentElement(hit)
        if not hit or not ui.auto.CompareElements(hit, el):
            raise Refused("A tab is covered or the pointer would hit another control.")
    return expected, (start, end)


def reorder(provider, hwnd, source, anchor, side):
    guard, win = provider.input_guard, provider.win
    if not guard or not win.ensure_dpi_aware():
        raise Refused("Moving tabs requires an interactive DPI-aware desktop.")
    check = guard.begin()
    was_front = win.foreground() == hwnd
    if not provider.focus_window(hwnd, check):
        raise Refused("Cannot bring the tab strip to the front.")
    if not was_front:
        time.sleep(0.2)

    def surface():
        rect = win.wt.RECT()
        if not win.user32.GetWindowRect(hwnd, win.ctypes.byref(rect)):
            raise Refused("Tab window unavailable.")
        return rect.left, rect.top, rect.right, rect.bottom

    bounds = surface()
    expected, points = provider._com(lambda ui: aim(ui, hwnd, source, anchor, side))
    check()
    if surface() != bounds:
        raise Refused("The tab window moved. Inspect it again.")
    if not points:
        return {"confirmed": True, "changed": False, "detail": "Already in that order."}
    start, end = [(x - bounds[0], y - bounds[1]) for x, y in points]

    def fixed():
        if surface() != bounds:
            raise Refused("The tab window moved.")
        return bounds

    try:
        if win.user32.GetSystemMetrics(0x1000):  # SM_REMOTESESSION
            gestures.drag(win, hwnd, fixed, start, end, guard, check=check)
        else:
            with device_activity.activity() as activity:
                gestures.drag(
                    win, hwnd, fixed, start, end, guard, check=check, activity=activity
                )
        stable = 0
        for delay in (0.18, 0.12, 0.18, 0.25, 0.30):
            time.sleep(delay)
            if win.foreground() != hwnd:
                break
            # Tab animations briefly overlap or leave gaps. Only retry the
            # observation, never the gesture.
            try:
                order = provider._com(
                    lambda ui: [i.runtime_id for i, _ in read(ui, hwnd)]
                )
            except Refused:
                stable = 0
                continue
            stable = stable + 1 if order == expected else 0
            if stable == 2:
                return {
                    "confirmed": True,
                    "changed": True,
                    "detail": "Verified the new tab order twice. Do not repeat.",
                }
    except (Cancelled, UserInterrupted):
        raise
    except Exception as exc:
        raise NotConfirmed("tab strip", "reorder", side, str(exc)) from exc
    raise NotConfirmed("tab strip", "reorder", side, "order not verified")
