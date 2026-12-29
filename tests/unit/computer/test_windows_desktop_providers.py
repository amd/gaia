# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pure logic of the Windows window and app providers. Runs on every OS."""

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from gaia.computer import Computer, Gate, Level, PersonApproval, Risk
from gaia.computer.errors import AppNotGranted, ComputerError, NotSupported, Refused
from gaia.computer.gate import tier_of
from gaia.computer.providers.windows import apps as A
from gaia.computer.providers.windows import windows as W
from gaia.utils import file_lock

# -- windows: text and bounds -------------------------------------------------


def test_enumeration_never_queries_title_of_own_pointer_overlay(monkeypatch):
    from unittest.mock import Mock

    api = Mock()
    api.enum_proc.side_effect = lambda callback: callback
    api.EnumWindows.side_effect = lambda cb, _: [cb(h, 0) for h in (1, 2, 3)]
    monkeypatch.setattr(W, "_api", lambda: api)
    desktop = Mock()
    desktop.pid_of.side_effect = [W.os.getpid(), 0, W.os.getpid() + 1]
    desktop._listable.return_value = True
    assert W._Desktop.handles(desktop) == [3]
    desktop._listable.assert_called_once_with(3)


def test_truncate_title_keeps_short_and_marks_cut():
    assert W.truncate_title("Notes") == "Notes"
    long = "x" * 80
    out = W.truncate_title(long)
    assert len(out) == 60 and out.endswith("…")
    assert W.truncate_title("  a \n b  ") == "a b"


@pytest.mark.parametrize(
    "value",
    ["100,80,1200,800", " 100 , 80 , 1200 , 800 ", [100, 80, 1200, 800]],
)
def test_parse_bounds_accepts_common_forms(value):
    assert W.parse_bounds(value) == (100, 80, 1200, 800)


def test_parse_bounds_accepts_dict_and_floats():
    assert W.parse_bounds({"x": 1, "y": 2, "width": 3.4, "height": 4.6}) == (
        1,
        2,
        3,
        5,
    )


@pytest.mark.parametrize("value", ["1,2,3", "a,b,c,d", "1,2,0,5", "1,2,-4,5", None])
def test_parse_bounds_rejects_bad_input_with_the_expected_form(value):
    with pytest.raises(NotSupported, match="x,y,width,height|positive"):
        W.parse_bounds(value)


def test_rect_to_bounds_round_trips():
    assert W.rect_to_bounds((10, 20, 110, 220)) == "10,20,100,200"
    assert W.parse_bounds(W.rect_to_bounds((10, 20, 110, 220))) == (10, 20, 100, 200)


# -- windows: monitors -------------------------------------------------------

LEFT = W.Monitor((-1920, 0, 0, 1080), (-1920, 0, 0, 1040), False, 2)
MAIN = W.Monitor((0, 0, 2560, 1440), (0, 0, 2560, 1392), True, 1)
TOP = W.Monitor((0, -1080, 1920, 0), (0, -1080, 1920, -40), False, 3)


def test_monitors_use_windows_display_numbers_like_the_display_provider():
    assert W.display_number("\\\\.\\DISPLAY2") == 2
    assert W.display_number("\\\\.\\DISPLAY12") == 12
    with pytest.raises(ComputerError):
        W.display_number("\\\\.\\SCREEN")
    assert W.order_monitors([TOP, LEFT, MAIN]) == [MAIN, LEFT, TOP]
    mons = W.order_monitors([LEFT, MAIN])
    assert W.monitor_of((-1800, 100, -900, 700), mons).number == 2
    assert W.monitor_numbered(2, mons) is LEFT
    with pytest.raises(NotSupported, match="no monitor 7"):
        W.monitor_numbered(7, mons)


def test_display_numbers_match_the_display_provider():
    display = pytest.importorskip("gaia.computer.providers.windows.display")
    for name in ("\\\\.\\DISPLAY1", "\\\\.\\DISPLAY3"):
        assert W.display_number(name) == display.display_number(name)


def test_monitor_index_picks_largest_overlap():
    mons = W.order_monitors([LEFT, MAIN])
    assert W.monitor_index((100, 100, 900, 700), mons) == 1
    assert W.monitor_index((-1800, 100, -900, 700), mons) == 2
    # Straddling: most of it on the left monitor.
    assert W.monitor_index((-1000, 0, 200, 500), mons) == 2


def test_monitor_index_nearest_when_off_screen():
    mons = W.order_monitors([LEFT, MAIN])
    assert W.monitor_index((3000, 100, 3200, 300), mons) == 1
    assert W.monitor_index((-4000, 100, -3000, 300), mons) == 2


def test_monitor_index_with_no_monitors_fails_loudly():
    with pytest.raises(ComputerError):
        W.monitor_index((0, 0, 1, 1), [])


def test_map_rect_keeps_size_and_relative_position():
    rect = (100, 100, 900, 700)  # 800x600 near the top left of MAIN
    moved = W.map_rect_to_monitor(rect, MAIN.work, LEFT.work)
    assert moved[2] - moved[0] == 800 and moved[3] - moved[1] == 600
    assert LEFT.work[0] <= moved[0] and moved[2] <= LEFT.work[2]
    # A window flush right stays flush right.
    right = (2560 - 800, 0, 2560, 600)
    moved = W.map_rect_to_monitor(right, MAIN.work, LEFT.work)
    assert moved[2] == LEFT.work[2]


def test_map_rect_shrinks_to_a_smaller_work_area():
    big = (0, 0, 2500, 1300)
    moved = W.map_rect_to_monitor(big, MAIN.work, LEFT.work)
    assert moved == (LEFT.work[0], 0, LEFT.work[2], 1040)


def test_workspace_coordinates_round_trip_with_a_top_taskbar():
    mon = W.Monitor((0, 0, 1920, 1080), (0, 48, 1920, 1080), True)
    screen = (100, 148, 900, 748)
    ws = W.to_workspace(screen, mon)
    assert ws == (100, 100, 900, 700)
    assert W.from_workspace(ws, mon) == screen


def test_relative_order_and_same_rect():
    assert W.relative_order([3, 1], [5, 1, 4, 3]) == [1, 3]
    assert W.same_rect((0, 0, 10, 10), (1, -2, 10, 11))
    assert not W.same_rect((0, 0, 10, 10), (0, 0, 10, 20))


def _info(**kw):
    base = dict(
        hwnd=42,
        pid=7,
        app="notepad",
        title="t" * 70,
        state="normal",
        rect=(10, 20, 810, 620),
        normal=(10, 20, 810, 620),
        monitor=1,
        order=1,
        focused=True,
        controllable=True,
        topmost=False,
    )
    base.update(kw)
    return W.WindowInfo(**base)


def test_window_resource_properties():
    r = W.WindowProvider()._resource(_info())
    assert r.address == "window:42"
    p = r.properties
    assert (p["x"], p["y"], p["width"], p["height"]) == (10, 20, 800, 600)
    assert len(p["title"]) == 60
    assert set(r.settable) == {"state", "monitor", "focused", "bounds"}
    assert set(r.actions) == {"raise", "close"}


def test_administrator_window_is_read_only_and_says_why():
    r = W.WindowProvider()._resource(_info(controllable=False))
    assert r.properties["controllable"] is False
    assert not r.settable and not r.actions
    assert "administrator" in r.note


def test_window_specs():
    p = W.WindowProvider.__new__(W.WindowProvider)
    assert p.property_spec("window:1", "state").values == W.WINDOW_STATES
    assert p.property_spec("window:1", "bounds").settable
    assert p.property_spec("window:1", "nope") is None
    assert p.action_spec("window:1", "close").risk is Risk.CONSEQUENTIAL
    assert p.action_spec("window:1", "raise").risk is Risk.REVERSIBLE


def _outcome(**kw):
    base = dict(problems=[], skipped=[], restored=3, changed={}, focus="returned")
    base.update(kw)
    return base


def test_layout_result_reports_problems_and_skips():
    ok = W._LayoutRestore.result(_outcome(skipped=["x: closed"]), retried=True)
    assert ok["confirmed"] and ok["skipped"] == ["x: closed"]
    assert "second pass" in ok["detail"]
    bad = W._LayoutRestore.result(_outcome(problems=["order"]), retried=True)
    assert not bad["confirmed"] and bad["detail"] == "order"


def test_focus_is_reported_apart_from_the_layout():
    """A refused focus no longer makes a verified layout unconfirmed."""
    focus = "not returned: Windows did not allow it"
    out = W._LayoutRestore.result(_outcome(focus=focus), retried=False)
    assert out["confirmed"] is True and out["focus"] == focus
    assert set(out) == {"confirmed", "focus", "skipped", "detail", "changed"}


# -- apps: naming and categories ----------------------------------------------


def test_slug():
    assert A.slug("Snipping Tool") == "snipping-tool"
    assert A.slug("Notepad++") == "notepad++"
    assert A.slug("  ") == "app"


@pytest.mark.parametrize(
    "exe,name,category",
    [
        ("chrome", "Google Chrome", "browser"),
        (None, "Microsoft Edge", "browser"),
        ("windowsterminal", "Terminal", "terminal"),
        (None, "Command Prompt", "terminal"),
        ("notepad", "Notepad", "editor"),
        ("slack", "Slack", "chat"),
        ("winword", "Word", "office"),
        (None, "Media Player", "media"),
        ("systemsettings", "Settings", "system"),
        ("calculatorapp", "Calculator", "utility"),
        ("mspaint", "Paint", "graphics"),
        (None, "Some Unknown Tool", None),
    ],
)
def test_category_of(exe, name, category):
    assert A.category_of(exe, name) == category


def test_category_words_do_not_match_inside_other_words():
    assert A.category_of(None, "WordPad") is None
    assert A.category_of(None, "QR Code Scanner") is None


def _apps(**kw):
    return A.AppProvider(index=A.AppIndex(reader=lambda: []), **kw)


@pytest.mark.parametrize(
    "exe,tier",
    [
        ("chrome", "view"),
        ("windowsterminal", "click"),
        ("code", "click"),
        ("1password", "never"),
        ("keepassxc", "never"),
        ("taskmgr", "never"),
        ("notepad", "full"),
    ],
)
def test_app_control_reports_the_grant_tier(exe, tier):
    entry = A.AppEntry(exe, exe, "id", exe, None, running=True, windows=1)
    r = _apps()._resource(entry)
    assert r.properties["control"] == tier
    if tier == "never":
        assert not r.actions and "never" in r.note


def test_app_resource_actions_follow_state():
    stopped = _apps()._resource(A.AppEntry("x", "X", "id", "x", None))
    assert stopped.actions == ["launch"]
    running = _apps()._resource(
        A.AppEntry("x", "X", "id", "x", "editor", running=True, windows=2)
    )
    assert running.actions == ["launch", "quit", "force_quit"]
    assert running.properties["category"] == "editor"
    unknown = _apps()._resource(A.AppEntry("y", "Y", "id", None, None))
    assert "cannot tell" in unknown.note


def test_exe_from_target():
    assert A.exe_from_target("x", r"C:\Program Files\App\App.EXE") == "app"
    assert A.exe_from_target("x", "::{GUID}") is None
    assert A.exe_from_target("Microsoft.Windows.Explorer", "::{GUID}") == "explorer"
    assert A.exe_from_target("x", None) is None


MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10">
  <Applications>
    <Application Id="Other" Executable="Other.exe"/>
    <Application Id="App" Executable="Notepad\\Notepad.exe"/>
    <Application Id="Dev" Executable="$targetnametoken$.exe"/>
  </Applications>
</Package>"""


def test_exe_from_manifest():
    assert A.exe_from_manifest(MANIFEST, "App") == "notepad"
    assert A.exe_from_manifest(MANIFEST, "Other") == "other"
    assert A.exe_from_manifest(MANIFEST, "Dev") is None
    assert A.exe_from_manifest(MANIFEST, "Missing") is None
    with pytest.raises(ValueError):
        A.exe_from_manifest("<not xml", "App")


def test_assign_keys_gives_the_exe_key_to_the_best_name():
    rows = [
        {"name": "Node.js command prompt", "exe": "cmd"},
        {"name": "Command Prompt", "exe": "cmd"},
        {"name": "Notepad", "exe": None},
        {"name": "Notes", "exe": "notepad"},
    ]
    keys = {r["name"]: r["key"] for r in A.assign_keys(rows)}
    assert keys["Command Prompt"] == "cmd" or keys["Node.js command prompt"] == "cmd"
    assert keys["Notes"] == "notepad"
    assert keys["Notepad"] == "notepad-2"
    assert len(set(keys.values())) == len(rows)


def test_assign_keys_prefers_the_entry_named_after_its_exe():
    rows = [
        {"name": "Install Additional Tools", "exe": "cmd"},
        {"name": "cmd", "exe": "cmd"},
    ]
    keys = {r["name"]: r["key"] for r in A.assign_keys(rows)}
    assert keys["cmd"] == "cmd"


def test_office_component_launch_and_host_match(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock

    office = A.libreoffice
    monkeypatch.setattr(office, "_program", lambda: tmp_path)
    app_id = "TheDocumentFoundation.LibreOffice.Impress"
    program = tmp_path / "simpress.exe"
    host = tmp_path / "soffice.bin"
    assert office.launcher(app_id, "simpress") is None
    program.touch()
    assert office.launcher(app_id, "simpress") == program
    assert office.launcher(app_id, "swriter") is None
    assert office.launcher(app_id + ".extra", "simpress") is None
    assert office.launcher(app_id, "../simpress") is None
    title = "Untitled 1 - LibreOffice Impress"
    assert office.window_component(host, title) == "simpress"
    assert (
        office.window_component(host, "Untitled 1 \u2014 LibreOffice Impress")
        == "simpress"
    )
    assert office.window_component(host, "Untitled 2 - LibreOffice Calc") == "scalc"
    assert office.window_component(host, "Select a Template") is None
    assert office.window_component(tmp_path / "other" / host.name, title) is None

    provider = _apps()
    entry = A.merge(
        A.build_rows(
            [{"id": app_id, "name": "LibreOffice Impress", "target": str(program)}]
        ),
        {},
        {},
    )["simpress"]
    window = SimpleNamespace(app="simpress", hwnd=8, focused=True)
    monkeypatch.setattr(provider, "_windows", Mock(side_effect=[[], [window]]))
    monkeypatch.setattr(A, "_running_processes", lambda: {})
    launch = Mock()
    monkeypatch.setattr(A.app_launch, "open_program", launch)
    assert provider._launch(entry, 1)["window"] == "window:8"
    launch.assert_called_once_with(program)


def test_direct_launch_uses_desktop_shell_without_arguments(tmp_path, monkeypatch):
    import ctypes
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    monkeypatch.setitem(
        sys.modules, "comtypes.automation", SimpleNamespace(VARIANT=ctypes.c_long)
    )
    shell = Mock()
    desktop = Mock()
    target = tmp_path / "path with spaces" / "simpress.exe"
    find = shell.Windows.return_value.FindWindowSW
    find.return_value = None
    with pytest.raises(A.ComputerError, match="not available"):
        A.app_launch._open_on_desktop(shell, target)
    shell.ShellExecute.assert_not_called()

    def find_desktop(location, root, kind, handle, flags):
        assert (kind, flags) == (8, 1)
        ctypes.cast(handle, ctypes.POINTER(ctypes.c_long))[0] = 42
        return desktop

    find.side_effect = find_desktop
    A.app_launch._open_on_desktop(shell, target)
    desktop.Document.Application.ShellExecute.assert_called_once_with(
        str(target), "", str(target.parent), "open", 1
    )


def test_launch_running_program_uses_desktop_shell(monkeypatch, tmp_path):
    from unittest.mock import Mock

    provider = _apps()
    entry = A.AppEntry("editor", "Editor", None, "editor", None)
    program = tmp_path / "Editor.exe"
    monkeypatch.setattr(provider, "_exe_path", lambda _: str(program))
    monkeypatch.setattr(provider, "_windows", lambda: [])
    monkeypatch.setattr(A, "_running_processes", lambda: {})
    launch = Mock(side_effect=OSError("test stopped here"))
    monkeypatch.setattr(A.app_launch, "open_program", launch)
    with pytest.raises(A.ComputerError, match="Windows could not open"):
        provider._launch(entry, 1)
    launch.assert_called_once_with(program)


def test_build_rows_skips_nameless_entries_and_categorises():
    raw = [
        {"name": "Notepad", "id": "N!App", "target": r"C:\W\notepad.exe"},
        {"name": "", "id": "x"},
        {"name": "Thing", "id": ""},
    ]
    rows = A.build_rows(raw)
    assert [(r["key"], r["category"]) for r in rows] == [("notepad", "editor")]


def test_system_shortcuts_without_explicit_ids_use_only_the_os_directory(
    tmp_path, monkeypatch
):
    from unittest.mock import Mock

    root = tmp_path / "System32"
    root.mkdir()
    program = root / "utility.exe"
    program.touch()
    other = tmp_path / "utility.exe"
    other.touch()
    monkeypatch.setattr(A, "_system_directory", lambda: root)
    links = [tmp_path / f"{n}.lnk" for n in range(4)]
    monkeypatch.setattr(A, "_shared_links", lambda _: links)
    shell = Mock()
    shell.NameSpace.return_value.Items.return_value.Count = 0
    entries = []
    for name, target, args in (
        ("Utility", program, None),
        ("Command", program, "/run"),
        ("Other", other, None),
        ("Duplicate", program, ""),
    ):
        link = Mock(Name=name)
        link.ExtendedProperty.side_effect = {
            "System.Link.TargetParsingPath": str(target),
            "System.Link.Arguments": args,
        }.get
        entries.append(link)
    shell.NameSpace.return_value.ParseName.side_effect = entries
    rows = A.build_rows(A._shell_rows(shell))
    assert [(r["name"], r["id"]) for r in rows] == [("Utility", "system32:utility.exe")]
    entry = A.merge(rows, {}, {})["utility"]
    provider = _apps()
    monkeypatch.setattr(provider, "_windows", lambda: [])
    monkeypatch.setattr(A, "_running_processes", lambda: {})
    launch = Mock(side_effect=OSError("test stopped here"))
    monkeypatch.setattr(A.app_launch, "open_program", launch)
    with pytest.raises(ComputerError, match="Windows could not open"):
        provider._launch(entry, 1)
    launch.assert_called_once_with(program)
    program.unlink()
    with pytest.raises(A.NotSupported, match="changed"):
        provider._launch(entry, 1)
    launch.assert_called_once()


@pytest.mark.parametrize(
    "filename",
    [
        "../utility.exe",
        r"..\utility.exe",
        "x.cmd",
        "x.exe /run",
        "file:app.exe",
        r"C:\app.exe",
    ],
)
def test_system_program_cannot_take_a_path_or_arguments(filename):
    assert A._system_program(filename) is None


def test_shared_start_entries_use_only_registered_ids_and_keep_native_names():
    shared = dict(
        name="Google Chrome", id="Chrome", target=r"C:\Apps\chrome.exe", shared=True
    )
    native = dict(name="Microsoft Edge", id="MSEdge", target=r"C:\Apps\msedge.exe")
    rows = A.build_rows(
        [
            shared,
            dict(shared, id="CHROME"),
            dict(shared, id="msedge"),
            native,
            dict(shared, id=r"..\run"),
            dict(shared, id="file:thing"),
            dict(shared, id="Other", target=r"\\server\apps\other.exe"),
            dict(shared, id="Script", target=r"C:\Apps\run.cmd"),
        ]
    )
    assert [(row["name"], row["id"]) for row in rows] == [
        ("Google Chrome", "Chrome"),
        ("Microsoft Edge", "MSEdge"),
    ]
    apps = A.merge(rows, {"msedge"}, {})
    assert apps["chrome"].launch_id == "Chrome"
    assert not apps["chrome"].running
    assert apps["msedge"].running


# -- apps: index -------------------------------------------------------------


def test_is_stale():
    assert A.is_stale(0, 1000)
    assert not A.is_stale(1000, 1000 + 60)
    assert A.is_stale(1000, 1000 + A.STALE_SECONDS + 1)
    assert A.is_stale(10_000, 1000)  # clock went backwards


def _index(tmp_path, rows_fn, now):
    calls = []

    def reader():
        calls.append(1)
        return rows_fn()

    idx = A.AppIndex(
        path=tmp_path / "computer" / "apps.json", reader=reader, clock=lambda: now[0]
    )
    return idx, calls


def test_index_builds_once_and_is_reused(tmp_path):
    now = [1000.0]
    idx, calls = _index(
        tmp_path, lambda: [{"name": "Notepad", "id": "N", "target": "n.exe"}], now
    )
    first = idx.rows()
    assert [r["key"] for r in first] == ["n"]
    assert idx.rows() is first
    assert len(calls) == 1
    data = json.loads(idx.path.read_text(encoding="utf-8"))
    assert data["version"] == A.INDEX_VERSION and data["built"] == 1000.0
    again, calls2 = _index(tmp_path, lambda: [], now)
    assert [r["key"] for r in again.rows()] == ["n"] and not calls2


def test_new_install_found_on_miss_without_rescanning_successes(tmp_path, monkeypatch):
    now = [1000.0]
    installed = [{"name": "Notepad", "id": "N", "target": "n.exe"}]
    idx, calls = _index(tmp_path, lambda: installed, now)
    apps = A.AppProvider(index=idx)
    monkeypatch.setattr(A, "_running_processes", lambda: {})
    monkeypatch.setattr(apps, "_windows", lambda: [])
    assert apps.find("app", "Notepad")
    now[0] += A.MISS_REFRESH_SECONDS + 1
    installed.append({"name": "Blender", "id": "B", "target": "blender.exe"})
    assert apps.find("app", "Notepad")
    assert not apps.find("app", "running")
    assert len(calls) == 1
    found = apps.find("app", "Blender")
    assert [r.address for r in found] == ["app:blender"]
    assert "launch" in found[0].actions
    assert apps.describe("app:blender").name == "Blender"
    for q in ("absent such program", "absent", "such", "program"):
        assert not apps.find("app", q)
    assert len(calls) == 2


def test_simultaneous_searches_share_shell_scan(tmp_path):
    now = [1000.0]
    idx, calls = _index(tmp_path, lambda: [{"name": "A", "id": "A"}], now)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(lambda _: idx.rows(), range(30)))
        assert len(calls) == 1
        now[0] += A.MISS_REFRESH_SECONDS + 1
        list(pool.map(lambda _: idx.refresh_on_miss(), range(30)))
        assert len(calls) == 2


def test_two_sessions_publish_independent_files(tmp_path, monkeypatch):
    barrier = threading.Barrier(2)
    replace = file_lock.replace_retrying

    def publish(src, dst):
        barrier.wait(timeout=5)
        replace(src, dst)

    monkeypatch.setattr(file_lock, "replace_retrying", publish)
    indexes = [
        A.AppIndex(
            path=tmp_path / "apps.json",
            reader=lambda name=name: [{"name": name, "id": name}],
        )
        for name in ("First", "Second")
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(lambda index: index.build(), indexes))
    assert [r[0]["name"] for r in rows] == ["First", "Second"]
    assert json.loads(indexes[0].path.read_text())["apps"] in rows
    assert not list(tmp_path.glob(".apps.json.*"))


def test_failed_index_publish_keeps_previous_file(tmp_path, monkeypatch):
    idx, _ = _index(tmp_path, lambda: [{"name": "A", "id": "A"}], [1000.0])
    idx.build()
    previous = idx.path.read_bytes()

    def denied(*args):
        raise PermissionError("busy")

    monkeypatch.setattr(file_lock, "replace_retrying", denied)
    with pytest.raises(ComputerError, match="busy"):
        idx.build()
    assert idx.path.read_bytes() == previous
    assert not list(idx.path.parent.glob(".apps.json.*"))


def test_stale_index_is_served_then_refreshed_in_the_background(tmp_path):
    now = [1000.0]
    names = [["Old"]]
    idx, calls = _index(tmp_path, lambda: [{"name": n, "id": n} for n in names[0]], now)
    idx.rows()
    names[0] = ["New"]
    now[0] += A.STALE_SECONDS + 10
    assert [r["name"] for r in idx.rows()] == ["Old"]
    for t in threading.enumerate():
        if t.name == "gaia-app-index":
            t.join(5)
    assert [r["name"] for r in idx.rows()] == ["New"]
    assert len(calls) == 2


def test_first_build_failure_is_loud(tmp_path):
    def broken():
        raise ComputerError("shell list failed")

    idx = A.AppIndex(path=tmp_path / "apps.json", reader=broken)
    with pytest.raises(ComputerError, match="shell list failed"):
        idx.rows()


def test_background_failure_keeps_the_old_index_and_records_why(tmp_path):
    now = [1000.0]
    fail = [False]

    def reader():
        if fail[0]:
            raise ComputerError("boom")
        return [{"name": "A", "id": "a"}]

    idx = A.AppIndex(path=tmp_path / "apps.json", reader=reader, clock=lambda: now[0])
    idx.rows()
    fail[0] = True
    now[0] += A.STALE_SECONDS + 1
    assert [r["name"] for r in idx.rows()] == ["A"]
    for t in threading.enumerate():
        if t.name == "gaia-app-index":
            t.join(5)
    assert idx.last_error == "boom"


# -- apps: merge and search ---------------------------------------------------

INDEX = [
    {
        "key": "notepad",
        "name": "Notepad",
        "id": "N!App",
        "exe": "notepad",
        "category": "editor",
    },
    {
        "key": "chrome",
        "name": "Google Chrome",
        "id": "C",
        "exe": "chrome",
        "category": "browser",
    },
    {"key": "help", "name": "Help", "id": "H", "exe": None, "category": None},
]


def test_merge_marks_running_and_counts_windows():
    merged = A.merge(
        INDEX, {"chrome": "C:/c.exe", "svchost": None}, {"chrome": 3, "tool": 1}
    )
    assert merged["chrome"].running and merged["chrome"].windows == 3
    assert not merged["notepad"].running and merged["notepad"].windows == 0
    assert not merged["help"].running
    # A window is discoverable even without a matching program to terminate.
    assert merged["tool"].is_open and not merged["tool"].running
    assert merged["tool"].launch_id is None
    # A background process without windows is not.
    assert "svchost" not in merged


@pytest.mark.parametrize("app,host", [("writer", "office"), ("studio", "suitehost")])
def test_running_app_includes_attributed_windows_without_process_actions(
    monkeypatch, app, host
):
    row = {"key": app, "name": app.title(), "exe": app, "id": app.upper()}
    entries = A.merge([*INDEX, row], {host}, {app: 1})
    provider = _apps()
    monkeypatch.setattr(provider, "_entries", lambda: entries)
    address = "app:" + app
    assert A.rank_matches(entries.values(), "")[0].key == app
    assert [hit.address for hit in provider.find("app", "running")] == [address]
    assert provider.get(address, "running") is True
    assert provider.get(address, "windows") == 1
    assert provider.describe(address).actions == ["launch"]

    entries = A.merge([*INDEX, row], {host}, {})
    assert provider.get(address, "running") is False
    assert not provider.find("app", "running")


@pytest.mark.parametrize(
    ("query", "key"),
    [
        ("VS Code", "code"),
        ("VsCode", "code"),
        (" visual   studio CODE ", "code"),
        ("Task Manager", "taskmgr"),
        ("File Explorer", "explorer"),
        ("PowerPoint", "powerpnt"),
        ("clock", "time"),
        ("Calculator", "calc"),
    ],
)
def test_find_matches_the_window_alias_even_when_only_process_is_known(query, key):
    entries = A.merge([], {key}, {key: 1})
    assert [e.key for e in A.rank_matches(entries.values(), query)] == [key]


def test_exact_alias_keeps_direct_matches_and_requires_the_canonical_key():
    editor = A.AppEntry("code", "code", None, "code", "editor", True, 1)
    other = A.AppEntry("trainer", "VS Code lessons", None, None, "utility")
    unrelated = A.AppEntry(
        "code-helper", "helper", None, "code-helper.exe", None, True, 1
    )
    assert A.rank_matches([other, unrelated, editor], "VS Code") == [editor, other]
    assert A.rank_matches([editor], "VS Code lessons") == []
    assert A.rank_matches([editor], "VS") == []
    assert A.rank_matches([editor], "running vs code") == [editor]
    assert A.rank_matches([other], "running vs code") == []
    assert A.rank_matches([editor], "code") == [editor]


def test_shortcut_name_does_not_identify_a_process_for_an_alias():
    shortcut = {"key": "time", "name": "Time", "id": "SomeOtherTimeApp", "exe": None}
    apps = A.merge([shortcut], {"time"}, {"time": 1})
    assert [e.key for e in A.rank_matches(apps.values(), "clock")] == ["time-running"]
    assert len(A.rank_matches(apps.values(), "time")) == 2
    assert A.rank_matches([apps["time"]], "clock") == []


def test_installed_alias_uses_the_executable_identity(monkeypatch):
    entry = {"key": "ms-ide", "name": "Visual Studio Code", "exe": "code", "id": "IDE"}
    different = {"key": "code", "name": "Snippet shelf", "exe": "other", "id": "OTHER"}
    apps = A.merge([entry, different], {"code"}, {"code": 1})
    provider = _apps()
    monkeypatch.setattr(provider, "_entries", lambda: apps)
    assert [r.address for r in provider.find("app", "vs code")] == ["app:ms-ide"]
    assert A.rank_matches(apps.values(), "vscode") == [apps["ms-ide"]]


def test_rank_matches_puts_running_apps_first():
    merged = A.merge(INDEX, {"chrome": None}, {"chrome": 1})
    names = [e.name for e in A.rank_matches(merged.values(), "")]
    assert names[0] == "Google Chrome"
    assert [e.key for e in A.rank_matches(merged.values(), "browser")] == ["chrome"]
    assert [e.key for e in A.rank_matches(merged.values(), "note")] == ["notepad"]
    assert A.rank_matches(merged.values(), "no such thing") == []


def test_protected_apps():
    assert A._protected("gaia")
    assert A._protected("gaia-cli")
    assert A._protected("gaiacpp")
    assert A._protected("svchost")
    assert not A._protected("notepad")


# -- through the engine --------------------------------------------------------


RAW = [
    {"name": "Notepad", "id": "N!App", "target": "C:/W/notepad.exe"},
    {"name": "Google Chrome", "id": "C", "target": "C:/G/chrome.exe"},
    {"name": "Help", "id": "H"},
    {"name": "1Password", "id": "P", "target": "C:/P/1Password.exe"},
    {"name": "Command Prompt", "id": "Cmd", "target": "C:/W/cmd.exe"},
    {"name": "Node.js command prompt", "id": "Node", "target": "C:/W/cmd.exe"},
]


class _FakeApps(A.AppProvider):
    """The real provider over a temporary index, with running apps faked."""

    def __init__(self, tmp_path, hint_fn=None):
        index = A.AppIndex(path=tmp_path / "apps.json", reader=lambda: RAW)
        super().__init__(index=index, hint_fn=hint_fn)
        self.scans = 0

    def available(self):
        return True

    def _entries(self, fresh=False):
        self.scans += 1
        return A.merge(self.index.rows(), {"chrome": None}, {"chrome": 1})


def _system_pc(*providers):
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("test"), keep=False)
    return Computer(list(providers), gate=gate)


def test_engine_finds_apps_and_classifies_risk(tmp_path):
    pc = _system_pc(_FakeApps(tmp_path))
    found = pc.find("app", "")
    assert found["results"][0]["address"] == "app:chrome"
    assert pc.get("app:notepad", "category")["value"] == "editor"
    assert pc.classify("act", {"address": "app:chrome", "action": "quit"}) is (
        Risk.CONSEQUENTIAL
    )
    assert pc.classify("act", {"address": "app:notepad", "action": "launch"}) is (
        Risk.REVERSIBLE
    )


@pytest.mark.parametrize("indexed", [True, False])
@pytest.mark.parametrize("verb", ["quit", "force_quit"])
def test_window_alone_cannot_identify_a_process_to_end(
    tmp_path, monkeypatch, indexed, verb
):
    provider = _FakeApps(tmp_path)
    index = (
        [{"key": "editor", "name": "Editor", "id": "suite", "exe": "editor"}]
        if indexed
        else []
    )
    shared = A.merge(index, {"suite"}, {"editor": 1})
    direct = A.merge(index, {"editor"}, {"editor": 1})
    monkeypatch.setattr(provider, "_entries", lambda fresh=False: shared)
    targeted = []

    def dispatched(*args):
        targeted.append(True)
        return {"confirmed": True}

    monkeypatch.setattr(provider, "_" + verb, dispatched)
    pc = _system_pc(provider)
    address = "app:editor"
    action = {"address": address, "action": verb}
    try:
        assert provider.get(address, "running")
        assert verb not in provider.describe(address).actions
        assert pc.classify("act", action) is Risk.REFUSED
        with pytest.raises(ComputerError):
            pc.act(address, verb)
        # The private snapshot may change between risk classification and delivery.
        monkeypatch.setattr(
            provider, "_entries", lambda fresh=False: shared if fresh else direct
        )
        assert pc.classify("act", action) is Risk.CONSEQUENTIAL
        with pytest.raises(NotSupported):
            provider.act(address, verb, {})
        assert not targeted
    finally:
        pc.close()


@pytest.mark.parametrize("verb", ["quit", "force_quit"])
def test_missing_process_does_not_prove_that_the_app_window_closed(monkeypatch, verb):
    from types import SimpleNamespace

    provider = _apps()
    entry = A.AppEntry("editor", "Editor", "E", "editor", None, True, 1)
    win = SimpleNamespace(app="editor", controllable=True, hwnd=77)
    monkeypatch.setattr(provider, "_windows", lambda: [win])
    monkeypatch.setattr(A, "_running_processes", lambda: {})
    monkeypatch.setattr(
        W, "_api", lambda: pytest.fail("Must not post to a shared host")
    )
    with pytest.raises(NotSupported):
        if verb == "quit":
            provider._quit(entry, 1)
        else:
            provider._force_quit(entry)


def test_disappearing_process_during_quit_still_checks_for_open_windows(monkeypatch):
    from types import SimpleNamespace

    provider = _apps()
    entry = A.AppEntry("editor", "Editor", "E", "editor", None, True, 1)
    win = SimpleNamespace(app="editor", controllable=True, hwnd=77)
    monkeypatch.setattr(provider, "_windows", lambda: [win])
    snapshots = iter(({"editor": []}, {}))
    monkeypatch.setattr(A, "_running_processes", lambda: next(snapshots))
    monkeypatch.setattr(
        W, "_api", lambda: SimpleNamespace(PostMessageW=lambda *args: True)
    )
    clock = iter((0, 0.2, 2))
    monkeypatch.setattr(
        A, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None)
    )
    outcome = provider._quit(entry, 1)
    assert not outcome["confirmed"] and "still open" in outcome["detail"]


def test_engine_refuses_apps_when_computer_use_is_off(tmp_path):
    pc = Computer([_FakeApps(tmp_path)], gate=Gate())
    with pytest.raises(ComputerError, match="off"):
        pc.find("app", "")


def test_app_of_answers_from_the_index_without_scanning(tmp_path):
    apps = _FakeApps(tmp_path)
    keys = {r["name"]: r["key"] for r in apps.index.rows()}
    assert apps.app_of("app:notepad") == "notepad"
    assert apps.app_of("app:1password") == "1password"
    # A second shortcut to cmd.exe is keyed by name but belongs to cmd.
    other = keys["Node.js command prompt"]
    assert other != "cmd" and apps.app_of(f"app:{other}") == "cmd"
    # Running apps outside the Start menu are keyed by their executable.
    assert apps.app_of("app:tool") == "tool"
    assert apps.app_of("app:tool-running") == "tool"
    assert apps.app_of("window:5") is None
    assert apps.scans == 0


def test_never_app_is_listed_but_cannot_be_launched(tmp_path):
    pc = _system_pc(_FakeApps(tmp_path))
    listed = pc.get("app:1password")
    assert listed["properties"]["control"] == "never"
    assert "actions" not in listed
    with pytest.raises((AppNotGranted, Refused)):
        pc.act("app:1password", "launch")


def test_apps_whose_name_says_vault_are_never_controlled(tmp_path):
    """The gate's name words count even when the executable name is bland."""
    assert A.control_of("app", "app", "My Password Vault") == "never"
    assert A.control_of("notepad", "notepad", "Notepad") == "full"
    assert A.control_of("explorer", "explorer", "File Explorer") == "view"
    entry = A.AppEntry("app", "Secret Vault", "id", "app", None, running=True)
    r = _apps()._resource(entry)
    assert r.properties["control"] == "never" and not r.actions


def test_find_scans_once_however_many_results(tmp_path):
    apps = _FakeApps(tmp_path)
    pc = _system_pc(apps)
    pc.find("app", "")
    assert apps.scans == 1


# -- connector hints -----------------------------------------------------------


def test_app_hint_is_added_to_the_note(tmp_path):
    hints = {"chrome": "Use the browser tools first."}
    pc = _system_pc(_FakeApps(tmp_path, hint_fn=hints.get))
    assert pc.get("app:chrome")["note"] == "Use the browser tools first."
    assert "note" not in pc.get("app:notepad")


def test_app_hint_is_appended_to_an_existing_note(tmp_path):
    apps = _FakeApps(tmp_path, hint_fn=lambda app: "Use the connector.")
    r = apps.describe("app:help")
    assert r.note.startswith("Windows does not say") and r.note.endswith(
        "Use the connector."
    )


def test_no_hint_function_means_no_hints(tmp_path):
    assert _FakeApps(tmp_path).describe("app:chrome").note == ""


def test_a_failing_hint_surfaces_as_a_computer_error(tmp_path):
    def broken(app):
        raise KeyError(app)

    apps = _FakeApps(tmp_path, hint_fn=broken)
    with pytest.raises(ComputerError, match="hint for app 'chrome'") as info:
        apps.describe("app:chrome")
    assert isinstance(info.value.__cause__, KeyError)


def test_window_hint_is_appended_after_the_administrator_note():
    provider = W.WindowProvider(hint_fn=lambda app: f"{app} has a connector.")
    r = provider._resource(_info(controllable=False))
    assert "administrator" in r.note and r.note.endswith("notepad has a connector.")
    assert W.WindowProvider()._resource(_info()).note == ""


def test_window_hint_failure_is_not_swallowed():
    def broken(app):
        raise RuntimeError("no connectors table")

    with pytest.raises(ComputerError, match="no connectors table"):
        W.WindowProvider(hint_fn=broken)._resource(_info())


# -- never-touched apps' windows ------------------------------------------------


class _FakeDesk:
    def __init__(self, windows):
        self.list = windows

    def windows(self):
        return list(self.list)

    def find_one(self, hwnd):
        for w in self.list:
            if w.hwnd == hwnd:
                return w
        raise W.NotFound(f"window:{hwnd}")


class _FakeWindows(W.WindowProvider):
    def __init__(self, windows):
        super().__init__()
        self._desk = _FakeDesk(windows)

    def available(self):
        return True

    def _read(self, fn):
        return fn()

    def app_of(self, address):
        return self._desk.find_one(int(address.split(":")[1])).app


SECRET = "bank login - My Vault"


def test_never_app_window_title_is_hidden_from_find_and_get():
    vault = _info(hwnd=7, app="1password", title=SECRET, focused=False)
    pc = _system_pc(_FakeWindows([_info(hwnd=1), vault]))
    listed = pc.find("window", "")
    assert SECRET not in repr(listed)
    shown = next(r for r in listed["results"] if r["address"] == "window:7")
    assert shown["properties"]["app"] == "1password"
    assert "title" not in shown["properties"] and "settable" not in shown
    assert SECRET not in repr(pc.get("window:7"))
    with pytest.raises(AppNotGranted):
        pc.get("window:7", "title")
    # A search cannot match the hidden title.
    assert pc.find("window", "bank")["total"] == 0


def test_window_resource_marks_every_field_but_the_title_public():
    r = W.WindowProvider()._resource(_info())
    assert "title" not in r.public
    assert set(r.public) == set(r.properties) - {"title"}


def test_layout_restore_leaves_skipped_windows_alone_and_names_by_address():
    state = {
        "windows": [
            {"hwnd": 1, "app": "notepad"},
            {"hwnd": 7, "app": "1password"},
        ],
        "foreground": 7,
    }
    restore = W._LayoutRestore(None, state, skip=lambda a: a == "window:7")
    assert [e["hwnd"] for e in restore.saved] == [1]
    assert restore.foreground == 0
    assert W._LayoutRestore._label({"hwnd": 1, "app": "notepad"}) == (
        "window:1 (notepad)"
    )
    # Even without the engine's skip, a never-tier window is never touched.
    unskipped = W._LayoutRestore(None, state)
    assert [e["hwnd"] for e in unskipped.saved] == [1]
    assert unskipped.foreground == 0


def test_layout_restore_leaves_unidentified_windows_alone():
    """A window whose app is unknown is not moved or focused."""
    state = {
        "windows": [{"hwnd": 1, "app": "notepad"}, {"hwnd": 3, "app": "unknown"}],
        "foreground": 3,
    }
    restore = W._LayoutRestore(None, state)
    assert [e["hwnd"] for e in restore.saved] == [1]
    assert restore.foreground == 0
    # A focused window that was never listed (GAIA's own) still gets focus back.
    own = W._LayoutRestore(None, dict(state, foreground=99))
    assert own.foreground == 99


def test_unidentified_window_is_listed_read_only():
    r = W.WindowProvider()._resource(_info(app=None))
    assert r.properties["controllable"] is False
    assert not r.settable and not r.actions
    assert "cannot tell which app" in r.note


def test_window_title_is_marked_as_app_content():
    r = W.WindowProvider()._resource(_info())
    assert r.content == ["title"]


def test_window_title_is_hidden_until_the_app_is_granted():
    pc = _system_pc(_FakeWindows([_info(hwnd=1, title=SECRET)]))
    listed = pc.find("window", "")["results"][0]
    assert "title" not in listed["properties"] and listed.get("name") == "notepad"
    assert SECRET not in repr(pc.get("window:1"))
    assert pc.find("window", "vault")["total"] == 0


def test_focus_fallback_skips_never_and_unknown_windows():
    """Focus never moves to a password manager or an unknown window."""
    assert W.eligible_for_focus(_info())
    assert not W.eligible_for_focus(_info(app="1password"))
    assert not W.eligible_for_focus(_info(app="My Vault"))
    assert not W.eligible_for_focus(_info(app=None))
    assert not W.eligible_for_focus(_info(controllable=False))
    assert not W.eligible_for_focus(_info(state="minimized"))


def test_frame_cache_answers_only_while_the_content_process_matches():
    """A reused frame handle cannot inherit another app's identity."""
    alive = {50: "C:/Apps/CalculatorApp.exe"}
    cached = (10, 50, "calculatorapp")
    assert W.frame_cache_answer(cached, 10, alive.get) == "calculatorapp"
    assert W.frame_cache_answer(cached, 11, alive.get) is None  # new frame host
    assert W.frame_cache_answer(cached, 10, {}.get) is None  # content process gone
    other = {50: "C:/Apps/Photos.exe"}
    assert W.frame_cache_answer(cached, 10, other.get) is None  # pid reused
    assert W.frame_cache_answer(None, 10, alive.get) is None


@pytest.mark.skipif(
    sys.platform != "win32", reason="runs under the Windows DPI context"
)
def test_a_timed_out_restore_stops_before_moving_more():
    """Once the caller was told it failed, nothing else moves."""
    import threading as th

    restore = W._LayoutRestore(None, {"windows": [], "foreground": 0})
    gate = th.Event()

    def slow():
        gate.wait(5)
        restore._check()
        return "moved"

    with pytest.raises(ComputerError, match="did not finish"):
        W._bounded(slow, 0.1, "Restoring the layout", restore.abandoned)
    assert restore.abandoned.is_set()
    with pytest.raises(W._Abandoned):
        restore._check()
    gate.set()


def test_calculator_open_reuses_frontmost_visible_frame(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    provider = A.AppProvider()
    entry = A.AppEntry(
        "calculatorapp", "Calculator", "Package!App", "calculatorapp", None, True, 3
    )
    monkeypatch.setattr(provider, "_entry", lambda address: entry)
    windows = [
        SimpleNamespace(hwnd=h, app="calculatorapp", focused=False, state=state)
        for h, state in [(12, "minimized"), (30, "normal"), (22, "normal")]
    ]
    monkeypatch.setattr(provider, "_windows", lambda: windows)
    controls = Mock()
    controls._window_app.return_value = "calculatorapp"

    def focus(hwnd, check, *, activation_only):
        assert activation_only
        assert hwnd == 30
        windows[1].focused = True
        return True

    controls.focus_window.side_effect = focus
    assert (
        provider.activate_packaged_window("app:calculatorapp", controls) == "window:30"
    )
    controls.focus_window.assert_called_once()


def test_open_reuses_one_desktop_window_and_never_guesses(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    provider = A.AppProvider()
    entry = A.AppEntry("editor", "Editor", None, "editor", None, True, 1)
    monkeypatch.setattr(provider, "_entry", lambda address: entry)
    window = SimpleNamespace(
        hwnd=10, pid=44, app="editor", focused=False, state="normal"
    )
    windows = [window]
    monkeypatch.setattr(provider, "_windows", lambda: windows)
    controls = Mock()
    controls._window_app.return_value = "editor"
    win = controls.win
    win.pid.return_value = 44
    win.user32.GetLastActivePopup.return_value = 10
    win.foreground.return_value = 0

    def reuse():
        return provider.reuse_desktop_window("app:editor", controls)

    result = reuse()
    assert result["running"] and result["reused"] and "confirmed" not in result
    assert "window" not in result
    assert "No launch" in result["note"]
    controls.input_guard.begin.assert_not_called()
    win.foreground.return_value = 12
    windows.append(window)
    with pytest.raises(A.ComputerError, match="Several"):
        reuse()
    windows.pop()
    win.pid.return_value = 88
    with pytest.raises(A.ComputerError, match="changed"):
        reuse()
    win.pid.return_value = 44
    win.user32.GetLastActivePopup.return_value = 19
    with pytest.raises(A.ComputerError, match="dialog"):
        reuse()
    win.user32.GetLastActivePopup.return_value = 10
    controls.input_guard.begin.return_value.side_effect = A.ComputerError("busy")
    with pytest.raises(A.ComputerError, match="busy"):
        reuse()
    controls.input_guard.begin.return_value.side_effect = None
    controls.focus_window.assert_not_called()
    with pytest.raises(A.ComputerError, match="not in front"):
        reuse()
    window.focused = True
    result = reuse()
    assert result["confirmed"] and result["window"] == "window:10"
    controls.focus_window.assert_called_with(
        10, controls.input_guard.begin.return_value, activation_only=True
    )
    win.pid.side_effect = [44, 44, 99]
    with pytest.raises(A.ComputerError, match="not in front"):
        reuse()


def test_open_activates_only_one_verified_packaged_window(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    provider = A.AppProvider()
    entry = A.AppEntry("time", "Clock", "Package!App", "time", None, True, 1)
    monkeypatch.setattr(provider, "_entry", lambda address: entry)
    window = SimpleNamespace(hwnd=10, app="time", focused=False, state="normal")
    windows = [window]
    monkeypatch.setattr(provider, "_windows", lambda: windows)
    controls = Mock()
    controls._window_app.return_value = "time"
    activate = provider.activate_packaged_window
    windows.append(window)
    assert activate("app:time", controls) is None
    windows.pop()
    window.state = "minimized"
    assert activate("app:time", controls) is None
    window.state = "normal"
    controls.focus_window.assert_not_called()
    controls._window_app.return_value = "other"
    with pytest.raises(A.ComputerError, match="changed"):
        activate("app:time", controls)
    controls.focus_window.assert_not_called()
    controls._window_app.return_value = "time"
    with pytest.raises(A.ComputerError, match="not in front"):
        activate("app:time", controls)
    window.focused = True
    assert activate("app:time", controls) == "window:10"


def test_open_reuses_top_visible_component_without_launch(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    provider = A.AppProvider()
    entry = A.AppEntry(
        "simpress",
        "LibreOffice Impress",
        "TheDocumentFoundation.LibreOffice.Impress",
        "simpress",
        None,
        True,
        2,
    )
    monkeypatch.setattr(A.libreoffice, "launcher", lambda *_: "simpress.exe")
    monkeypatch.setattr(provider, "_entry", lambda address: entry)
    windows = [
        SimpleNamespace(hwnd=1, app="swriter", focused=False, state="normal"),
        SimpleNamespace(hwnd=2, app="simpress", focused=False, state="minimized"),
        SimpleNamespace(hwnd=3, app="simpress", focused=True, state="normal"),
        SimpleNamespace(hwnd=4, app="simpress", focused=False, state="normal"),
    ]
    monkeypatch.setattr(provider, "_windows", lambda: windows)
    controls = Mock()
    controls._window_app.return_value = "simpress"
    controls.win.user32.GetLastActivePopup.return_value = 3
    assert provider.activate_packaged_window("app:simpress", controls) == "window:3"
    controls.focus_window.assert_called_once_with(
        3, controls.input_guard.begin.return_value, activation_only=True
    )
    controls.focus_window.reset_mock()
    windows[2].pid = 42
    controls.win.user32.GetLastActivePopup.return_value = 5
    controls.win.user32.GetAncestor.return_value = 3
    controls.win.pid.return_value = 42
    assert provider.activate_packaged_window("app:simpress", controls) == "window:3"
    controls.focus_window.assert_called_once_with(
        5, controls.input_guard.begin.return_value, activation_only=True
    )
    for parent, pid in [(4, 42), (3, 99)]:
        controls.win.user32.GetAncestor.return_value = parent
        controls.win.pid.return_value = pid
        with pytest.raises(A.ComputerError, match="dialog changed"):
            provider.activate_packaged_window("app:simpress", controls)
    assert controls.focus_window.call_count == 1


def test_open_reuses_only_the_exact_visible_foreground_app(monkeypatch):
    from types import SimpleNamespace

    provider = A.AppProvider()
    entry = A.AppEntry("time", "Clock", "ClockApp", "time", None, True, 1)
    monkeypatch.setattr(provider, "_entry", lambda address: entry)
    window = SimpleNamespace(hwnd=10, app="time", focused=True, state="normal")
    monkeypatch.setattr(provider, "_windows", lambda: [window])
    assert provider.foreground_window("app:time") == "window:10"
    window.focused = False
    assert provider.foreground_window("app:time") is None
    window.focused = True
    window.state = "minimized"
    assert provider.foreground_window("app:time") is None
    window.state = "normal"
    window.app = "timer"
    assert provider.foreground_window("app:time") is None


def test_launch_is_confirmed_only_by_the_apps_own_window():
    """An unrelated new window does not confirm a launch."""
    other = _info(hwnd=5, app="discord", focused=False)
    mine = _info(hwnd=6, app="notepad", focused=False)
    front = _info(hwnd=2, app="notepad", focused=True)
    assert A.launched_window(None, {1}, 1, [other]) is None
    assert A.launched_window("notepad", {1}, 1, [other]) is None
    assert A.launched_window("notepad", {1}, 1, [other, mine]) is mine
    # An app that keeps one window: its existing window newly in front counts.
    assert A.launched_window("notepad", {1, 2}, 1, [front]) is front
    # ...but not when it was already in front before the launch.
    assert A.launched_window("notepad", {1, 2}, 2, [front]) is None


def test_categories_agree_with_the_gate_tiers():
    """Purpose and risk are separate lists; where they overlap they must agree."""
    browsers, _ = A._CATEGORIES["browser"]
    terminals, _ = A._CATEGORIES["terminal"]
    assert all(tier_of(b) == "view" for b in browsers)
    assert all(tier_of(t) == "click" for t in terminals)


def test_shell_inventory_returns_only_text_and_skips_shared_rescan():
    from unittest.mock import Mock

    shell = Mock()
    items = shell.NameSpace.return_value.Items.return_value
    items.Count = 1
    item = items.Item.return_value
    item.Name = "Example"
    item.Path = "example.app"
    item.ExtendedProperty.side_effect = ["example.exe", object()]
    assert A._shell_rows(shell) == [
        {
            "name": "Example",
            "id": "example.app",
            "target": "example.exe",
            "package": None,
        }
    ]
    shell.NameSpace.assert_called_once_with("shell:AppsFolder")


def test_missing_shell_folder_is_not_an_empty_inventory():
    from unittest.mock import Mock

    shell = Mock()
    shell.NameSpace.return_value = None
    with pytest.raises(ComputerError, match="Start menu"):
        A._shell_rows(shell)


def test_inventory_failure_redacts_private_paths(monkeypatch):
    from unittest.mock import Mock

    shell = Mock()
    shell.call.side_effect = TimeoutError("private-shortcut.lnk")
    monkeypatch.setattr(A, "_INVENTORY", shell)
    with pytest.raises(ComputerError, match="TimeoutError") as exc:
        A._read_start_apps()
    assert "private" not in str(exc.value)


def test_stuck_inventory_bounds_retries_and_recovers_on_the_same_worker(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    entered = threading.Event()
    release = threading.Event()
    threads = []

    def scan(shell):
        threads.append(threading.current_thread())
        entered.set()
        assert release.wait(5)
        return [{"name": "Example"}]

    worker = A.ComThread("test-inventory", single_flight=True)
    client = SimpleNamespace(CreateObject=lambda *a, **k: object())
    com = SimpleNamespace(
        CoInitialize=lambda: None, CoUninitialize=lambda: None, client=client
    )
    monkeypatch.setitem(sys.modules, "comtypes", com)
    monkeypatch.setitem(sys.modules, "comtypes.client", client)
    monkeypatch.setattr(A, "_INVENTORY", worker)
    monkeypatch.setattr(A, "INDEX_BUILD_TIMEOUT", 0.25)
    monkeypatch.setattr(A, "_shell_rows", scan)
    try:
        with ThreadPoolExecutor(1) as pool:
            call = pool.submit(A._read_start_apps)
            try:
                assert entered.wait(2)
                with pytest.raises(ComputerError, match="may still finish"):
                    call.result()
                for _ in range(20):
                    with pytest.raises(ComputerError, match="still running"):
                        A._read_start_apps()
                assert len(threads) == 1
                assert worker._queue.empty()
            finally:
                release.set()
        deadline = A.time.monotonic() + 2
        while worker._pending is not None and A.time.monotonic() < deadline:
            A.time.sleep(0.005)
        assert A._read_start_apps() == [{"name": "Example"}]
        assert threads == [threads[0], threads[0]]
    finally:
        worker.close()


@pytest.mark.parametrize("defer", [True, False])
def test_lazy_app_worker_keeps_dpi_setup(monkeypatch, defer):
    from unittest.mock import Mock

    from gaia.computer.providers.windows import controls

    provider = controls.ControlProvider(defer_uia=defer)
    provider._win = Mock()
    provider._com = Mock()
    monkeypatch.setattr(controls, "sys", Mock(platform="win32"))
    assert provider.available()
    provider._win.ensure_dpi_aware.assert_called_once()
    assert provider._com.call_count == int(not defer)
