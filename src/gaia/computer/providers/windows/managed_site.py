# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An isolated Chrome app window for a host-selected public site."""

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from gaia.computer.errors import Refused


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

    def open(self, win):
        if self.process and self.process.poll() is None:
            raise Refused(
                "The managed Chrome session is already running. Check its controls."
            )
        exe = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
        if not exe.is_file():
            raise Refused("System Chrome installation was not found.")
        profile = tempfile.mkdtemp(prefix="gaia-site-")
        self.process = subprocess.Popen(
            [
                str(exe),
                "--user-data-dir=" + profile,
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
            for h in win.top_windows():
                if (
                    win.pid(h) == self.process.pid
                    and win.class_name(h) == "Chrome_WidgetWin_1"
                ):
                    self.hwnd = h
                    return
            time.sleep(0.1)
        raise Refused("No dedicated Chrome app window appeared. Check the desktop.")


_DATE = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[12]\d|3[01]|[1-9])"
_PRICE = re.compile(
    rf"(?P<currency>[$£€])(?P<price>\d{{1,6}}|\d{{1,3}}(?:,\d{{3}})+), "
    rf"(?:(?:cheapest|low|high) price, )?(?P<start>{_DATE}) to (?P<end>{_DATE})(?:, selected)?"
)


def calendar_prices(labels):
    """Compact date-pair buttons from one UIA snapshot, without mixing currencies."""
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
    return {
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


def pending_calendar(labels):
    """A loading skeleton is not a set of zero-dollar fares."""
    # Chrome exposes these groups even when the dialog headers are absent.
    if any(
        re.fullmatch(rf"Loading prices, {_DATE} to {_DATE}", label) for label in labels
    ):
        return True
    return labels.count("0000") >= 7 and {"Departure", "Return", "Dates"}.issubset(
        labels
    )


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
    return days[:7] if label in {"Scroll right", "Scroll left"} else days[7:]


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
            return {"confirmed": True, "selected": choice}
    return None


def flight_search(rows):
    """Read the visible route and travel dates together, from the same snapshot."""
    route = {}
    failed = False
    cards = []
    for item, state in rows:
        if state.get("offscreen") or item.is_password:
            continue
        name = item.name
        if name == "Oops, something went wrong.":
            failed = True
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
    if failed:
        route["results_status"] = "error"
    elif cards:
        route["results_status"] = "loaded"
        route["lowest_listed_round_trip_usd"] = min(cards)
    return route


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
    else:
        if any(before.get(k) != current.get(k) for k in ("departure", "return")):
            return None
        if action == "Reload" and current.get("results_status") != "loaded":
            return None
    return {"confirmed": True, "flight_search": current}
