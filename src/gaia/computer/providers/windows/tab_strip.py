# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Verify native tabs whose accessibility provider supplies no runtime ID."""

from dataclasses import replace

from gaia.computer.model import MAX_TAB_ITEMS

from .controls import (
    MAX_CONTROLS_PER_WINDOW,
    SELECT,
    TABITEM,
    looks_secret,
)


def _one_strip(peers):
    """Require a single row or column, allowing small DPI rounding differences."""
    for axis in (0, 1):
        cross = 1 - axis
        boxes = sorted((box for _, box in peers), key=lambda box: box[axis])
        top, bottom = boxes[0][cross], boxes[0][cross + 2]
        if any(
            abs(box[cross] - top) > 2 or abs(box[cross + 2] - bottom) > 2
            for box in boxes
        ):
            continue
        if all(
            right[axis] - left[axis + 2] <= min(12, bottom - top)
            for left, right in zip(boxes, boxes[1:])
        ):
            return True
    return False


def certify(rows, pid):
    """Return the rows with an optional, snapshot-local identity for a tab strip.

    Never guess between strips or across a partial walk. In particular, a
    shared runtime ID of () does not prove two UIA elements are the same.
    """
    if not pid or len(rows) >= MAX_CONTROLS_PER_WINDOW * 3:
        return rows
    tabs = [
        (item, state, el) for item, state, el in rows if item.control_type == TABITEM
    ]
    if not 2 <= len(tabs) <= MAX_TAB_ITEMS:
        return rows
    labels = set()
    selected = []
    peers = []
    for item, state, el in tabs:
        label = " ".join(item.name.casefold().split())
        left, top, right, bottom = item.rect
        if (
            item.runtime_id
            or item.automation_id
            or item.patterns != {SELECT}
            or item.is_password
            or not label
            or label in labels
            or looks_secret(item.name, "")
            or right - left < 4
            or bottom - top < 4
            or state.get("enabled") is not True
            or state.get("offscreen") is not False
            or not isinstance(state.get("selected"), bool)
            or not el
            or el.CurrentProcessId != pid
        ):
            return rows
        # Native controls can share a border pixel, never a hit region.
        for _, (x, y, u, v) in peers:
            if min(right, u) - max(left, x) > 1 and min(bottom, v) - max(top, y) > 1:
                return rows
        labels.add(label)
        peers.append((item.name, item.rect))
        if state["selected"]:
            selected.append(item.name)
    if len(selected) != 1 or not _one_strip(peers):
        return rows
    strip = tuple(peers)
    return [
        (
            (replace(item, tab_peers=strip, tab_selected=selected[0]), state, el)
            if item.control_type == TABITEM
            else (item, state, el)
        )
        for item, state, el in rows
    ]


def target(rows, pid, ident):
    """Rebuild the complete strip for each aim and each selection check."""
    for item, state, el in certify(rows, pid):
        if (
            item.control_type == TABITEM
            and item.name == ident.name
            and item.rect == ident.rect
            and item.tab_peers == ident.tab_peers
        ):
            return el, item, state
    return None


def hits_tab(ui, hit, el, found, pid):
    """Do not rely on CompareElements alone for controls with empty IDs."""
    if (
        not hit
        or hit.CurrentProcessId != pid
        or hit.CurrentControlType != TABITEM
        or hit.CurrentIsPassword
        or hit.CurrentIsOffscreen
        or not hit.CurrentIsEnabled
        or hit.CurrentName != found.name
    ):
        return False
    r = hit.CurrentBoundingRectangle
    return found.rect == (r.left, r.top, r.right, r.bottom) and ui.auto.CompareElements(
        hit, el
    )
