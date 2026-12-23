# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
from types import SimpleNamespace

import pytest

from gaia.computer.errors import Refused
from gaia.computer.providers.windows.managed_site import ManagedSite, calendar_prices


@pytest.mark.parametrize(
    "dates",
    [
        "2027-02-29 2027-03-01",
        "2027-03-31 2027-03-01",
        "2027-01-01",
        "2027-01-02 2027-02-02&extra",
    ],
)
def test_dated_route_requires_two_ordered_calendar_dates(dates):
    from gaia.computer.providers.windows.managed_site import flight_request

    with pytest.raises(Refused):
        flight_request("JFK to SFO " + dates)


def test_dated_route_only_matches_exact_results():
    from gaia.computer.providers.windows.managed_site import flight_request

    flight = flight_request("JFK to SFO 2028-02-29 2028-03-01")
    assert "on%202028-02-29%20returning%202028-03-01" in flight.url
    search = {"from": "New York JFK", "to": "San Francisco SFO", "trip": "Round trip"}
    assert not flight.matches(search)
    search["dates_iso"] = ["2028-02-29", "2028-03-01"]
    assert flight.matches(search)
    assert not flight.matches(dict(search, to="Oakland OAK"))
    assert not flight.matches(dict(search, dates_iso=["2028-02-28", "2028-03-01"]))
    assert not flight.matches(dict(search, trip="One way"))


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
        "selected": "Jan 22 to Jan 28",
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


@pytest.mark.parametrize(
    "outcome",
    [
        "loaded",
        "stale",
        "changed",
        "interrupt",
        "focus",
        "foreign",
        "repaint",
        "gone",
        "repaint_interrupted",
    ],
)
def test_refresh_requires_new_document_and_unchanged_trip(monkeypatch, outcome):
    from unittest.mock import Mock

    from gaia.computer.providers.windows import managed_site

    site = ManagedSite("https://www.google.com/travel/flights")
    site.hwnd = 23
    site.process = Mock(pid=83)
    site.process.poll.return_value = None
    controls = Mock(managed_site=site)
    controls.win.pid.return_value = 84 if outcome == "foreign" else 83
    controls.win.elevated.return_value = False
    controls.win.foreground.return_value = 24 if outcome == "focus" else 23
    before = dict(
        trip="Round trip",
        to="Las Vegas LAS",
        dates_iso=["2027-01-23", "2027-01-28"],
        results_status="loaded",
        lowest_listed_round_trip_usd=111,
    )
    before["from"] = "Seattle SEA"
    after = dict(before, lowest_listed_round_trip_usd=109)
    if outcome == "changed":
        after["dates_iso"] = ["2027-01-24", "2027-01-28"]
    reads = [
        ((1,), before["dates_iso"]),
        ((1,), before),
        ((2,), dict(after, dates_iso=None)),
        ((2,), after),
    ]
    if outcome in ("repaint", "gone", "repaint_interrupted"):
        reads.insert(0, managed_site.NotFound("control", "Chrome repainted"))
        if outcome == "gone":
            reads.insert(0, managed_site.NotFound("control", "Chrome repainted again"))
    controls._com.side_effect = reads
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, 0, 8] if outcome == "stale" else [0] * 8
    monkeypatch.setattr(managed_site, "time", clock)
    if outcome in ("interrupt", "repaint_interrupted"):
        controls.input_guard.begin.return_value.side_effect = Refused("interrupted")
    flight = managed_site.flight_request("SEA to LAS")
    if outcome in ("loaded", "repaint"):
        result = site.refresh(controls, flight)
        assert result["flight_search"] == after and result["confirmed"]
    else:
        with pytest.raises(Refused):
            site.refresh(controls, flight)
    assert controls.win.reload_flights.call_count == (
        0 if outcome in ("interrupt", "foreign", "gone", "repaint_interrupted") else 1
    )


@pytest.mark.parametrize("start", ["Jan 23", "Jan 24"])
def test_refresh_keeps_applied_grid_dates_and_refuses_preview(monkeypatch, start):
    from unittest.mock import Mock

    from gaia.computer.providers.windows import managed_site

    site = ManagedSite("https://www.google.com/travel/flights")
    site.hwnd = 23
    site.process = Mock(pid=83)
    site.process.poll.return_value = None
    controls = Mock(managed_site=site)
    controls.win.pid.return_value = 83
    controls.win.elevated.return_value = False
    controls.win.foreground.return_value = 23
    ui = Mock()
    ui.document_root.return_value.GetRuntimeId.side_effect = [(1,), (2,)]
    item = SimpleNamespace(
        name=f"$111, {start} to Jan 28, selected", role="button", is_password=False
    )
    ui.walk.return_value = [(item, {}, None)]
    controls._com.side_effect = lambda fn, **kwargs: fn(ui)
    search = dict(
        trip="Round trip",
        dates_iso=["2027-01-23", "2027-01-28"],
        results_status="loaded",
    )
    monkeypatch.setattr(managed_site, "flight_search", lambda rows: search)
    if start == "Jan 24":
        with pytest.raises(Refused, match="selection"):
            site.refresh(controls, Mock())
        controls.win.reload_flights.assert_not_called()
    else:
        assert site.refresh(controls, Mock())["confirmed"]


@pytest.mark.parametrize(
    "case", ["ok", "foreign", "changed", "missing", "duplicate", "partial", "after"]
)
def test_refresh_stalled_grid_requires_exact_document_and_selection(monkeypatch, case):
    from unittest.mock import Mock

    from gaia.computer.providers.windows import managed_site

    flight = managed_site.flight_request("SEA to LAS 2027-01-23 2027-01-28")
    site = ManagedSite(flight.url)
    site.hwnd = 23
    site.process = Mock(pid=83)
    site.process.poll.return_value = None
    controls = Mock(managed_site=site)
    controls.win.pid.return_value = 83
    controls.win.elevated.return_value = False
    controls.win.foreground.return_value = 23
    ui = Mock()
    root = ui.document_root.return_value
    root.GetRuntimeId.side_effect = [(1,), (2,)]
    root.GetCurrentPropertyValue.return_value = flight.url + (
        "#other" if case == "foreign" else ""
    )
    start = "Jan 24" if case == "changed" else "Jan 23"
    label = f"Loading prices, {start} to Jan 28"
    labels = [label if case == "missing" else label + ", selected"]
    if case == "duplicate":
        labels *= 2
    if case == "partial":
        labels.append("Where to? Portland PDX")
    ui.walk.return_value = [
        (SimpleNamespace(name=name, role="group", is_password=False), {}, None)
        for name in labels
    ]
    controls._com.side_effect = lambda fn, **kwargs: fn(ui)
    after = {
        "trip": "Round trip",
        "from": "Seattle SEA",
        "to": "Las Vegas LAS",
        "dates_iso": list(flight.dates),
        "results_status": "loaded",
    }
    if case == "after":
        after["to"] = "Portland PDX"
    monkeypatch.setattr(managed_site, "flight_search", Mock(side_effect=[None, after]))
    if case == "ok":
        assert site.refresh(controls, flight)["flight_search"] == after
    else:
        with pytest.raises(Refused):
            site.refresh(controls, flight)
    assert controls.win.reload_flights.call_count == int(case in ("ok", "after"))
    assert ui.walk.call_args_list[0].kwargs["include_groups"] is True
    if case in ("ok", "after"):
        assert ui.walk.call_args_list[1].kwargs["include_groups"] is False


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "foreign",
        "wrong_path",
        "undated",
        "wrong_route",
        "wrong_day",
        "missing_return",
        "changed_after",
        "missing_year_after",
        "tab_ok",
        "tab_no_prior",
        "tab_old_cards",
        "tab_other_url",
        "tab_other_day",
        "tab_conflict",
        "tab_unselected",
    ],
)
def test_refresh_failed_dated_search_requires_matching_fields_and_new_evidence(
    monkeypatch, case
):
    from unittest.mock import Mock

    from gaia.computer.providers.windows import managed_site

    request = "SEA to LAS"
    if case != "undated":
        request += " 2027-01-23 2027-01-28"
    flight = managed_site.flight_request(request)
    site = ManagedSite(flight.url)
    site.hwnd = 23
    site.process = Mock(pid=83)
    site.process.poll.return_value = None
    controls = Mock(managed_site=site)
    controls.win.pid.return_value = 83
    controls.win.elevated.return_value = False
    controls.win.foreground.return_value = 23
    ui = Mock()
    root = ui.document_root.return_value
    root.GetRuntimeId.side_effect = [(1,), (2,)]
    root.GetCurrentPropertyValue.return_value = {
        "foreign": "https://example.org/travel/flights/search",
        "wrong_path": "https://www.google.com/search",
    }.get(case, "https://www.google.com/travel/flights/search?q=trip")
    ui.walk.return_value = []
    controls._com.side_effect = lambda fn, **kwargs: fn(ui)
    before = {
        "trip": "Round trip",
        "from": "Seattle SEA",
        "to": "Portland PDX" if case == "wrong_route" else "Las Vegas LAS",
        "departure": "Sun, Jan 24" if case == "wrong_day" else "Sat, Jan 23",
        "return": None if case == "missing_return" else "Thu, Jan 28",
        "results_status": "error",
    }
    after = dict(before, results_status="loaded", dates_iso=list(flight.dates))
    if case == "changed_after":
        after["dates_iso"][0] = "2027-01-24"
    if case == "missing_year_after":
        after.pop("dates_iso")
    prior = ()
    if case.startswith("tab_"):
        after.pop("dates_iso")
        after["lowest_listed_round_trip_usd"] = 100
        after["cheapest_matches_listing"] = case != "tab_old_cards"
        if case != "tab_no_prior":
            prior = flight.dates
        tab = SimpleNamespace(
            role="tab", name="Cheapest from 100 US dollars", is_password=False
        )
        rows = [(tab, {"selected": case != "tab_unselected"}, None)]
        if case == "tab_conflict":
            rows.append(
                (
                    SimpleNamespace(
                        role="button",
                        name="Track prices from Seattle to Las Vegas departing 2032-01-23 and returning 2032-01-28",
                        is_password=False,
                    ),
                    {},
                    None,
                )
            )
        ui.walk.side_effect = [[], rows]
        if case == "tab_other_day":
            after["return"] = "Fri, Jan 29"
        if case == "tab_other_url":
            url = root.GetCurrentPropertyValue.return_value
            root.GetCurrentPropertyValue.side_effect = [url, url + "2"]
    monkeypatch.setattr(
        managed_site, "flight_search", Mock(side_effect=[before, after])
    )
    clock = Mock()
    clock.monotonic.side_effect = [0, 0, 0, 8]
    monkeypatch.setattr(managed_site, "time", clock)
    if case == "ok":
        assert site.refresh(controls, flight)["flight_search"] == after
    elif case == "tab_ok":
        result = site.refresh(controls, flight, verified_dates=prior)["flight_search"]
        assert result["dates_iso"] == list(flight.dates)
        assert result["lowest_listed_round_trip_usd"] == 100
        assert "Previously verified" in result["date_source"]
    else:
        with pytest.raises(Refused):
            site.refresh(controls, flight, verified_dates=prior)
    assert controls.win.reload_flights.call_count == int(
        case.startswith("tab_") or case in {"ok", "changed_after", "missing_year_after"}
    )


def test_refresh_sends_only_f5_when_focused_without_modifiers():
    import ctypes
    from ctypes import wintypes
    from unittest.mock import Mock

    from gaia.computer.providers.windows.controls import _Win32

    win = _Win32.__new__(_Win32)
    win.ctypes, win.wt, win.user32 = ctypes, wintypes, Mock()
    win.foreground = Mock(return_value=77)
    win.user32.GetAsyncKeyState.return_value = 0
    with pytest.raises(Refused, match="focus"):
        win.reload_flights(12, Mock())
    win.user32.GetAsyncKeyState.return_value = 0x8000
    with pytest.raises(Refused, match="held"):
        win.reload_flights(77, Mock())
    win.user32.SendInput.assert_not_called()
    win.user32.GetAsyncKeyState.return_value = 0
    win.user32.SendInput.return_value = 2
    win.reload_flights(77, Mock())
    count, buffer, size = win.user32.SendInput.call_args.args
    assert count == 2 and size == ctypes.sizeof(win._input_type())
    assert [(e.type, e.u.ki.wVk, e.u.ki.dwFlags) for e in buffer._obj] == [
        (1, 0x74, 0),
        (1, 0x74, 2),
    ]


def test_click_builds_one_move_and_stationary_press_release(monkeypatch):
    import ctypes
    from ctypes import wintypes
    from unittest.mock import Mock

    from gaia.computer.providers.windows import input_guard
    from gaia.computer.providers.windows.controls import _Win32

    monkeypatch.setattr(input_guard, "last_input", lambda: (1, 0))
    win = _Win32.__new__(_Win32)
    win.ctypes, win.wt, win.user32 = ctypes, wintypes, Mock()
    win.user32.GetAsyncKeyState.return_value = 0
    win.user32.GetSystemMetrics.side_effect = [0, 0, 101, 101]
    win.user32.GetAncestor.return_value = 77
    win.user32.SendInput.return_value = 3
    events = []
    monkeypatch.setattr("time.sleep", lambda delay: events.append(("wait", delay)))
    win.click(50, 100, 77, on_sent=lambda marker: events.append(("pulse", marker)))
    assert events == [("pulse", 1), ("wait", 0.09)]
    count, buffer, size = win.user32.SendInput.call_args.args
    assert count == 3 and size == ctypes.sizeof(win._input_type())
    assert [(e.type, e.u.mi.dx, e.u.mi.dy, e.u.mi.dwFlags) for e in buffer._obj] == [
        (0, 32768, 65211, 0xC001),
        (0, 0, 0, 2),
        (0, 0, 0, 4),
    ]


def test_fixed_stay_grid_excludes_cheaper_wrong_lengths_and_keeps_ties():
    from gaia.computer.providers.windows.managed_site import fixed_stay_grid

    grid = calendar_prices(
        [
            "$58, Jan 22 to Jan 28",
            "$58, Jan 24 to Jan 28, selected",
            "$63, Jan 21 to Jan 28",
            "$111, Jan 23 to Jan 28",
            "$88, Jan 24 to Jan 29",
            "$88, Jan 25 to Jan 30",
        ]
    )
    result = fixed_stay_grid(grid, 5)
    assert result["grid_priced_pairs"] == grid["visible_pairs"] == 6
    assert result["visible_pairs"] == 3 and "selected" not in result
    assert result["lowest_first"] == [
        "$88, Jan 24 to Jan 29",
        "$88, Jan 25 to Jan 30",
        "$111, Jan 23 to Jan 28",
    ]
    assert fixed_stay_grid(grid, 4)["selected"] == "Jan 24 to Jan 28"
    assert not fixed_stay_grid(grid, 8)["lowest_first"]
    assert fixed_stay_grid(grid, None) is grid


def test_compare_stays_keeps_cheaper_fares_on_their_own_dates():
    from gaia.computer.providers.windows.managed_site import compared_stay_grid

    grid = calendar_prices(
        [
            "Fri",
            "Jan 22",
            "Sat",
            "Jan 23",
            "Sun",
            "Jan 24",
            "$58, Jan 22 to Jan 28",
            "$88, Jan 22 to Jan 29",
            "$112, Jan 22 to Jan 26",
            "$112, Jan 22 to Jan 27",
            "$157, Jan 23 to Jan 27",
            "$111, Jan 23 to Jan 28",
            "$58, Jan 24 to Jan 28",
        ]
    )
    result = compared_stay_grid(grid, [4, 5])
    assert result["matches_by_nights"] == {"4": 3, "5": 2}
    assert result["grid_priced_pairs"] == grid["visible_pairs"] == 7
    assert result["lowest_first"] == [
        "4 nights | Sun Jan 24 to Jan 28 | $58",
        "5 nights | Sat Jan 23 to Jan 28 | $111",
        "4 nights | Fri Jan 22 to Jan 26 | $112",
        "5 nights | Fri Jan 22 to Jan 27 | $112",
        "4 nights | Sat Jan 23 to Jan 27 | $157",
    ]


def test_compare_stays_does_not_guess_when_year_or_weekday_is_missing():
    from gaia.computer.providers.windows.managed_site import compared_stay_grid

    grid = calendar_prices(["$91, Dec 30 to Jan 4", "$83, Feb 26 to Mar 3"])
    result = compared_stay_grid(grid, [5, 6])
    assert result["lowest_first"] == ["5 nights | Dec 30 to Jan 4 | $91"]
    assert result["matches_by_nights"] == {"5": 1, "6": 0}
    assert "could not be verified" in result["comparison"]
    for invalid in ([1], [1, 1], [True, 2], [0, 4]):
        with pytest.raises(ValueError):
            compared_stay_grid(grid, invalid)


def test_fixed_stay_grid_rollover_and_uncertain_february():
    from gaia.computer.providers.windows.managed_site import fixed_stay_grid

    grid = calendar_prices(["$91, Dec 30 to Jan 4", "$83, Feb 26 to Mar 3"])
    result = fixed_stay_grid(grid, 5)
    assert result["unverified_stay_lengths"] == 1
    assert result["lowest_first"] == ["$91, Dec 30 to Jan 4"]
    assert fixed_stay_grid(dict(grid, year=2027), 5)["visible_pairs"] == 2
    assert fixed_stay_grid(dict(grid, year=2028), 5)["visible_pairs"] == 1


def test_loading_calendar_is_not_a_zero_fare():
    from gaia.computer.providers.windows.managed_site import pending_calendar

    labels = ["Dates", "Departure", "Return", "0000", "0000"]
    assert pending_calendar(["Loading prices, Jan 20 to Jan 28"])
    assert not pending_calendar(["Loading prices", "Jan 20 to Jan 28"])
    assert not pending_calendar(labels)
    assert pending_calendar(labels + ["0000"] * 49)
    assert not pending_calendar(["0000"] * 49)
    assert calendar_prices(labels + ["0000"] * 49) is None


def test_pending_calendar_reports_only_complete_visible_axes():
    from gaia.computer.providers.windows.managed_site import calendar_ranges

    labels = ["Dates", "Departure", "Return", "0000"]
    departures = [f"Mar {n}" for n in (12, 6, 7, 8, 9, 10, 11)]
    returns = [f"Mar {n}" for n in range(12, 19)]
    assert calendar_ranges(labels + departures + returns) == {
        "departures": "Mar 6 to Mar 12",
        "returns": "Mar 12 to Mar 18",
    }
    assert calendar_ranges(labels + departures + returns[:-1]) is None
    assert calendar_ranges(labels + departures + returns[:-1] + ["Mar 19"]) is None
    assert calendar_ranges(departures + returns) is None


def test_overlay_allocates_only_edge_pixels():
    from gaia.computer.providers.windows.pointer import _edge_boxes

    for width, height, dpi in ((1691, 1365, 96), (3840, 2160, 144)):
        edges = _edge_boxes((width, height), dpi)
        assert (
            sum((r - left) * (b - t) for left, t, r, b in edges) < width * height * 0.05
        )


def test_managed_button_text_must_match_and_cover_the_hotspot():
    from types import SimpleNamespace

    from gaia.computer.providers.windows.controls import BUTTON, _button_child_hit

    button = SimpleNamespace(
        control_type=BUTTON,
        name="Date grid",
        rect=(1078, 772, 1209, 808),
        centre=lambda: (1143, 790),
    )
    bounds = (1130, 781, 63, 18)
    assert _button_child_hit(button, 0x29, "Date grid", bounds)
    assert _button_child_hit(button, 0x28, None, bounds)
    assert not _button_child_hit(button, 0x28, "Unrelated", bounds)
    assert not _button_child_hit(button, 0x29, None, bounds)
    assert not _button_child_hit(button, 0x2B, None, bounds)
    assert not _button_child_hit(button, 0x29, "Other", bounds)
    assert not _button_child_hit(button, 0x29, "Date grid", (1130, 781, 10, 18))
    assert not _button_child_hit(button, 0x29, "Date grid", (1077, 781, 110, 18))


def test_button_caption_can_precede_a_description():
    from types import SimpleNamespace

    from gaia.computer.providers.windows.controls import BUTTON, _button_child_hit

    button = SimpleNamespace(
        control_type=BUTTON,
        name="Done. Search for round trip flights, departing on January 22, 2027 and returning on January 28, 2027",
        rect=(1284, 688, 1368, 720),
        centre=lambda: (1326, 704),
    )
    bounds = (1308, 695, 36, 18)
    assert _button_child_hit(button, 0x29, "Done", bounds)
    for text in ("", "Do", "Done. Search", "Search", "Cancel"):
        assert not _button_child_hit(button, 0x29, text, bounds)
    assert not _button_child_hit(button, 0x29, "Done", (1308, 695, 12, 18))


def test_calendar_click_checks_the_actual_result():
    from gaia.computer.providers.windows.managed_site import calendar_effect

    price = "$58, cheapest price, Jan 24 to Jan 28"
    pending = "Loading prices, Jan 20 to Jan 28"
    assert calendar_effect("Date grid", [pending, price]) == {
        "confirmed": True,
        "calendar_status": "loading",
    }
    assert calendar_effect("Date grid", [price])["calendar"]["visible_pairs"] == 1
    assert calendar_effect("Date grid", ["Departure", "$58"]) is None
    assert calendar_effect(price, [price]) is None
    selected = "$58, Jan 24 to Jan 28"
    assert calendar_effect(price, [price + ", selected"])["selected"] == selected
    preview = calendar_effect(price, [selected + ", selected"])
    assert preview["selected"] == selected
    assert preview["applied"] is False
    assert calendar_effect(price, ["$59, Jan 24 to Jan 28, selected"]) is None
    assert calendar_effect(price, ["$58, Jan 22 to Jan 28, selected", selected]) is None
    assert (
        calendar_effect(
            price, ["$58, Jan 22 to Jan 28, selected", selected + ", selected"]
        )
        is None
    )


def test_flight_search_reads_visible_fields_without_guessing():
    from types import SimpleNamespace

    from gaia.computer.providers.windows.managed_site import flight_search

    def row(name, value=None, hidden=False):
        return SimpleNamespace(
            role="field" if value else "combo box", name=name, is_password=False
        ), {"value": value, "offscreen": hidden}

    fields = [
        row("Where from? Seattle SEA"),
        row("Where to? Las Vegas LAS"),
        row("Change ticket type. Round trip"),
        row("Departure", "Fri, Jan 22"),
        row("Return", "Thu, Jan 28"),
        row("Return", "Mon, Jan 25", hidden=True),
    ]
    assert flight_search(fields) == {
        "from": "Seattle SEA",
        "to": "Las Vegas LAS",
        "trip": "Round trip",
        "departure": "Fri, Jan 22",
        "return": "Thu, Jan 28",
    }
    from gaia.computer.providers.windows.managed_site import picker_done_effect

    done = "Done. Search for round trip flights, departing on January 22, 2027 and returning on January 28, 2027"
    tracked = fields + [
        row(
            "Track prices from Seattle to Las Vegas departing 2027-01-22 and returning 2027-01-28"
        )
    ]
    assert picker_done_effect(done, fields) is None
    assert picker_done_effect(done, tracked + [row(done)]) is None
    assert picker_done_effect(done.replace("28", "29"), tracked) is None
    assert picker_done_effect(done.replace("2027", "2038"), tracked) is None
    closed = picker_done_effect(done, tracked)
    assert closed["confirmed"] and closed["picker_closed"] and "Icons" in closed["note"]
    assert closed["flight_search"]["dates_iso"] == ["2027-01-22", "2027-01-28"]
    assert closed["flight_search"]["nights"] == 6
    arrow = SimpleNamespace(role="button", name="Next day", is_password=False)
    assert "note" not in picker_done_effect(done, tracked + [(arrow, {})])

    error = row("Oops, something went wrong.")
    card = row("From 58 US dollars round trip total. Nonstop flight")
    card[0].role = "link"
    assert flight_search(fields + [card])["lowest_listed_round_trip_usd"] == 58
    tab = row("Cheapest from 57 US dollars Learn more about ranking")
    tab[0].role = "tab"
    result = flight_search(fields + [card, tab])
    assert result["lowest_listed_round_trip_usd"] == 58
    assert result["cheapest_tab_from_usd"] == 57
    assert "advertises" in result["note"]
    tab[0].name = "Cheapest from 58 US dollars Learn more about ranking"
    equal = flight_search(fields + [card, tab])
    assert equal["cheapest_matches_listing"] is True
    assert "cheapest_tab_from_usd" not in equal
    assert "cheapest_matches_listing" not in flight_search(fields + [card])
    tab[0].name = (
        "Cheapest from Fetching results 57 US dollars Learn more about ranking"
    )
    pending = flight_search(fields + [card, tab])
    assert pending["cheapest_pending"]
    assert pending["lowest_listed_round_trip_usd"] == 58
    assert flight_search(fields + [tab])["fetching_results"]
    tab[0].name = "Best from Fetching results 57 US dollars"
    assert flight_search(fields + [card, tab])["fetching_results"]
    assert "lowest_listed_round_trip_usd" not in flight_search(fields + [card, tab])
    assert "cheapest_tab_from_usd" not in pending
    assert "cheapest_tab_from_usd" not in flight_search(fields + [tab])
    assert "cheapest_tab_from_usd" not in flight_search(fields + [card, tab, error])
    tab[1]["offscreen"] = True
    assert "cheapest_tab_from_usd" not in flight_search(fields + [card, tab])
    assert flight_search(fields + [card, error])["results_status"] == "error"
    reload_button = (
        SimpleNamespace(role="button", name="Reload", is_password=False),
        {},
    )
    note = flight_search(fields + [error, reload_button])["note"]
    assert "Reload" in note and "one fresh dated search" in note
    assert "dates_iso" in note and "If already tried, stop" in note
    assert "note" not in flight_search(fields + [error])
    assert "lowest_listed_round_trip_usd" not in flight_search(fields + [card, error])
    assert flight_search(fields[1:]) is None
    assert flight_search(fields + [row("Where to? Portland PDX")]) is None
    assert flight_search(fields[:3] + [row("Departure", "Loading")]) is None


def test_grid_navigation_confirms_only_the_requested_axis_and_direction():
    from gaia.computer.providers.windows.managed_site import (
        calendar_axis,
        calendar_effect,
    )

    def grid(start):
        return [
            "Dates",
            *(f"Jan {n}" for n in range(start, start + 7)),
            *(f"Jan {n}" for n in range(25, 32)),
        ]

    before = calendar_axis("Scroll right", grid(19))
    after = grid(20) + ["$58, Jan 24 to Jan 28"]
    assert calendar_effect("Scroll right", grid(19), before) is None
    assert calendar_effect("Scroll left", after, before) is None
    assert calendar_effect("Scroll right", grid(22), before) is None
    result = calendar_effect("Scroll right", after, before)
    assert result["visible_dates"] == [f"Jan {n}" for n in range(20, 27)]
    assert result["axis"] == "departure"
    assert result["calendar"]["visible_pairs"] == 1
    assert calendar_axis("Scroll down", after) == calendar_axis("Scroll down", grid(19))
    assert not calendar_axis("Scroll right", ["Dates", "Jan 20"])
    recycled = grid(21)
    recycled.insert(1, recycled.pop(7))
    move = calendar_effect("Scroll right", recycled, tuple(result["visible_dates"]))
    assert move["visible_dates"] == [f"Jan {n}" for n in range(21, 28)]
    assert (
        calendar_effect("Scroll right", grid(21), tuple(move["visible_dates"])) is None
    )
    recycled[1] = "Jan 28"
    assert not calendar_axis("Scroll right", recycled)
    recycled[1] = "Jan 21"
    assert not calendar_axis("Scroll right", recycled)


@pytest.mark.parametrize(
    "days",
    [
        "Dec 29,Dec 30,Dec 31,Jan 1,Jan 2,Jan 3,Jan 4",
        "Feb 26,Feb 27,Feb 28,Feb 29,Mar 1,Mar 2,Mar 3",
        "Feb 26,Feb 27,Feb 28,Mar 1,Mar 2,Mar 3,Mar 4",
    ],
)
def test_recycled_return_headers_preserve_calendar_order(days):
    from gaia.computer.providers.windows.managed_site import calendar_axis

    week = days.split(",")
    labels = ["Dates", *(f"Feb {n}" for n in range(1, 8)), *week[-2:], *week[:-2]]
    assert calendar_axis("Scroll down", labels) == tuple(week)


def test_applying_dates_does_not_imply_the_results_loaded():
    from gaia.computer.providers.windows.managed_site import flight_dialog_effect

    before = {
        "from": "SEA",
        "to": "LAS",
        "departure": "Fri, Jan 22",
        "return": "Thu, Jan 28",
    }
    selected = "Jan 24 to Jan 28"
    error = dict(before, departure="Sun, Jan 24", results_status="error")
    assert not flight_dialog_effect("OK", before, before, selected, [])
    assert not flight_dialog_effect("OK", before, error, selected, ["Dates"])
    assert not flight_dialog_effect("OK", before, dict(error, to="SFO"), selected, [])
    assert flight_dialog_effect("OK", before, error, selected, []) == {
        "confirmed": True,
        "flight_search": error,
    }
    assert not flight_dialog_effect("Reload", error, error, None, [])
    assert flight_dialog_effect(
        "Reload", error, dict(error, results_status="loaded"), None, []
    )
    assert flight_dialog_effect("Cancel", before, before, None, [])


def test_applied_grid_can_recover_a_failed_search_but_never_invent_a_fare():
    from gaia.computer.providers.windows.managed_site import flight_dialog_effect

    before = {
        "trip": "Round trip",
        "from": "Seattle SEA",
        "to": "Las Vegas LAS",
        "departure": "Sat, Jan 23",
        "return": "Thu, Jan 28",
        "dates_iso": ["2027-01-23", "2027-01-28"],
    }
    error = dict(before, departure="Fri, Jan 22", results_status="error")
    error.pop("dates_iso")

    def applied(after, selection="Jan 22 to Jan 28", start=before):
        return flight_dialog_effect("OK", start, after, selection, [])

    result = applied(error)
    assert result["stepped_dates"] == ["2027-01-22", "2027-01-28"]
    assert result["flight_search"] == error and "dates_iso" not in error
    assert "stepped_dates" not in applied(dict(error, departure="Thu, Jan 22"))
    assert "stepped_dates" not in applied(error, start=dict(before, dates_iso=None))
    assert "stepped_dates" not in applied(
        dict(error, departure="Fri, Jan 15"), "Jan 15 to Jan 28"
    )
    assert "stepped_dates" not in applied(dict(error, results_status="loaded"))
    assert not applied(dict(error, to="Portland PDX"))
    assert not applied(error, "Jan 24 to Jan 28")
    loaded = dict(error, results_status="loaded", dates_iso=result["stepped_dates"])
    assert applied(loaded)["stepped_dates"] == loaded["dates_iso"]


def test_chrome_hit_check_can_settle_but_never_follows_a_focus_change(monkeypatch):
    from gaia.computer.providers.windows import controls

    attempts = []

    def hit(*args):
        attempts.append(args)
        return len(attempts) == 2

    monkeypatch.setattr(controls, "_msaa_button_at", hit)
    monkeypatch.setattr(controls.time, "sleep", lambda _: None)
    ui = object()
    assert controls._verified_button_hit("button", 10, ui, lambda: 10)
    assert attempts == [("button", 10, ui)] * 2
    attempts.clear()
    windows = iter([10, 11])
    assert not controls._verified_button_hit("button", 10, ui, lambda: next(windows))
    assert len(attempts) == 1
    attempts.clear()
    assert not controls._verified_button_hit("button", 10, None, lambda: 10)
    assert len(attempts) == 1


def test_calendar_uses_visible_weekdays_and_omits_conflicts():
    from gaia.computer.providers.windows.managed_site import calendar_prices

    fare = "$58, Jan 24 to Jan 28"
    headings = ["Sun", "Jan 24", "Thu", "Jan 28"]
    assert calendar_prices([*headings, fare])["weekday_headers"] == {
        "Jan 24": "Sun",
        "Jan 28": "Thu",
    }
    assert calendar_prices([fare], headings=headings + ["Sat", "Jan 24"])[
        "weekday_headers"
    ] == {"Jan 28": "Thu"}


def test_grid_requires_matching_weekdays_and_month_for_year():
    fare = "$58, Jan 24 to Jan 28"
    heading = "Track prices from Seattle to Las Vegas departing 2027-01-24 and returning 2027-01-28"
    grid = [fare, "Sun", "Jan 24", "Thu", "Jan 28"]
    data = calendar_prices(grid + [heading])
    assert data["year"] == 2027
    assert data["departures"] == ["Jan 24"]
    assert data["returns"] == ["Jan 28"]
    assert "Omit" in calendar_prices(grid + [heading.replace("2027", "2026")])["year"]
    assert "Omit" in calendar_prices(grid + [heading, "$98, Jan 24 to Feb 1"])["year"]


def test_outline_consumes_shared_pointer_target(monkeypatch):
    import sys
    from unittest.mock import MagicMock

    from gaia.computer.providers.windows import pointer

    outline = pointer.WindowOutline()
    monkeypatch.setattr(outline, "_run", lambda: None)
    monkeypatch.setattr(pointer, "_Edge", MagicMock())
    monkeypatch.setattr(pointer.ctypes, "windll", MagicMock(), raising=False)
    monkeypatch.setitem(sys.modules, "win32con", MagicMock())
    gui = MagicMock()
    monkeypatch.setitem(sys.modules, "win32gui", gui)
    gui.GetForegroundWindow.return_value = 42
    gui.IsWindow.side_effect = lambda hwnd: outline._stop.set() or False
    outline.show(42, True, 123)
    outline._render()
    gui.IsWindow.assert_called_once_with(42)
    outline.close()


def test_preview_wait_is_bounded_and_specific_to_each_target(monkeypatch):
    from gaia.computer.providers.windows import controls

    pointer = controls.TargetPointer()
    monkeypatch.setattr(pointer, "_run", lambda: None)
    first = pointer.show(10, 20, 1)
    second = pointer.show(10, 20, 1)
    first.set()
    assert not second.is_set()
    sleeps = []
    monkeypatch.setattr(controls.time, "sleep", sleeps.append)
    controls._wait_for_preview(first)
    assert sleeps == [0.04]
    waits = []
    monkeypatch.setattr(second, "wait", waits.append)
    controls._wait_for_preview(second)
    assert waits == [0.42]
    assert sleeps == [0.04]
    pointer.close()


def test_pointer_overlaps_baseline_but_rechecks_input_and_target(monkeypatch):
    from gaia.computer.providers.windows import controls

    events = []
    point = (10, 20)
    monkeypatch.setattr(controls, "_wait_for_preview", lambda e: events.append(e))

    def run(target, taken=False):
        def check():
            if taken and "baseline" in events:
                raise controls.ComputerError("User intervened")

        return controls._preview_click(
            lambda: events.append("hit test") or target,
            lambda *xy: events.append(("move", xy)) or "arrived",
            check,
            lambda: False,
            initial=point,
            during_preview=lambda: events.append("baseline"),
        )

    assert run(point) == point
    assert events == [("move", point), "baseline", "hit test", "arrived", "hit test"]
    events.clear()
    with pytest.raises(controls.ComputerError, match="User intervened"):
        run(point, taken=True)
    assert events == [("move", point), "baseline"]
    events.clear()
    with pytest.raises(controls.ComputerError, match="Did not click"):
        run((10, 21))


def test_pointer_reaims_only_before_click_and_requires_stability(monkeypatch):
    from gaia.computer.providers.windows import controls

    monkeypatch.setattr(controls, "_wait_for_preview", lambda _: None)
    first, second, third = (10, 20), (10, 30), (10, 40)
    previews = []

    def run(points, allowed=True):
        previews.clear()
        return controls._preview_click(
            iter(points).__next__,
            lambda *p: previews.append(p),
            lambda: None,
            lambda: allowed,
        )

    assert run([first, first]) == first
    assert previews == [first]
    previews.clear()
    assert (
        controls._preview_click(
            iter([second, second]).__next__,
            lambda *p: previews.append(p),
            lambda: None,
            lambda: True,
            initial=first,
        )
        == second
    )
    assert previews == [first, second]
    assert run([first, second, second]) == second
    assert previews == [first, second]
    with pytest.raises(controls.ComputerError, match="Did not click"):
        run([first, second, third])
    with pytest.raises(controls.ComputerError, match="Did not click"):
        run([first, second], False)
    assert previews == [first]

    def interrupt():
        if len(previews) == 2:
            raise controls.ComputerError("User intervened")

    with pytest.raises(controls.ComputerError, match="User intervened"):
        controls._preview_click(
            lambda: first, lambda *p: previews.append(p), interrupt, lambda: True
        )


def test_shifted_grid_reports_missing_column_without_loading_groups():
    departures = ["Jan 27", *(f"Jan {i}" for i in range(21, 27))]
    returns = [f"Jan {i}" for i in range(25, 32)]
    headings = [*departures, *returns]
    fares = [
        f"$58, {day} to {end}"
        for day in departures[1:]
        for end in returns
        if day <= end
    ]
    partial = calendar_prices(fares, headings=headings)
    loading = calendar_prices(fares, headings=headings, pending=True)
    assert loading["partial"] and loading["visible_pairs"] == 41
    assert loading["unpriced_departures"] == ["Jan 27"]
    assert loading["departures"] == [f"Jan {d}" for d in range(21, 28)]
    assert loading["returns"] == returns
    assert partial["departures"] == loading["departures"]
    assert calendar_prices(fares, headings=headings[:-1], pending=True) is None
    for stale in ("$1, Jan 20 to Jan 28", "$1, Jan 24 to Feb 1"):
        assert calendar_prices([*fares, stale], headings=headings, pending=True) is None
    assert partial["visible_pairs"] == 41
    assert partial["unpriced_departures"] == ["Jan 27"]
    assert "unpriced_returns" not in partial
    assert "Partial grid" in partial["note"]
    fares.extend(f"$111, Jan 27 to {end}" for end in returns[2:])
    full = calendar_prices(fares, headings=headings)
    assert full["visible_pairs"] == 46
    assert "unpriced_departures" not in full and "note" not in full


def test_picker_uses_only_visible_day_buttons_and_no_background_fares():
    from gaia.computer.providers.windows.managed_site import date_picker

    def item(role, name, **props):
        return SimpleNamespace(role=role, name=name, is_password=False), props

    jan22 = "Friday, January 22, 2027"
    jan23 = "Saturday, January 23, 2027"
    rows = [
        item("field", "Departure"),
        item("field", "Return"),
        item("button", jan22 + ", departure date."),
        item("button", jan23),
        item("button", "Sunday, January 24, 2027, $14", offscreen=True),
        item("link", "From 58 US dollars round trip total. Nonstop flight"),
        item("text", "$57"),
    ]
    assert date_picker(rows[1:]) is None
    blank = date_picker(rows)
    assert blank["visible_days"] == 2 and blank["day_prices"] == []
    assert "No prices" in blank["note"]
    rows.append(item("button", jan22 + ", $1,250"))
    rows.append(item("button", jan23 + ", $10.95"))
    assert date_picker(rows)["day_prices"] == ["$1,250, " + jan22]
    rows.append(item("button", jan22 + ", $80"))
    assert date_picker(rows)["day_prices"] == []


def test_retire_only_unchanged_failed_window(monkeypatch):
    from unittest.mock import Mock, call

    from gaia.computer.errors import ComputerError, Refused
    from gaia.computer.providers.windows import windows
    from gaia.computer.providers.windows.input_guard import InputGuard
    from gaia.computer.providers.windows.managed_site import ManagedSite

    old = ManagedSite("https://www.google.com/travel/flights")
    fresh = ManagedSite(old.url)
    for site, hwnd in ((old, 11), (fresh, 22)):
        site.hwnd = hwnd
        site.process = Mock(pid=hwnd + 100)
        site.process.poll.return_value = None
    controls = Mock(managed_site=fresh)
    controls.win.pid.side_effect = lambda h: h + 100
    controls.win.foreground.return_value = fresh.hwnd
    failed = {"results_status": "error", "departure": "Sat, Jan 23"}
    controls._com.return_value = failed
    api = Mock()
    monkeypatch.setattr(windows, "_api", lambda: api)
    sample = Mock(return_value=(1, 0.1))
    guard = InputGuard(lambda: False, sample=sample)
    check = guard.watch()
    assert not old.retire_failed(controls, failed, None)
    controls.win.foreground.return_value = old.hwnd
    assert not old.retire_failed(controls, failed, check)
    controls.win.foreground.return_value = fresh.hwnd
    for site in (old, fresh):
        site.process.poll.return_value = 0
        assert not old.retire_failed(controls, failed, check)
        site.process.poll.return_value = None
    for changed in (
        None,
        dict(failed, results_status="loaded"),
        dict(failed, departure="Mon, Jan 25"),
    ):
        controls._com.return_value = changed
        assert not old.retire_failed(controls, failed, check)
    controls._com.return_value = failed
    sample.side_effect = [(1, 2), (2, 0)]
    with pytest.raises(Refused, match="User input"):
        old.retire_failed(controls, failed, check)
    sample.side_effect = None
    api.PostMessageW.assert_not_called()
    assert old.retire_failed(controls, failed, check)
    assert api.PostMessageW.call_args_list == [call(old.hwnd, windows.WM_CLOSE, 0, 0)]
    api.PostMessageW.return_value = False
    with pytest.raises(ComputerError, match="could not dismiss"):
        old.retire_failed(controls, failed, check)
