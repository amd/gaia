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
    currency = None
    for label in labels:
        m = _PRICE.fullmatch(label)
        if not m:
            continue
        if currency and m["currency"] != currency:
            return None
        currency = m["currency"]
        dates = (m["start"], m["end"])
        amount = int(m["price"].replace(",", ""))
        if pairs.setdefault(dates, amount) != amount:
            return None
    if not pairs:
        return None
    ranked = sorted(pairs.items(), key=lambda item: item[1])
    return {
        "visible_pairs": len(pairs),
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


def calendar_effect(label, labels):
    """Verify the requested transition, not incidental changes behind a dialog."""
    loading = pending_calendar(labels)
    prices = calendar_prices(labels)
    if label == "Date grid":
        if loading:
            return {"confirmed": True, "calendar_status": "loading"}
        if prices:
            return {"confirmed": True, "calendar": prices}
    elif _PRICE.fullmatch(label) and not loading and prices:
        choice = label.removesuffix(", selected")
        if choice + ", selected" in labels:
            return {"confirmed": True, "selected": choice}
    return None


def flight_search(rows):
    """Read the visible route and travel dates together, from the same snapshot."""
    route = {}
    for item, state in rows:
        if state.get("offscreen") or item.is_password:
            continue
        name = item.name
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
    return route if {"from", "to", "departure"} <= route.keys() else None
