# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reorder tabs using current identities, never remembered coordinates."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gaia.computer.errors import Refused
from gaia.computer.providers.windows import controls as c
from gaia.computer.providers.windows import tabs


def test_all_moves_preserve_other_tabs_and_are_idempotent():
    for n in range(2, 18):
        order = list(range(n))
        for source in order:
            for anchor in order:
                if source == anchor:
                    continue
                for side in ("before", "after"):
                    new, index = tabs.plan(order, source, anchor, side)
                    assert new[index] == source
                    assert new.index(anchor) == index + (1 if side == "before" else -1)
                    assert [x for x in new if x != source] == [
                        x for x in order if x != source
                    ]
                    assert tabs.plan(new, source, anchor, side) == (new, index)


@pytest.mark.parametrize(
    "args",
    [
        ([1, 1], 1, 2, "after"),
        ([1, 2], 1, 1, "after"),
        ([1, 2], 1, 3, "before"),
        ([1, 2], 1, 2, "over"),
        ([1, 2, 2], 1, 2, "before"),
    ],
)
def test_invalid_moves(args):
    with pytest.raises(Refused):
        tabs.plan(*args)


def strip():
    ui = Mock()
    items = [
        c.Identity(
            name=str(n),
            runtime_id=(n,),
            class_name="ListViewItem",
            patterns=frozenset({c.SELECT}),
            control_type=c.TABITEM,
            rect=(n * 160, 0, (n + 1) * 160, 32),
        )
        for n in range(4)
    ]
    elements = [
        SimpleNamespace(CurrentControlType=c.TABITEM, name=i.name) for i in items
    ]
    ui.walk.return_value = [
        (item, {}, e) for item, e in reversed(list(zip(items, elements)))
    ]
    ui.auto.ControlViewWalker.GetParentElement.return_value = "strip"
    ui.auto.CompareElements.side_effect = lambda a, b: a == b
    ui.U.tagPOINT.side_effect = lambda x, y: (x, y)
    ui.auto.ElementFromPoint.side_effect = lambda p: elements[p[0] // 160]
    ui.U.UIA_TextControlTypeId = c.TEXT
    return ui, items


def test_aim_crosses_only_intervening_tabs():
    ui, items = strip()
    expected, points = tabs.aim(ui, 10, items[0], items[3], "before")
    assert points == ((80, 16), (440, 16))
    assert expected == [(1,), (2,), (0,), (3,)]
    expected, points = tabs.aim(ui, 10, items[3], items[0], "after")
    assert points == ((560, 16), (200, 16))
    assert expected == [(0,), (3,), (1,), (2,)]


@pytest.mark.parametrize(
    "case", ["other_parent", "covered", "renamed", "duplicate", "row", "gap"]
)
def test_stale_or_ambiguous_tab_strips(case):
    ui, items = strip()
    source = items[0]
    if case == "other_parent":
        ui.auto.ControlViewWalker.GetParentElement.side_effect = lambda item: item.name
    if case == "renamed":
        source = replace(source, name="old")
    if case == "duplicate":
        ui.walk.return_value[0] = (replace(items[3], runtime_id=(0,)), {}, items[3])
    if case in ("row", "gap"):
        x = 480 if case == "row" else 700
        ui.walk.return_value[0] = (
            replace(
                items[3],
                rect=(x, 50, x + 160, 82) if case == "row" else (x, 0, x + 160, 32),
            ),
            {},
            items[3],
        )
    if case == "covered":
        ui.auto.ElementFromPoint.side_effect = None
        ui.auto.ElementFromPoint.return_value = SimpleNamespace(
            CurrentControlType=c.BUTTON
        )
    with pytest.raises(Refused):
        tabs.aim(ui, 10, source, items[2], "after")


def test_window_move_requires_fresh_positions():
    ui, items = strip()
    ui.walk.return_value = [
        (replace(i, rect=(l + 240, t + 50, r + 240, b + 50)), state, element)
        for i, state, element in ui.walk.return_value
        for l, t, r, b in (i.rect,)
    ]
    hits = [ui.walk.return_value[-1][2], ui.walk.return_value[0][2]]
    ui.auto.ElementFromPoint.side_effect = hits
    _, points = tabs.aim(ui, 10, items[0], items[3], "after")
    assert points == ((320, 66), (840, 66))
