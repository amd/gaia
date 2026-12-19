# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
from types import SimpleNamespace

import pytest

from gaia.computer.errors import Refused
from gaia.computer.providers.windows.managed_site import ManagedSite, calendar_prices


def test_grid_preserves_ties_and_ignores_unrelated_flight_cards():
    data = calendar_prices(
        [
            "$1,200, Jan 20 to Feb 1",
            "$58, cheapest price, Jan 22 to Jan 28, selected",
            "Flight from $10 on Jan 20 to Jan 25",
            "$58, Jan 24 to Jan 28",
            "$58, Jan 24 to Jan 28",
        ]
    )
    assert data == {
        "visible_pairs": 3,
        "lowest_first": [
            "$58, Jan 22 to Jan 28",
            "$58, Jan 24 to Jan 28",
            "$1200, Jan 20 to Feb 1",
        ],
    }


def test_inconsistent_grids_are_not_summarized():
    assert calendar_prices(["$58, Jan 22 to Jan 28", "$57, Jan 22 to Jan 28"]) is None
    assert calendar_prices(["$58, Jan 22 to Jan 28", "£60, Jan 21 to Jan 28"]) is None
    assert calendar_prices(["$58", "Jan 22 to Jan 28"]) is None


def test_managed_window_requires_same_live_process_and_handle():
    site = ManagedSite("https://example.org")
    site.process = SimpleNamespace(pid=55, poll=lambda: None)
    site.hwnd = 42
    assert site.owns(42, 55)
    assert not site.owns(42, 9)
    assert not site.owns(5, 55)
    site.process.poll = lambda: 0
    assert not site.owns(42, 55)


@pytest.mark.parametrize(
    "bad", ["file:///local", "http://example.org", "https://user@example.org/"]
)
def test_rejects_invalid_managed_site(bad):
    with pytest.raises(Refused):
        ManagedSite(bad)


def test_loading_calendar_is_not_a_zero_fare():
    from gaia.computer.providers.windows.managed_site import pending_calendar

    labels = ["Dates", "Departure", "Return", "0000", "0000"]
    assert not pending_calendar(labels)
    assert pending_calendar(labels + ["0000"] * 49)
    assert not pending_calendar(["0000"] * 49)
    assert calendar_prices(labels + ["0000"] * 49) is None


def test_overlay_allocates_only_edge_pixels():
    from gaia.computer.providers.windows.pointer import _edge_boxes

    for width, height, dpi in ((1691, 1365, 96), (3840, 2160, 144)):
        edges = _edge_boxes((width, height), dpi)
        assert sum((r - l) * (b - t) for l, t, r, b in edges) < width * height * 0.05
