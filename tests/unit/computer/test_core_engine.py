# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The engine's verbs, driven against the simulated PC and small fake providers."""

import threading
import time

import pytest

from gaia.computer.engine import (
    EMPTY_FINDS_BEFORE_STOP,
    MAX_LIMIT,
    NAMES_IN_A_MISS,
    STOP_SEARCHING,
    Computer,
    same_value,
)
from gaia.computer.errors import (
    ASK_FOR_APP,
    NOT_FOR_ASKING,
    AppNotGranted,
    Cancelled,
    CapabilityOff,
    NotConfirmed,
    NotFound,
    NotSupported,
    Refused,
)
from gaia.computer.gate import LOCK_ENV, Gate, PersonApproval
from gaia.computer.model import (
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
    split_address,
)
from gaia.computer.providers.sim import sim_providers

APPROVAL = PersonApproval("test")


@pytest.fixture(autouse=True)
def _no_env_lock(monkeypatch):
    monkeypatch.delenv(LOCK_ENV, raising=False)


def make(
    level=Level.SYSTEM,
    grants=(),
    verify=0.3,
    cancelled=lambda: False,
    look_fn=None,
    providers=None,
):
    providers = providers if providers is not None else sim_providers()
    gate = Gate()
    if level is not Level.OFF:
        gate.set_level(level, APPROVAL, keep=False)
    for app in grants:
        gate.grant_app(app, APPROVAL)
    computer = Computer(
        providers,
        gate=gate,
        cancelled=cancelled,
        look_fn=look_fn,
        verify_seconds=verify,
    )
    return computer, providers[0]


class FakeProvider(Provider):
    """A dict-backed provider for one kind."""

    def __init__(self, kind="thing", items=None, label="fake", level=Level.SYSTEM):
        self.kinds = (kind,)
        self.level = level
        self.label = label
        self.items = items if items is not None else {"x": {"value": "a"}}
        self.calls = []

    def describe(self, address):
        kind, key = split_address(address)
        if kind not in self.kinds or key not in self.items:
            raise NotFound(address)
        return Resource(
            address, f"{self.label} {key}", dict(self.items[key]), ["value"], ["poke"]
        )

    def find(self, kind, query):
        return [self.describe(f"{kind}:{k}") for k in self.items if query.lower() in k]

    def property_spec(self, address, name):
        self.describe(address)
        return PropertySpec(name, settable=True) if name == "value" else None

    def action_spec(self, address, name):
        self.describe(address)
        return ActionSpec(name) if name == "poke" else None

    def get(self, address, name):
        self.calls.append(("get", address, name))
        return self.describe(address).properties[name]

    def set(self, address, name, value):
        self.calls.append(("set", address, name, value))
        self.items[split_address(address)[1]][name] = value
        return value

    def act(self, address, action, args):
        self.calls.append(("act", address, action))
        return {"confirmed": True}


# -- find ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind", ["setting", "window", "display", "media", "device", "app", "session"]
)
def test_find_every_sim_kind(kind):
    computer, _ = make()
    out = computer.find(kind)
    assert out["results"], out
    assert out["total"] >= len(out["results"])
    for result in out["results"]:
        assert result["address"].startswith(f"{kind}:")


def test_find_query_narrows():
    computer, _ = make()
    out = computer.find("setting", "dark mode")
    assert [r["address"] for r in out["results"]] == ["setting:dark_mode"]
    assert out["total"] == 1
    assert "more" not in out


def test_find_no_match_says_so():
    computer, _ = make()
    out = computer.find("setting", "no such thing")
    assert out["results"] == [] and out["total"] == 0
    assert "note" in out


def test_find_unknown_kind_lists_kinds():
    computer, _ = make()
    with pytest.raises(NotSupported) as e:
        computer.find("toaster")
    assert "setting" in str(e.value) and "window" in str(e.value)


def test_find_pages_cover_everything_once():
    computer, pc = make()
    total = len(pc.state["settings"])
    seen, offset = [], 0
    while True:
        out = computer.find("setting", limit=4, offset=offset)
        assert out["total"] == total
        assert len(out["results"]) <= 4
        seen += [r["address"] for r in out["results"]]
        if "more" not in out:
            break
        assert f"offset={offset + len(out['results'])}" in out["more"]
        offset += len(out["results"])
    assert len(seen) == total == len(set(seen))


def test_find_limit_is_capped_and_says_more():
    items = {f"k{i:03}": {"value": i} for i in range(60)}
    computer, _ = make(providers=[FakeProvider(items=items)])
    out = computer.find("thing", limit=1000)
    assert len(out["results"]) == MAX_LIMIT
    assert out["total"] == 60
    assert "35 more" in out["more"]


@pytest.mark.parametrize(
    "limit,offset,expected_len",
    [(0, 0, 10), (-5, 0, 1), ("3", "2", 3), (None, None, 10), (5, -9, 5)],
)
def test_find_limit_offset_coercion(limit, offset, expected_len):
    items = {f"k{i:03}": {"value": i} for i in range(30)}
    computer, _ = make(providers=[FakeProvider(items=items)])
    out = computer.find("thing", limit=limit, offset=offset)
    assert len(out["results"]) == expected_len
    assert out["total"] == 30


def test_find_offset_past_end_is_empty_not_error():
    computer, _ = make()
    out = computer.find("setting", offset=500)
    assert out["results"] == []
    assert out["total"] > 0
    assert "more" not in out


def test_find_kind_is_normalised_for_the_provider_too():
    computer, _ = make()
    out = computer.find(" Setting ")
    assert out["total"] == len(make()[1].state["settings"])


# -- provider order and duplicates ---------------------------------------------


def test_api_provider_answers_before_controls_provider():
    api = FakeProvider(items={"x": {"value": "api"}}, label="api")
    controls = FakeProvider(
        items={"x": {"value": "controls"}, "y": {"value": "only-controls"}},
        label="controls",
    )
    computer, _ = make(providers=[api, controls])
    out = computer.find("thing")
    by_address = {r["address"]: r for r in out["results"]}
    assert out["total"] == 2
    assert by_address["thing:x"]["name"] == "api x"
    assert computer.get("thing:x", "value")["value"] == "api"
    computer.set("thing:x", "value", "new")
    assert api.items["x"]["value"] == "new"
    assert controls.items["x"]["value"] == "controls"
    assert not [c for c in controls.calls if c[0] == "set"]
    # An address only the second provider knows still resolves to it.
    assert computer.get("thing:y", "value")["value"] == "only-controls"


def test_duplicate_addresses_are_listed_once():
    a = FakeProvider(items={"x": {"value": 1}, "y": {"value": 2}})
    b = FakeProvider(items={"x": {"value": 3}, "y": {"value": 4}, "z": {"value": 5}})
    computer, _ = make(providers=[a, b])
    out = computer.find("thing")
    addresses = [r["address"] for r in out["results"]]
    assert sorted(addresses) == ["thing:x", "thing:y", "thing:z"]
    assert out["total"] == 3


class _Unavailable(FakeProvider):
    def available(self):
        return False


class _BrokenProbe(FakeProvider):
    def available(self):
        raise OSError("probe exploded")


def test_unavailable_provider_is_withdrawn():
    computer, _ = make(providers=[_Unavailable(kind="gone"), FakeProvider()])
    assert "gone" not in computer.kinds()
    assert "_Unavailable" in computer.unavailable
    with pytest.raises(NotSupported):
        computer.find("gone")


def test_provider_whose_probe_raises_is_withdrawn_loudly(caplog):
    with caplog.at_level("WARNING"):
        computer, _ = make(providers=[_BrokenProbe(kind="gone"), FakeProvider()])
    assert "gone" not in computer.kinds()
    assert "_BrokenProbe" in computer.unavailable
    assert any("probe exploded" in r.getMessage() for r in caplog.records)


# -- get -----------------------------------------------------------------------


def test_get_all_properties_and_one():
    computer, _ = make()
    whole = computer.get("setting:volume")
    assert whole["address"] == "setting:volume"
    assert whole["properties"]["value"] == 70
    one = computer.get("setting:volume", "value")
    assert one == {"address": "setting:volume", "property": "value", "value": 70}


def test_get_unknown_property_lists_what_exists():
    computer, _ = make()
    with pytest.raises(NotSupported) as e:
        computer.get("window:1", "colour")
    assert "state" in str(e.value)


def test_get_unknown_address_is_not_found():
    computer, _ = make()
    with pytest.raises(NotFound) as e:
        computer.get("setting:no_such_setting")
    assert "pc_find" in str(e.value)


@pytest.mark.parametrize(
    "address", ["", "dark_mode", ":dark_mode", "setting:", None, ":", "window:abc"]
)
def test_malformed_or_unknown_addresses_are_not_found(address):
    computer, _ = make()
    with pytest.raises(NotFound):
        computer.get(address)


def test_unknown_kind_in_address_is_not_supported():
    computer, _ = make()
    with pytest.raises(NotSupported):
        computer.get("toaster:1")


# -- set -----------------------------------------------------------------------


def test_set_changes_confirms_and_journals():
    computer, pc = make()
    out = computer.set("setting:dark_mode", "value", "on")
    assert out == {
        "confirmed": True,
        "address": "setting:dark_mode",
        "property": "value",
        "was": "off",
        "now": "on",
    }
    assert pc.state["settings"]["dark_mode"] == "on"
    entry = computer.journal.entries()[-1]
    assert (entry.verb, entry.address, entry.old, entry.new, entry.confirmed) == (
        "set",
        "setting:dark_mode",
        "off",
        "on",
        True,
    )


def test_set_number_given_as_text():
    computer, pc = make()
    out = computer.set("setting:volume", "value", "40")
    assert out["confirmed"] and out["now"] == 40
    assert pc.state["settings"]["volume"] == 40


@pytest.mark.parametrize("value", ["on", True, "1", "ON", " yes ", "enabled"])
def test_set_accepts_equivalent_spellings(value):
    computer, _ = make()
    out = computer.set("setting:dark_mode", "value", value)
    assert out["confirmed"] is True


@pytest.mark.parametrize(
    "address,value,canonical",
    [
        ("setting:dark_mode", "1", "on"),
        ("setting:dark_mode", True, "on"),
        ("window:1", "MINIMIZED ", "minimized"),
    ],
)
def test_set_sends_the_canonical_allowed_value(address, value, canonical):
    computer, pc = make()
    name = "value" if address.startswith("setting") else "state"
    computer.set(address, name, value)
    assert pc.describe(address).properties[name] == canonical


@pytest.mark.parametrize("value", ["purple", "", "2", "maybe"])
def test_set_rejects_values_outside_the_allowed_set(value):
    computer, pc = make()
    events = len(pc.state["events"])
    with pytest.raises(NotSupported) as e:
        computer.set("setting:dark_mode", "value", value)
    assert "on" in str(e.value) and "off" in str(e.value)
    assert pc.state["settings"]["dark_mode"] == "off"
    assert len(pc.state["events"]) == events


def test_set_unsettable_property_names_the_way_round():
    computer, pc = make()
    with pytest.raises(NotSupported) as e:
        computer.set("setting:night_light", "value", "on")
    assert "Settings app" in str(e.value)
    with pytest.raises(NotSupported):
        computer.set("window:1", "title", "pwned")
    assert pc.state["windows"][1]["title"] == "Chrome"


def test_set_unknown_property_and_address():
    computer, _ = make()
    with pytest.raises(NotSupported):
        computer.set("setting:dark_mode", "colour", "on")
    with pytest.raises(NotFound):
        computer.set("setting:nope", "value", "on")


def test_set_refused_property_never_reaches_provider():
    computer, pc = make()
    events = list(pc.state["events"])
    with pytest.raises(Refused):
        computer.set("setting:firewall", "value", "off")
    assert pc.state["settings"]["firewall"] == "on"
    assert pc.state["events"] == events
    assert computer.journal.entries() == []


# -- same_value ----------------------------------------------------------------


@pytest.mark.parametrize(
    "a,b",
    [
        ("on", True),
        ("1", True),
        ("on", "1"),
        ("yes", "enabled"),
        ("off", False),
        ("0", "off"),
        ("40", 40),
        (40, 40.0),
        (" 40 ", "40.0"),
        ("Minimized", "minimized"),
        ("C:\\Pictures\\beach.jpg", "C:/Pictures/beach.jpg"),
        (None, None),
    ],
)
def test_same_value_equivalences(a, b):
    assert same_value(a, b)
    assert same_value(b, a)


@pytest.mark.parametrize(
    "a,b",
    [
        ("on", "off"),
        (True, "off"),
        ("1", "0"),
        ("40", "41"),
        ("40", "40.5"),
        ("40", "4"),
        ("C:/a/b.jpg", "C:/a/c.jpg"),
        ("on", ""),
        (None, "off"),
        (None, ""),
        ("", "0"),
        ("normal", "minimized"),
        (0, "on"),
        ("abc", "abd"),
        ("nan", "1"),
    ],
)
def test_same_value_distinguishes(a, b):
    assert not same_value(a, b)
    assert not same_value(b, a)


# -- read-back confirmation ----------------------------------------------------


def test_stop_during_initial_read_prevents_dispatch(monkeypatch):
    stopped = threading.Event()
    computer, pc = make(cancelled=stopped.is_set)
    read = pc.get

    def slow_read(address, name):
        result = read(address, name)
        stopped.set()
        return result

    monkeypatch.setattr(pc, "get", slow_read)
    with pytest.raises(Cancelled):
        computer.set("setting:volume", "value", 40)
    assert pc.state["settings"]["volume"] == 70
    assert not computer.journal.entries()


@pytest.mark.parametrize("missing", ["address", "property", "equals", "all"])
def test_incomplete_wait_rejected_before_any_batch_change(missing):
    computer, pc = make()
    wait = {
        "do": "wait",
        "address": "setting:dark_mode",
        "property": "value",
        "equals": "on",
        "timeout_seconds": 0,
    }
    for key in ("address", "property", "equals"):
        if missing in (key, "all"):
            del wait[key]
    with pytest.raises(NotSupported, match="address, property and equals"):
        computer.batch(
            [
                {
                    "do": "set",
                    "address": "setting:volume",
                    "property": "value",
                    "value": 35,
                },
                wait,
            ]
        )
    assert pc.state["settings"]["volume"] == 70
    assert not computer.journal.entries()


@pytest.mark.parametrize("met", [False, True])
def test_batch_wait_gates_the_next_change(met):
    computer, pc = make()
    result = computer.batch(
        [
            {
                "do": "wait",
                "address": "setting:dark_mode",
                "property": "value",
                "equals": "off" if met else "on",
                "timeout_seconds": 0,
            },
            {
                "do": "set",
                "address": "setting:volume",
                "property": "value",
                "value": 35,
            },
        ]
    )
    assert result["results"][0]["met"] is met
    assert pc.state["settings"]["volume"] == (35 if met else 70)
    if met:
        assert result["completed"] == 2
    else:
        assert result["completed"] == 0 and result["stopped_at"] == 1
        assert "timed out" in result["results"][0]["error"]
        assert "condition was not met" in result["note"]
        assert "did not run" in result["note"]
        assert "retry" not in result["note"]


def test_batch_partial_restore_keeps_evidence_and_stops(monkeypatch):
    computer, pc = make()
    partial = {"confirmed": False, "restored": ["layout"], "not_restored": ["volume"]}
    monkeypatch.setattr(computer, "restore", lambda *a, **kw: partial)
    result = computer.batch(
        [
            {"do": "save", "scope": "all"},
            {"do": "restore", "handle": "$1.handle"},
            {
                "do": "set",
                "address": "setting:volume",
                "property": "value",
                "value": 35,
            },
        ]
    )
    assert pc.state["settings"]["volume"] == 70
    assert result["completed"] == 1 and result["stopped_at"] == 2
    assert result["results"][1]["not_restored"] == ["volume"]
    assert result["results"][1]["confirmed"] is False


def test_batch_does_not_claim_an_unconfirmed_write_never_ran(monkeypatch):
    computer, pc = make(verify=0)
    write = pc.set

    def wrong_value(address, name, value):
        write(address, name, 41)
        return value

    monkeypatch.setattr(pc, "set", wrong_value)
    result = computer.batch(
        [
            {
                "do": "set",
                "address": "setting:volume",
                "property": "value",
                "value": 40,
            },
            {"do": "get", "address": "setting:volume", "property": "value"},
        ]
    )
    assert result["stopped_at"] == 1
    assert pc.state["settings"]["volume"] == 41
    assert "Step 1 failed" in result["note"]
    assert "remaining 1" in result["note"]


def test_set_that_does_not_stick_raises_and_is_journaled_unconfirmed():
    computer, pc = make(verify=0.2)
    pc.sticky.add("setting:dark_mode")
    with pytest.raises(NotConfirmed) as e:
        computer.set("setting:dark_mode", "value", "on")
    assert "Do not report this as done" in str(e.value)
    assert pc.state["settings"]["dark_mode"] == "off"
    entry = computer.journal.entries()[-1]
    assert entry.confirmed is False and entry.address == "setting:dark_mode"
    assert computer.journal.pending() == []


class _SlowApply(FakeProvider):
    """Accepts a set, but the new value only shows after *lag* seconds."""

    def __init__(self, lag, **kw):
        super().__init__(**kw)
        self.lag = lag
        self._pending = None

    def get(self, address, name):
        if self._pending and time.monotonic() >= self._pending[0]:
            self.items["x"]["value"] = self._pending[1]
            self._pending = None
        return super().get(address, name)

    def set(self, address, name, value):
        self.calls.append(("set", address, name, value))
        self._pending = (time.monotonic() + self.lag, value)
        return value


def test_slow_change_confirms_within_the_window():
    provider = _SlowApply(0.3)
    computer, _ = make(providers=[provider], verify=2.0)
    out = computer.set("thing:x", "value", "b")
    assert out["confirmed"] and out["now"] == "b"
    assert computer.journal.entries()[-1].confirmed is True


def test_change_slower_than_the_window_is_not_confirmed():
    provider = _SlowApply(5.0)
    computer, _ = make(providers=[provider], verify=0.2)
    start = time.monotonic()
    with pytest.raises(NotConfirmed):
        computer.set("thing:x", "value", "b")
    assert time.monotonic() - start < 2.0


# -- act -----------------------------------------------------------------------


def test_act_confirms_and_journals():
    computer, pc = make()
    out = computer.act("media:1", "pause")
    assert out["confirmed"] is True and out["playing"] is False
    assert pc.state["media"][1]["playing"] is False
    entry = computer.journal.entries()[-1]
    assert entry.verb == "act" and entry.restorable is False


def test_act_unknown_action_lists_actions():
    computer, _ = make()
    with pytest.raises(NotSupported) as e:
        computer.act("media:1", "explode")
    assert "pause" in str(e.value)


class _Unconfirming(FakeProvider):
    def __init__(self, reply, **kw):
        super().__init__(**kw)
        self.reply = reply

    def act(self, address, action, args):
        return self.reply


@pytest.mark.parametrize(
    "reply", [{"confirmed": False, "detail": "button greyed out"}, None, {}]
)
def test_act_without_confirmation_raises(reply):
    computer, _ = make(providers=[_Unconfirming(reply)])
    with pytest.raises(NotConfirmed):
        computer.act("thing:x", "poke")
    assert computer.journal.entries()[-1].confirmed is False


# -- wait ----------------------------------------------------------------------


def test_wait_met_immediately():
    computer, _ = make()
    out = computer.wait("setting:dark_mode", "value", "off", timeout=5)
    assert out["met"] is True and out["value"] == "off"


def test_wait_met_after_a_change():
    computer, pc = make()
    timer = threading.Timer(0.3, lambda: pc.state["settings"].__setitem__("volume", 10))
    timer.start()
    try:
        out = computer.wait("setting:volume", "value", "10", timeout=5)
    finally:
        timer.cancel()
    assert out["met"] is True and out["waited_s"] >= 0.2


def test_wait_times_out():
    computer, _ = make()
    start = time.monotonic()
    out = computer.wait("setting:volume", "value", "5", timeout=0.3)
    assert out["met"] is False and out["value"] == 70
    assert 0.25 <= time.monotonic() - start < 2.0


def test_wait_negative_timeout_checks_once():
    computer, _ = make()
    start = time.monotonic()
    out = computer.wait("setting:volume", "value", "5", timeout=-10)
    assert out["met"] is False
    assert time.monotonic() - start < 0.5


def test_wait_cancelled():
    flag = threading.Event()
    computer, _ = make(cancelled=flag.is_set)
    threading.Timer(0.3, flag.set).start()
    start = time.monotonic()
    with pytest.raises(Cancelled):
        computer.wait("setting:volume", "value", "5", timeout=30)
    assert time.monotonic() - start < 1.5


def test_wait_unknown_property_errors():
    computer, _ = make()
    with pytest.raises(NotSupported):
        computer.wait("setting:volume", "colour", "5", timeout=0.1)


# -- look ----------------------------------------------------------------------


def _looker(calls):
    def look_fn(image, question):
        calls.append((image, question))
        return "a browser"

    return look_fn


def test_look_needs_apps_level_even_for_a_system_window_provider():
    calls = []
    computer, _ = make(level=Level.SYSTEM, look_fn=_looker(calls))
    with pytest.raises(CapabilityOff):
        computer.look("window:1")
    assert calls == []


def test_look_needs_a_grant_for_the_app():
    calls = []
    computer, _ = make(level=Level.APPS, look_fn=_looker(calls))
    with pytest.raises(AppNotGranted):
        computer.look("window:1")
    assert calls == []


def test_look_with_grant_asks_the_vision_model():
    calls = []
    computer, _ = make(level=Level.APPS, grants=["chrome"], look_fn=_looker(calls))
    out = computer.look("window:1", "what is open?")
    assert out == {"address": "window:1", "answer": "a browser"}
    assert calls and calls[0][0].startswith(b"\xff\xd8")
    assert calls[0][1] == "what is open?"


def test_look_without_vision_model_says_what_to_do():
    computer, _ = make(level=Level.APPS, grants=["chrome"])
    with pytest.raises(NotSupported) as e:
        computer.look("window:1")
    assert "control" in str(e.value)


def test_look_at_something_that_cannot_be_captured():
    calls = []
    computer, _ = make(level=Level.APPS, grants=["settings"], look_fn=_looker(calls))
    computer.act("app:settings", "launch")
    with pytest.raises(NotSupported):
        computer.look("control:settings/dark_mode")
    assert calls == []


def test_look_at_a_setting_is_refused_as_unknown_app():
    computer, _ = make(level=Level.APPS, grants=["chrome"], look_fn=_looker([]))
    with pytest.raises(AppNotGranted):
        computer.look("setting:dark_mode")


def test_wait_zero_timeout_checks_once():
    computer, _ = make()
    done = threading.Event()
    result = {}

    def call():
        result["out"] = computer.wait("setting:volume", "value", "5", timeout=0)
        done.set()

    threading.Thread(target=call, daemon=True).start()
    assert done.wait(2.0), "wait(timeout=0) did not return promptly"
    assert result["out"]["met"] is False


@pytest.mark.parametrize(
    "address",
    [
        "setting：time_zone",  # fullwidth colon
        "setting:time_zоne",  # Cyrillic o
        "settіng:time_zone",  # Ukrainian i
        "setting:time_zone​",  # zero-width space
        "setting:TIME_ZONE",
    ],
)
def test_lookalike_addresses_neither_resolve_nor_spend_an_approval(address):
    computer, pc = make()
    args = {"address": "setting:time_zone", "property": "value", "value": "PST"}
    computer.approve_once("pc_set", args)
    with pytest.raises((NotFound, NotSupported)):
        computer.set(address, "value", "PST")
    assert pc.state["settings"]["time_zone"] == "UTC"
    assert computer.set("setting:time_zone", "value", "PST")["confirmed"] is True


# -- a query with too many words ------------------------------------------------


@pytest.mark.parametrize(
    "query, first",
    [
        ("wallpaper lockscreen", "setting:wallpaper"),
        ("do not disturb weekends schedule", "setting:do_not_disturb"),
        ("night light warm screen", "setting:night_light"),
    ],
)
def test_find_offers_the_closest_when_no_resource_has_every_word(query, first):
    computer, _ = make()
    out = computer.find("setting", query)
    assert out["results"][0]["address"] == first
    assert "every word" in out["note"] and "closest" in out["note"]
    assert out["total"] == len(out["results"])


def test_find_ranks_the_closest_by_words_matched():
    computer, _ = make()
    out = computer.find("setting", "screen timeout brightness")
    assert out["results"][0]["address"] == "setting:screen_timeout"
    out = computer.find("setting", "sound volume mute")
    assert {r["address"] for r in out["results"]} == {"setting:volume", "setting:mute"}


def test_find_closest_is_paged_like_any_other_search():
    computer, _ = make()
    whole = computer.find("setting", "mode light disturb zzz")
    assert whole["total"] == 3
    page = computer.find("setting", "mode light disturb zzz", limit=1, offset=1)
    assert [r["address"] for r in page["results"]] == [whole["results"][1]["address"]]
    assert "more" in page and "closest" in page["note"]


def test_find_with_one_word_or_no_shared_word_still_says_nothing_matches():
    computer, _ = make()
    for query in ("spaceship", "spaceship rocket", "the of spaceship"):
        out = computer.find("setting", query)
        assert out["results"] == [] and out["total"] == 0
        assert "closest" not in out["note"]


def test_find_that_matches_every_word_says_nothing_about_closest():
    computer, _ = make()
    assert "note" not in computer.find("setting", "dark mode")


def test_an_act_without_an_action_says_what_an_act_needs():
    computer, _ = make()
    with pytest.raises(NotSupported) as e:
        computer.act("setting:dark_mode", "")
    assert '"action"' in str(e.value) and "set" in str(e.value)
    out = computer.batch(
        [
            {
                "do": "act",
                "address": "setting:dark_mode",
                "property": "value",
                "value": "on",
            }
        ]
    )
    assert '"action"' in str(out)


# -- a refusal says the one next step, and a miss says what there is -----------


def test_every_not_granted_refusal_ends_with_how_to_ask_for_the_app():
    computer, _ = make(level=Level.APPS, look_fn=_looker([]))
    refusals = []
    for call in (
        lambda: computer.look("window:1"),
        lambda: computer.gate.require_app("slack", acting=True),
        lambda: computer.get("window:1", "title"),
    ):
        with pytest.raises(AppNotGranted) as e:
            call()
        refusals.append(str(e.value))
    computer.gate.grant_app("settings", APPROVAL)
    computer.act("app:settings", "launch")
    computer.gate.deny_app("settings")
    refusals.append(computer.find("control", "dark")["not_granted"])
    for text in refusals:
        assert text.endswith(ASK_FOR_APP), text
        # The app grant is not the on/off level: nothing here sends anyone to Settings.
        assert "Settings" not in text and "/computer-use" not in text


def test_a_refusal_no_grant_would_lift_does_not_send_the_model_to_ask():
    computer, _ = make(level=Level.APPS, grants=["chrome"])
    with pytest.raises(AppNotGranted) as e:
        computer.gate.require_app("chrome", acting=True)  # a browser is view-only
    assert ASK_FOR_APP not in str(e.value)
    assert NOT_FOR_ASKING in str(e.value)


def test_a_level_too_low_names_the_level_and_never_the_app_grant():
    how = "they raise it in GAIA's Settings under Computer use, or `/computer-use`."
    gate = Gate(how_to_raise=how)
    computer = Computer(sim_providers(), gate=gate)
    with pytest.raises(CapabilityOff) as e:
        computer.find("setting", "dark")
    assert "Settings under Computer use" in str(e.value)
    assert "request_app_access" not in str(e.value)


def test_exact_search_miss_does_not_enumerate_unrelated_resources(monkeypatch):
    computer, _ = make()
    original = computer._search
    queries = []

    def track(providers, kind, query):
        queries.append(query)
        return original(providers, kind, query)

    monkeypatch.setattr(computer, "_search", track)
    out = computer.find("setting", "unknown words", closest_matches=False)
    assert queries == ["unknown words"]
    assert out["results"] == []
    assert "unknown words" in out["note"]
    assert "dark mode" not in out["note"]


def test_a_miss_lists_the_names_there_are_to_choose_from():
    computer, _ = make()
    out = computer.find("setting", "zzz")
    assert out["results"] == []
    for name in ("dark mode", "do not disturb", "wallpaper", "volume"):
        assert name in out["note"]
    assert "instead of guessing" in out["note"]


def test_a_miss_lists_no_more_names_than_the_cap():
    items = {f"n{i:03d}": {"value": i} for i in range(NAMES_IN_A_MISS + 12)}
    computer, _ = make(providers=[FakeProvider(items=items)])
    note = computer.find("thing", "zzz")["note"]
    assert "n029" in note and "n030" not in note
    assert "and 12 more" in note


def test_a_miss_never_names_what_an_empty_search_would_not_show():
    computer, _ = make(level=Level.APPS, grants=["settings"])
    computer.act("app:settings", "launch")
    listed = {
        r["name"] for r in computer.find("window", "", limit=MAX_LIMIT)["results"]
    }
    note = computer.find("window", "zzz").get("note", "")
    hidden = [w["title"] for w in computer._providers[0].state["windows"].values()]
    for title in hidden:
        if title not in listed:
            assert title not in note
    out = computer.find("control", "zzz")
    assert "not_granted" not in out and "names here are" in out["note"]


def test_an_ungranted_app_gets_no_list_of_its_controls():
    computer, _ = make(level=Level.APPS)
    out = computer.find("control", "zzz")
    assert "names here are" not in out.get("note", "")


@pytest.mark.parametrize(
    "query, address",
    [
        ("dnd", "setting:do_not_disturb"),
        ("notifications", "setting:do_not_disturb"),
        ("focus", "setting:do_not_disturb"),
        ("background", "setting:wallpaper"),
        ("sound", "setting:volume"),
        ("audio", "setting:volume"),
        ("sound", "setting:mute"),
        ("audio", "setting:mute"),
    ],
)
def test_the_simulated_pc_knows_the_other_words_for_a_setting(query, address):
    computer, _ = make()
    found = {r["address"] for r in computer.find("setting", query)["results"]}
    assert address in found


def test_the_simulated_aliases_are_the_windows_catalogue_s():
    from gaia.computer.providers.sim import SETTING_ALIASES
    from gaia.computer.providers.windows.settings import CATALOGUE

    real = {entry.id: entry.aliases for entry in CATALOGUE}
    for setting, aliases in SETTING_ALIASES.items():
        assert real[setting] == aliases, setting


def test_searches_that_keep_finding_nothing_are_told_to_stop():
    computer, _ = make()
    for _ in range(EMPTY_FINDS_BEFORE_STOP - 1):
        assert STOP_SEARCHING not in computer.find("setting", "zzz")["note"]
    assert STOP_SEARCHING in computer.find("setting", "qqq")["note"]
    assert STOP_SEARCHING in computer.find("setting", "www")["note"]


def test_one_search_that_finds_something_starts_the_count_again():
    computer, _ = make()
    for _ in range(EMPTY_FINDS_BEFORE_STOP - 1):
        computer.find("setting", "zzz")
    assert computer.find("setting", "dark")["results"]
    for _ in range(EMPTY_FINDS_BEFORE_STOP - 1):
        assert STOP_SEARCHING not in computer.find("setting", "zzz")["note"]


def test_the_volume_setting_points_at_mute_on_both_pcs():
    from gaia.computer.errors import MUTE_NOT_VOLUME
    from gaia.computer.providers.windows.settings import CATALOGUE

    pc, _ = make()
    assert pc.find("setting", "volume")["results"][0]["note"] == MUTE_NOT_VOLUME
    volume = next(e for e in CATALOGUE if e.id == "volume")
    assert volume.note_now() == MUTE_NOT_VOLUME
    assert "setting:mute" in MUTE_NOT_VOLUME
