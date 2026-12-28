# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Live tests of the Windows window and app providers on a real desktop.

Skipped unless on Windows with ``GAIA_COMPUTER_LIVE=1``. They launch Notepad
and Calculator themselves and change only those windows; the user's own
windows are read, and their layout is captured and put back unchanged. Output
names apps and timings, never window titles.
"""

import io
import os
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("GAIA_COMPUTER_LIVE") != "1",
    reason="live desktop test: needs Windows and GAIA_COMPUTER_LIVE=1",
)

if sys.platform == "win32":
    from gaia.computer import (
        AppNotGranted,
        CapabilityOff,
        Computer,
        Gate,
        Level,
        NotSupported,
        PersonApproval,
    )
    from gaia.computer.providers.windows.apps import AppProvider
    from gaia.computer.providers.windows.windows import WM_CLOSE, WindowProvider, _api


def _ms(start):
    return f"{(time.perf_counter() - start) * 1000:.0f} ms"


@pytest.fixture(scope="module")
def providers():
    windows, apps = WindowProvider(), AppProvider()
    assert windows.available() and apps.available()
    yield windows, apps
    windows.close()
    apps.close()


@pytest.fixture(scope="module")
def pc(providers):
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("test"), keep=False)
    return Computer(list(providers), gate=gate)


@pytest.fixture(scope="module")
def own(providers, pc):
    """Windows this module launched; closed afterwards, then the user's layout put back."""
    windows, _ = providers
    before = {r.address for r in windows.find("window", "")}
    saved = windows.capture("layout")
    launched = []

    def launch(app):
        start = time.perf_counter()
        out = pc.act(f"app:{app}", "launch", {"timeout": 20})
        print(f"\nlaunch {app}: {_ms(start)}")
        address = out.get("window")
        if not address or address in before:
            pytest.skip(f"{app} did not open a new window of its own: {sorted(out)}")
        launched.append(address)
        return address

    yield launch
    # Only windows a launch returned are closed: other sessions may share this desktop.
    api = _api()
    for address in launched:
        hwnd = int(address.split(":")[1])
        if api.IsWindow(hwnd) and api.IsWindowVisible(hwnd):
            api.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    time.sleep(1.5)
    left = [
        a
        for a in launched
        if api.IsWindow(int(a.split(":")[1]))
        and api.IsWindowVisible(int(a.split(":")[1]))
    ]
    start = time.perf_counter()
    result = windows.restore("layout", saved)
    print(
        f"\nput the user's layout back: confirmed={result['confirmed']} "
        f"changed={result['changed']} focus={result['focus']!r} in {_ms(start)}"
    )
    assert not left, f"{len(left)} test window(s) did not close"
    # Focus is reported apart: Windows may refuse it without a click.
    assert result["confirmed"], result["detail"]
    assert result["focus"] == "returned" or result["focus"].startswith("not returned")


def test_index_build_and_find(providers):
    _, apps = providers
    start = time.perf_counter()
    rows = apps.index.build()
    print(f"\nindex: {len(rows)} apps built in {_ms(start)}")
    assert len(rows) > 10
    start = time.perf_counter()
    found = apps.find("app", "")
    print(f"find all apps: {len(found)} in {_ms(start)}")
    assert any(r.properties["running"] for r in found)
    assert found[0].properties["running"]
    notepad = apps.find("app", "notepad")
    assert notepad and notepad[0].properties["category"] == "editor"
    assert notepad[0].properties["control"] == "full"


def test_list_windows(pc):
    start = time.perf_counter()
    out = pc.find("window", "", limit=25)
    print(f"\nfind windows: {out['total']} in {_ms(start)}")
    assert out["total"] >= 1
    orders = [r["properties"]["order"] for r in out["results"]]
    assert orders == sorted(orders) and orders[0] == 1
    for r in out["results"]:
        p = r["properties"]
        assert p["state"] in ("normal", "minimized", "maximized")
        # Titles are app content: hidden at the system level.
        assert p["monitor"] >= 1 and "title" not in p
    assert sum(1 for r in out["results"] if r["properties"]["focused"]) <= 1


def test_administrator_windows_are_refused_without_touching_them(pc, providers):
    windows, _ = providers
    admin = [r for r in windows.find("window", "") if not r.properties["controllable"]]
    if not admin:
        pytest.skip("no administrator window is open")
    address = admin[0].address
    assert "administrator" in admin[0].note and not admin[0].settable
    with pytest.raises((NotSupported, AppNotGranted)):
        pc.set(address, "state", "minimized")
    # The provider itself refuses before any call reaches the window.
    with pytest.raises(NotSupported, match="administrator"):
        windows.set(address, "state", "minimized")


def test_layout_round_trip_of_the_users_windows_changes_nothing(providers):
    windows, _ = providers
    start = time.perf_counter()
    state = windows.capture("layout")
    took = _ms(start)
    start = time.perf_counter()
    result = windows.restore("layout", state)
    print(
        f"\nread-only layout: {len(state['windows'])} windows captured in {took}, "
        f"restored in {_ms(start)}, changed={result['changed']}"
    )
    assert result["confirmed"], result["detail"]
    assert result["changed"] == {"placement": 0, "focus": False, "order": False}


def test_window_lifecycle(pc, own, providers):
    address = own("notepad")
    props = pc.get(address)["properties"]
    assert props["app"] == "notepad" and props["controllable"]
    for state in ("minimized", "normal", "maximized", "normal"):
        start = time.perf_counter()
        out = pc.set(address, "state", state)
        print(f"\nstate -> {state}: {_ms(start)}")
        assert out["confirmed"] and out["now"] == state
    start = time.perf_counter()
    out = pc.set(address, "bounds", "200,150,900,600")
    print(f"bounds: {_ms(start)}")
    assert out["confirmed"]
    p = pc.get(address)["properties"]
    assert (p["x"], p["y"], p["width"], p["height"]) == (200, 150, 900, 600)
    assert pc.set(address, "monitor", p["monitor"])["confirmed"]
    start = time.perf_counter()
    assert pc.act(address, "raise")["confirmed"]
    print(f"raise: {_ms(start)}")
    topmost = sum(1 for w in providers[0]._desk.windows() if w.topmost)
    assert pc.get(address, "order")["value"] == topmost + 1
    assert pc.get(address, "focused")["value"] is True

    windows, _ = providers
    start = time.perf_counter()
    jpeg = windows.capture_image(address)
    print(f"capture_image: {len(jpeg) // 1024} KB in {_ms(start)}")
    from PIL import Image

    image = Image.open(io.BytesIO(jpeg))
    assert image.format == "JPEG" and image.width <= 1280

    pc.approve_once("act", {"address": address, "action": "close"})
    start = time.perf_counter()
    assert pc.act(address, "close")["confirmed"]
    print(f"close: {_ms(start)}")


def test_look_needs_the_apps_level_and_a_grant(providers):
    windows, apps = providers
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("test"), keep=False)
    pc = Computer(
        [windows, apps], gate=gate, look_fn=lambda image, question: "an answer"
    )
    address = pc.find("window", "")["results"][0]["address"]
    with pytest.raises(CapabilityOff):
        pc.look(address)
    gate.set_level(Level.APPS, PersonApproval("test"), keep=False)
    with pytest.raises(AppNotGranted):
        pc.look(address)


def test_quit_an_app_the_test_started(pc, providers, own):
    _, apps = providers
    if (
        apps.find("app", "calculator")
        and apps.describe("app:calculatorapp").properties["running"]
    ):
        pytest.skip("Calculator was already running; it may be the user's")
    own("calculatorapp")
    time.sleep(0.5)
    args = {"timeout": 10}
    pc.approve_once("act", {"address": "app:calculatorapp", "action": "quit", **args})
    start = time.perf_counter()
    out = pc.act("app:calculatorapp", "quit", args)
    print(f"\nquit calculator: {_ms(start)}")
    assert out["confirmed"]
    assert pc.get("app:calculatorapp", "running")["value"] is False


def test_layout_cycle_with_the_tests_own_windows(pc, own):
    notepad = own("notepad")
    calc = own("calculatorapp")
    time.sleep(0.5)
    assert pc.get(calc, "app")["value"] == "calculatorapp"
    # Restore never flickers a window to win focus, so save with Notepad in front.
    assert pc.set(notepad, "focused", True)["confirmed"]
    start = time.perf_counter()
    handle = pc.save("layout")["handle"]
    print(f"\nsave layout: {_ms(start)}")
    for address in (notepad, calc):
        assert pc.set(address, "state", "minimized")["confirmed"]
    start = time.perf_counter()
    out = pc.restore(handle)
    print(f"restore layout: {_ms(start)}; not restored: {len(out['not_restored'])}")
    assert out["confirmed"], out["not_restored"]
    print(f"focus came back: {pc.get(notepad, 'focused')['value']}")
    assert pc.get(notepad, "state")["value"] != "minimized"
    assert pc.get(calc, "state")["value"] != "minimized"
