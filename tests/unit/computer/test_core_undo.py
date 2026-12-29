# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The undo journal, save and restore."""

import copy
import json
import threading
import time

import pytest

from gaia.computer.engine import Computer
from gaia.computer.errors import NotConfirmed, NotFound, NotSupported
from gaia.computer.gate import LOCK_ENV, Gate, PersonApproval
from gaia.computer.journal import Entry, Journal
from gaia.computer.model import (
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
)
from gaia.computer.providers.sim import SimControls, SimPC

APPROVAL = PersonApproval("test")


@pytest.fixture(autouse=True)
def _no_env_lock(monkeypatch):
    monkeypatch.delenv(LOCK_ENV, raising=False)


def make(level=Level.SYSTEM, journal=None, pc=None, verify=0.2):
    pc = pc or SimPC()
    gate = Gate()
    gate.set_level(level, APPROVAL, keep=False)
    computer = Computer(
        [pc, SimControls(pc)], gate=gate, journal=journal, verify_seconds=verify
    )
    return computer, pc


def approve_set(computer, address, value, name="value"):
    computer.approve_once(
        "pc_set", {"address": address, "property": name, "value": value}
    )


def approve_act(computer, address, action, **args):
    computer.approve_once("pc_act", {"address": address, "action": action, **args})


def layout(pc):
    windows = {
        n: (w["state"], w["monitor"], w["focused"])
        for n, w in pc.state["windows"].items()
    }
    return windows, list(pc.state["order"])


# -- undo last -----------------------------------------------------------------


def test_restore_preserves_a_change_made_outside_gaia():
    computer, pc = make()
    computer.set("setting:volume", "value", 40)
    pc.state["settings"]["volume"] = 55
    out = computer.restore("last")
    assert not out["confirmed"]
    assert "changed since GAIA set it" in out["not_restored"][0]
    assert pc.state["settings"]["volume"] == 55


def test_restore_last_undoes_newest_first():
    computer, pc = make()
    computer.set("setting:dark_mode", "value", "on")
    computer.set("setting:volume", "value", "40")
    out = computer.restore("last")
    assert out["confirmed"] is True
    assert out["not_restored"] == []
    assert any("setting:volume" in r for r in out["restored"])
    assert pc.state["settings"]["volume"] == 70
    assert pc.state["settings"]["dark_mode"] == "on"
    out = computer.restore("last")
    assert out["confirmed"] is True
    assert pc.state["settings"]["dark_mode"] == "off"
    out = computer.restore("last")
    assert out["confirmed"] is True and out["restored"] == []
    assert out["note"].startswith("Nothing to undo")


def test_restore_last_with_nothing_pending():
    computer, pc = make()
    before = copy.deepcopy(pc.state)
    out = computer.restore("last")
    assert out["restored"] == [] and "Nothing" in out["note"]
    assert pc.state == before


def test_same_property_changed_twice_goes_back_to_the_original():
    computer, pc = make()
    handle = computer.save("settings")["handle"]
    computer.set("setting:volume", "value", "40")
    computer.set("setting:volume", "value", "10")
    out = computer.restore(handle)
    assert out["confirmed"] is True
    assert pc.state["settings"]["volume"] == 70


# -- save / restore ------------------------------------------------------------


def test_save_settings_then_many_changes_then_restore():
    computer, pc = make()
    before = copy.deepcopy(pc.state["settings"])
    brightness = pc.state["displays"][1]["brightness"]
    handle = computer.save("settings")
    assert handle["scope"] == "settings" and handle["handle"].startswith("saved:")
    computer.set("setting:dark_mode", "value", "on")
    computer.set("setting:volume", "value", 15)
    computer.set("setting:mute", "value", "on")
    computer.set("setting:screen_timeout", "value", "5")
    computer.set("setting:wallpaper", "value", "D:\\x.png")
    computer.set("display:1", "brightness", "30")
    out = computer.restore(handle["handle"])
    assert out["confirmed"] is True, out
    assert out["not_restored"] == []
    assert len(out["restored"]) == 6
    assert pc.state["settings"] == before
    assert pc.state["displays"][1]["brightness"] == brightness


def test_restore_handle_twice_is_harmless():
    computer, pc = make()
    handle = computer.save("settings")["handle"]
    computer.set("setting:volume", "value", "40")
    assert computer.restore(handle)["confirmed"] is True
    events = len(pc.state["events"])
    again = computer.restore(handle)
    assert again["confirmed"] is True and again["restored"] == []
    assert len(pc.state["events"]) == events


def test_changes_before_the_save_are_kept():
    computer, pc = make()
    computer.set("setting:dark_mode", "value", "on")
    handle = computer.save("settings")["handle"]
    computer.set("setting:volume", "value", "40")
    computer.restore(handle)
    assert pc.state["settings"]["dark_mode"] == "on"
    assert pc.state["settings"]["volume"] == 70


def test_save_layout_then_rearrange_then_restore():
    computer, pc = make()
    saved = layout(pc)
    handle = computer.save("layout")
    assert handle["captured"] == ["window layout"]
    computer.set("window:2", "state", "minimized")
    computer.set("window:3", "monitor", "2")
    computer.act("window:4", "raise")
    computer.set("window:1", "state", "maximized")
    assert layout(pc) != saved
    out = computer.restore(handle["handle"])
    assert out["confirmed"] is True, out
    assert layout(pc) == saved


def test_save_all_restores_settings_and_layout():
    computer, pc = make()
    settings = copy.deepcopy(pc.state["settings"])
    saved = layout(pc)
    handle = computer.save("all")
    assert handle["scope"] == "all"
    computer.set("setting:dark_mode", "value", "on")
    computer.act("window:5", "raise")
    computer.set("window:2", "state", "maximized")
    out = computer.restore(handle["handle"])
    assert out["confirmed"] is True, out
    assert pc.state["settings"] == settings
    assert layout(pc) == saved


@pytest.mark.parametrize("scope", ["LAYOUT", " layout ", "", None])
def test_save_scope_is_normalised(scope):
    computer, _ = make()
    assert computer.save(scope)["scope"] == "layout"


def test_save_unknown_scope():
    computer, _ = make()
    with pytest.raises(NotSupported) as e:
        computer.save("everything")
    assert "layout" in str(e.value)


def test_handles_are_unique():
    computer, _ = make()
    handles = {computer.save("settings")["handle"] for _ in range(5)}
    assert len(handles) == 5


@pytest.mark.parametrize("handle", ["saved:999", "saved:", "SAVED:1", "nonsense"])
def test_unknown_handle(handle):
    computer, _ = make()
    computer.save("settings")
    with pytest.raises(NotFound) as e:
        computer.restore(handle)
    assert "pc_save" in str(e.value)


# -- what cannot be restored ---------------------------------------------------


def test_unrestorable_change_is_reported_not_restored():
    computer, pc = make()
    pc.wallpaper_restorable = False
    approve_set(computer, "setting:wallpaper", "D:/new.jpg")
    out = computer.set("setting:wallpaper", "value", "D:/new.jpg")
    assert "cannot be restored" in out["note"]
    events = len(pc.state["events"])
    out = computer.restore("last")
    assert out["confirmed"] is False
    assert out["restored"] == []
    assert any("setting:wallpaper" in f for f in out["not_restored"])
    assert pc.state["settings"]["wallpaper"] == "D:/new.jpg"
    assert len(pc.state["events"]) == events


def test_unrestorable_inside_a_saved_scope_is_reported():
    computer, pc = make()
    handle = computer.save("settings")["handle"]
    computer.set("setting:volume", "value", "40")
    pc.wallpaper_restorable = False
    approve_set(computer, "setting:wallpaper", "D:/new.jpg")
    computer.set("setting:wallpaper", "value", "D:/new.jpg")
    out = computer.restore(handle)
    assert out["confirmed"] is False
    assert any("setting:volume" in r for r in out["restored"])
    assert any("setting:wallpaper" in f for f in out["not_restored"])
    assert pc.state["settings"]["volume"] == 70


def test_restore_last_after_an_action_does_not_silently_skip_it():
    computer, pc = make()
    computer.set("setting:dark_mode", "value", "on")
    computer.act("app:notepad", "launch")
    out = computer.restore("last")
    assert any("app:notepad" in f for f in out["not_restored"]), out
    assert out["confirmed"] is False
    assert pc.state["settings"]["dark_mode"] == "on"


def test_restore_handle_reports_actions_it_cannot_undo():
    computer, _ = make()
    handle = computer.save("settings")["handle"]
    computer.act("media:1", "pause")
    computer.set("setting:volume", "value", "40")
    out = computer.restore(handle)
    assert any("media:1" in f for f in out["not_restored"]), out
    assert out["confirmed"] is False


def test_restore_layout_after_a_window_closed():
    computer, pc = make()
    handle = computer.save("layout")["handle"]
    computer.set("window:2", "state", "minimized")
    approve_act(computer, "window:3", "close")
    computer.act("window:3", "close")
    out = computer.restore(handle)
    assert out["confirmed"] is False
    assert any("closed" in f for f in out["not_restored"])
    assert pc.state["windows"][2]["state"] == "normal"
    assert 3 not in pc.state["windows"]


def test_undo_of_a_window_change_after_the_window_closed():
    computer, pc = make()
    computer.set("window:2", "state", "minimized")
    approve_act(computer, "window:2", "close")
    computer.act("window:2", "close")
    out = computer.restore("last")
    assert out["confirmed"] is False
    assert any("window:2 close" in f for f in out["not_restored"])
    assert "Call again" in out["note"]
    # The window is gone, so the undo's risk cannot be read: it fails closed.
    assert computer.needs_person("pc_restore", {"handle": "last"})
    computer.approve_once("pc_restore", {"handle": "last"})
    out = computer.restore("last")
    assert out["confirmed"] is False
    assert any("window:2 state" in f for f in out["not_restored"])
    assert 2 not in pc.state["windows"]
    # The failed undo stays pending; it is not marked undone.
    assert computer.journal.pending()[0].address == "window:2"


def test_windows_opened_after_the_save_are_left_alone():
    computer, pc = make()
    handle = computer.save("layout")["handle"]
    computer.act("app:notepad", "launch")
    new = max(pc.state["windows"])
    computer.set(f"window:{new}", "state", "maximized")
    out = computer.restore(handle)
    assert out["confirmed"] is True
    assert pc.state["windows"][new]["state"] == "maximized"


def test_layout_restore_leaves_exactly_one_focused_window():
    computer, pc = make()
    handle = computer.save("layout")["handle"]
    computer.act("app:notepad", "launch")
    new = max(pc.state["windows"])
    computer.act(f"window:{new}", "raise")
    computer.restore(handle)
    focused = [n for n, w in pc.state["windows"].items() if w["focused"]]
    assert focused == [1]


# -- an undo that fails --------------------------------------------------------


def test_undo_whose_set_does_not_stick_is_reported_and_stays_pending():
    computer, pc = make()
    computer.set("setting:dark_mode", "value", "on")
    pc.sticky.add("setting:dark_mode")
    out = computer.restore("last")
    assert out["confirmed"] is False
    assert out["restored"] == []
    assert any("setting:dark_mode" in f for f in out["not_restored"])
    assert pc.state["settings"]["dark_mode"] == "on"
    assert computer.journal.pending()[0].address == "setting:dark_mode"


class _FailingUndoPC(SimPC):
    """Lets the first set through, then rejects every later one."""

    def __init__(self):
        super().__init__()
        self.sets = 0

    def set(self, address, name, value):
        self.sets += 1
        if self.sets > 1:
            raise NotSupported("the device went away")
        return super().set(address, name, value)


def test_undo_whose_set_raises_is_reported():
    pc = _FailingUndoPC()
    computer, _ = make(pc=pc)
    computer.set("setting:volume", "value", "40")
    out = computer.restore("last")
    assert out["confirmed"] is False
    assert any("device went away" in f for f in out["not_restored"])
    assert pc.state["settings"]["volume"] == 40
    assert computer.journal.pending()


def test_undo_while_computer_use_is_lowered_does_not_claim_success():
    computer, pc = make()
    computer.set("setting:volume", "value", "40")
    computer.gate.set_level(Level.OFF, APPROVAL, keep=False)
    try:
        out = computer.restore("last")
    except Exception as e:  # noqa: BLE001 — raising is also acceptable here
        assert "off" in str(e).lower()
    else:
        assert out["confirmed"] is False
    assert pc.state["settings"]["volume"] == 40


# -- journal and its audit log -------------------------------------------------


def test_audit_log_is_written(tmp_path):
    log = tmp_path / "deep" / "dir" / "computer.jsonl"
    computer, _ = make(journal=Journal(log))
    computer.set("setting:volume", "value", "40")
    computer.act("media:1", "pause")
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [line["verb"] for line in lines] == ["set", "act"]
    assert lines[0]["address"] == "setting:volume"
    assert lines[0]["old"] == 70 and lines[0]["new"] == 40
    assert lines[0]["at"] > 0


def test_live_window_rows_are_excluded_from_action_history(tmp_path, monkeypatch):
    log = tmp_path / "computer.jsonl"
    journal = Journal(log)
    computer, pc = make(journal=journal)
    rows = [["Mix", "Paused", "Resume"], ["Other private project", "Playing", "Pause"]]
    provider_result = {"confirmed": True, "detail": "Paused", "aligned_rows": rows}
    monkeypatch.setattr(pc, "act", lambda *a: provider_result)
    try:
        result = computer.act("media:1", "pause")
        assert result["aligned_rows"] == provider_result["aligned_rows"] == rows
        (entry,) = journal.entries()
        assert entry.new == {"confirmed": True, "detail": "Paused"}
        saved = log.read_text(encoding="utf-8")
        assert "Other private project" not in saved
        assert json.loads(saved)["new"] == entry.new
    finally:
        computer.close()


def test_audit_log_write_failure_is_loud(tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    journal = Journal(blocker / "computer.jsonl")
    with pytest.raises(OSError) as e:
        journal.record(Entry("set", "setting:volume", "value", 70, 40))
    assert "action log" in str(e.value)


def test_engine_set_with_a_broken_audit_log_raises(tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    computer, _ = make(journal=Journal(blocker / "computer.jsonl"))
    with pytest.raises(OSError):
        computer.set("setting:volume", "value", "40")


def test_restore_is_written_to_the_audit_log(tmp_path):
    log = tmp_path / "computer.jsonl"
    computer, _ = make(journal=Journal(log))
    computer.set("setting:volume", "value", "40")
    computer.restore("last")
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2, lines


def test_journal_pending_only_lists_confirmed_sets():
    journal = Journal()
    journal.record(Entry("set", "a:1", "v", 1, 2, confirmed=True))
    journal.record(Entry("set", "a:2", "v", 1, 2, confirmed=False))
    journal.record(Entry("act", "a:3", "go", None, {}, confirmed=True))
    undone = Entry("set", "a:4", "v", 1, 2)
    undone.undone = True
    journal.record(undone)
    journal.record(Entry("set", "a:5", "v", 1, 2))
    assert [e.address for e in journal.pending()] == ["a:5", "a:1"]
    assert [e.address for e in journal.pending(1)] == ["a:5"]


def test_journal_positions_are_unique_under_concurrency():
    journal = Journal()
    positions = []
    lock = threading.Lock()
    barrier = threading.Barrier(16)

    def worker(n):
        barrier.wait()
        for i in range(200):
            p = journal.record(Entry("set", f"k:{n}-{i}", "v", i, i + 1))
            with lock:
                positions.append(p)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(positions) == list(range(1, 3201))
    assert len({e.address for e in journal.entries()}) == 3200


def test_journal_record_is_thread_safe(tmp_path):
    log = tmp_path / "computer.jsonl"
    journal = Journal(log)
    positions = []
    lock = threading.Lock()
    barrier = threading.Barrier(16)

    def worker(n):
        barrier.wait()
        for i in range(50):
            p = journal.record(Entry("set", f"k:{n}-{i}", "v", i, i + 1))
            with lock:
                positions.append(p)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(positions) == list(range(1, 801))
    assert len(journal.entries()) == 800
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 800
    assert {json.loads(line)["address"] for line in lines} == {
        e.address for e in journal.entries()
    }


class _SlowSetPC(SimPC):
    def set(self, address, name, value):
        time.sleep(0.3)
        return super().set(address, name, value)


def test_two_concurrent_undos_undo_two_changes():
    pc = SimPC()
    computer, _ = make(pc=pc)
    computer.set("setting:dark_mode", "value", "on")
    computer.set("setting:volume", "value", "40")
    slow = _SlowSetPC(pc.state)
    computer._providers[0] = slow
    for kind in slow.kinds:
        computer._by_kind[kind] = [slow]
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(computer.restore("last")))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
        time.sleep(0.05)
    for t in threads:
        t.join(timeout=10)
    assert pc.state["settings"]["volume"] == 70
    assert pc.state["settings"]["dark_mode"] == "off"


# -- open, dismissed and undo entries ------------------------------------------


def test_restore_last_dismisses_an_action_then_moves_on():
    computer, pc = make()
    computer.set("setting:dark_mode", "value", "on")
    computer.act("media:1", "pause")
    out = computer.restore("last")
    assert out["confirmed"] is False and out["restored"] == []
    assert any("media:1 pause" in f for f in out["not_restored"])
    assert "Call again" in out["note"]
    act = [e for e in computer.journal.entries() if e.verb == "act"][0]
    assert act.dismissed is True and act.open is False
    out = computer.restore("last")
    assert out["confirmed"] is True
    assert pc.state["settings"]["dark_mode"] == "off"
    assert computer.restore("last")["note"].startswith("Nothing to undo")


def test_unrestorable_set_is_dismissed_once_not_forever():
    computer, pc = make()
    computer.set("setting:volume", "value", "40")
    pc.wallpaper_restorable = False
    approve_set(computer, "setting:wallpaper", "D:/new.jpg")
    computer.set("setting:wallpaper", "value", "D:/new.jpg")
    first = computer.restore("last")
    assert any("setting:wallpaper" in f for f in first["not_restored"])
    second = computer.restore("last")
    assert second["confirmed"] is True
    assert pc.state["settings"]["volume"] == 70
    assert pc.state["settings"]["wallpaper"] == "D:/new.jpg"


def test_undo_is_recorded_and_is_not_itself_undoable():
    computer, pc = make()
    computer.set("setting:volume", "value", "40")
    computer.restore("last")
    entries = computer.journal.entries()
    assert [e.verb for e in entries] == ["set", "undo"]
    set_entry, undo_entry = entries
    assert set_entry.undone is True and set_entry.open is False
    assert (undo_entry.old, undo_entry.new, undo_entry.confirmed) == (40, 70, True)
    assert undo_entry.open is False
    assert computer.journal.open_entries() == []
    assert computer.restore("last")["note"].startswith("Nothing to undo")
    assert pc.state["settings"]["volume"] == 70


def test_open_entries_and_pending_differ_on_actions():
    computer, _ = make()
    computer.set("setting:volume", "value", "40")
    computer.act("media:1", "pause")
    assert [e.verb for e in computer.journal.open_entries()] == ["act", "set"]
    assert [e.verb for e in computer.journal.pending()] == ["set"]


def test_unconfirmed_set_is_not_open():
    computer, pc = make()
    pc.sticky.add("setting:dark_mode")
    with pytest.raises(NotConfirmed):
        computer.set("setting:dark_mode", "value", "on")
    assert computer.journal.open_entries() == []


def test_failed_undo_is_recorded_unconfirmed_and_stays_open():
    computer, pc = make()
    computer.set("setting:dark_mode", "value", "on")
    pc.sticky.add("setting:dark_mode")
    computer.restore("last")
    set_entry, undo_entry = computer.journal.entries()
    assert undo_entry.verb == "undo" and undo_entry.confirmed is False
    assert set_entry.open is True


# -- settings and layout scopes are separate -----------------------------------


def test_settings_scope_leaves_windows_alone():
    computer, pc = make()
    handle = computer.save("settings")["handle"]
    computer.set("setting:dark_mode", "value", "on")
    computer.set("window:2", "state", "minimized")
    out = computer.restore(handle)
    assert out["confirmed"] is True
    assert pc.state["settings"]["dark_mode"] == "off"
    assert pc.state["windows"][2]["state"] == "minimized"


def test_layout_scope_leaves_settings_alone():
    computer, pc = make()
    handle = computer.save("layout")["handle"]
    computer.set("setting:dark_mode", "value", "on")
    computer.set("window:2", "state", "minimized")
    out = computer.restore(handle)
    assert out["confirmed"] is True
    assert pc.state["settings"]["dark_mode"] == "on"
    assert pc.state["windows"][2]["state"] == "normal"


def test_layout_restore_marks_window_changes_undone():
    computer, pc = make()
    computer.set("setting:volume", "value", "40")
    handle = computer.save("layout")["handle"]
    computer.set("window:2", "state", "minimized")
    computer.restore(handle)
    window_entry = [e for e in computer.journal.entries() if e.address == "window:2"]
    assert window_entry[0].undone is True
    out = computer.restore("last")
    assert any("setting:volume" in r for r in out["restored"])
    assert pc.state["settings"]["volume"] == 70
    assert pc.state["windows"][2]["state"] == "normal"


def test_all_scope_undoes_settings_and_puts_layout_back():
    computer, pc = make()
    handle = computer.save("all")["handle"]
    computer.set("setting:dark_mode", "value", "on")
    computer.set("window:2", "state", "minimized")
    computer.set("window:3", "monitor", "2")
    out = computer.restore(handle)
    assert out["confirmed"] is True
    assert pc.state["settings"]["dark_mode"] == "off"
    assert pc.state["windows"][2]["state"] == "normal"
    assert pc.state["windows"][3]["monitor"] == 1
    # Window changes were put back by the layout, not undone one by one.
    assert not [r for r in out["restored"] if r.startswith("window:")]


# -- typed text never reaches the journal --------------------------------------


class TextBox(Provider):
    """One text field in a fully granted app."""

    kinds = ("field",)
    level = Level.APPS

    def __init__(self, sticks=True):
        self.text = "old secret"
        self.sticks = sticks

    def describe(self, address):
        if address != "field:notes":
            raise NotFound(address)
        return Resource(address, "notes", {"text": self.text}, ["text"], ["type"])

    def find(self, kind, query):
        return [self.describe("field:notes")]

    def property_spec(self, address, name):
        self.describe(address)
        return (
            PropertySpec("text", settable=True, typing=True) if name == "text" else None
        )

    def action_spec(self, address, name):
        self.describe(address)
        return ActionSpec("type", typing=True) if name == "type" else None

    def get(self, address, name):
        return self.text

    def set(self, address, name, value):
        if self.sticks:
            self.text = value
        return value

    def act(self, address, action, args):
        self.text += args.get("value", "")
        return {"confirmed": True}

    def app_of(self, address):
        return "notepad"


def _typing_computer(tmp_path, sticks=True):
    box = TextBox(sticks)
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    gate.grant_app("notepad", APPROVAL)
    log = tmp_path / "computer.jsonl"
    computer = Computer([box], gate=gate, journal=Journal(log), verify_seconds=0.1)
    return computer, box, log


def test_typed_text_is_redacted_everywhere(tmp_path):
    computer, box, log = _typing_computer(tmp_path)
    out = computer.set("field:notes", "text", "hunter2")
    assert out["confirmed"] is True
    assert "hunter2" not in str(out) and "old secret" not in str(out)
    computer.act("field:notes", "type", {"value": "pa55word"})
    text = log.read_text(encoding="utf-8")
    for secret in ("hunter2", "pa55word", "old secret"):
        assert secret not in text
        assert secret not in str([vars(e) for e in computer.journal.entries()])
    assert box.text == "hunter2pa55word"


def test_typed_text_cannot_be_undone_and_says_so(tmp_path):
    computer, box, _ = _typing_computer(tmp_path)
    computer.set("field:notes", "text", "hunter2")
    out = computer.restore("last")
    assert out["confirmed"] is False
    assert any("field:notes" in f for f in out["not_restored"])
    assert box.text == "hunter2"


def test_unconfirmed_typing_does_not_echo_the_text(tmp_path):
    computer, _, log = _typing_computer(tmp_path, sticks=False)
    with pytest.raises(NotConfirmed) as e:
        computer.set("field:notes", "text", "hunter2")
    assert "hunter2" not in str(e.value) and "old secret" not in str(e.value)
    assert "hunter2" not in log.read_text(encoding="utf-8")
