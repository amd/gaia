# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Visual day arrows must be grounded in current field pixels and dates."""

import pytest
from PIL import Image, ImageDraw

from gaia.computer.providers.windows.date_arrows import (
    DayStep,
    day_arrows,
    shifted_dates,
)


def frame(background, foreground):
    image = Image.new("L", (180, 80), background)
    pen = ImageDraw.Draw(image)
    for start, direction in [(110, -1), (134, 1)]:
        pen.line(
            [
                (start, 34),
                (start + direction * 5, 39),
                (start + direction * 5, 40),
                (start, 45),
            ],
            fill=foreground,
            width=2,
        )
    return image


@pytest.mark.parametrize("colors", [(32, 230), (245, 31)])
@pytest.mark.parametrize("scale", [0.75, 1, 1.25, 1.5, 2])
def test_visual_day_pair_at_negative_screen_origin(colors, scale):
    image = frame(*colors).resize((round(180 * scale), round(80 * scale)))
    bounds = (
        -500,
        100 + round(13 * scale),
        -500 + round(90 * scale),
        100 + round(67 * scale),
    )
    left, right = day_arrows(image, (-500, 100), bounds)
    for rect, x in zip((left, right), (107, 137)):
        assert rect[0] < -500 + x * scale < rect[2]
        assert rect[1] < 100 + 40 * scale < rect[3]


def test_no_guess_on_single_chevron_or_wrong_shape():
    rect = (0, 13, 90, 67)
    image = frame(32, 230)
    assert day_arrows(image, (0, 0), rect)
    assert not day_arrows(image, (0, 0), (0, 13, 150, 67))
    assert not day_arrows(frame(32, 55), (0, 0), rect)
    pen = ImageDraw.Draw(image)
    pen.rectangle((120, 0, 155, 79), fill=32)
    assert not day_arrows(image, (0, 0), rect)
    pen.line([(134, 34), (129, 39), (134, 45)], fill=230, width=2)
    assert not day_arrows(image, (0, 0), rect)
    pen.rectangle((130, 34, 139, 45), fill=230)
    assert not day_arrows(image, (0, 0), rect)


def test_day_change_needs_both_dates_and_same_route():
    dates = ("2028-02-28", "2028-03-01")
    target = shifted_dates(dates, 0, 1)
    assert target == ("2028-02-29", "2028-03-01")
    assert shifted_dates(("2028-03-01", "2028-03-01"), 1, -1) is None
    assert shifted_dates(("2027-12-31", "2028-01-03"), 0, 1)[0] == "2028-01-01"
    step = DayStep(("Seattle SEA", "Las Vegas LAS"), dates, target)
    search = {
        "trip": "Round trip",
        "from": step.route[0],
        "to": step.route[1],
        "dates_iso": list(target),
    }
    assert step.matches(search)
    assert not step.matches(dict(search, to="Reno RNO"))
    assert not step.matches(dict(search, trip="One way"))
    assert not step.matches(dict(search, dates_iso=dates))
    assert not step.matches(dict(search, dates_iso=[target[0], "2028-03-02"]))
    assert not step.matches(None)


def test_visual_click_rechecks_window_pixels_and_dates(monkeypatch):
    from unittest.mock import Mock

    from gaia.computer.errors import NotFound
    from gaia.computer.providers.windows import controls as c
    from gaia.computer.providers.windows.windows import WindowProvider

    provider = c.ControlProvider()
    provider._win = Mock()
    provider.managed_site = Mock()
    image = Image.new("L", (360, 80))
    for x in (0, 180):
        image.paste(frame(32, 230), (x, 0))
    capture = Mock(return_value=(image, (0, 0)))
    monkeypatch.setattr(WindowProvider, "capture_frame", capture)
    rows = [
        (c.Identity(name=name, control_type=c.COMBOBOX), {})
        for name in (
            "Where from? Seattle SEA",
            "Where to? Las Vegas LAS",
            "Change ticket type. Round trip",
            "Track prices from Seattle to Las Vegas departing 2027-01-22 and returning 2027-01-28",
        )
    ]
    rows.extend(
        [
            (
                c.Identity(name="Departure", control_type=c.EDIT, rect=(0, 13, 90, 67)),
                {"value": "Fri, Jan 22"},
            ),
            (
                c.Identity(name="Return", control_type=c.EDIT, rect=(180, 13, 270, 67)),
                {"value": "Thu, Jan 28"},
            ),
        ]
    )
    provider.managed_site.owns.return_value = False
    assert not provider._day_buttons(10, rows)
    provider.managed_site.owns.return_value = True
    assert not provider._day_buttons(10, rows + [(c.Identity(name="Dates"), {})])
    capture.assert_not_called()
    buttons = provider._day_buttons(10, rows)
    assert len(buttons) == 4
    target = buttons[1]
    assert target.actions == ["click"]
    assert target.date_step.after == ("2027-01-23", "2027-01-28")
    ui = Mock()
    ui.walk.return_value = [(i, s, None) for i, s in rows]
    assert provider._locate(ui, 10, 1, 1, target)[1] == target

    class Gone(Exception):
        hresult = 0x80040201

    def stale():
        yield ui.walk.return_value[0]
        raise Gone()

    ui.COMError = Gone
    ui.walk.side_effect = [stale(), ui.walk.return_value]
    assert provider._locate(ui, 10, 1, 1, target)[1] == target
    waits = Mock()
    monkeypatch.setattr(c.time, "sleep", waits)
    ui.walk.side_effect = [stale(), Gone(), ui.walk.return_value]
    assert provider._locate(ui, 10, 1, 1, target)[1] == target
    assert [call.args for call in waits.call_args_list] == [(0.12,), (0.24,)]
    ui.walk.side_effect = [Gone(), Gone(), Gone()]
    with pytest.raises(Gone):
        provider._locate(ui, 10, 1, 1, target)
    ui.walk.side_effect = [Gone()]
    ui.cancel.check.side_effect = [None, RuntimeError("interrupted")]
    with pytest.raises(RuntimeError, match="interrupted"):
        provider._locate(ui, 10, 1, 1, target)
    ui.cancel.check.side_effect = None
    ui.walk.side_effect = None
    rows[-1][1]["value"] = "Fri, Jan 29"
    with pytest.raises(NotFound):
        provider._locate(ui, 10, 1, 1, target)
    rows[-1][1]["value"] = "Thu, Jan 28"
    image.paste(32, (90, 0, 150, 80))
    with pytest.raises(NotFound):
        provider._locate(ui, 10, 1, 1, target)


def test_day_step_error_requires_matching_fields_without_conflicting_years():
    from gaia.computer.providers.windows.managed_site import day_step_effect

    step = DayStep(
        ("Seattle SEA", "Las Vegas LAS"),
        ("2027-01-22", "2027-01-28"),
        ("2027-01-23", "2027-01-28"),
    )
    search = {
        "trip": "Round trip",
        "from": step.route[0],
        "to": step.route[1],
        "departure": "Sat, Jan 23",
        "return": "Thu, Jan 28",
        "results_status": "error",
    }
    result = day_step_effect(step, search)
    assert result["confirmed"] and result["stepped_dates"] == list(step.after)
    assert "dates_iso" not in result["flight_search"]
    assert not day_step_effect(step, dict(search, dates_iso=list(step.before)))
    assert not day_step_effect(step, dict(search, departure="Fri, Jan 22"))
    assert not day_step_effect(step, dict(search, results_status="loaded"))
    assert not day_step_effect(step, dict(search, to="Portland PDX"))
    assert day_step_effect(
        step, dict(search, dates_iso=list(step.after), results_status="loaded")
    )["confirmed"]


@pytest.mark.parametrize(
    "frames,expected",
    [
        ([58, 111, 111], 111),
        (["error", 111, 111], 111),
        (["error", "error"], "error"),
        ([58, "redraw", 58, 111, 111], 111),
        ([58, None, 58, 111, 58], None),
        ([58, "lost"], None),
    ],
)
def test_wait_for_stable_day_results(monkeypatch, frames, expected):
    from gaia.computer.providers.windows import controls as c

    monkeypatch.setattr(c.time, "sleep", lambda _: None)
    step = DayStep(
        ("Seattle SEA", "Las Vegas LAS"),
        ("2027-01-22", "2027-01-28"),
        ("2027-01-23", "2027-01-28"),
    )

    def read(timeout):
        assert 0 < timeout <= 3
        value = frames.pop(0)
        if value == "redraw":
            raise c.NotFound("Document replaced")
        if value is None:
            return None
        search = {
            "trip": "Round trip",
            "from": step.route[0],
            "to": step.route[1],
            "dates_iso": list(step.after),
            "results_status": "error" if value == "error" else "loaded",
        }
        if isinstance(value, int):
            search["lowest_listed_round_trip_usd"] = value
        return search

    result = c._observe_day_step(step, read, lambda: frames != ["lost"])
    if expected is None:
        assert not result["confirmed"] and "flight_search" not in result
    else:
        assert result["confirmed"] and not frames
        search = result["flight_search"]
        assert (
            search.get("lowest_listed_round_trip_usd", search["results_status"])
            == expected
        )


@pytest.mark.parametrize(
    "frames,expected,reads",
    [
        ([111, 111, 111, 58, 58], 58, 5),
        ([111] * 5, 111, 5),
        ([58, 58], 58, 2),
        ([111, 111, 111, 111, 58], None, 5),
    ],
)
def test_day_step_ignores_old_cards_after_dates_change(
    monkeypatch, frames, expected, reads
):
    from gaia.computer.providers.windows import controls as c

    clock = [0.0]
    monkeypatch.setattr(c.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        c.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay)
    )
    step = DayStep(
        ("Seattle SEA", "Las Vegas LAS"),
        ("2027-01-23", "2027-01-28"),
        ("2027-01-24", "2027-01-28"),
        prior_fare=111,
    )
    samples = []

    def read(timeout):
        samples.append(clock[0])
        return {
            "trip": "Round trip",
            "from": step.route[0],
            "to": step.route[1],
            "dates_iso": list(step.after),
            "results_status": "loaded",
            "lowest_listed_round_trip_usd": frames.pop(0),
        }

    result = c._observe_day_step(step, read, lambda: True)
    assert len(samples) == reads
    assert result["confirmed"] == (expected is not None)
    assert (
        result.get("flight_search", {}).get("lowest_listed_round_trip_usd") == expected
    )
