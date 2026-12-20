# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Live tests of operating apps' own controls on a real Windows desktop.

Skipped unless on Windows with ``GAIA_COMPUTER_LIVE=1``. Each app is tested
only when it is not already running, so the user's own windows are never
touched: the tests launch their own Calculator, Notepad (on a temporary file)
and Settings, act only on those, and close them afterwards. The calendar test
uses a dedicated Chrome profile with a local HTML fixture. Settings is only
navigated; no setting is changed. Output names apps and timings, never window
titles or document text.
"""

import os
import statistics
import subprocess
import sys
import tempfile
import time

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("GAIA_COMPUTER_LIVE") != "1",
    reason="live desktop test: needs Windows and GAIA_COMPUTER_LIVE=1",
)

if sys.platform == "win32":
    import ctypes

    import psutil

    from gaia.computer.engine import Computer
    from gaia.computer.errors import (
        AppNotGranted,
        ApprovalNeeded,
        ComputerError,
        NotFound,
    )
    from gaia.computer.gate import Gate, PersonApproval
    from gaia.computer.model import Level, Risk
    from gaia.computer.providers.windows.controls import (
        ControlProvider,
        parse_control_address,
    )

WM_CLOSE = 0x0010
CALC, NOTEPAD, SETTINGS = "calculatorapp", "notepad", "systemsettings"
STEM = "gaia_controls_test"
_PROCESSES = {
    CALC: "calculatorapp.exe",
    NOTEPAD: "notepad.exe",
    SETTINGS: "systemsettings.exe",
}


def _ms(start):
    return round((time.perf_counter() - start) * 1000)


def _running(provider, app):
    """Whether the user may already have *app* open.

    Notepad counts while its process runs, because the test closes every
    window of the process it starts. Calculator and Settings keep a process
    in the background, so for them only an open window counts.
    """
    if app == NOTEPAD:
        return any(
            (p.info["name"] or "").lower() == _PROCESSES[app]
            for p in psutil.process_iter(["name"])
        )
    # A hidden or minimised window would be reused rather than a new one
    # opened; _launch skips when no new window appears.
    return any(provider._window_app(h) == app for h in provider.win.top_windows())


def _hwnd(address):
    return int(address.split(":", 1)[1].split("/", 1)[0])


def _gate(*apps):
    gate = Gate()
    gate.set_level(Level.APPS, PersonApproval("test"), keep=False)
    for app in apps:
        gate.grant_app(app, PersonApproval("test"))
    return gate


@pytest.fixture(scope="module")
def provider():
    p = ControlProvider()
    assert p.available()
    yield p
    p.close()


def _launch(provider, app, argv):
    """Start *app* and return its new window, or skip when that is not safe."""
    if _running(provider, app):
        pytest.skip(f"{app} is already running; its windows belong to the user")
    before = set(provider.win.top_windows())
    subprocess.Popen(argv)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for h in provider.win.top_windows():
            if (
                h not in before
                and not provider.win.owner(h)
                and provider._window_app(h) == app
            ):
                return h
        time.sleep(0.1)
    pytest.skip(f"{app} opened no new window; it may be reusing one of the user's")


def _close(provider, hwnd):
    win = provider.win
    if not win.is_window(hwnd):
        return
    ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and win.is_window(hwnd):
        time.sleep(0.1)
    assert not win.is_window(hwnd), "a window this test opened did not close"


@pytest.mark.parametrize(
    "dismiss,dates",
    [
        ("Close", "Jan 23 to Jan 28"),
        ("Date grid", "Jan 18 to Jan 25"),
        ("Close dialog", "Jan 24 to Jan 31"),
        ("Cancel", "Jan 21 to Jan 29"),
    ],
)
def test_chrome_loaded_grid_preview_and_cancel(tmp_path, monkeypatch, dismiss, dates):
    """Exercise real Windows UIA and pointer input without depending on fare service uptime."""
    from gaia.computer.app_worker import AppSession
    from gaia.computer.factory import build
    from gaia.computer.providers.windows import managed_site

    fixture = tmp_path / "grid.html"
    fixture.write_text(
        """<!doctype html><title>GAIA test calendar</title>
        <style>body{font:18px system-ui}button{padding:10px}
        #cells{display:grid;grid-template-columns:repeat(7,64px)}</style>
        <main><h1>GAIA test calendar · sample prices</h1>
          <select aria-label="Change ticket type. Round trip"><option>Round trip</option></select>
          <select aria-label="Where from? Seattle SEA"><option>Seattle</option></select>
          <select aria-label="Where to? Las Vegas LAS"><option>Las Vegas</option></select>
          <p><input aria-label="Departure" value="Fri, Jan 22">
          <input aria-label="Return" value="Thu, Jan 28"></p>
          <p>Track prices from Seattle to Las Vegas departing 2027-01-22 and returning 2027-01-28</p>
          <a href="#fare" aria-label="From 58 US dollars round trip total.">Round trip $58</a>
          <button onclick="grid.showModal()">Date grid</button>
        </main>
        <dialog id="grid"><h2>Dates</h2><p>GAIA test calendar</p><div id="cells"></div>
          <button onclick="grid.close()">Cancel</button>
          <button onclick="document.body.textContent='Unexpected apply'">OK</button>
        </dialog>
        <script>
        // A keyboard action or UIA Invoke alone must not pass a pointer test.
        let down, selected;
        document.addEventListener('pointerdown', e => {
          down = e.isTrusted && e.pointerType === 'mouse' && e.button === 0 && e.target;
        }, true);
        document.addEventListener('click', e => {
          if (!e.isTrusted || down !== e.target) e.stopImmediatePropagation();
          down = null;
        }, true);
        for (let end=25;end<=31;end++) for(let start=18;start<=24;start++){
          const cell=document.createElement('button');
          const original=start===22 && end===28;
          cell.textContent=original?'$58':'$111';
          cell.ariaLabel=cell.textContent+', Jan '+start+' to Jan '+end;
          cell.onclick=()=>{
            if(selected) selected.ariaLabel=selected.ariaLabel.replace(', selected','');
            selected=cell;
            cell.ariaLabel+=', selected';
          };
          cells.append(cell);
          if(original) {
            selected=cell;
            cell.ariaLabel+=', selected';
          }
        }
        </script>""",
        encoding="utf-8",
    )
    launch = managed_site.launch_chrome

    def open_fixture(args, **kwargs):
        assert args[-1].startswith("--app=https://www.google.com/travel/flights?")
        return launch([*args[:-1], "--app=" + fixture.as_uri()], **kwargs)

    monkeypatch.setattr(managed_site, "launch_chrome", open_fixture)
    monkeypatch.setenv("GAIA_EVAL_GOOGLE_FLIGHTS", "1")
    monkeypatch.delenv("GAIA_MANAGED_SITE_URL", raising=False)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    session = AppSession(build(_gate(), apps_only=True))
    approval = PersonApproval("test")

    def click(query, label, turn):
        params = {"app": "app:managedchrome", "_turn": turn}
        page = session.dispatch(
            {**params, "operation": "controls", "query": query}, approval
        )
        (row,) = page["results"]
        assert row["address"].startswith(label + " [") and "click" in row["actions"]
        return session.dispatch(
            {**params, "operation": "click", "control": row["address"]}, approval
        )

    try:
        session.dispatch(
            {
                "operation": "open",
                "query": "Google Flights",
                "value": "SEA to LAS 2027-01-22 2027-01-28",
                "_turn": 1,
            },
            approval,
        )
        opened = click("Date grid", "Date grid", 1)
        assert opened["calendar"]["visible_pairs"] == 49
        assert opened["calendar"]["selected"] == "Jan 22 to Jan 28"
        preview = click(dates, "$111, " + dates, 2)
        assert preview["confirmed"] and not preview["applied"]
        assert preview["selected"] == "$111, " + dates
        closed = click(dismiss, "Cancel", 3)
        assert closed["confirmed"]
        listing = session.dispatch(
            {
                "operation": "controls",
                "query": "flight_search",
                "app": "app:managedchrome",
            },
            approval,
        )["flight_search"]
        assert listing["dates_iso"] == ["2027-01-22", "2027-01-28"]
        assert listing["lowest_listed_round_trip_usd"] == 58
    finally:
        try:
            site = session.site
            if (
                site
                and site.hwnd
                and site.owns(site.hwnd, session.controls.win.pid(site.hwnd))
            ):
                _close(session.controls, site.hwnd)
        finally:
            session.pc.close()


@pytest.fixture(scope="module")
def calculator(provider):
    hwnd = _launch(provider, CALC, ["cmd", "/c", "start", "", "calculator:"])
    try:
        _wait_for(provider, "calculator seven")
        yield hwnd
    finally:
        _close(provider, hwnd)


@pytest.fixture(scope="module")
def notepad(provider):
    folder = tempfile.mkdtemp(prefix="gaia_controls_")
    path = os.path.join(folder, f"{STEM}.txt")
    with open(path, "w", encoding="utf-8"):
        pass
    hwnd = _launch(provider, NOTEPAD, ["notepad.exe", path])
    pid = provider.win.pid(hwnd)
    try:
        _wait_for(provider, "notepad text editor")
        yield hwnd
    finally:
        try:
            _close_notepad(provider, hwnd, pid)
        finally:
            # Notepad reports an error if its open file vanishes first.
            os.remove(path)
            os.rmdir(folder)


def _notepad_windows(provider, pid):
    win = provider.win
    return [
        h for h in win.top_windows() if win.pid(h) == pid and not provider.win.owner(h)
    ]


def _close_notepad(provider, hwnd, pid):
    """Close this test's tab (discarding its text), then every window of the
    Notepad process the test started (it was not running before)."""
    _standalone(provider)
    for _ in range(3):
        if not provider.win.is_window(hwnd):
            break
        found = [
            r
            for r in provider.find("control", f"notepad {STEM}")
            if _hwnd(r.address) == hwnd and r.properties["role"] == "tab"
        ]
        if not found:
            break
        if not found[0].properties.get("selected"):
            provider.act(found[0].address, "select", {})
        close = [
            r
            for r in provider.find("control", "notepad close tab")
            if _hwnd(r.address) == hwnd and r.name == "Close Tab"
        ]
        assert close, "Notepad's Close Tab button was not found"
        provider.act(close[0].address, "press", {})
        time.sleep(0.5)
        if not provider.win.is_window(hwnd):
            break
        dont = [
            r
            for r in provider.find("control", "notepad save")
            if r.name.lower().replace("’", "'") == "don't save"
            and provider.win.pid(_hwnd(r.address)) == pid
        ]
        if dont:
            provider.act(dont[0].address, "press", {})
            time.sleep(0.3)
    for h in _notepad_windows(provider, pid):
        _close(provider, h)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and psutil.pid_exists(pid):
        time.sleep(0.2)
    assert not psutil.pid_exists(pid), "the Notepad this test started did not exit"


@pytest.fixture(scope="module")
def settings(provider):
    hwnd = _launch(provider, SETTINGS, ["cmd", "/c", "start", "", "ms-settings:"])
    try:
        _wait_for(provider, "settings system")
        yield hwnd
    finally:
        _close(provider, hwnd)


def _standalone(provider):
    """Used without an engine (setup and cleanup of the test's own windows)."""
    provider.visible_to = lambda app: True


def _wait_for(provider, query, timeout=10.0):
    _standalone(provider)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if provider.find("control", query):
            return
        time.sleep(0.2)
    pytest.fail(f"no control matching {query!r} appeared within {timeout:.0f} s")


def _find(pc, query, *, name=None, role=None, hwnd=None, timeout=5.0):
    """Results of an engine find, filtered; retried while a page is still loading."""
    deadline = time.monotonic() + timeout
    while True:
        out = pc.find("control", query, limit=25)
        hits = [
            r
            for r in out["results"]
            if (name is None or r.get("name") == name)
            and (role is None or r["properties"]["role"] == role)
            and (hwnd is None or _hwnd(r["address"]) == hwnd)
        ]
        if hits or time.monotonic() >= deadline:
            return hits, out
        time.sleep(0.2)


# -- tests --------------------------------------------------------------------


def test_find_controls_by_name_is_fast(provider, calculator):
    pc = Computer([provider], gate=_gate(CALC))
    hits, _ = _find(pc, "calculator seven", name="Seven", hwnd=calculator)
    assert hits and hits[0]["properties"]["role"] == "button"
    assert hits[0]["properties"]["app"] == CALC
    assert "press" in hits[0]["actions"]
    times = []
    for _ in range(7):
        start = time.perf_counter()
        pc.find("control", "calculator")
        times.append(_ms(start))
    warm = statistics.median(times)
    print(f"\n[controls] calculator find, warm median {warm} ms (runs {times})")
    assert warm < 300


def test_press_calculator_buttons_and_read_the_display(provider, calculator):
    pc = Computer([provider], gate=_gate(CALC))
    changed = []
    for name in ("Clear", "Seven", "Plus", "Two", "Equals"):
        (button,), _ = _find(pc, f"calculator {name}", name=name, hwnd=calculator)
        start = time.perf_counter()
        try:
            result = pc.act(button["address"], "press")
        except ComputerError as e:
            if name == "Clear":  # an already-clear display does not change
                continue
            raise AssertionError(f"press {name}: {e}") from e
        print(f"[controls] press {name}: {_ms(start)} ms")
        assert result["confirmed"]
        changed += result.get("changed", [])
    assert any("9" in c for c in changed[-2:]), "the display did not read 9"


def test_type_into_notepad(provider, notepad):
    hwnd = notepad
    pc = Computer([provider], gate=_gate(NOTEPAD))
    ours, _ = _find(pc, f"notepad {STEM}", role="tab", hwnd=hwnd)
    assert (
        ours and ours[0]["properties"]["selected"]
    ), "the test's own tab is not active"
    (editor,), _ = _find(pc, "notepad text editor", role="field", hwnd=hwnd)
    assert pc.classify("pc_act", {"address": editor["address"], "action": "type"}) is (
        Risk.REVERSIBLE
    )
    text = "GAIA controls test 123"
    start = time.perf_counter()
    result = pc.act(editor["address"], "type", {"value": text})
    print(f"\n[controls] type into notepad: {_ms(start)} ms")
    assert result["confirmed"]
    assert pc.get(editor["address"], "value")["value"] == text
    # Typing over text replaces it for good, so a person must approve.
    again = {"address": editor["address"], "action": "type", "value": "second"}
    assert pc.classify("pc_act", again) is Risk.UNRESTORABLE
    with pytest.raises(ApprovalNeeded):
        pc.act(editor["address"], "type", {"value": "second"})
    pc.approve_call("pc_act", again)
    assert pc.act(editor["address"], "type", {"value": "second"})["confirmed"]


def test_navigate_settings_to_night_light(provider, settings):
    pc = Computer([provider], gate=_gate(SETTINGS))
    (system,), _ = _find(pc, "settings system", name="System", role="list item")
    # Settings is a confirm-tier app: each action needs a person's approval.
    call = {"address": system["address"], "action": system["actions"][0]}
    assert pc.classify("pc_act", call) is Risk.CONSEQUENTIAL
    pc.approve_call("pc_act", call)
    start = time.perf_counter()
    assert pc.act(system["address"], system["actions"][0])["confirmed"]
    print(f"\n[controls] settings: open System {_ms(start)} ms")
    display, _ = _find(pc, "settings display", name="Display", hwnd=settings)
    assert display, "System > Display was not found"
    pc.approve_call(
        "pc_act",
        {"address": display[0]["address"], "action": display[0]["actions"][0]},
    )
    start = time.perf_counter()
    assert pc.act(display[0]["address"], display[0]["actions"][0])["confirmed"]
    print(f"[controls] settings: open Display {_ms(start)} ms")
    start = time.perf_counter()
    switches, _ = _find(pc, "settings night light", role="switch", hwnd=settings)
    print(f"[controls] settings: find Night light {_ms(start)} ms")
    assert switches, "the Night light switch was not found"
    assert switches[0]["properties"]["value"] in ("on", "off")
    assert "toggle" in switches[0]["actions"]
    risk = pc.classify(
        "pc_act", {"address": switches[0]["address"], "action": "toggle"}
    )
    assert risk is Risk.CONSEQUENTIAL


def test_ungranted_app_is_hidden_and_refused(provider, calculator, notepad):
    granted = Computer([provider], gate=_gate(CALC))
    (seven,), _ = _find(granted, "calculator seven", name="Seven", hwnd=calculator)
    pc = Computer([provider], gate=_gate(NOTEPAD))
    walked = []
    real_list = provider._list
    provider._list = lambda ui, info: walked.append(info.hwnd) or real_list(ui, info)
    try:
        out = pc.find("control", "calculator")
    finally:
        del provider._list
    assert out["results"] == [] and CALC in out.get("not_granted", "")
    assert calculator not in walked, "an ungranted window was read"
    with pytest.raises(AppNotGranted):
        pc.act(seven["address"], "press")
    with pytest.raises(AppNotGranted):
        pc.get(seven["address"])


class _Posing(ControlProvider):
    """Reports chosen windows as another app, to drive the gate's tiers for real."""

    def __init__(self, poses):
        super().__init__()
        self.poses = poses

    def _window_app(self, hwnd):
        real = super()._window_app(hwnd)
        return self.poses.get(real, real)


def test_view_only_tier_reads_but_never_acts(calculator):
    p = _Posing({CALC: "msedge"})
    pc = Computer([p], gate=_gate("msedge"))
    (seven,), _ = _find(pc, "calculator seven", name="Seven", hwnd=calculator)
    assert seven["properties"]["role"] == "button"
    with pytest.raises(AppNotGranted, match="view-only"):
        pc.act(seven["address"], "press")


def test_click_only_tier_presses_but_never_types(calculator, notepad):
    hwnd = notepad
    p = _Posing({CALC: "windowsterminal", NOTEPAD: "windowsterminal"})
    pc = Computer([p], gate=_gate("windowsterminal"))
    (editor,), _ = _find(pc, "notepad text editor", role="field", hwnd=hwnd)
    with pytest.raises(AppNotGranted, match="click-only"):
        pc.act(editor["address"], "type", {"value": "no"})
    (eight,), _ = _find(pc, "calculator eight", name="Eight", hwnd=calculator)
    assert pc.act(eight["address"], "press")["confirmed"]


def test_unknown_control_number_says_find_again(provider, calculator):
    pc = Computer([provider], gate=_gate(CALC))
    with pytest.raises(NotFound, match="pc_find again"):
        pc.act(f"control:{calculator}/1.999999", "press")


def test_administrator_windows_are_named_not_waited_on(provider):
    if provider.win.self_elevated():
        pytest.skip("this test process runs as administrator")
    admin = [
        p.info["pid"]
        for p in psutil.process_iter(["name", "pid"])
        if (p.info["name"] or "").lower() == "taskmgr.exe"
    ]
    if not admin:
        pytest.skip("no administrator app (Task Manager) is running to check against")
    start = time.perf_counter()
    assert provider._elevated(admin[0])
    with_window = [
        h for h in provider.win.top_windows() if provider.win.pid(h) == admin[0]
    ]
    if with_window:
        # Through the engine it is never-tier: not read at all, not listed.
        pc = Computer([provider], gate=_gate())
        walked = []
        real_list = provider._list
        provider._list = lambda ui, info: walked.append(info.hwnd) or real_list(
            ui, info
        )
        try:
            assert pc.find("control", "task manager")["results"] == []
        finally:
            del provider._list
        assert not walked
        # Read directly, the administrator window is named, not waited on.
        _standalone(provider)
        with pytest.raises(ComputerError, match="administrator"):
            provider.find("control", "task manager")
    print(f"\n[controls] administrator check: {_ms(start)} ms")
    assert _ms(start) < 1000


@pytest.mark.skipif(
    os.environ.get("GAIA_COMPUTER_LIVE_POINTER") != "1",
    reason="moves the pointer and brings a window forward: GAIA_COMPUTER_LIVE_POINTER=1",
)
def test_pointer_click_fallback(provider, calculator):
    # No Calculator button lacks a pattern, so drive the fallback directly.
    _standalone(provider)
    (five,) = [
        r
        for r in provider.find("control", "calculator five")
        if _hwnd(r.address) == calculator and r.name == "Five"
    ]
    _, gen, n = parse_control_address(five.address)
    ident = provider._table.get(calculator, gen, n)
    before = provider.win.foreground()
    try:
        start = time.perf_counter()
        result = provider._click(calculator, gen, n, ident, Risk.REVERSIBLE)
        print(f"\n[controls] pointer click: {_ms(start)} ms")
    finally:
        if before:
            provider.win.bring_to_front(before)
    assert result["confirmed"]
    assert any("5" in c for c in result.get("changed", []))



@pytest.mark.parametrize("cancel", [False, True])
def test_canvas_drag_releases_on_real_desktop(cancel):
    """Record native pointer events on a disposable surface, never a user document."""
    import tkinter as tk
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from gaia.computer.errors import Cancelled
    from gaia.computer.providers.windows.controls import _Win32
    from gaia.computer.providers.windows.gestures import drag
    from gaia.computer.providers.windows.input_guard import InputGuard

    win = _Win32()
    assert win.ensure_dpi_aware()
    root = tk.Tk()
    root.title("GAIA pointer test")
    root.geometry("590x350+170+170")
    canvas = tk.Canvas(root, bg="#102032", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    pressed, released, moves = [], [], []
    stop = Event()

    def move(event):
        moves.append((event.x, event.y))
        if cancel and len(moves) == 4:
            stop.set()

    canvas.bind("<ButtonPress-1>", lambda e: pressed.append((e.x, e.y)))
    canvas.bind("<ButtonRelease-1>", lambda e: released.append((e.x, e.y)))
    canvas.bind("<B1-Motion>", move)
    try:
        root.update()
        hwnd = win.root(canvas.winfo_id())
        x, y = canvas.winfo_rootx(), canvas.winfo_rooty()
        bounds = x, y, x + canvas.winfo_width(), y + canvas.winfo_height()
        guard = InputGuard(stop.is_set)

        def run():
            guard.begin()()
            assert win.bring_to_front(hwnd)
            drag(win, hwnd, lambda: bounds, (60, 90), (510, 290), guard)

        with ThreadPoolExecutor(max_workers=1) as executor:
            job = executor.submit(run)
            deadline = time.monotonic() + 20
            while not job.done() and time.monotonic() < deadline:
                root.update()
                time.sleep(0.005)
            if not job.done():
                stop.set()
                pytest.fail("Pointer gesture did not terminate")
            for _ in range(10):
                root.update()
                time.sleep(0.01)
            if cancel:
                with pytest.raises(Cancelled):
                    job.result()
            else:
                job.result()
        assert pressed == [(60, 90)]
        assert len(released) == 1
        assert len(moves) >= 4
        assert (released[0] == (510, 290)) is not cancel
        assert not win.user32.GetAsyncKeyState(1) & 0x8000
    finally:
        stop.set()
        root.destroy()
