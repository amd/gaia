# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Speed budgets for the Windows system providers, measured live.

Runs only on Windows with ``GAIA_COMPUTER_LIVE=1``. Times start-up, find and
get on every kind these providers own (first call and warm median), and set +
undo on two harmless settings, restored in ``finally``. Budgets match
``util/bench_computer_use.py``. Run with ``-s`` to see the timing table.
"""

import os
import statistics
import sys
import time

import pytest

from gaia.computer.engine import Computer, same_value
from gaia.computer.errors import NotSupported
from gaia.computer.gate import Gate, PersonApproval
from gaia.computer.model import Level
from gaia.computer.providers.windows.audio import AudioProvider
from gaia.computer.providers.windows.display import DisplayProvider
from gaia.computer.providers.windows.media import MediaProvider
from gaia.computer.providers.windows.session import SessionProvider
from gaia.computer.providers.windows.settings import SettingsProvider

pytestmark = pytest.mark.skipif(
    not (sys.platform == "win32" and os.environ.get("GAIA_COMPUTER_LIVE") == "1"),
    reason="live Windows test; set GAIA_COMPUTER_LIVE=1 on a Windows PC",
)

#: Milliseconds: (warm median, first call).
BUDGETS = {"find": (150.0, 1500.0), "get": (50.0, 500.0), "set": (300.0, 800.0)}
STARTUP_BUDGET_MS = 300.0
#: The first display find used to spawn PowerShell; it must stay well clear of that.
DISPLAY_FIRST_FIND_MS = 300.0
RUNS = 5
KINDS = ("setting", "device", "display", "media", "session")
ROWS = []


def _ms(fn):
    start = time.perf_counter()
    fn()
    return (time.perf_counter() - start) * 1000


def _first_and_warm(fn):
    first = _ms(fn)
    return first, statistics.median(_ms(fn) for _ in range(RUNS))


def _computer():
    providers = [
        SettingsProvider(),
        AudioProvider(),
        DisplayProvider(),
        MediaProvider(),
        SessionProvider(),
    ]
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("test"), keep=False)
    return Computer(providers, gate=gate)


@pytest.fixture(scope="module", autouse=True)
def table():
    yield
    print(f"\n{'operation':40} {'first':>7} {'warm':>7} {'budget':>12}")
    for label, first, warm, budget in ROWS:
        print(f"{label:40} {first:6.0f}  {warm:6.0f}   {budget:>10}")


def _check(label, verb, first, warm):
    warm_budget, first_budget = BUDGETS[verb]
    ROWS.append((label, first, warm, f"{warm_budget:.0f}/{first_budget:.0f}"))
    assert first <= first_budget, f"{label}: first call {first:.0f} ms"
    assert warm <= warm_budget, f"{label}: warm median {warm:.0f} ms"


def test_start_up_is_cheap():
    elapsed = _ms(_computer)
    ROWS.append(("start-up (build + probe 5 providers)", elapsed, elapsed, "300"))
    assert elapsed <= STARTUP_BUDGET_MS, f"start-up took {elapsed:.0f} ms"


@pytest.mark.parametrize("kind", KINDS)
def test_find_and_get_within_budget(kind):
    pc = _computer()
    first, warm = _first_and_warm(lambda: pc.find(kind, limit=25))
    _check(f"find {kind}", "find", first, warm)
    if kind == "display":
        assert first <= DISPLAY_FIRST_FIND_MS, f"first display find {first:.0f} ms"
    results = pc.find(kind, limit=25)["results"]
    if not results:
        return
    address = results[0]["address"]
    first, warm = _first_and_warm(lambda: pc.get(address))
    _check(f"get  {kind} (all properties)", "get", first, warm)
    name = "value" if kind == "setting" else next(iter(results[0]["properties"]))
    first, warm = _first_and_warm(lambda: pc.get(address, name))
    _check(f"get  {kind} {name}", "get", first, warm)


def test_every_setting_reads_within_budget():
    pc = _computer()
    worst = ("", 0.0, 0.0)
    for result in pc.find("setting", limit=25)["results"]:
        address = result["address"]
        try:
            first, warm = _first_and_warm(lambda a=address: pc.get(a, "value"))
        except NotSupported:
            continue
        _check(f"get  {address}", "get", first, warm)
        worst = max(worst, (address, first, warm), key=lambda w: w[2])
    assert worst[0], "no setting could be read"


@pytest.mark.parametrize(
    "setting_id, change",
    [
        ("dark_mode", lambda v: "off" if same_value(v, "on") else "on"),
        ("volume", lambda v: 36 if same_value(v, 35) else 35),
    ],
)
def test_set_and_undo_within_budget(setting_id, change):
    pc = _computer()
    provider = pc._by_kind["setting"][0]
    entry = provider._entries[setting_id]
    raw = entry.source.read()
    address = f"setting:{setting_id}"
    try:
        # One untimed round trip so the timed one measures the steady state.
        before = pc.get(address, "value")["value"]
        pc.set(address, "value", change(before))
        pc.restore("last")
        set_ms = _ms(lambda: pc.set(address, "value", change(before)))
        undo_ms = _ms(lambda: pc.restore("last"))
        _check(f"set  {address}", "set", set_ms, set_ms)
        _check(f"undo {address}", "set", undo_ms, undo_ms)
        assert same_value(pc.get(address, "value")["value"], before)
    finally:
        if entry.source.read() != raw:
            entry.source.write(raw)
    assert entry.source.read() == raw
