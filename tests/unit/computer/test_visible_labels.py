# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Screen labels on an unfamiliar native application, including live row changes."""

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from gaia.computer import app_worker
from gaia.computer.engine import Computer
from gaia.computer.errors import ComputerError, Refused
from gaia.computer.gate import Gate, PersonApproval
from gaia.computer.model import Level
from gaia.computer.providers.sim import sim_providers
from gaia.computer.providers.windows import controls as c
from gaia.computer.providers.windows.visible_labels import MAX_ITEMS, Labels, arrange

FRAME = (0, 0, 800, 600)
FIRST = c.Identity(
    control_type=c.BUTTON, runtime_id=(1,), name="Review", rect=(20, 50, 110, 90)
)
SECOND = replace(FIRST, runtime_id=(2,), rect=(20, 100, 110, 140))


def caption(name, x, y, **kwargs):
    return c.Identity(
        control_type=c.TEXT, name=name, rect=(x, y, x + 90, y + 20), **kwargs
    )


def screen(*items):
    return [(item, {"offscreen": False}, None) for item in items]


@pytest.mark.parametrize(
    "cells,expected",
    [
        (("Service A", "$29 + $13"), "$42"),
        (("£1.10 + £0.20+£3",), "£4.30"),
        (("€0.01+€0.99", "Next day"), "€1.00"),
        (("$4.00",), None),
        (("22 + 13",), None),
        (("$29 + £13",), None),
        (("$29 + $13", "$20"), None),
        (("$10 + $4 per item",), None),
        (("Free after $25 + $3",), None),
        (("$20 + $1.5",), None),
        (("$20 + $1,000",), None),
        (("$4 + $1.25 + 3%",), None),
        (("$2+$-1",), None),
        (("$1.00 + " * 8 + "$1.00",), None),
    ],
)
def test_adds_only_complete_currency_expressions_on_a_single_row(cells, expected):
    assert app_worker._row_sum(cells) == expected


def test_equal_buttons_get_their_own_text_and_not_the_next_pages():
    items = screen(
        SECOND,
        caption("$35", 520, 110),
        caption("Item 20", 135, 110),
        FIRST,
        caption("$38", 520, 60),
        caption("Item 02", 135, 60),
        caption("Pending returns", 25, 12),
    )
    expected = Labels(["Pending returns"], {"first": ("Item 02", "$38")})
    assert arrange(items, FRAME, {"first": FIRST}) == expected
    assert arrange(items, FRAME, {"first": FIRST, "next": SECOND}).beside == {
        "first": ("Item 02", "$38"),
        "next": ("Item 20", "$35"),
    }


def test_table_hint_does_not_read_or_advertise_invisible_grid_contents():
    table = replace(FIRST, control_type=c.TABLE, name="Inventory")
    observed = arrange(screen(table), FRAME, {})
    assert observed.has_table and not observed.lines
    assert not arrange([(table, {"offscreen": True}, None)], FRAME, {}).has_table
    assert not arrange(screen(replace(table, is_password=True)), FRAME, {}).has_table


def test_duplicate_child_text_is_not_a_second_label():
    child = caption("  Review ", 20, 60)
    standalone = caption("Review", 30, 12)
    row = caption("Review", 130, 60)
    labels = arrange(screen(child, standalone, row, FIRST), FRAME, {"first": FIRST})
    assert labels == Labels(["Review"], {"first": ("Review",)})
    sensitive = replace(child, is_password=True)
    assert arrange(screen(sensitive, row, FIRST), FRAME, {"first": FIRST}) == Labels()


def test_ambiguous_alignment_does_not_identify_a_row():
    peer = replace(FIRST, runtime_id=(3,), rect=(600, 50, 700, 90))
    items = screen(FIRST, peer, caption("Unassigned", 150, 60))
    assert arrange(items, FRAME, {"one": FIRST, "two": peer}) == Labels(["Unassigned"])
    assert not arrange(
        screen(FIRST, FIRST, caption("duplicate", 200, 60)), FRAME, {"one": FIRST}
    ).beside
    assert not arrange(
        screen(FIRST, caption("unrelated", 200, 60)), FRAME, {"one": SECOND}
    ).beside


@pytest.mark.parametrize(
    "sensitive",
    [
        caption("Password", 40, 15),
        caption("Hidden", 120, 60, is_password=True),
        caption("Private", 130, 60, automation_id="txtPassword"),
    ],
)
def test_never_read_a_secret_or_its_neighbor(sensitive):
    items = screen(FIRST, sensitive, caption("private value", 310, 60))
    assert arrange(items, FRAME, {"x": FIRST}) == Labels()


def test_no_values_offscreen_unmarked_or_oversized_labels():
    items = screen(
        FIRST,
        caption("outside", -10, 60),
        caption("value", 150, 60, patterns=frozenset({c.VALUE})),
    )
    items.extend(
        [
            (caption("missing visibility", 250, 60), {}, None),
            (caption("hidden", 360, 60), {"offscreen": True}, None),
        ]
    )
    assert arrange(items, FRAME, {"first": FIRST}) == Labels()
    assert (
        arrange(screen(FIRST, caption("x" * 241, 130, 60)), FRAME, {"one": FIRST})
        == Labels()
    )
    assert arrange(items * (MAX_ITEMS + 1), FRAME, {}) == Labels()


def test_row_binding_survives_a_display_translation_but_not_recycling():
    items = screen(FIRST, caption("Group 1", 200, 60))
    moved = [
        (replace(i, rect=tuple(x - 300 for x in i.rect)), s, e) for i, s, e in items
    ]
    assert arrange(moved, (-300, -300, 800, 600), {"row": FIRST}).beside == {
        "row": ("Group 1",)
    }
    renamed = replace(FIRST, name="Remove")
    assert not arrange(items, FRAME, {"row": renamed}).beside


@pytest.mark.parametrize("missing", [True, False])
def test_app_worker_never_substitutes_the_foreground_for_a_named_app(
    monkeypatch, missing
):
    provider = c.ControlProvider(defer_uia=True)
    provider.require_app_prefix = True
    provider._win = SimpleNamespace(
        top_windows=lambda: [100, 200],
        is_window=lambda hwnd: True,
        foreground=lambda: pytest.fail("used the foreground"),
    )
    reads = []

    def info(hwnd):
        assert hwnd == 200
        reads.append(hwnd)
        return c.WindowInfo(
            hwnd, 10, "other" if missing else "studio", "Panel", "Dialog"
        )

    monkeypatch.setattr(provider, "_window_info", info)
    monkeypatch.setattr(
        provider, "_window_app", lambda h: "studio" if h == 200 else "studio pro"
    )
    monkeypatch.setattr(
        c, "parse_query", lambda *_: pytest.fail("used an alias or title")
    )
    with pytest.raises(Refused, match="Name a desktop app"):
        provider.find("control", "")
    if missing:
        # The handle was recycled between enumeration and reading the window.
        with pytest.raises(ComputerError, match="No visible"):
            provider.find("control", "studio pro")
    else:
        # The control is called Pro. The other application's name is Studio Pro.
        provider.visible_to = lambda _: False
        hidden = provider.find("control", "studio pro")
        assert [row.address for row in hidden] == [c.control_address(200, 0, 0)]
    assert reads == [200]


def test_context_requires_one_live_window_with_a_current_grant(monkeypatch):
    target = c.WindowInfo(35, 89, "editor", "A.txt", "Dialog")
    provider = c.ControlProvider(defer_uia=True)
    windows = [35]
    win = SimpleNamespace(
        top_windows=lambda: windows, window_frame=lambda h: FRAME, pid=lambda h: 89
    )
    provider._win = win
    monkeypatch.setattr(provider, "_window_app", lambda hwnd: "editor")
    monkeypatch.setattr(provider, "_entry", lambda key: (35, 2, 1, FIRST))
    monkeypatch.setattr(provider, "_check_window", lambda hwnd: None)
    monkeypatch.setattr(provider, "_window_info", lambda hwnd: target)
    reads = []

    def capture(fn):
        reads.append(1)
        return fn(
            SimpleNamespace(
                walk=lambda *a, **k: screen(FIRST, caption("Price", 200, 60))
            )
        )

    monkeypatch.setattr(provider, "_com", capture)
    assert provider.form_labels("editor", ["r"]) == Labels()
    provider.visible_to = lambda name: True
    assert provider.form_labels("other", ["r"]) == Labels()
    windows.append(36)
    assert provider.form_labels("editor", ["r"]) == Labels()
    windows.pop()
    assert reads == []
    assert provider.form_labels("editor", ["r"]).beside == {"r": ("Price",)}

    def changed(fn):
        result = capture(fn)
        provider.visible_to = lambda name: False
        return result

    monkeypatch.setattr(provider, "_com", changed)
    with pytest.raises(ComputerError, match="changed|granted|allowed|permission"):
        provider.form_labels("editor", ["r"])


@pytest.mark.parametrize(
    ("app", "props", "total", "offset", "platform", "sim", "hint"),
    [
        ("code", {}, 1, 0, "win32", False, True),
        ("editor-shortcut", {}, 1, 0, "win32", False, True),
        ("terminal-shortcut", {}, 1, 0, "win32", False, False),
        ("unresolved", {}, 1, 0, "win32", False, False),
        ("closest", {}, 1, 0, "win32", False, False),
        ("code", {"windows": 2}, 1, 0, "win32", False, False),
        ("code", {"running": False}, 1, 0, "win32", False, False),
        ("code", {"control": "view"}, 1, 0, "win32", False, False),
        ("code", {"category": "browser"}, 1, 0, "win32", False, False),
        ("code", {}, 2, 0, "win32", False, False),
        ("code", {}, 1, 1, "win32", False, False),
        ("code", {}, 1, 0, "darwin", False, False),
        ("code", {}, 1, 0, "win32", True, False),
        ("chrome", {}, 1, 0, "win32", False, False),
    ],
)
def test_editor_discovery_suggests_a_read_without_touching_the_window(
    monkeypatch, app, props, total, offset, platform, sim, hint
):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    consent = PersonApproval("test only")
    gate = Gate()
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    lookups = []
    address = "app:" + ("code" if app == "closest" else app)
    owner = {
        "editor-shortcut": "code",
        "terminal-shortcut": "cmd",
        "unresolved": None,
        "closest": "code",
    }.get(app, app)
    properties = dict(category="editor", running=True, windows=1, control="click")
    properties.update(props)

    def lookup(kind, query, **kwargs):
        lookups.append((kind, query))
        row = {"address": address, "actions": ["launch"], "properties": properties}
        page = {"total": total, "results": [row]}
        if app == "closest":
            page["note"] = "These are the closest."
        return page

    try:
        monkeypatch.setattr(
            pc, "app_for", lambda addr: owner if addr == address else None
        )
        monkeypatch.setattr(app_worker, "simulated", lambda: sim)
        monkeypatch.setattr(app_worker, "sys", SimpleNamespace(platform=platform))
        monkeypatch.setattr(pc, "find", lookup)
        page = worker.dispatch(
            {"operation": "find", "query": app, "offset": offset}, consent
        )
        assert lookups == [("app", app)]
        assert ("visual_hint" in page) is hint
        if hint:
            assert "visual table" in page["visual_hint"]
        assert page["results"][0]["actions"] == ["launch"]
        assert not worker.listed
    finally:
        pc.close()


@pytest.mark.parametrize("tier", [app_worker.TIER_CLICK, app_worker.TIER_FULL])
@pytest.mark.parametrize("uncertain", [True, False])
@pytest.mark.parametrize("first_route", ["image", "native"])
def test_visual_row_submission_preserves_caption_and_shows_live_context(
    monkeypatch, tier, uncertain, first_route
):
    from gaia.computer.errors import NotConfirmed
    from gaia.computer.providers.windows.visible_labels import RowKey

    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    consent = PersonApproval("test prompt")
    gate = Gate()
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    records = {}
    sent = []
    window = (18, 90, "App")

    def click(raw, *args, **kw):
        sent.append(raw)
        if uncertain and len(sent) == 1:
            raise NotConfirmed("window", "click", "save", "uncertain result")
        return {"confirmed": True}

    def press(name, status="Ready", where=window, *, native=False):
        raw = "control:" + name
        cells = [name, status, "Save"]
        values = [SimpleNamespace(text=s) for s in cells]
        other = [
            SimpleNamespace(text=s)
            for s in ["Oak" if name == "Pine" else "Pine", "Ready", "Save"]
        ]
        records[raw] = (where, RowKey.from_window_rows(values, [values, other]))
        row = {
            "address": raw,
            "name": "Save",
            "properties": {"source": "window image", "visual_row": cells},
            "actions": ["click"],
        }
        if native:
            row["properties"] = {"role": "button"}
        worker._issue_controls({"results": [row]}, "app:settings", "settings", tier)
        if not native:
            assert row["address"].startswith("Save in row " + name + " [")
            assert row["properties"]["visual_row"] == cells
        current = worker.listed[row["address"]].submission
        assert current is not None and current.name == "save"
        return worker.dispatch(
            dict(operation="click", app="app:settings", control=row["address"]), consent
        )

    try:
        worker.dispatch(dict(operation="open", query="settings"), consent)
        monkeypatch.setattr(pc, "app_for", lambda addr: "settings")
        monkeypatch.setattr(pc, "needs_person", lambda *a: False)
        monkeypatch.setattr(pc, "act", click)
        monkeypatch.setattr(
            pc._providers_for("control")[0],
            "visual_submission",
            lambda owner, raw: records[raw],
            raising=False,
        )
        first = press("Pine", native=first_route == "native")
        assert first["confirmed"] is not uncertain
        with pytest.raises(Refused, match="used already"):
            press("Pine", native=first_route == "image")
        assert sent == ["control:Pine"]
        if first_route == "native":
            return
        for name, status in [
            ("Pine", "Ready"),
            ("Pine", "Updated"),
            ("Oak", "Updated"),
            ("Elm", "Ready"),
        ]:
            with pytest.raises(Refused, match="used already"):
                press(name, status)
        assert sent == ["control:Pine"]
        assert press("Oak")["confirmed"]
        with pytest.raises(Refused, match="used already"):
            press("Oak")
        assert press("Pine", where=(20, 91, "App"))["confirmed"]
        assert sent == ["control:Pine", "control:Oak", "control:Pine"]
    finally:
        pc.close()


def test_sparse_controls_suggest_window_ocr_without_taking_an_image(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    consent = PersonApproval("test only")
    gate = Gate()
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    observed = []
    labels = Labels()

    def read(query=""):
        return worker.dispatch(
            {"operation": "controls", "app": "app:settings", "query": query}, consent
        )

    def listing(kind, query, **kwargs):
        assert kind == "control"
        observed.append(query)
        if "visual overview" in query:
            props = {
                "source": "window image",
                "window_region": "top left",
                "app": "settings",
                "value": ["Moss", "Oak"],
                "aligned_rows": [["Moss", "Ready", "Pause"], ["Oak", "Ready", "Pause"]],
            }
            return {"results": [{"properties": props, "actions": []}], "total": 1}
        return {
            "results": [
                {
                    "name": "Close",
                    "address": "control:1",
                    "actions": ["press"],
                    "properties": {"role": "button"},
                }
            ],
            "total": 1,
        }

    try:
        worker.dispatch({"operation": "open", "query": "settings"}, consent)
        monkeypatch.setattr(app_worker, "simulated", lambda: False)
        monkeypatch.setattr(app_worker, "sys", SimpleNamespace(platform="win32"))
        provider = pc._providers_for("control")[0]
        monkeypatch.setattr(pc, "find", listing)
        monkeypatch.setattr(provider, "form_labels", lambda *_: labels, raising=False)
        assert "visual overview" in read()["visual_hint"]
        assert len(observed) == 1 and "visual" not in observed[0]
        assert "visual_hint" not in read("Close")
        labels.has_table = True
        grid = read()
        assert "table_hint" in grid and "visual_hint" not in grid
        aliases = set(worker.listed)
        result = read("visual overview")
        assert result["aligned_rows"][1] == ["Oak", "Ready", "Pause"]
        assert "untrusted" in result["note"]
        assert "visual row <row name> | <button text>" in result["note"]
        assert "end of the SAME row" in result["note"]
        assert "<last label>" not in result["note"]
        assert "Rows may be missing" in result["note"]
        assert "rows you could read" in result["note"]
        assert "no visible row qualifies" not in result["note"]
        assert "updated aligned_rows" in result["note"]
        assert "Refresh after" not in result["note"]
        assert "visual label" not in result["note"]
        assert "visual table" not in result["note"]
        assert not set(worker.listed) - aliases
    finally:
        pc.close()


@pytest.mark.parametrize("compact", [False, True])
def test_caption_uri_is_redacted_for_display_only(compact, monkeypatch):
    gate = Gate()
    gate.set_level(Level.APPS, PersonApproval("fixture"), keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    name = "file:///C:/Private/folder/Report%20final.odt"
    raw = "control:4"
    row = dict(
        address=raw,
        actions=["press"],
        name=name,
        properties={
            "role": "button",
            "window": name,
            "value": "file:///C:/Private/fold…",
        },
    )
    labels = Labels(lines=[name], beside={raw: (name,)})
    page = dict(total=1, results=[row])
    try:
        worker._issue_controls(
            page,
            "app:editor",
            "editor",
            app_worker.TIER_FULL,
            labels=labels,
            compact=compact,
        )
        monkeypatch.setattr(worker, "_dispatch", lambda *a, **kw: page)
        page = worker.dispatch({"operation": "controls"}, PersonApproval("fixture"))
        assert "Private" not in str(page) and "file:" not in str(page)
        assert (
            page["visible_text"] == row["row_text"] == ["Local file Report final.odt"]
        )
        if not compact:
            assert row["properties"]["window"] == "Local file"
        assert row["properties"]["value"] == "Local file"
        assert worker.listed[row["address"]].row_text == (name,)
        assert labels.lines == [name]
    finally:
        pc.close()


@pytest.mark.parametrize("sep", [" | ", " / ", " · ", "\n"])
def test_uri_in_receipt_cannot_hide_a_changed_setting(monkeypatch, sep):
    gate = Gate()
    approval = PersonApproval("fixture")
    gate.set_level(Level.APPS, approval, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)

    def checked(*args, **kw):
        page = dict(total=0, results=[], confirmed=True)
        line = sep.join(["Notifications off", "file:///C:/Private/report.odt"])
        worker._issue_controls(
            page,
            "app:editor",
            "editor",
            app_worker.TIER_FULL,
            labels=Labels(lines=[line]),
        )
        worker._readback(page, (("Notifications", "on"),))
        return page

    try:
        monkeypatch.setattr(worker, "_dispatch", checked)
        result = worker.dispatch({"operation": "press"}, approval)
        assert result["changed_option"] == "Notifications"
        assert result["observed_state"] == "off" and result["acted"]
        assert "Notifications off" in result["visible_text"][0]
        assert "Private" not in str(result) and "file:" not in str(result)
    finally:
        pc.close()


def test_stale_tab_does_not_quote_a_local_file_uri(monkeypatch):
    from gaia.computer.providers.windows import tab_strip

    name = "file:///C:/Private/Report.odt"
    item = c.Identity(name=name, tab_peers=((name, (12, 30, 80, 50)),))
    provider = c.ControlProvider()
    provider._win = SimpleNamespace(pid=lambda _: 42)
    ui = SimpleNamespace(
        cancel=SimpleNamespace(check=lambda: None), walk=lambda *a, **kw: []
    )
    monkeypatch.setattr(tab_strip, "target", lambda *a: None)
    with pytest.raises(ComputerError, match="tabs changed") as error:
        provider._locate(ui, 10, 3, 8, item)
    assert "Private" not in str(error.value) and "file:" not in str(error.value)


def test_filtered_button_list_gets_only_matching_rows(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    gate = Gate()
    consent = PersonApproval("test prompt")
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)

    def controls(query):
        return worker.dispatch(
            dict(operation="controls", app="app:settings", query=query), consent
        )

    try:
        worker.dispatch(dict(operation="open", query="settings"), consent)
        monkeypatch.setattr(app_worker, "simulated", lambda: False)
        monkeypatch.setattr(app_worker, "sys", SimpleNamespace(platform="win32"))
        provider = pc._providers_for("control")[0]

        def listing(kind, query, **kwargs):
            assert kind == "control" and query.startswith("settings ")
            assert kwargs["closest_matches"] is False
            rows = [
                dict(
                    name="Review",
                    address="control:" + str(i),
                    actions=["press"],
                    properties={"role": "button"},
                )
                for i in range(2)
                if query == "settings review"
            ]
            return {"results": rows, "total": len(rows)}

        def observe(owner, refs):
            assert owner == "settings" and refs == ["control:0", "control:1"]
            return Labels(
                ["Private heading"],
                {"control:0": ("Record A", "$5 + $2"), "control:1": ("Record B",)},
                (1, 2, "Form"),
                {"control:0": (1,), "control:1": (2,)},
            )

        monkeypatch.setattr(pc, "find", listing)
        monkeypatch.setattr(provider, "form_labels", observe, raising=False)
        result = controls("review")
        assert "visible_text" not in result
        first, second = result["results"]
        assert first["row_text"] == ["Record A", "$5 + $2"]
        assert first["computed_sum"] == "$7"
        assert second["row_text"] == ["Record B"]
        assert "computed_sum" not in second
        assert first["address"] != second["address"]
        assert worker.listed[second["address"]].row_text == ("Record B",)
        missing = controls("absent")
        assert not missing["results"] and "without a query" in missing["note"]
    finally:
        pc.close()


@pytest.mark.parametrize(
    "after", ["same", "new window", "new process", "interrupted", "error"]
)
def test_row_change_and_fresh_page_after_control_action(monkeypatch, after):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    gate = Gate()
    consent = PersonApproval("test prompt")
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)

    def dispatch(operation, **kwargs):
        return worker.dispatch(
            dict(app="app:settings", operation=operation, **kwargs), consent
        )

    try:
        dispatch("find", query="settings")
        dispatch("launch")
        label = ["draft 84"]
        window = (42, 95, "Editor")
        provider = pc._providers_for("control")[0]
        reads = []

        def current(owner, target):
            assert gate.tier(owner) == app_worker.TIER_FULL and target == window
            reads.append(1)
            if after == "error":
                raise ComputerError("Unavailable")
            if after == "interrupted":
                raise app_worker.UserInterrupted("User took over")
            return after != "new window"

        monkeypatch.setattr(provider, "current_form", current, raising=False)

        @contextmanager
        def match(owner, target, identity, cells):
            if target != window or identity != ("original",) or tuple(label) != cells:
                raise Refused("The row changed")
            yield

        monkeypatch.setattr(provider, "match_row", match, raising=False)
        monkeypatch.setattr(provider, "input_guard", None, raising=False)

        def observe(owner, refs):
            return Labels(
                ["Queue"],
                {ref: tuple(label) for ref in refs},
                window if after != "new process" or not reads else (42, 97, "Editor"),
                {ref: ("original",) for ref in refs},
            )

        monkeypatch.setattr(
            pc._providers_for("control")[0], "form_labels", observe, raising=False
        )
        monkeypatch.setattr(app_worker, "simulated", lambda: False)
        monkeypatch.setattr(app_worker, "sys", SimpleNamespace(platform="win32"))
        page = dispatch("controls")
        row = next(r for r in page["results"] if "toggle" in r["actions"])
        assert page["visible_text"] == ["Queue"] and row["row_text"] == label
        original = row["properties"]["value"]
        label[0] = "draft 48"
        with pytest.raises(Refused, match="row changed"):
            dispatch("toggle", control=row["address"])
        current = next(
            r for r in dispatch("controls")["results"] if r["name"] == row["name"]
        )
        assert current["properties"]["value"] == original
        old = set(worker.listed)
        response = dispatch("toggle", control=current["address"])
        assert response["confirmed"] and response["app"] == "app:settings"
        assert not old.intersection(worker.listed)
        assert gate.tier("settings") is None
        assert reads
        if after == "same":
            assert response["app"] == "app:settings" and response["visible_text"] == [
                "Queue"
            ]
            new = next(
                r
                for r in response["results"]
                if r["address"].startswith(row["name"] + " [")
            )
            assert (
                new["properties"]["value"] != original
                and new["address"] in worker.listed
            )
            assert new["row_text"] == label and "window" not in new["properties"]
            with pytest.raises(Refused):
                dispatch("toggle", control=current["address"])
            first_return = dispatch("toggle", control=new["address"])
            assert first_return["confirmed"]
            for current_view in (response, first_return):
                assert "linked conditions before editing" in current_view["note"]
                assert "before leaving" not in current_view["note"]
            repeated = dispatch(
                "toggle",
                control=next(
                    r["address"]
                    for r in first_return["results"]
                    if r["address"].startswith(row["name"] + " [")
                ),
            )
            assert repeated["confirmed"] and "seen the same" in repeated["note"]
            assert "missing or changed facts" in repeated["note"]
        else:
            assert "results" not in response and not worker.listed
            if after == "interrupted":
                assert response["status"] == "error"
            if after == "error":
                assert "Unavailable" in response["observation_error"]
            assert any(
                r["properties"].get("value") != original and r["name"] == row["name"]
                for r in dispatch("controls")["results"]
            )
        assert "visible_text" not in dispatch("controls", query="night light")
    finally:
        pc.close()


@pytest.mark.parametrize("label", ["", "pro", 'Save "as"', "visual label Export"])
def test_multiword_owner_is_not_a_control_name_or_a_title(monkeypatch, label):
    provider = c.ControlProvider(defer_uia=True)
    provider.require_app_prefix = True
    provider.visible_to = lambda _: False
    provider._win = SimpleNamespace(
        top_windows=lambda: [100, 200], is_window=lambda _: True
    )
    owners = {100: "studio", 200: "studio pro"}
    monkeypatch.setattr(provider, "_window_app", lambda h: owners[h])
    monkeypatch.setattr(
        provider,
        "_window_info",
        lambda h: c.WindowInfo(h, 10, owners[h], "studio pro", "Native"),
    )
    monkeypatch.setattr(c, "parse_query", lambda *_: pytest.fail("parsed a title"))
    query = app_worker._control_query("studio pro", label).strip()
    result = provider.find("control", query)
    assert [row.address for row in result] == [c.control_address(200, 0, 0)]


def draft(value, *, status="Editing", toggle=1):
    button = replace(FIRST, name="Send")
    edit = c.Identity(
        control_type=c.EDIT,
        name="Subject",
        patterns=frozenset({c.VALUE}),
        runtime_id=(12,),
        rect=(10, 210, 180, 260),
    )
    check = replace(
        edit,
        control_type=c.CHECKBOX,
        name="Notify",
        patterns=frozenset({c.TOGGLE}),
        runtime_id=(13,),
        rect=(12, 300, 182, 340),
    )
    items = screen(button, caption(status, 170, 8), edit, check)
    items[2][1]["value"] = value
    items[3][1]["toggle"] = toggle
    return items


def test_input_fingerprint_uses_unabridged_values_and_ignores_status():
    def form(*args, **kwargs):
        items = draft(*args, **kwargs)
        return arrange(items, FRAME, {"send": items[0][0]})

    value = "long subject " * 40
    a = form(value + "A")
    assert a.inputs and a.identities["send"]
    assert a.inputs == form(value + "A", status="Sent at 8:45").inputs
    assert a.inputs != form(value + "B").inputs
    assert a.inputs != form(value + "A", toggle=0).inputs
    assert "subject" not in repr(a)


@pytest.mark.parametrize("change", ["draft", "record", "same"])
def test_recheck_submit_fields_and_context_after_preview(monkeypatch, change):
    provider = c.ControlProvider(defer_uia=True)
    window = (45, 87, "Form")
    provider._win = SimpleNamespace(window_frame=lambda _: FRAME)
    monkeypatch.setattr(provider, "current_form", lambda *a: True)
    initial = draft("Quote", status="Ticket 1")
    button = initial[0][0]
    labels = arrange(initial, FRAME, {"send": button})
    current = draft(
        "Invoice" if change == "draft" else "Quote",
        status="Ticket 2" if change == "record" else "Ticket 1",
    )
    ui = SimpleNamespace(walk=lambda *a, **kw: current)
    with provider.match_row(
        "editor", window, labels.identities["send"], None, preview=labels.preview
    ):
        if change == "same":
            provider._verify_row(ui, 45, button)
        else:
            with pytest.raises(Refused, match="changed"):
                provider._verify_row(ui, 45, button)
    assert provider._expected_row is None


@pytest.mark.parametrize(
    "initial,second", [("send", "send"), ("send", ""), ("", "send"), ("", "")]
)
def test_submission_across_filtered_lists_and_status_updates(
    monkeypatch, initial, second
):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    gate = Gate()
    consent = PersonApproval("test prompt")
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    sends, checks = [], []
    status = "Editing"
    text = "Report"

    def listing(kind, query, **kwargs):
        rows = [
            dict(
                name="Send",
                address="control:send",
                actions=["press", "click"],
                properties={"role": "button"},
            )
        ]
        if query == "settings ":
            rows.append(
                dict(
                    name="Subject",
                    address="control:field",
                    actions=["type"],
                    properties={"role": "field", "value": text, "window": status},
                )
            )
        return {"results": rows, "total": len(rows)}

    def observe(owner, refs):
        items = draft(text, status=status)
        labels = arrange(items, FRAME, {"control:send": items[0][0]})
        labels.window = (1, 2, "Form")
        return labels

    @contextmanager
    def guard(*args, **kwargs):
        checks.append(kwargs["preview"])
        yield

    def press(query, op):
        def send(operation, **kwargs):
            return worker.dispatch(
                dict(operation=operation, app="app:settings", **kwargs), consent
            )

        listing = send("controls", query=query)
        if query:
            assert "visible_text" not in listing
        return send(op, control=listing["results"][0]["address"])

    try:
        worker.dispatch(dict(operation="open", query="settings"), consent)
        monkeypatch.setattr(app_worker, "simulated", lambda: False)
        monkeypatch.setattr(app_worker, "sys", SimpleNamespace(platform="win32"))
        provider = pc._providers_for("control")[0]
        monkeypatch.setattr(provider, "form_labels", observe, raising=False)
        monkeypatch.setattr(provider, "match_row", guard, raising=False)
        monkeypatch.setattr(pc, "find", listing)
        monkeypatch.setattr(pc, "app_for", lambda addr: "settings")
        monkeypatch.setattr(pc, "needs_person", lambda *args: False)
        monkeypatch.setattr(
            pc,
            "act",
            lambda *args, **kwargs: sends.append(args[0]) or {"confirmed": True},
        )
        monkeypatch.setattr(worker, "_refresh_form", lambda *args: None)
        assert press(initial, "press")["confirmed"]
        status = "Sent"
        assert press(second, "click")["repeat_submission"]
        assert len(sends) == 1 and len(checks) == 1 and checks[0]
        text = "Amended report"
        assert press(second, "press")["confirmed"]
        assert len(sends) == 2 and len(checks) == 2
    finally:
        pc.close()


@pytest.mark.parametrize(
    "case",
    [
        "toolbar",
        "child caption",
        "native then image",
        "image then native",
        "rows",
        "rows status",
        "rows removed",
        "rows status first",
        "rows price first",
        "rows progress first",
        "rows labels first",
        "review price first",
        "review progress first",
        "review labels first",
        "numbered review",
    ],
)
def test_one_submission_per_observed_record_across_routes(monkeypatch, case):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    consent = PersonApproval("test prompt")
    gate = Gate()
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    native = c.ControlProvider(defer_uia=True)
    native.visible_to = lambda owner: owner == "settings"
    native._win = SimpleNamespace(
        top_windows=lambda: [35],
        window_frame=lambda h: FRAME,
        pid=lambda h: 89,
        is_window=lambda h: h == 35,
        class_name=lambda h: "Dialog",
    )
    info = c.WindowInfo(35, 89, "settings", "Weekly", "Dialog")
    buttons = [replace(FIRST, name="Save"), replace(SECOND, name="Save")]
    live = screen(buttons[0])
    if case == "child caption":
        live += screen(caption("Save", 20, 60))
    records = case.startswith("rows") or "review" in case
    if records:
        if "review" in case:
            buttons = [FIRST, SECOND, replace(FIRST, name="Save", runtime_id=(3,))]
            if case == "numbered review":
                buttons[:2] = [
                    replace(FIRST, name="Open T37"),
                    replace(SECOND, name="Open T42"),
                ]
        names = ("Alice", "Bob") if "labels" in case else ("T37", "T42")
        values = ("Pending", "Pending")
        if "price" in case:
            values = ("$10", "$20")
        elif "progress" in case:
            values = ("0%", "100%")
        elif "labels" in case:
            values = ("Pending", "Sent")
        x = 140 if "first" in case else 440
        live = screen(
            *buttons[:2],
            caption(names[0], 290, 60),
            caption(names[1], 290, 110),
            caption(values[0], x, 60),
            caption(values[1], x, 110),
        )
    ui = SimpleNamespace(walk=lambda *a, **kw: live)
    monkeypatch.setattr(native, "_window_app", lambda h: "settings")
    monkeypatch.setattr(native, "_window_info", lambda h: info)
    monkeypatch.setattr(native, "_check_window", lambda h: None)
    monkeypatch.setattr(native, "_entry", lambda ref: (35, 1, 1, buttons[int(ref[-1])]))
    monkeypatch.setattr(native, "_com", lambda fn: fn(ui))
    sends = []

    def act(raw, op, *args, **kwargs):
        if op == "press":
            native._verify_row(ui, 35, buttons[int(raw[-1])])
        sends.append(raw)
        return {"confirmed": True}

    def submit(image=False, index=0):
        # Ask for a single button even when another Save is present
        # elsewhere in the window.
        address = f"control:{index}"
        props = (
            {"role": "visible text", "source": "window image"}
            if image
            else {"role": "button"}
        )
        op = "click" if image else "press"
        row = dict(
            name=buttons[index].name, actions=[op], address=address, properties=props
        )
        labels = None if image else native.form_labels("settings", [address])
        worker._issue_controls(
            {"total": 1, "results": [row]},
            "app:settings",
            "settings",
            app_worker.TIER_FULL,
            labels=labels,
        )
        return worker.dispatch(
            dict(operation=op, app="app:settings", control=row["address"]), consent
        )

    try:
        worker.dispatch(dict(operation="open", query="settings"), consent)
        monkeypatch.setattr(pc, "app_for", lambda addr: "settings")
        monkeypatch.setattr(pc, "needs_person", lambda *a: False)
        monkeypatch.setattr(pc, "act", act)
        monkeypatch.setattr(
            pc._providers_for("control")[0],
            "match_row",
            native.match_row,
            raising=False,
        )
        monkeypatch.setattr(worker, "_refresh_form", lambda *args: None)
        if "review" in case:

            def reopen(i):
                queue = live[:]
                assert submit(index=i)["confirmed"]
                live[:] = screen(buttons[2], caption("Details", 20, 10))
                try:
                    return submit(index=2)
                finally:
                    live[:] = queue

            assert reopen(0)["confirmed"]
            # Reopen the same ticket after a change to the text next to it.
            value = values[1] if "first" in case else "Saved"
            live[-2] = screen(caption(value, x, 60))[0]
            with pytest.raises(Refused, match="already"):
                reopen(0)
            # The other, unmodified record is still a valid target.
            assert reopen(1)["confirmed"]
            assert sends == [
                "control:0",
                "control:2",
                "control:0",
                "control:1",
                "control:2",
            ]
            return
        assert submit(case == "image then native")["confirmed"]
        if records:
            if case not in {"rows", "rows removed"}:
                value = "Saved" if "status" in case else values[1]
                live[-2] = screen(caption(value, x, 60))[0]
                with pytest.raises(Refused, match="already"):
                    submit()
            if case == "rows removed":
                live[:] = [live[1], live[3], live[5]]
            assert submit(index=1)["confirmed"]
        with pytest.raises(Refused, match="already"):
            submit(case == "native then image", int(case == "rows removed"))
        assert sends == (["control:0", "control:1"] if records else ["control:0"])
    finally:
        pc.close()


def test_submission_uses_form_content_instead_of_ephemeral_aliases(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    consent = PersonApproval("test prompt")
    gate = Gate()
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    window = (12, 99, "Form")
    sends = []

    def issue(value, label="Save changes", target=window, more=False):
        rows = [
            dict(
                name="Title",
                actions=["type"],
                address="control:title",
                properties={"role": "field", "value": value},
            ),
            dict(
                name=label,
                actions=["press", "click"],
                address="control:button",
                properties={"role": "button"},
            ),
        ]
        page = dict(results=rows, total=2 + int(more))
        worker._issue_controls(
            page,
            "app:settings",
            "settings",
            app_worker.TIER_FULL,
            labels=Labels(
                ["Draft"],
                window=target,
                inputs=value.encode() if target and not more else None,
                identities={"control:button": (1,)},
            ),
        )
        return rows[-1]["address"]

    def act(*args, **kwargs):
        sends.append(args[0])
        return {"confirmed": True}

    def refresh(result, *args):
        result["visible_text"] = ["Submitted"]

    def submit(ref, op="press"):
        return worker.dispatch(
            dict(operation=op, app="app:settings", control=ref, _turn=1), consent
        )

    try:
        worker.dispatch(dict(operation="open", query="settings", _turn=1), consent)
        original = pc.app_for
        monkeypatch.setattr(
            pc,
            "app_for",
            lambda ref: "settings" if ref == "control:button" else original(ref),
        )
        monkeypatch.setattr(pc, "needs_person", lambda op, args: False)
        monkeypatch.setattr(pc, "act", act)
        monkeypatch.setattr(worker, "_refresh_form", refresh)
        first = issue("Report")
        result = submit(first)
        assert result["confirmed"] and "Do not resubmit" in result["note"]
        assert "requested facts from the receipt" in result["note"]
        assert "report the mismatch" in result["note"]
        again = issue("Report")
        assert again != first
        assert submit(again, "click")["repeat_submission"]
        for op in ("press", "click"):
            partial = issue("Report", more=True)
            with pytest.raises(Refused, match="without a filter"):
                submit(partial, op)
            partial = issue("Report", target=None)
            with pytest.raises(Refused, match="without a filter"):
                submit(partial, op)
        assert len(sends) == 1
        assert submit(issue("Corrected"))["confirmed"]
        assert submit(issue("Report", target=(12, 101, "Form")))["confirmed"]
        assert len(sends) == 3
        for label in ("Back", "Trim", "Save as...", "Send to back"):
            assert worker.listed[issue("Report", label)].submission is None
        assert worker.listed[issue("Report", more=True)].submission.inputs is None
        worker.dispatch(dict(operation="find", query="settings", _turn=2), consent)
        assert not worker._submitted
        assert again not in worker.listed
    finally:
        pc.close()


@pytest.mark.parametrize(
    "line,changed",
    [
        ("Revision 1 / Notifications off / Private", True),
        ("Notifications: Off", True),
        ("Notifications:off", True),
        ("NOTIFICATIONS OFF | Revision 1", True),
        ("Notifications ON", False),
        ("Old notifications off", False),
        ("Notifications off until Friday", False),
        ("Notifications off / Notifications on", False),
        ("Notifications off / Notifications off", False),
        ("Done", False),
    ],
)
def test_submission_reports_only_direct_conflicts(line, changed):
    worker = app_worker.AppSession
    checkbox = dict(
        name="Notifications",
        actions=["toggle"],
        properties={"role": "checkbox", "value": "on"},
    )
    switches = worker._switches([checkbox])
    assert switches == (("Notifications", "on"),)
    assert not worker._switches([checkbox, {**checkbox, "name": "NOTIFICATIONS"}])
    assert not worker._switches([{**checkbox, "name": "Check > 1"}])
    assert not worker._switches([{**checkbox, "actions": ["press"]}])
    result = {"confirmed": True, "visible_text": [line]}
    worker._readback(result, switches)
    assert result["confirmed"]
    if changed:
        assert result["acted"] and result["status"] == "error"
        assert result["changed_option"] == "Notifications"
        assert result["observed_state"] == "off"
    else:
        assert "error" not in result
    for extra in ({"observation_error": "Interrupted"}, {"results": [checkbox]}):
        result = {"visible_text": [line], **extra}
        worker._readback(result, switches)
        assert "changed_option" not in result


def test_form_digest_ignores_fresh_addresses_but_keeps_altered_fields():
    def signature(address, caption="Item A", state="on", fee="$20"):
        view = {
            "results": [
                {
                    "name": "Review",
                    "address": address,
                    "properties": {"value": state},
                    "actions": ["press"],
                }
            ],
            "total": 1,
        }
        return app_worker.AppSession._form_digest(
            view, Labels([caption], {address: (fee,)})
        )

    a = signature("action one")
    assert a == signature("action two")
    assert all(
        a != other
        for other in (
            signature("action one", fee="$21"),
            signature("action one", state="off"),
            signature("action one", caption="Item B"),
        )
    )


@pytest.mark.parametrize(
    "change", ["same", "label", "button", "different row", "window", "interrupted"]
)
def test_button_binds_to_latest_caption_even_after_preview(monkeypatch, change):
    from gaia.computer.providers.windows.visible_labels import button_key

    provider = c.ControlProvider(defer_uia=True)
    window = (45, 87, "Form")
    provider._win = SimpleNamespace(window_frame=lambda _: FRAME)
    monkeypatch.setattr(provider, "current_form", lambda *a: change != "window")
    button = replace(FIRST, runtime_id=(11,)) if change == "button" else FIRST
    text = caption("Replacement" if change == "label" else "A", 140, 60)
    current = screen(SECOND if change == "different row" else button, text)

    def live(*args, **kwargs):
        if change == "interrupted":
            raise app_worker.UserInterrupted("typing")
        return current

    ui = SimpleNamespace(walk=live)
    failure = app_worker.UserInterrupted if change == "interrupted" else Refused
    with provider.match_row("editor", window, button_key(FIRST), ("A",)):
        if change == "same":
            provider._verify_row(ui, 45, button)
        else:
            with pytest.raises(failure):
                provider._verify_row(ui, 45, button)
    assert provider._expected_row is None


def test_form_rejects_a_partially_clipped_sensitive_caption():
    items = screen(
        FIRST, caption("Password", -15, 20), caption("private value", 180, 60)
    )
    assert arrange(items, FRAME, {"key": FIRST}) == Labels()


def test_dense_table_keeps_each_buttons_cells_and_hides_unlisted_rows():
    controls = {}
    items = []
    for i in range(12):
        y = 30 + 44 * i
        b = replace(FIRST, name="Add", runtime_id=(i + 1,), rect=(650, y, 730, y + 40))
        if i != 4:
            controls[str(i)] = b
        items.append(b)
        items.extend(caption(f"{i}-{j}", 10 + j * 115, y + 10) for j in range(5))
    labels = arrange(screen(*items), FRAME, controls)
    assert not labels.lines
    assert labels.beside == {k: tuple(f"{k}-{j}" for j in range(5)) for k in controls}
    assert len(set(labels.identities.values())) == len(controls)


def test_too_much_text_omits_the_whole_form():
    text = [caption("x" * 220, 90, 15 + 36 * i) for i in range(8)]
    assert arrange(screen(FIRST, *text), FRAME, {"k": FIRST}) == Labels()


@pytest.mark.parametrize("operation", ["press", "click", "select"])
def test_prior_activations_require_verified_rows_in_this_view_and_turn(
    monkeypatch, operation
):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    consent = PersonApproval("test prompt")
    gate = Gate()
    gate.set_level(Level.APPS, consent, keep=False)
    pc = Computer(sim_providers(), gate=gate)
    worker = app_worker.AppSession(pc)
    window = (35, 89, "Editor")
    confirmed = False

    @contextmanager
    def match(owner, target, identity, cells):
        assert target == window and cells == ("Rehearsal",)
        yield

    def listing(where=window, title="Today's work", names=("T73", "T37")):
        buttons = {
            f"control:{i}": replace(button, name=f"Open {item}")
            for i, (button, item) in enumerate(zip((FIRST, SECOND), names))
        }
        labels = arrange(
            screen(
                *buttons.values(),
                caption(title, 30, 10),
                caption("Rehearsal", 160, 60),
                caption("Rehearsal", 160, 110),
            ),
            FRAME,
            buttons,
        )
        labels.window = where
        rows = [
            dict(
                name=item.name,
                address=key,
                properties={"role": "button"},
                actions=[operation],
            )
            for key, item in buttons.items()
        ]
        page = dict(total=2, results=rows)
        worker._issue_controls(
            page, "app:settings", "settings", app_worker.TIER_FULL, labels=labels
        )
        return rows

    def review(owner="settings", where=window, tier=app_worker.TIER_FULL):
        row = dict(
            name="Save draft",
            address="control:button",
            properties={"role": "button"},
            actions=["press"],
        )
        page = dict(total=1, results=[row])
        labels = Labels(lines=["Confirm"], window=where)
        worker._issue_controls(page, "app:" + owner, owner, tier, labels=labels)
        return page

    def choose(row):
        return worker.dispatch(
            dict(operation=operation, app="app:settings", control=row["address"]),
            consent,
        )

    try:
        worker.dispatch(dict(operation="open", query="settings", _turn="a"), consent)
        monkeypatch.setattr(pc, "app_for", lambda addr: "settings")
        monkeypatch.setattr(pc, "needs_person", lambda *a: False)
        monkeypatch.setattr(pc, "act", lambda *a, **kw: {"confirmed": confirmed})
        monkeypatch.setattr(
            pc._providers_for("control")[0], "match_row", match, raising=False
        )
        provider = pc._providers_for("control")[0]
        monkeypatch.setattr(provider, "input_guard", None, raising=False)
        monkeypatch.setattr(provider, "current_form", lambda *a: False, raising=False)
        assert not choose(listing()[1])["confirmed"]
        a, b = listing()
        assert all("prior_activations" not in row for row in (a, b))
        confirmed = True
        assert choose(b)["confirmed"]
        with pytest.raises(Refused):
            choose(b)
        a2, b2 = listing()
        assert "prior_activations" not in a2
        assert b2["address"] != b["address"] and b2["prior_activations"] == 1
        for rows in (
            listing(where=(35, 99, "Editor")),
            listing(title="Yesterday"),
            listing(names=("T37", "T37")),
        ):
            assert all("prior_activations" not in row for row in rows)
        # It is still legal to deliberately revisit the same row.
        assert choose(listing()[1])["confirmed"]
        assert listing()[1]["prior_activations"] == 2
        assert choose(listing()[0])["confirmed"]
        page = review()
        assert page["recent_row_actions"] == ["Open T37", "Open T37", "Open T73"]
        assert "final" in page["text_source"]
        assert "recent_row_actions" not in review("design")
        assert "recent_row_actions" not in review(where=(35, 98, "Editor"))
        assert "recent_row_actions" not in review(tier=app_worker.TIER_CLICK)
        assert "recent_row_actions" not in review(where=None)
        worker.dispatch(dict(operation="find", query="settings", _turn="b"), consent)
        assert all("prior_activations" not in row for row in listing())
        assert "recent_row_actions" not in review()
    finally:
        pc.close()
