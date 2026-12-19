# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Speed budgets of the Windows window and app providers on a real desktop.

Skipped unless on Windows with ``GAIA_COMPUTER_LIVE=1``. Reads only, except
the capture budget, which launches its own Notepad window and closes it.
Prints a timing table; names no window titles.
"""

import os
import statistics
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("GAIA_COMPUTER_LIVE") != "1",
    reason="live desktop test: needs Windows and GAIA_COMPUTER_LIVE=1",
)

if sys.platform == "win32":
    from gaia.computer import Computer, Gate, Level, PersonApproval
    from gaia.computer.providers.windows.apps import AppProvider
    from gaia.computer.providers.windows.windows import WM_CLOSE, WindowProvider, _api

RUNS = 7
#: label -> (first-call budget ms, warm-median budget ms)
BUDGETS = {
    "construct + available": (50, 50),
    "find app": (500, 100),
    "find app 'note'": (500, 100),
    "get app": (500, 30),
    "find window": (150, 30),
    "get window": (50, 20),
    "capture_image": (300, 100),
}
ROWS = []


def _ms(fn):
    start = time.perf_counter()
    fn()
    return (time.perf_counter() - start) * 1000


def _measure(label, fn, runs=RUNS):
    first = _ms(fn)
    warm = [_ms(fn) for _ in range(runs)]
    median = statistics.median(warm)
    ROWS.append((label, first, median, max(warm)))
    first_budget, warm_budget = BUDGETS[label]
    assert first <= first_budget, f"{label}: first call {first:.0f} ms"
    assert median <= warm_budget, f"{label}: median {median:.0f} ms"


def _pc(*providers):
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("test"), keep=False)
    return Computer(list(providers), gate=gate)


@pytest.fixture(scope="module", autouse=True)
def table():
    yield
    print(f"\n{'operation':24} {'first':>8} {'median':>8} {'worst':>8}  (ms)")
    for label, first, median, worst in ROWS:
        print(f"{label:24} {first:8.1f} {median:8.1f} {worst:8.1f}")


@pytest.fixture(scope="module")
def index_exists():
    apps = AppProvider()
    if not apps.index.path.exists():
        apps.index.build()


def test_construct_and_probe_are_instant(index_exists):
    def build():
        assert WindowProvider().available() and AppProvider().available()

    _measure("construct + available", build, runs=3)


def test_app_reads_cold_and_warm(index_exists):
    # Each label's first call runs on a fresh provider over the existing index file.
    for label, call in (
        ("find app", lambda pc: pc.find("app", "")),
        ("find app 'note'", lambda pc: pc.find("app", "note")),
        ("get app", lambda pc: pc.get("app:notepad")),
    ):
        pc = _pc(WindowProvider(), AppProvider())
        _measure(label, lambda: call(pc))


def test_window_reads():
    pc = _pc(WindowProvider(), AppProvider())
    _measure("find window", lambda: pc.find("window", ""))
    address = pc.find("window", "")["results"][0]["address"]
    _measure("get window", lambda: pc.get(address))


def test_capture_image():
    windows, apps = WindowProvider(), AppProvider()
    before = {r.address for r in windows.find("window", "")}
    address = _pc(windows, apps).act("app:notepad", "launch").get("window")
    if not address or address in before:
        pytest.skip("Notepad did not open a new window of its own")
    try:
        time.sleep(1.0)
        _measure("capture_image", lambda: windows.capture_image(address))
    finally:
        _api().PostMessageW(int(address.split(":")[1]), WM_CLOSE, 0, 0)
