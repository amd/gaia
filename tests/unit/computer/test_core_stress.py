# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Concurrency, cancellation and hostile input against the engine."""

import random
import threading
import time

import pytest

from gaia.computer.engine import MAX_LIMIT, Computer
from gaia.computer.errors import Cancelled, ComputerError, NotFound
from gaia.computer.gate import LOCK_ENV, Gate, PersonApproval
from gaia.computer.journal import Entry
from gaia.computer.model import (
    Level,
    PropertySpec,
    Provider,
    Resource,
    split_address,
)
from gaia.computer.providers.sim import SimControls, SimPC
from gaia.computer.tools import build_tools

APPROVAL = PersonApproval("test")


@pytest.fixture(autouse=True)
def _no_env_lock(monkeypatch):
    monkeypatch.delenv(LOCK_ENV, raising=False)


def make(providers, level=Level.SYSTEM, cancelled=lambda: False, verify=0.1):
    gate = Gate()
    gate.set_level(level, APPROVAL, keep=False)
    return Computer(providers, gate=gate, cancelled=cancelled, verify_seconds=verify)


# -- many threads ---------------------------------------------------------------


def test_many_threads_mixed_verbs_on_one_computer():
    pc = SimPC()
    computer = make([pc, SimControls(pc)])
    errors, unexpected = [], []
    counts = {"set": 0, "act": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(12)

    def worker(seed):
        rnd = random.Random(seed)
        barrier.wait()
        for _ in range(60):
            choice = rnd.randrange(7)
            try:
                if choice == 0:
                    out = computer.find("setting", rnd.choice(["", "mode", "vol"]))
                    assert len(out["results"]) <= MAX_LIMIT
                elif choice == 1:
                    computer.get("setting:volume", "value")
                elif choice == 2:
                    computer.set("setting:volume", "value", str(rnd.randrange(101)))
                    with lock:
                        counts["set"] += 1
                elif choice == 3:
                    computer.act("media:1", rnd.choice(["play", "pause"]))
                    with lock:
                        counts["act"] += 1
                elif choice == 4:
                    computer.set("display:2", "brightness", str(rnd.randrange(101)))
                    with lock:
                        counts["set"] += 1
                elif choice == 5:
                    computer.wait("setting:mute", "value", "off", timeout=0)
                else:
                    computer.save("settings")
            except ComputerError as e:
                with lock:
                    errors.append(e)
            except Exception as e:  # noqa: BLE001 — collected and asserted below
                with lock:
                    unexpected.append(repr(e))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    assert unexpected == []
    entries = computer.journal.entries()
    confirmed_sets = [e for e in entries if e.verb == "set" and e.confirmed]
    assert len(confirmed_sets) == counts["set"]
    assert len([e for e in entries if e.verb == "act"]) == counts["act"]
    # Concurrent writers can make a read-back miss; that must be NotConfirmed, never success.
    assert all(type(e).__name__ == "NotConfirmed" for e in errors)


# -- cancellation ---------------------------------------------------------------


def test_cancel_mid_wait_is_prompt():
    flag = threading.Event()
    computer = make([SimPC()], cancelled=flag.is_set)
    threading.Timer(0.25, flag.set).start()
    start = time.monotonic()
    with pytest.raises(Cancelled):
        computer.wait("setting:volume", "value", "3", timeout=60)
    assert time.monotonic() - start < 1.5
    assert computer.journal.entries() == []


class _NeverApplies(Provider):
    """Accepts every set and never shows it, so read-back keeps polling."""

    kinds = ("thing",)

    def __init__(self):
        self.value = "a"
        self.sets = 0

    def describe(self, address):
        if address != "thing:x":
            raise NotFound(address)
        return Resource(address, "x", {"value": self.value}, ["value"])

    def find(self, kind, query):
        return [self.describe("thing:x")]

    def property_spec(self, address, name):
        return PropertySpec(name, settable=True) if name == "value" else None

    def get(self, address, name):
        return self.value

    def set(self, address, name, value):
        self.sets += 1
        return value


def test_cancel_mid_read_back_is_prompt():
    flag = threading.Event()
    provider = _NeverApplies()
    computer = make([provider], cancelled=flag.is_set, verify=30)
    threading.Timer(0.25, flag.set).start()
    start = time.monotonic()
    with pytest.raises(Cancelled):
        computer.set("thing:x", "value", "b")
    assert time.monotonic() - start < 1.5
    assert provider.sets == 1


def test_cancel_mid_read_back_still_journals_the_change_that_was_sent():
    flag = threading.Event()
    provider = _NeverApplies()
    computer = make([provider], cancelled=flag.is_set, verify=30)
    threading.Timer(0.25, flag.set).start()
    with pytest.raises(Cancelled):
        computer.set("thing:x", "value", "b")
    entries = computer.journal.entries()
    assert len(entries) == 1 and entries[0].address == "thing:x"
    assert entries[0].confirmed is False


class _CountingPC(SimPC):
    """Flips the cancel flag after *after* sets."""

    def __init__(self, flag, after):
        super().__init__()
        self.flag, self.after, self.sets = flag, after, 0

    def set(self, address, name, value):
        out = super().set(address, name, value)
        self.sets += 1
        if self.sets >= self.after:
            self.flag.set()
        return out


def test_cancel_mid_restore_raises_and_keeps_the_journal_consistent():
    flag = threading.Event()
    pc = _CountingPC(flag, after=10**9)
    computer = make([pc], cancelled=flag.is_set)
    handle = computer.save("settings")["handle"]
    changes = {
        "setting:volume": "10",
        "setting:dark_mode": "on",
        "setting:mute": "on",
        "setting:screen_timeout": "3",
    }
    for address, value in changes.items():
        computer.set(address, "value", value)
    pc.after = pc.sets + 2
    with pytest.raises(Cancelled):
        computer.restore(handle)
    entries = [e for e in computer.journal.entries() if e.verb == "set"]
    undone = [e for e in entries if e.undone]
    assert 1 <= len(undone) < len(entries)
    for e in entries:
        key = split_address(e.address)[1]
        live = pc.state["settings"][key]
        if e.undone:
            assert str(live) == str(e.old), e
        else:
            assert str(live) == str(e.new), e
    # What was not undone is still pending, so a later restore can finish it.
    flag.clear()
    pc.after = 10**9
    out = computer.restore(handle)
    assert out["confirmed"] is True
    assert pc.state["settings"]["volume"] == 70
    assert pc.state["settings"]["dark_mode"] == "off"


def test_cancel_before_anything_touches_nothing():
    pc = SimPC()
    computer = make([pc], cancelled=lambda: True)
    for call in (
        lambda: computer.find("setting"),
        lambda: computer.get("setting:volume"),
        lambda: computer.set("setting:volume", "value", "1"),
        lambda: computer.act("media:1", "pause"),
        lambda: computer.wait("setting:volume", "value", "1", timeout=5),
        lambda: computer.save("layout"),
        lambda: computer.restore("last"),
    ):
        with pytest.raises(Cancelled):
            call()
    assert pc.state["events"] == []


# -- providers that hang or raise ------------------------------------------------


class _Hangs(Provider):
    kinds = ("hang",)

    def __init__(self):
        self.release = threading.Event()

    def describe(self, address):
        return Resource(address, "hang", {"value": 1})

    def find(self, kind, query):
        self.release.wait(10)
        return []

    def get(self, address, name):
        self.release.wait(10)
        return 1


def test_a_hung_provider_does_not_block_other_providers():
    hang = _Hangs()
    computer = make([hang, SimPC()])
    stuck = threading.Thread(target=lambda: computer.get("hang:1", "value"))
    stuck.start()
    try:
        time.sleep(0.1)
        start = time.monotonic()
        assert computer.find("setting")["total"] > 0
        computer.set("setting:volume", "value", "30")
        handle = computer.save("settings")["handle"]
        assert handle
        assert time.monotonic() - start < 2.0
    finally:
        hang.release.set()
        stuck.join(timeout=5)


class _RaisesEverywhere(Provider):
    kinds = ("bad",)
    scopes = ("layout",)

    def _boom(self, *a, **k):
        raise RuntimeError("provider is broken")

    find = describe = property_spec = action_spec = _boom
    get = set = act = app_of = capture = restore = close = _boom


def test_a_provider_that_raises_everywhere_is_contained():
    pc = SimPC()
    computer = make([_RaisesEverywhere(), pc])
    tools = {t.__name__: t for t in build_tools(computer)}
    for name, kwargs in (
        ("pc_find", {"kind": "bad"}),
        ("pc_get", {"address": "bad:1"}),
        ("pc_set", {"address": "bad:1", "property": "x", "value": "1"}),
        ("pc_act", {"address": "bad:1", "action": "x"}),
        ("pc_wait", {"address": "bad:1", "property": "x", "equals": "1"}),
        ("pc_save", {"scope": "layout"}),
    ):
        out = tools[name](**kwargs)
        assert out["status"] == "error", (name, out)
        assert "provider is broken" in out["error"]
    assert computer.classify("pc_set", {"address": "bad:1", "property": "x"}).value == (
        "consequential"
    )
    # The healthy provider still works.
    assert tools["pc_get"]("setting:volume", "value")["value"] == 70
    computer.close()


# -- size --------------------------------------------------------------------------


class _Huge(Provider):
    kinds = ("file",)

    def __init__(self, n):
        self.n = n

    def describe(self, address):
        return Resource(address, address, {"size": 1})

    def find(self, kind, query):
        return [
            Resource(f"file:{i}", f"file {i}", {"size": i})
            for i in range(self.n)
            if query in f"file {i}"
        ]


def test_thousands_of_results_stay_within_the_cap():
    computer = make([_Huge(20000)])
    start = time.monotonic()
    out = computer.find("file", limit=10**6)
    assert len(out["results"]) == MAX_LIMIT
    assert out["total"] == 20000
    assert f"{20000 - MAX_LIMIT} more" in out["more"]
    last = computer.find("file", limit=25, offset=19990)
    assert len(last["results"]) == 10 and "more" not in last
    assert time.monotonic() - start < 10


# -- hostile strings --------------------------------------------------------------


def _short_id(value) -> str:
    # Windows caps an environment variable, and pytest puts the test id in one.
    text = repr(value)
    return text if len(text) <= 60 else f"{text[:40]}...({len(text)} chars)"


HOSTILE = [
    "../../../../etc/passwd",
    "setting:../../windows/system32",
    "..\\..\\Windows\\System32\\config\\SAM",
    "{0}{1}{address}%s%d%n",
    "setting:{__class__}",
    "line1\nline2\r\nsetting:firewall",
    "nul\x00byte",
    "\u202eevil\u202c",
    "😀ꙮ" * 50,
    "a" * 100_000,
    "setting:" + "x" * 10_000,
    "window:" + "9" * 400,
    "window:-1",
    "window:1.0",
    " window:1",
    "setting:dark_mode ",
    "SETTING:dark_mode",
    "window:²",
    "window:١",
]


@pytest.mark.parametrize("text", HOSTILE, ids=_short_id)
def test_hostile_addresses_are_rejected_cleanly(text):
    pc = SimPC()
    computer = make([pc, SimControls(pc)], level=Level.APPS)
    for call in (
        lambda: computer.get(text),
        lambda: computer.get(text, "value"),
        lambda: computer.set(text, "value", "on"),
        lambda: computer.act(text, "close"),
        lambda: computer.wait(text, "value", "on", timeout=0),
    ):
        try:
            call()
        except ComputerError as e:
            assert "\n" not in str(e) and "\r" not in str(e)
        else:
            pytest.fail(f"{text[:40]!r} resolved to a resource")
    assert pc.state["events"] == []


@pytest.mark.parametrize(
    "text", [h for h in HOSTILE if isinstance(h, str)], ids=_short_id
)
def test_hostile_queries_do_not_crash_find(text):
    pc = SimPC()
    computer = make([pc])
    out = computer.find("setting", text)
    assert out["total"] == 0 or out["results"]
    assert len(out["results"]) <= MAX_LIMIT


@pytest.mark.parametrize(
    "text", [h for h in HOSTILE if isinstance(h, str)], ids=_short_id
)
def test_hostile_values_are_stored_verbatim_not_interpolated(text):
    pc = SimPC()
    computer = make([pc])
    out = computer.set("setting:wallpaper", "value", text)
    assert out["confirmed"] is True
    assert pc.state["settings"]["wallpaper"] == text
    computer.restore("last")
    assert pc.state["settings"]["wallpaper"] == "C:/Pictures/beach.jpg"


@pytest.mark.parametrize(
    "text", [h for h in HOSTILE if isinstance(h, str)], ids=_short_id
)
def test_hostile_strings_through_the_tools(text):
    pc = SimPC()
    computer = make([pc])
    tools = {t.__name__: t for t in build_tools(computer)}
    for out in (
        tools["pc_find"](text),
        tools["pc_get"](text, text),
        tools["pc_restore"](text),
        tools["pc_save"](text),
        tools["pc_act"]("media:1", text, text),
    ):
        assert isinstance(out, dict)
        assert out.get("status") == "error"
        assert "Unexpected failure" not in out["error"], out["error"][:200]


def test_journal_handles_hostile_values(tmp_path):
    from gaia.computer.journal import Journal

    log = tmp_path / "computer.jsonl"
    journal = Journal(log)
    for text in [h for h in HOSTILE if isinstance(h, str)]:
        journal.record(Entry("set", text, text, text, object()))
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len([h for h in HOSTILE if isinstance(h, str)])
