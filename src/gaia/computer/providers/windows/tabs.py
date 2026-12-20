# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reorder horizontal Windows tabs and confirm the complete visible order."""

import time
from contextlib import nullcontext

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


def read(ui, hwnd, *, single=False):
    from gaia.computer.providers.windows.controls import TABITEM

    rows = [
        (i, e) for i, _, e in ui.walk(hwnd, listing=True) if i.control_type == TABITEM
    ]
    rows.sort(key=lambda row: row[0].rect[0])
    if not rows or (not single and len(rows) < 2):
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
    check_hits(ui, ((start, rows[old][1]), (end, rows[index][1])))
    return expected, (start, end)


def check_hits(ui, targets):
    for point, el in targets:
        hit = ui.auto.ElementFromPoint(ui.U.tagPOINT(*point))
        if hit and hit.CurrentControlType == ui.U.UIA_TextControlTypeId:
            hit = ui.auto.ControlViewWalker.GetParentElement(hit)
        if not hit or not ui.auto.CompareElements(hit, el):
            raise Refused("A tab is covered or the pointer would hit another control.")


def transfer_plan(left, right, source, anchor, side):
    """IDs change on transfer. Retain the identities of every other tab."""
    if side not in ("before", "after"):
        raise Refused("Specify before or after the destination tab.")
    for items, target in ((left, source), (right, anchor)):
        by_id = {i.runtime_id: i for i in items}
        match = by_id.get(target.runtime_id)
        if (
            len(by_id) != len(items)
            or match is None
            or match.name != target.name
            or "reorder" not in match.actions
            or sum(i.name == target.name for i in (*left, *right)) != 1
        ):
            raise Refused(
                "The tab is missing or ambiguous. Inspect both windows again."
            )
    remaining = [i.runtime_id for i in left if i.runtime_id != source.runtime_id]
    order = [i.runtime_id for i in right]
    index = order.index(anchor.runtime_id) + int(side == "after")
    return remaining, order, index, source.name


def arrival(expected, left, right):
    """Distinguish a transfer to the wrong slot from an uncertain drop."""
    remaining, order, _, name = expected
    if [i.runtime_id for i in left] != remaining or len(right) != len(order) + 1:
        return None
    candidates = [(n, i) for n, i in enumerate(right) if i.name == name]
    if len(candidates) != 1:
        return None
    index, item = candidates[0]
    if (
        item.runtime_id in order
        or "reorder" not in item.actions
        or [i.runtime_id for j, i in enumerate(right) if j != index] != order
    ):
        return None
    return index, item


def aim_transfer(ui, hwnd, dest, source, anchor, side):
    left = read(ui, hwnd, single=True)
    right = read(ui, dest, single=True)
    expected = transfer_plan(
        [i for i, _ in left], [i for i, _ in right], source, anchor, side
    )
    moving, first = next(row for row in left if row[0].runtime_id == source.runtime_id)
    target, last = next(row for row in right if row[0].runtime_id == anchor.runtime_id)
    start = moving.centre()
    l, _, r, _ = target.rect
    inset = max(40, (r - l) // 4)
    end = (l + inset if side == "before" else r - inset, target.centre()[1])
    check_hits(ui, ((start, first), (end, last)))
    return expected, (start, end)


def reorder(provider, hwnd, source, anchor, side, destination=None):
    dest = destination or hwnd
    transfer = dest != hwnd
    guard, win = provider.input_guard, provider.win
    if not guard or not win.ensure_dpi_aware():
        raise Refused("Moving tabs requires an interactive DPI-aware desktop.")
    check = guard.begin()
    was_front = win.foreground() == hwnd
    if not provider.focus_window(hwnd, check):
        raise Refused("Cannot bring the tab strip to the front.")
    if not was_front:
        time.sleep(0.2)

    def window_rect(handle):
        rect = win.wt.RECT()
        if not win.user32.GetWindowRect(handle, win.ctypes.byref(rect)):
            raise Refused("Tab window unavailable.")
        return rect.left, rect.top, rect.right, rect.bottom

    def frames():
        return (
            (window_rect(hwnd), window_rect(dest)) if transfer else (window_rect(hwnd),)
        )

    initial = frames()
    bounds = tuple(
        fn(coords) for fn, coords in zip((min, min, max, max), zip(*initial))
    )
    expected, points = provider._com(
        lambda ui: (
            aim_transfer(ui, hwnd, dest, source, anchor, side)
            if transfer
            else aim(ui, hwnd, source, anchor, side)
        )
    )
    check()
    if frames() != initial:
        raise Refused("The tab window moved. Inspect it again.")
    if not points:
        return {"confirmed": True, "changed": False, "detail": "Already in that order."}
    start, end = [(x - bounds[0], y - bounds[1]) for x, y in points]

    def fixed():
        if frames() != initial:
            raise Refused("The tab window moved.")
        return bounds

    def observe(ui):
        if not transfer:
            order = [i.runtime_id for i, _ in read(ui, hwnd)]
            return (0, source) if order == expected else None
        left = (
            [i for i, _ in read(ui, hwnd, single=True)] if win.is_window(hwnd) else []
        )
        right = [i for i, _ in read(ui, dest, single=True)]
        return arrival(expected, left, right)

    try:
        remote = win.user32.GetSystemMetrics(0x1000)  # SM_REMOTESESSION
        with nullcontext() if remote else device_activity.activity() as activity:
            gestures.drag(
                win,
                hwnd,
                fixed,
                start,
                end,
                guard,
                check=check,
                activity=activity,
                destination=dest if transfer else None,
            )
        last = None
        for delay in (0.18, 0.12, 0.18, 0.25, 0.30):
            time.sleep(delay)
            if win.foreground() not in (hwnd, dest):
                break
            try:
                result = provider._com(observe)
            except Refused:
                # Animated tab strips briefly overlap or leave gaps.
                last = None
                continue
            if not result:
                last = None
                continue
            index, item = result
            key = (index, item.runtime_id)
            if key != last:
                last = key
                continue
            if transfer and index != expected[2]:
                # WinUI sometimes appends a dropped tab. Its arrival in
                # this window is proven. Finish the local ordering once,
                # without ever repeating the inter-window drag.
                # The regular input guard at the start of reorder waits
                # through any extra WinUI notifications after the drop.
                provider._check_window(dest)
                if provider._require_visible(dest) != "notepad":
                    break
                placed = reorder(provider, dest, item, anchor, side)
                placed["transferred"] = True
                placed["changed"] = True
                placed["positioned"] = True
                return placed
            return {
                "confirmed": True,
                "changed": True,
                "transferred": transfer,
                "detail": "Verified the new tab order twice. Do not repeat.",
            }
    except (Cancelled, UserInterrupted):
        raise
    except Exception as exc:
        raise NotConfirmed("tab strip", "reorder", side, str(exc)) from exc
    raise NotConfirmed("tab strip", "reorder", side, "order not verified")
