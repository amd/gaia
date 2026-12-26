# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An isolated Chrome app window for a host-selected public site."""

import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from gaia.computer.errors import ComputerError, NotFound, Refused
from gaia.computer.providers.windows.chrome_profiles import launch_chrome


@dataclass(frozen=True)
class FlightRequest:
    codes: tuple
    dates: tuple

    @property
    def url(self):
        text = f"Flights from {self.codes[0]} to {self.codes[1]}"
        if self.dates:
            text += f" on {self.dates[0]} returning {self.dates[1]}"
        query = quote(text + " round trip")
        return f"https://www.google.com/travel/flights?q={query}&hl=en&curr=USD"

    def matches_route(self, search):
        return bool(
            search
            and search.get("trip") == "Round trip"
            and search.get("from", "").endswith(" " + self.codes[0])
            and search.get("to", "").endswith(" " + self.codes[1])
        )

    def matches(self, search):
        return self.matches_route(search) and (
            not self.dates or search.get("dates_iso") == list(self.dates)
        )


def flight_request(route):
    """Only allow a round-trip query on the fixed Google Flights origin."""
    match = isinstance(route, str) and re.fullmatch(
        r"([a-z]{3}) to ([a-z]{3})(?: (20\d\d-\d\d-\d\d) (20\d\d-\d\d-\d\d))?",
        route,
        re.ASCII | re.IGNORECASE,
    )
    if not match or match[1].upper() == match[2].upper():
        raise Refused("Expected two distinct airport codes, e.g. JFK to LAX.")
    dates = ()
    if match[3]:
        try:
            start, end = date.fromisoformat(match[3]), date.fromisoformat(match[4])
        except ValueError as exc:
            raise Refused("Expected valid calendar dates.") from exc
        if start > end:
            raise Refused("Return cannot precede departure.")
        dates = (match[3], match[4])
    return FlightRequest((match[1].upper(), match[2].upper()), dates)


class ManagedSite:
    def __init__(self, url):
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
        ):
            raise Refused("A managed site requires a host-selected HTTPS URL.")
        self.url = url
        self.process = None
        self.hwnd = None

    def owns(self, hwnd, pid):
        return bool(
            self.process
            and self.process.pid == pid
            and self.process.poll() is None
            and self.hwnd == hwnd
        )

    def retire_failed(self, controls, failed, check):
        """Dismiss only the unchanged error page replaced by a verified search."""
        from gaia.computer.providers.windows.windows import WM_CLOSE, _api

        win = controls.win
        replacement = controls.managed_site
        hwnd = self.hwnd
        if not check or not hwnd or not replacement or replacement.hwnd == hwnd:
            return False

        def still_owned():
            return (
                self.owns(hwnd, win.pid(hwnd))
                and replacement.owns(replacement.hwnd, win.pid(replacement.hwnd))
                and win.foreground() == replacement.hwnd
            )

        check()
        if not still_owned():
            return False

        def read(ui):
            return flight_search(
                (item, props)
                for item, props, _ in ui.walk(hwnd, listing=True, document=True)
                if item.name and not props.get("offscreen")
            )

        current = controls._com(read, timeout=1.0)
        if not current or current.get("results_status") != "error" or current != failed:
            return False
        api = _api()
        if not still_owned():
            return False
        check()
        if not api.PostMessageW(hwnd, WM_CLOSE, 0, 0):
            raise ComputerError("Windows could not dismiss the previous flight search.")
        return True

    def refresh(self, controls, flight, *, verified_dates=()):
        """Reload the current itinerary once and verify a new Chrome document."""
        win, hwnd = controls.win, self.hwnd
        check = controls.input_guard.begin()
        failed_url = None

        def owned():
            return self.owns(hwnd, win.pid(hwnd)) and controls.managed_site is self

        def snapshot(ui, *, before_reload=False):
            nonlocal failed_url
            root = ui.document_root(hwnd)
            if not root:
                return (), None
            identity = tuple(root.GetRuntimeId() or ())
            rows = [
                (item, state)
                for item, state, _ in ui.walk(
                    hwnd, listing=True, document=True, include_groups=before_reload
                )
                if item.name and not state.get("offscreen")
            ]
            search = flight_search(rows)
            # Chrome can hide the entire listing tree behind a stalled grid.
            # Only the exact dated URL we launched and one matching selected
            # cell can stand in for those fields, and only BEFORE the reload.
            # Never use this evidence for fares or the post-reload check.
            masked = (
                before_reload
                and search is None
                and flight.dates
                and self.url == flight.url
                and not any(
                    item.name.startswith(
                        (
                            "Where from?",
                            "Where to?",
                            "Change ticket type.",
                            "Track prices from ",
                        )
                    )
                    or (item.role == "field" and item.name in ("Departure", "Return"))
                    for item, _ in rows
                )
                and pending_calendar([item.name for item, _ in rows])
                and root.GetCurrentPropertyValue(ui.U.UIA_ValueValuePropertyId)
                == self.url
            )
            dates = (search or {}).get("dates_iso") or ()
            # An errored document can lose the year-bearing tracking control.
            # Only a matching dated search can justify a requested F5.
            failed_trip = (
                before_reload
                and search
                and not dates
                and search.get("results_status") == "error"
                and flight.dates
                and self.url == flight.url
                and flight.matches_route(search)
                and _matches_day_fields(search, flight.dates)
                and not any(i.name.startswith("Track prices from ") for i, _ in rows)
            )
            if failed_trip:
                url = root.GetCurrentPropertyValue(ui.U.UIA_ValueValuePropertyId)
                failed_trip = isinstance(url, str) and urlsplit(url)[:3] == (
                    "https",
                    "www.google.com",
                    "/travel/flights/search",
                )
                if (
                    failed_trip
                    and verified_dates == flight.dates
                    and urlsplit(url).query
                ):
                    failed_url = url
            if masked or failed_trip:
                dates = flight.dates
            applied = tuple(_short_date(date.fromisoformat(d)) for d in dates)
            selected = [
                cell.group("start", "end")
                for item, _ in rows
                if item.name.endswith(", selected")
                and (
                    cell := _PRICE.fullmatch(item.name)
                    or _LOADING_CELL.fullmatch(item.name)
                )
            ]
            if date_picker(rows) or any(pair != applied for pair in selected):
                raise Refused("Close the date selection before refreshing.")
            if before_reload:
                if failed_trip and not selected:
                    return identity, list(flight.dates)
                if masked and selected == [applied]:
                    return identity, list(flight.dates)
                return identity, (
                    search.get("dates_iso") if flight.matches_route(search) else None
                )
            # Cheapest can omit the tracking control even after cards settle.
            # Carry only the previously verified year across this exact reload.
            # Never carry over a price or override a conflicting year.
            if (
                failed_url
                and not dates
                and not selected
                and flight.matches_route(search)
                and search.get("results_status") == "loaded"
                and search.get("lowest_listed_round_trip_usd")
                # The selected tab can repaint before the old Best cards go.
                and search.get("cheapest_matches_listing") is True
                and _matches_day_fields(search, flight.dates)
                and root.GetCurrentPropertyValue(ui.U.UIA_ValueValuePropertyId)
                == failed_url
                and not any(i.name.startswith("Track prices from ") for i, _ in rows)
                and any(
                    i.role == "tab"
                    and i.name.startswith("Cheapest from ")
                    and state.get("selected") is True
                    for i, state in rows
                )
            ):
                search = dict(
                    search,
                    dates_iso=list(flight.dates),
                    date_source="Previously verified year. Same search, both weekday and date fields rechecked.",
                    note="Cheapest is selected and the listed fare matches its label. Best and Cheapest may show different flights.",
                )
            return identity, search

        if not hwnd or not owned() or win.elevated(win.pid(hwnd)):
            raise Refused("The managed Chrome window is unavailable.")
        # Chrome can replace accessibility nodes while its calendar is
        # loading. Re-read the document once before sending any input. Never
        # retry focus or F5 after a failed action.
        try:
            previous, expected = controls._com(
                lambda ui: snapshot(ui, before_reload=True)
            )
        except NotFound:
            time.sleep(0.15)
            check()
            if not owned() or win.elevated(win.pid(hwnd)):
                raise Refused("The managed Chrome window is unavailable.")
            try:
                previous, expected = controls._com(
                    lambda ui: snapshot(ui, before_reload=True)
                )
            except NotFound as exc:
                raise Refused(
                    "The current route and dates could not be verified. No refresh sent."
                ) from exc
        if not previous or not expected:
            raise Refused(
                "The current route and dates could not be verified. No refresh sent."
            )
        check()
        if not owned() or not controls.focus_window(hwnd, check):
            raise Refused("Cannot focus the managed Chrome window.")

        def ready():
            check()
            if not owned():
                raise Refused("The managed Chrome window changed.")

        win.reload_flights(hwnd, ready)
        watch = controls.input_guard.watch()
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            time.sleep(0.25)
            watch()
            if not owned() or win.foreground() != hwnd:
                break
            try:
                current, after = controls._com(
                    snapshot, timeout=max(0.1, deadline - time.monotonic())
                )
            except NotFound:
                continue
            if (
                not current
                or current == previous
                or not after
                or not after.get("results_status")
                # Cards can paint before Chrome exposes the tracking dates
                # or the trip selector. Wait for evidence, never resend F5.
                or not after.get("dates_iso")
                or not after.get("trip")
            ):
                continue
            if not flight.matches_route(after) or after["dates_iso"] != expected:
                break
            watch()
            if not owned() or win.foreground() != hwnd:
                break
            return {
                "confirmed": True,
                "app": "app:managedchrome",
                "flight_search": after,
            }
        raise Refused(
            "Refresh sent but a new document with the same trip was not verified. Do not repeat."
        )

    def open(self, win):
        if self.process and self.process.poll() is None:
            raise Refused(
                "The managed Chrome session is already running. Check its controls."
            )
        exe = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
        if not exe.is_file():
            raise Refused("System Chrome installation was not found.")
        self.process = launch_chrome(
            [
                str(exe),
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--force-renderer-accessibility",
                "--app=" + self.url,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.hwnd = None
        for _ in range(100):
            for h in win.top_windows(process_id=self.process.pid):
                if (
                    win.pid(h) == self.process.pid
                    and win.class_name(h) == "Chrome_WidgetWin_1"
                ):
                    self.hwnd = h
                    return
            time.sleep(0.1)
        raise Refused("No dedicated Chrome app window appeared. Check the desktop.")


_DATE = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[12]\d|3[01]|[1-9])"
_LOADING_CELL = re.compile(
    rf"Loading prices, (?P<start>{_DATE}) to (?P<end>{_DATE})(?:, selected)?"
)
_PRICE = re.compile(
    rf"(?P<currency>[$£€])(?P<price>\d{{1,6}}|\d{{1,3}}(?:,\d{{3}})+), "
    rf"(?:(?:cheapest|low|high) price, )?(?P<start>{_DATE}) to (?P<end>{_DATE})(?:, selected)?"
)


_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_WEEKDAYS = "Mon Tue Wed Thu Fri Sat Sun".split()


_DAY_BUTTON = re.compile(
    r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), "
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December) "
    r"(?:[12]\d|3[01]|[1-9]), 20\d\d"
)


def date_picker(rows):
    """Summarize visible day buttons without importing fares behind the picker."""
    days = {}
    fields = set()
    for item, state in rows:
        if state.get("offscreen") or item.is_password:
            continue
        if item.role == "field":
            fields.add(item.name)
        if item.role != "button":
            continue
        match = _DAY_BUTTON.match(item.name)
        if not match:
            continue
        day = match[0]
        # Only amounts on the same day button are evidence. Currency text,
        # background flight links and arbitrary neighboring labels are not.
        amounts = re.findall(
            r"\$(?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,5})(?![\w,]|\.\d)",
            item.name[match.end() :],
        )
        days.setdefault(day, set()).update(amounts)
    if len(days) < 2 or not {"Departure", "Return"} <= fields:
        return None
    prices = [
        f"{next(iter(values))}, {day}"
        for day, values in days.items()
        if len(values) == 1
    ]
    return {
        "visible_days": len(days),
        "day_prices": prices,
        "note": (
            "These are day labels, not confirmed round-trip listings."
            if prices
            else "No prices readable on the day buttons. Report that now. Do not page through dates or quote background fares."
        ),
    }


def _tracked_dates(label):
    match = re.fullmatch(
        r"Track prices from .{1,160} departing (20\d\d-\d\d-\d\d) and returning (20\d\d-\d\d-\d\d)",
        label,
    )
    if not match:
        return None
    try:
        return tuple(date.fromisoformat(x) for x in match.groups())
    except ValueError:
        return None


def _short_date(day):
    return f"{_MONTHS[day.month - 1]} {day.day}"


def calendar_prices(labels, *, headings=None, pending=False):
    """Compact date-pair buttons from one UIA snapshot, without mixing currencies."""
    if headings is None:
        labels = list(labels)
        headings = labels
    pairs = {}
    selected = set()
    currency = None
    for label in labels:
        m = _PRICE.fullmatch(label)
        if not m:
            continue
        if currency and m["currency"] != currency:
            return None
        currency = m["currency"]
        dates = (m["start"], m["end"])
        if label.endswith(", selected"):
            selected.add(dates)
        amount = int(m["price"].replace(",", ""))
        if pairs.setdefault(dates, amount) != amount:
            return None
    if not pairs:
        return None
    ranked = sorted(pairs.items(), key=lambda item: item[1])
    # Weekday and date are adjacent text nodes. The fare buttons omit
    # weekdays and years, so never ask the model to compute either.
    weekdays = {}
    dates = {day for pair in pairs for day in pair}
    tracked = set()
    previous = ""
    headers = []
    for heading in headings:
        if re.fullmatch(_DATE, heading):
            headers.append(heading)
        if anchor := _tracked_dates(heading):
            tracked.add(anchor)
        if heading in dates and previous in {
            "Mon",
            "Tue",
            "Wed",
            "Thu",
            "Fri",
            "Sat",
            "Sun",
        }:
            if weekdays.setdefault(heading, previous) != previous:
                weekdays[heading] = None
        previous = heading
    known = {k: v for k, v in weekdays.items() if v}
    scope = {}
    # Chrome sometimes omits the loading groups from the visible UIA walk.
    # A recycled header can be on screen before any fare for it is priced.
    if pending:
        if len(headers) != 14:
            return None
        scope["partial"] = True
        scope["note"] = (
            "Partial grid. Some prices are still loading. Compare only visible "
            "priced pairs and mention that coverage is incomplete."
        )
    if len(headers) == 14:
        for i, key in enumerate(("departures", "returns")):
            week = _ordered_week(headers[i * 7 : (i + 1) * 7])
            priced = {pair[i] for pair in pairs}
            # During a slide Chrome can expose the previous edge column
            # alongside the new headings. Never mix two date ranges.
            if pending and not priced.issubset(week):
                return None
            # A visible heading can have no price buttons yet. Preserve the
            # full verified week separately from the set of priced cells.
            if week and priced.issubset(week):
                scope[key] = list(week)
            missing = [day for day in week if day not in priced]
            if missing:
                scope["unpriced_" + key] = missing
                scope["note"] = (
                    "Partial grid. Name the unpriced dates. Compare only priced pairs. "
                    "You cannot say whether the missing dates would save money."
                )
    if known:
        scope["weekday_headers"] = known
        for i, key in enumerate(("departures", "returns")):
            axis = list(dict.fromkeys(pair[i] for pair in pairs))
            ordered = [day for day in known if day in axis]
            # Use the order in the price matrix. Both axes may contain the same date.
            if key not in scope and len(ordered) == len(axis):
                scope[key] = list(_ordered_week(axis)) or axis
        scope["year"] = "Not verified. Omit year."
        if len(tracked) == 1:
            start, end = next(iter(tracked))
            if (
                start.year == end.year
                and start.month == end.month
                and all(day.startswith(_MONTHS[start.month - 1] + " ") for day in dates)
                and all(
                    known.get(_short_date(day)) == _WEEKDAYS[day.weekday()]
                    for day in (start, end)
                )
            ):
                scope["year"] = start.year
    return {
        **scope,
        "visible_pairs": len(pairs),
        **(
            {"selected": " to ".join(next(iter(selected)))}
            if len(selected) == 1
            else {}
        ),
        "lowest_first": [
            f"{currency}{amount}, {start} to {end}" for (start, end), amount in ranked
        ],
    }


def compared_stay_grid(grid, lengths):
    """Keep each verified price attached to its dates, weekday and duration."""
    if (
        not isinstance(lengths, list)
        or len(lengths) != 2
        or any(
            not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 99
            for n in lengths
        )
        or lengths[0] == lengths[1]
    ):
        raise ValueError("Expected two distinct stay lengths")
    weekdays = grid.get("weekday_headers", {})
    by_label = {}
    counts = {}
    unknown = False
    for nights in lengths:
        group = fixed_stay_grid(grid, nights)
        counts[str(nights)] = group["visible_pairs"]
        unknown |= bool(group.get("unverified_stay_lengths"))
        for label in group["lowest_first"]:
            cell = _PRICE.fullmatch(label)
            start, end = cell["start"], cell["end"]
            day = weekdays.get(start, "")
            departure = f"{day} {start}" if day else start
            by_label[label] = (
                f"{nights} nights | {departure} to {end} | {cell['currency']}{cell['price']}"
            )
    result = dict(
        grid,
        grid_priced_pairs=grid["visible_pairs"],
        visible_pairs=len(by_label),
        matches_by_nights=counts,
        lowest_first=[by_label[x] for x in grid["lowest_first"] if x in by_label],
        comparison=(
            "Compare each stay length separately. Filter by requested departure weekdays "
            "first. Use the price on that exact row only. Ignore earlier prices."
        ),
    )
    if unknown:
        result["comparison"] += " Some stay lengths could not be verified."
    return result


def fixed_stay_grid(grid, nights):
    """Keep ranked fares only when the grid proves the requested stay length."""
    if not isinstance(nights, int) or isinstance(nights, bool) or not 1 <= nights <= 99:
        return grid
    matches = []
    unknown = 0
    for label in grid["lowest_first"]:
        cell = _PRICE.fullmatch(label)
        if not cell:
            unknown += 1
            continue
        start, end = cell.group("start", "end")
        month, day = start.split()
        # When the year is absent, require agreement across leap and ordinary
        # years. This also covers December to January without assuming a year.
        years = (grid["year"],) if isinstance(grid.get("year"), int) else (2000, 2001)
        possible = set()
        for year in years:
            try:
                departure = date(year, _MONTHS.index(month) + 1, int(day))
            except ValueError:
                continue
            possible.add(_short_date(departure + timedelta(days=nights)) == end)
        if possible == {True}:
            matches.append(label)
        elif possible != {False}:
            unknown += 1
    result = dict(
        grid,
        nights=nights,
        grid_priced_pairs=grid["visible_pairs"],
        visible_pairs=len(matches),
        lowest_first=matches,
    )
    if unknown:
        result["unverified_stay_lengths"] = unknown
    if not any(label.endswith(", " + grid.get("selected", "")) for label in matches):
        result.pop("selected", None)
    result["comparison"] = (
        f"Only these {nights}-night prices match. Use this list, not earlier fares."
        if matches
        else f"No verified {nights}-night price here. Do not substitute other stays."
    )
    return result


def grid_control(label):
    """Chrome also exposes controls from the old results behind the grid."""
    return label in {
        "OK",
        "Cancel",
        "Scroll right",
        "Scroll left",
        "Scroll up",
        "Scroll down",
    } or bool(_PRICE.fullmatch(label))


def pending_calendar(labels):
    """A loading skeleton is not a set of zero-dollar fares."""
    # Chrome exposes these groups even when the dialog headers are absent.
    if any(_LOADING_CELL.fullmatch(label) for label in labels):
        return True
    return labels.count("0000") >= 7 and {"Departure", "Return", "Dates"}.issubset(
        labels
    )


def _ordered_week(days):
    # Chrome recycles the seven cells. UIA can enumerate the newly inserted
    # day first, even when it is painted at the far right of the grid.
    if len(set(days)) != 7:
        return ()
    parts = [(_MONTHS.index(day.split()[0]) + 1, int(day.split()[1])) for day in days]
    # Try both February lengths. These synthetic years never leave this helper.
    for year in (2000, 2001):
        rollover = any(month == 12 for month, _ in parts)
        try:
            week = sorted(
                date(year + int(rollover and month == 1), month, day)
                for month, day in parts
            )
        except ValueError:
            continue
        if week[-1] - week[0] == timedelta(days=6):
            return tuple(_short_date(day) for day in week)
    return ()


def calendar_axis(label, labels):
    """The visible grid exposes departure headings followed by return headings."""
    if "Dates" not in labels or label not in {
        "Scroll right",
        "Scroll left",
        "Scroll up",
        "Scroll down",
    }:
        return ()
    days = tuple(name for name in labels if re.fullmatch(_DATE, name))
    if len(days) != 14:
        return ()
    return _ordered_week(
        days[:7] if label in {"Scroll right", "Scroll left"} else days[7:]
    )


def calendar_ranges(labels):
    """Visible grid headings are independent of the fare service."""
    if not {"Dates", "Departure", "Return"}.issubset(labels):
        return None
    departures = calendar_axis("Scroll right", labels)
    returns = calendar_axis("Scroll down", labels)
    if not departures or not returns:
        return None
    return {
        "departures": f"{departures[0]} to {departures[-1]}",
        "returns": f"{returns[0]} to {returns[-1]}",
    }


def calendar_effect(label, labels, previous_axis=()):
    """Verify the requested transition, not incidental changes behind a dialog."""
    loading = pending_calendar(labels)
    prices = calendar_prices(labels)
    if previous_axis:
        axis = calendar_axis(label, labels)
        if not axis or axis == previous_axis:
            return None
        if label in {"Scroll right", "Scroll down"}:
            shifted = previous_axis[1:] == axis[:-1]
        else:
            shifted = previous_axis[:-1] == axis[1:]
        if not shifted:
            return None
        return {
            "confirmed": True,
            "visible_dates": list(axis),
            "axis": (
                "departure" if label in {"Scroll left", "Scroll right"} else "return"
            ),
            **(
                {"calendar": prices}
                if prices and not loading
                else {"calendar_status": "loading"}
            ),
        }
    if label == "Date grid":
        if loading:
            return {"confirmed": True, "calendar_status": "loading"}
        if prices:
            return {"confirmed": True, "calendar": prices}
    elif _PRICE.fullmatch(label) and not loading and prices:
        # Google Flights can drop "cheapest price" when a cell is selected.
        # Compare the actual dates, amount and currency, not display wording.
        choice = calendar_prices([label])["lowest_first"][0]
        if (
            "selected" in prices
            and choice.endswith(", " + prices["selected"])
            and choice in prices["lowest_first"]
        ):
            return {
                "confirmed": True,
                "selected": choice,
                "applied": False,
                "note": "Grid selection only. To apply requested dates click OK, then verify the new results.",
            }
    return None


def flight_search(rows):
    """Read the visible route and travel dates together, from the same snapshot."""
    route = {}
    failed = False
    tracked = set()
    reload_visible = False
    cards = []
    advertised = set()
    fetching = cheapest_pending = False
    for item, state in rows:
        if state.get("offscreen") or item.is_password:
            continue
        name = item.name
        if anchor := _tracked_dates(name):
            tracked.add(anchor)
        if item.role == "button" and name == "Reload":
            reload_visible = True
        if name == "Oops, something went wrong.":
            failed = True
            continue
        if item.role == "tab":
            if name.startswith("Cheapest from Fetching results"):
                cheapest_pending = True
                continue
            if name.startswith("Best from Fetching results"):
                fetching = True
                continue
            tab = re.fullmatch(
                r"Cheapest from ([1-9]\d{0,5}|[1-9]\d{0,2},\d{3}) "
                r"US dollars(?: Learn more about ranking)?",
                name,
            )
            if tab:
                advertised.add(int(tab[1].replace(",", "")))
            continue
        if item.role == "link":
            card = re.match(r"From ([0-9,]+) US dollars round trip total\.", name)
            if card and re.fullmatch(r"\d{1,6}|\d{1,3}(?:,\d{3})+", card[1]):
                cards.append(int(card[1].replace(",", "")))
            continue
        if item.role == "combo box":
            match = re.fullmatch(r"Where (from|to)\? ([^\r\n]{1,64} [A-Z]{3})", name)
            if match:
                key, value = match.groups()
            elif name in (
                "Change ticket type. Round trip",
                "Change ticket type. One way",
            ):
                key, value = "trip", name.split(". ", 1)[1]
            else:
                continue
        elif item.role == "field" and name in ("Departure", "Return"):
            key, value = name.lower(), state.get("value")
            if not isinstance(value, str) or not re.fullmatch(
                rf"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), {_DATE}", value
            ):
                continue
        else:
            continue
        if route.setdefault(key, value) != value:
            return None
    if not {"from", "to", "departure"} <= route.keys():
        return None
    if len(tracked) == 1:
        dates = next(iter(tracked))
        if all(
            route.get(key) == f"{_WEEKDAYS[day.weekday()]}, {_short_date(day)}"
            for key, day in zip(("departure", "return"), dates)
        ):
            route["dates_iso"] = [day.isoformat() for day in dates]
            route["nights"] = (dates[1] - dates[0]).days
    if failed:
        route["results_status"] = "error"
        if reload_visible:
            route["note"] = (
                "Search failed. No verified fare. Reload is visible but may repeat the error. "
                "After applying grid dates, use one fresh dated search with the verified "
                "route and dates_iso instead. If already tried, stop."
            )
    elif fetching or (cheapest_pending and not cards):
        route["fetching_results"] = True
    elif cards:
        route["results_status"] = "loaded"
        route["lowest_listed_round_trip_usd"] = min(cards)
        if cheapest_pending:
            route["cheapest_pending"] = True
            route["note"] = (
                "Only compare stays matching the requested length. "
                "Cheapest is still fetching so the overall minimum is unknown."
            )
        elif advertised == {min(cards)}:
            # Absence of a lower offer alone does not prove a matching quote.
            route["cheapest_matches_listing"] = True
        elif len(advertised) == 1 and min(advertised) < min(cards):
            route["cheapest_tab_from_usd"] = min(advertised)
            route["note"] = (
                f"Visible round trips start at ${min(cards)}. Cheapest advertises "
                f"from ${min(advertised)} for this search. Availability unverified. "
                "Compare visible listings only. The overall minimum is unknown."
            )
    return route


def _matches_day_fields(search, dates):
    for key, day in zip(("departure", "return"), map(date.fromisoformat, dates)):
        if search.get(key) != f"{_WEEKDAYS[day.weekday()]}, {_short_date(day)}":
            return False
    return True


def day_step_effect(step, search):
    """A failed refresh may remove the year-bearing tracking control."""
    if step.matches(search):
        return {
            "confirmed": True,
            "flight_search": search,
            "stepped_dates": list(step.after),
        }
    if (
        not search
        or search.get("dates_iso")
        or search.get("results_status") != "error"
        or search.get("trip") != "Round trip"
        or (search.get("from"), search.get("to")) != step.route
    ):
        return None
    if not _matches_day_fields(search, step.after):
        return None
    # These dates come from the verified starting pair and one day step.
    # Keep them separate from dates independently read from the results.
    return {
        "confirmed": True,
        "flight_search": search,
        "stepped_dates": list(step.after),
    }


def picker_done_effect(label, rows):
    """Verify the picker closed and both dates match its full confirmation label."""
    if date_picker(rows) or any(item.name == label for item, _ in rows):
        return None
    search = flight_search(rows)
    if not search or search.get("trip") != "Round trip" or not search.get("dates_iso"):
        return None
    months = "January February March April May June July August September October November December".split()
    start, end = [
        f"{months[day.month - 1]} {day.day}, {day.year}"
        for day in map(date.fromisoformat, search["dates_iso"])
    ]
    if (
        label
        != f"Done. Search for round trip flights, departing on {start} and returning on {end}"
    ):
        return None
    result = {"confirmed": True, "picker_closed": True, "flight_search": search}
    if not any(
        item.role == "button"
        and re.search(
            r"\b(previous|next|earlier|later|arrow|back|forward|increment|decrement)\b",
            item.name,
            re.I,
        )
        for item, _ in rows
    ):
        result["note"] = (
            "No named date arrows found among the visible buttons. Icons may still be on screen. "
            "Do not repeat text searches for arrows or infer that icons are absent."
        )
    return result


def _applied_grid_dates(before, current):
    """Recover the year only for nearby grid cells anchored by the prior listing."""
    if current.get("trip") != "Round trip":
        return None
    if current.get("dates_iso"):
        return current["dates_iso"]
    if current.get("results_status") != "error" or not before.get("dates_iso"):
        return None
    # A failed Google Flights search drops the year-bearing tracking control.
    # Require the full weekday and date on each side of the change. Never
    # assign a year to an arbitrary month/day from a distant scrolled grid.
    dates = []
    for field, iso in zip(("departure", "return"), before["dates_iso"]):
        anchor = date.fromisoformat(iso)
        if before.get(field) != f"{_WEEKDAYS[anchor.weekday()]}, {_short_date(anchor)}":
            return None
        for offset in range(-7, 8):
            day = anchor + timedelta(days=offset)
            if current.get(field) == f"{_WEEKDAYS[day.weekday()]}, {_short_date(day)}":
                dates.append(day.isoformat())
                break
    if len(dates) == 2 and dates[0] <= dates[1]:
        return dates
    return None


def flight_dialog_effect(action, before, current, selected, labels):
    """An applied search can have the right dates and still fail to return fares."""
    if not current or not before or "Dates" in labels:
        return None
    if any(before.get(k) != current.get(k) for k in ("from", "to", "trip")):
        return None
    if action == "OK":
        dates = " to ".join(
            current.get(k, "").partition(", ")[2] for k in ("departure", "return")
        )
        if not selected or dates != selected:
            return None
        applied = _applied_grid_dates(before, current)
        if applied and applied != before.get("dates_iso"):
            return {
                "confirmed": True,
                "flight_search": current,
                "stepped_dates": applied,
            }
    else:
        if any(before.get(k) != current.get(k) for k in ("departure", "return")):
            return None
        if action == "Reload" and current.get("results_status") != "loaded":
            return None
    return {"confirmed": True, "flight_search": current}
