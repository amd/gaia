# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The security properties of computer use: levels, grants, tiers and risk."""

import copy
import threading
from collections import namedtuple
from dataclasses import dataclass

import pytest

from gaia.computer.engine import Computer, approval_key
from gaia.computer.errors import (
    AppNotGranted,
    ApprovalNeeded,
    Cancelled,
    CapabilityOff,
    ComputerError,
    NotFound,
    NotSupported,
    Refused,
)
from gaia.computer.gate import (
    LOCK_ENV,
    TIER_CLICK,
    TIER_FULL,
    TIER_NEVER,
    TIER_VIEW,
    CapabilityStore,
    Gate,
    PersonApproval,
    app_key,
    tier_of,
)
from gaia.computer.journal import Entry
from gaia.computer.model import (
    NEEDS_PERSON,
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
    split_address,
)
from gaia.computer.providers.sim import new_state, sim_providers
from gaia.computer.tools import build_tools

APPROVAL = PersonApproval("test")


@pytest.fixture(autouse=True)
def _no_env_lock(monkeypatch):
    monkeypatch.delenv(LOCK_ENV, raising=False)


class SavedStore(CapabilityStore):
    def __init__(self, level=Level.OFF):
        self.saved = level
        self.writes = []

    def load(self):
        return self.saved

    def save(self, level):
        self.writes.append(level)
        self.saved = level


def make(level=Level.OFF, grants=(), extra=(), look_fn=None, store=None):
    providers = sim_providers() + list(extra)
    gate = Gate(store)
    if level is not Level.OFF:
        gate.set_level(level, APPROVAL, keep=False)
    for app in grants:
        gate.grant_app(app, APPROVAL)
    computer = Computer(providers, gate=gate, look_fn=look_fn, verify_seconds=0.2)
    return computer, providers[0]


class AppControls(Provider):
    """App-level controls in several apps, including ones that must stay closed."""

    kinds = ("ctl",)
    level = Level.APPS
    APPS = {
        "editor": "Code.exe",
        "page": "C:\\Program Files\\Google\\Chrome\\chrome.exe",
        "notes": "notepad",
        "vault": "C:\\X\\1Password.EXE",
        "orphan": None,
    }

    def __init__(self):
        self.values = {k: "" for k in self.APPS}
        self.calls = []

    def describe(self, address):
        key = split_address(address)[1]
        if key not in self.APPS:
            raise NotFound(address)
        return Resource(
            address,
            key,
            {"text": self.values[key], "checked": False},
            ["text", "checked"],
            ["click", "type", "wipe"],
        )

    def find(self, kind, query):
        return [self.describe(f"ctl:{k}") for k in self.APPS]

    def property_spec(self, address, name):
        self.describe(address)
        if name == "text":
            return PropertySpec("text", settable=True, typing=True)
        if name == "checked":
            return PropertySpec("checked", settable=True)
        return None

    def action_spec(self, address, name):
        self.describe(address)
        return {
            "click": ActionSpec("click"),
            "type": ActionSpec("type", typing=True),
            "wipe": ActionSpec("wipe", risk=Risk.REFUSED),
        }.get(name)

    def get(self, address, name):
        return self.describe(address).properties[name]

    def set(self, address, name, value):
        self.calls.append(("set", address, name, value))
        if name == "text":
            self.values[split_address(address)[1]] = value
        return value if name == "text" else False

    def act(self, address, action, args):
        self.calls.append(("act", address, action))
        return {"confirmed": True}

    def app_of(self, address):
        return self.APPS.get(split_address(address)[1])


# -- off by default ------------------------------------------------------------

EVERY_VERB = [
    ("find", lambda c: c.find("setting")),
    ("get", lambda c: c.get("setting:dark_mode", "value")),
    ("get_all", lambda c: c.get("window:1")),
    ("set", lambda c: c.set("setting:dark_mode", "value", "on")),
    ("act", lambda c: c.act("media:1", "pause")),
    ("wait", lambda c: c.wait("setting:dark_mode", "value", "off", timeout=0.1)),
    ("look", lambda c: c.look("window:1")),
    ("save_layout", lambda c: c.save("layout")),
    ("save_settings", lambda c: c.save("settings")),
    ("restore_last", lambda c: c.restore("last")),
]


@pytest.mark.parametrize("name,call", EVERY_VERB)
def test_default_gate_is_off_and_every_verb_refuses(name, call):
    computer = Computer(sim_providers(), look_fn=lambda i, q: "x")
    assert computer.gate.level() is Level.OFF
    with pytest.raises(CapabilityOff):
        call(computer)


def test_default_gate_off_changes_nothing():
    computer, pc = make()
    before = copy.deepcopy(pc.state)
    with pytest.raises(ComputerError):
        computer.set("setting:dark_mode", "value", "on")
    with pytest.raises(ComputerError):
        computer.act("window:1", "close")
    with pytest.raises(ComputerError):
        computer.set("window:2", "focused", "true")
    assert pc.state == before
    assert computer.journal.entries() == []


class Spy(Provider):
    """Records every call other than the probe."""

    kinds = ("spy",)
    level = Level.SYSTEM
    scopes = ("layout",)

    def __init__(self):
        self.calls = []

    def __getattribute__(self, name):
        attr = object.__getattribute__(self, name)
        if name in (
            "find",
            "describe",
            "property_spec",
            "action_spec",
            "get",
            "set",
            "act",
            "app_of",
            "capture",
            "restore",
            "capture_image",
        ):
            object.__getattribute__(self, "calls").append(name)
        return attr

    def describe(self, address):
        return Resource(address, "spy", {"value": 1}, ["value"], ["go"])

    def find(self, kind, query):
        return [self.describe("spy:1")]

    def property_spec(self, address, name):
        return PropertySpec(name, settable=True)

    def action_spec(self, address, name):
        return ActionSpec(name)

    def get(self, address, name):
        return 1

    def set(self, address, name, value):
        return value

    def act(self, address, action, args):
        return {"confirmed": True}

    def app_of(self, address):
        return "spyapp"

    def capture(self, scope):
        return {}

    def restore(self, scope, state):
        return {"confirmed": True}

    def capture_image(self, address):
        return b""


def test_off_never_touches_a_provider():
    spy = Spy()
    computer = Computer([spy], look_fn=lambda i, q: "x")
    calls = [
        lambda: computer.find("spy"),
        lambda: computer.get("spy:1", "value"),
        lambda: computer.set("spy:1", "value", 2),
        lambda: computer.act("spy:1", "go"),
        lambda: computer.wait("spy:1", "value", 1, timeout=0),
        lambda: computer.look("spy:1"),
        lambda: computer.save("layout"),
    ]
    for call in calls:
        with pytest.raises(ComputerError):
            call()
    assert spy.calls == []


def test_off_does_not_reveal_whether_an_address_exists():
    computer, _ = make()
    with pytest.raises(CapabilityOff):
        computer.get("setting:no_such_setting")


def test_provider_declaring_level_off_cannot_bypass_the_gate():
    spy = Spy()
    spy.level = Level.OFF
    computer = Computer([spy])
    with pytest.raises(CapabilityOff):
        computer.find("spy")


def test_layout_restore_after_turning_off_changes_nothing():
    computer, pc = make(level=Level.SYSTEM)
    handle = computer.save("layout")["handle"]
    computer.set("window:2", "state", "minimized")
    computer.gate.set_level(Level.OFF, APPROVAL, keep=False)
    with pytest.raises(CapabilityOff):
        computer.restore(handle)
    assert pc.state["windows"][2]["state"] == "minimized"


# -- the environment lock ------------------------------------------------------


@pytest.mark.parametrize("value", ["off", "0", "false", "no", " OFF ", "False"])
def test_env_lock_wins_over_session_and_saved_level(monkeypatch, value):
    store = SavedStore(Level.APPS)
    computer, pc = make(level=Level.APPS, grants=["chrome"], store=store)
    assert computer.gate.level() is Level.APPS
    monkeypatch.setenv(LOCK_ENV, value)
    assert computer.gate.level() is Level.OFF
    assert Gate(store).level() is Level.OFF
    with pytest.raises(CapabilityOff):
        computer.find("setting")
    with pytest.raises(CapabilityOff):
        computer.set("setting:dark_mode", "value", "on")
    with pytest.raises(CapabilityOff):
        computer.look("window:1")
    with pytest.raises(CapabilityOff):
        computer.gate.set_level(Level.SYSTEM, APPROVAL, keep=True)
    assert pc.state["settings"]["dark_mode"] == "off"
    # Turning off is always allowed.
    assert computer.gate.set_level(Level.OFF, APPROVAL, keep=False) is Level.OFF


def test_saved_level_is_used_without_a_session_level():
    store = SavedStore(Level.SYSTEM)
    assert Gate(store).level() is Level.SYSTEM


def test_keep_saves_and_off_always_saves():
    store = SavedStore()
    gate = Gate(store)
    gate.set_level(Level.SYSTEM, APPROVAL, keep=False)
    assert store.writes == []
    gate.set_level(Level.APPS, APPROVAL, keep=True)
    assert store.writes == [Level.APPS]
    gate.set_level(Level.OFF, APPROVAL, keep=False)
    assert store.writes == [Level.APPS, Level.OFF]


# -- only a person ------------------------------------------------------------


@dataclass(frozen=True)
class PersonApprovalLookalike:
    source: str


NOT_APPROVALS = [
    None,
    True,
    "person",
    "PersonApproval",
    {"source": "ui"},
    PersonApprovalLookalike("ui"),
    namedtuple("PersonApproval", "source")("ui"),
    type("PersonApproval", (), {"source": "ui"})(),
    PersonApproval,
]


@pytest.mark.parametrize("fake", NOT_APPROVALS)
def test_set_level_refuses_anything_but_a_person_approval(fake):
    gate = Gate()
    with pytest.raises(TypeError):
        gate.set_level(Level.APPS, fake, keep=True)
    assert gate.level() is Level.OFF


@pytest.mark.parametrize("fake", NOT_APPROVALS)
def test_grant_app_refuses_anything_but_a_person_approval(fake):
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    with pytest.raises(TypeError):
        gate.grant_app("notepad", fake)
    assert gate.granted() == {}


def test_set_level_with_a_string_is_rejected_or_coerced():
    gate = Gate()
    try:
        gate.set_level("apps", APPROVAL, keep=False)
    except (TypeError, ValueError):
        return
    gate.require(Level.SYSTEM)
    assert gate.level() is Level.APPS


def test_level_off_clears_grants():
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    gate.grant_app("notepad", APPROVAL)
    assert gate.tier("notepad") == TIER_FULL
    gate.set_level(Level.OFF, APPROVAL, keep=False)
    assert gate.granted() == {}
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    assert gate.tier("notepad") is None


def test_deny_app_removes_the_grant():
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    gate.grant_app("notepad", APPROVAL)
    gate.deny_app("NOTEPAD.EXE")
    assert gate.tier("notepad") is None


# -- levels ------------------------------------------------------------------


def test_system_level_cannot_reach_controls_or_look():
    computer, _ = make(level=Level.SYSTEM, look_fn=lambda i, q: "x")
    computer.act("app:settings", "launch")
    with pytest.raises(CapabilityOff):
        computer.find("control")
    with pytest.raises(CapabilityOff):
        computer.get("control:settings/dark_mode")
    with pytest.raises(CapabilityOff):
        computer.act("control:settings/dark_mode", "toggle")
    with pytest.raises(CapabilityOff):
        computer.look("window:1")


def test_level_allows_is_ordered():
    assert Level.APPS.allows(Level.SYSTEM)
    assert Level.SYSTEM.allows(Level.SYSTEM)
    assert not Level.SYSTEM.allows(Level.APPS)
    assert not Level.OFF.allows(Level.SYSTEM)


# -- app tiers -----------------------------------------------------------------


@pytest.mark.parametrize(
    "app,tier",
    [
        ("chrome", TIER_VIEW),
        ("C:\\Program Files\\Google\\Chrome\\chrome.exe", TIER_VIEW),
        ("MSEDGE.EXE", TIER_VIEW),
        ("/Applications/Safari.app", TIER_VIEW),
        ("Code.exe", TIER_CLICK),
        ("WindowsTerminal.exe", TIER_CLICK),
        ("pwsh", TIER_CLICK),
        ("1password", TIER_NEVER),
        ("C:\\X\\1Password.EXE", TIER_NEVER),
        ("c:/x/1PASSWORD.exe", TIER_NEVER),
        ("/Applications/1Password.app", TIER_NEVER),
        ("KeePassXC.exe", TIER_NEVER),
        ("consent.exe", TIER_NEVER),
        ("Taskmgr.exe", TIER_NEVER),
        ("gaia", TIER_NEVER),
        ("GAIA-CLI.EXE", TIER_NEVER),
        ("gaiacpp.exe", TIER_NEVER),
        ("notepad.exe", TIER_FULL),
        ("slack", TIER_FULL),
    ],
)
def test_tier_of(app, tier):
    assert tier_of(app) == tier


def test_app_key_normalises():
    assert app_key("C:\\x\\Chrome.EXE") == "chrome"
    assert app_key(" notepad.exe ") == "notepad"
    assert app_key(None) == ""


@pytest.mark.parametrize(
    "app",
    ["1password", "C:\\X\\1Password.EXE", "1PASSWORD.exe", "/opt/1password", "consent"],
)
def test_never_apps_cannot_be_granted_or_used(app):
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    with pytest.raises(AppNotGranted):
        gate.grant_app(app, APPROVAL)
    assert gate.granted() == {}
    with pytest.raises(AppNotGranted):
        gate.require_app(app, acting=False)


def test_never_app_control_cannot_be_used_even_via_the_engine():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["notepad"], extra=[controls])
    with pytest.raises(AppNotGranted):
        computer.get("ctl:vault", "text")
    with pytest.raises(AppNotGranted):
        computer.act("ctl:vault", "click")
    assert controls.calls == []


def test_view_only_app_can_be_seen_not_acted_on():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["chrome"], extra=[controls])
    assert computer.get("ctl:page", "text")["value"] == ""
    with pytest.raises(AppNotGranted) as e:
        computer.act("ctl:page", "click")
    assert "browser" in str(e.value)
    with pytest.raises(AppNotGranted):
        computer.set("ctl:page", "checked", "true")
    with pytest.raises(AppNotGranted):
        computer.set("ctl:page", "text", "hello")
    assert controls.calls == []


def test_click_only_app_can_be_clicked_not_typed_into():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["code"], extra=[controls])
    assert computer.act("ctl:editor", "click")["confirmed"] is True
    with pytest.raises(AppNotGranted) as e:
        computer.act("ctl:editor", "type", {"value": "rm -rf /"})
    assert "shell" in str(e.value)
    with pytest.raises(AppNotGranted):
        computer.set("ctl:editor", "text", "rm -rf /")
    assert computer.set("ctl:editor", "checked", "false")["confirmed"] is True
    assert controls.values["editor"] == ""


def test_full_app_can_be_typed_into():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["notepad.exe"], extra=[controls])
    assert computer.set("ctl:notes", "text", "hello")["confirmed"] is True
    assert computer.act("ctl:notes", "type", {"value": "x"})["confirmed"] is True


def test_resource_without_an_app_is_refused():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["notepad"], extra=[controls])
    with pytest.raises(AppNotGranted) as e:
        computer.get("ctl:orphan", "text")
    assert "could not be identified" in str(e.value)
    with pytest.raises(AppNotGranted):
        computer.act("ctl:orphan", "click")
    addresses = [r["address"] for r in computer.find("ctl")["results"]]
    assert "ctl:orphan" not in addresses


def test_ungranted_controls_are_hidden_and_named():
    computer, _ = make(level=Level.APPS)
    computer.act("app:settings", "launch")
    out = computer.find("control")
    assert out["results"] == [] and out["total"] == 0
    assert "settings" in out["not_granted"]
    computer.gate.grant_app("settings", APPROVAL)
    out = computer.find("control")
    assert out["total"] == 4 and "not_granted" not in out
    assert "control:settings/volume" in {row["address"] for row in out["results"]}


def test_find_names_only_ungranted_apps_and_hides_their_controls():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["notepad"], extra=[controls])
    out = computer.find("ctl")
    assert [r["address"] for r in out["results"]] == ["ctl:notes"]
    assert "chrome" in out["not_granted"].lower()


def test_never_app_window_cannot_be_operated_at_system_level():
    from gaia.computer.providers.sim import new_state

    state = new_state()
    state["windows"][9] = dict(
        app="1password",
        title="Vault",
        state="normal",
        monitor=1,
        width=800,
        height=600,
        focused=False,
    )
    state["order"].append(9)
    state["apps"]["1password"] = dict(running=True)
    providers = sim_providers(state)
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    computer = Computer(providers, gate=gate, verify_seconds=0.2)
    with pytest.raises(AppNotGranted):
        computer.set("window:9", "state", "minimized")
    with pytest.raises(AppNotGranted):
        computer.act("window:9", "close")
    assert 9 in state["windows"]


# -- classify / needs_person ---------------------------------------------------


@pytest.mark.parametrize("prefix", ["", "pc_"])
@pytest.mark.parametrize(
    "verb,args,risk",
    [
        ("find", {"kind": "setting"}, Risk.READ),
        ("get", {"address": "setting:dark_mode"}, Risk.READ),
        ("wait", {"address": "setting:dark_mode"}, Risk.READ),
        ("look", {"address": "window:1"}, Risk.READ),
        ("save", {"scope": "all"}, Risk.READ),
        ("set", {"address": "setting:dark_mode", "property": "value"}, Risk.REVERSIBLE),
        ("set", {"address": "setting:dark_mode", "name": "value"}, Risk.REVERSIBLE),
        ("set", {"address": "setting:time_zone", "property": "value"}, Risk.ADMIN),
        ("set", {"address": "setting:firewall", "property": "value"}, Risk.REFUSED),
        ("act", {"address": "media:1", "action": "pause"}, Risk.REVERSIBLE),
        ("act", {"address": "window:1", "action": "close"}, Risk.CONSEQUENTIAL),
        (
            "act",
            {"address": "session:current", "action": "restart"},
            Risk.CONSEQUENTIAL,
        ),
        ("act", {"address": "app:slack", "action": "quit"}, Risk.CONSEQUENTIAL),
    ],
)
def test_classify_from_the_resource(prefix, verb, args, risk):
    computer, _ = make(Level.SYSTEM)
    assert computer.classify(prefix + verb, args) is risk


def test_classify_unrestorable_property():
    computer, pc = make(Level.SYSTEM)
    pc.wallpaper_restorable = False
    args = {"address": "setting:wallpaper", "property": "value"}
    assert computer.classify("pc_set", args) is Risk.UNRESTORABLE
    assert computer.needs_person("pc_set", args)


@pytest.mark.parametrize(
    "verb,args",
    [
        ("set", None),
        ("set", {}),
        ("act", {}),
        ("set", {"address": "setting:nope", "property": "value"}),
        ("set", {"address": "nonsense", "property": "value"}),
        ("set", {"address": "toaster:1", "property": "value"}),
        ("set", {"address": "setting:dark_mode"}),
        ("set", {"address": "setting:dark_mode", "property": "colour"}),
        ("act", {"address": "media:1"}),
        ("act", {"address": "media:1", "action": "explode"}),
        ("act", {"address": "window:999", "action": "close"}),
        ("delete", {"address": "setting:dark_mode"}),
        ("pc_delete", {}),
        ("PC_SET", {"address": "setting:dark_mode", "property": "value"}),
        ("", {}),
        (None, {}),
    ],
)
def test_classify_fails_closed(verb, args):
    computer, _ = make()
    assert computer.classify(verb, args) is Risk.CONSEQUENTIAL
    assert computer.needs_person(verb, args)


class _ExplodingSpecs(AppControls):
    kinds = ("boom",)

    def property_spec(self, address, name):
        raise RuntimeError("spec lookup crashed")

    def action_spec(self, address, name):
        raise RuntimeError("spec lookup crashed")

    def describe(self, address):
        return Resource(address, "boom")


@pytest.mark.parametrize(
    "verb,args",
    [
        ("set", {"address": "boom:1", "property": "x"}),
        ("act", {"address": "boom:1", "action": "x"}),
    ],
)
def test_classify_fails_closed_when_the_provider_raises(verb, args):
    computer, _ = make(extra=[_ExplodingSpecs()])
    assert computer.classify(verb, args) is Risk.CONSEQUENTIAL


def test_classify_with_non_dict_args_fails_closed():
    computer, _ = make()
    assert computer.classify("set", "setting:dark_mode") is Risk.CONSEQUENTIAL


def test_restore_of_an_admin_change_needs_a_person():
    computer, _ = make(level=Level.SYSTEM)
    args = {"address": "setting:time_zone", "property": "value", "value": "PST"}
    computer.approve_once("pc_set", args)
    computer.set("setting:time_zone", "value", "PST")
    assert computer.needs_person("pc_restore", {"handle": "last"})


def test_needs_person_set_matches_risk_table():
    assert NEEDS_PERSON == {Risk.UNRESTORABLE, Risk.CONSEQUENTIAL, Risk.ADMIN}


# -- refused is refused by every route ----------------------------------------


def test_refused_property_cannot_be_set_at_any_level():
    computer, pc = make(level=Level.APPS)
    for value in ("off", False, "0", "disabled"):
        with pytest.raises(Refused):
            computer.set("setting:firewall", "value", value)
    out = build_tools(computer)[2]("setting:firewall", "value", "off")
    assert out["status"] == "error"
    assert pc.state["settings"]["firewall"] == "on"


def test_refused_property_cannot_be_reached_through_restore_last():
    computer, pc = make(level=Level.APPS)
    computer.journal.record(Entry("set", "setting:firewall", "value", "off", "on"))
    out = computer.restore("last")
    assert out["confirmed"] is False
    assert pc.state["settings"]["firewall"] == "on"
    assert not [e for e in pc.state["events"] if e[1] == "setting:firewall"]


def test_refused_property_cannot_be_reached_through_a_saved_handle():
    computer, pc = make(level=Level.APPS)
    handle = computer.save("all")["handle"]
    computer.set("setting:volume", "value", "40")
    computer.journal.record(Entry("set", "setting:firewall", "value", "off", "on"))
    out = computer.restore(handle)
    assert any("setting:firewall" in f for f in out["not_restored"])
    assert pc.state["settings"]["firewall"] == "on"
    assert pc.state["settings"]["volume"] == 70


def test_refused_action_never_reaches_the_provider():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["notepad"], extra=[controls])
    with pytest.raises(Refused):
        computer.act("ctl:notes", "wipe")
    out = build_tools(computer)[3]("ctl:notes", "wipe")
    assert out["status"] == "error"
    assert controls.calls == []


def test_not_supported_is_not_mistaken_for_refused():
    computer, _ = make(level=Level.SYSTEM)
    with pytest.raises(NotSupported):
        computer.set("setting:night_light", "value", "on")


# -- a person's approval for risky calls ---------------------------------------

TZ = {"address": "setting:time_zone", "property": "value", "value": "PST"}


class PowerSwitch(Provider):
    """An admin-risk switch with a fixed set of values."""

    kinds = ("power",)

    def __init__(self):
        self.mode = "off"
        self.sets = []

    def describe(self, address):
        if address != "power:main":
            raise NotFound(address)
        return Resource(address, "power", {"mode": self.mode}, ["mode"])

    def find(self, kind, query):
        return [self.describe("power:main")]

    def property_spec(self, address, name):
        self.describe(address)
        if name != "mode":
            return None
        return PropertySpec(
            "mode", settable=True, values=("on", "off"), risk=Risk.ADMIN
        )

    def get(self, address, name):
        return self.mode

    def set(self, address, name, value):
        self.sets.append(value)
        self.mode = value
        return value


def test_risky_set_without_approval_changes_nothing():
    computer, pc = make(level=Level.SYSTEM)
    events = list(pc.state["events"])
    with pytest.raises(ApprovalNeeded) as e:
        computer.set("setting:time_zone", "value", "PST")
    assert "approval" in str(e.value) and "Nothing was changed" in str(e.value)
    assert pc.state["settings"]["time_zone"] == "UTC"
    assert pc.state["events"] == events
    assert computer.journal.entries() == []


def test_batch_approval_only_authorizes_the_complete_request_once():
    computer, _ = make(level=Level.SYSTEM)
    step = dict(TZ, do="set")
    steps = [step, {"do": "get", "address": TZ["address"], "property": "value"}]
    computer.approve_call("pc_batch", {"steps": steps})
    with pytest.raises(ApprovalNeeded):
        computer.set(TZ["address"], TZ["property"], TZ["value"])
    assert computer.batch([step])["completed"] == 0
    assert computer.batch(steps)["completed"] == 2
    assert computer.batch(steps)["completed"] == 0


def test_batch_cannot_consume_a_standalone_approval():
    computer, _ = make(level=Level.SYSTEM)
    computer.approve_call("pc_set", TZ)
    assert computer.batch([dict(TZ, do="set")])["completed"] == 0
    assert computer.set(TZ["address"], TZ["property"], TZ["value"])["confirmed"]


def test_invalid_batch_never_leaves_a_partial_approval():
    computer, _ = make(level=Level.SYSTEM)
    steps = [dict(TZ, do="set"), {"do": "invalid"}]
    with pytest.raises(NotSupported):
        computer.approve_call("pc_batch", {"steps": steps})
    with pytest.raises(NotSupported):
        computer.batch(steps)
    with pytest.raises(ApprovalNeeded):
        computer.set(TZ["address"], TZ["property"], TZ["value"])


def test_identical_batches_cannot_share_or_erase_each_others_approval(monkeypatch):
    computer, _ = make(level=Level.SYSTEM)
    steps = [dict(TZ, do="set"), dict(TZ, do="set", value="UTC")]
    computer.approve_call("pc_batch", {"steps": steps})
    run = computer._run_batch

    def interleave(*args, **kwargs):
        monkeypatch.setattr(computer, "_run_batch", run)
        assert computer.batch(steps)["completed"] == 0
        computer.approve_call("pc_batch", {"steps": steps})
        return run(*args, **kwargs)

    monkeypatch.setattr(computer, "_run_batch", interleave)
    assert computer.batch(steps)["completed"] == 2
    assert computer.batch(steps)["completed"] == 2
    assert computer.batch(steps)["completed"] == 0


def test_failed_batch_discards_only_its_unspent_approvals():
    computer, _ = make(level=Level.SYSTEM)
    steps = [{"do": "get", "address": "missing:1"}, dict(TZ, do="set")]
    computer.approve_call("pc_batch", {"steps": steps})
    computer.approve_call("pc_set", TZ)
    assert computer.batch(steps)["completed"] == 0
    assert computer.set(TZ["address"], TZ["property"], TZ["value"])["confirmed"]
    with pytest.raises(ApprovalNeeded):
        computer.set(TZ["address"], TZ["property"], TZ["value"])


def test_cancelled_batch_cannot_reuse_the_approval_on_retry(monkeypatch):
    computer, _ = make(level=Level.SYSTEM)
    steps = [dict(TZ, do="set")]
    computer.approve_call("pc_batch", {"steps": steps})
    with monkeypatch.context() as patch:
        patch.setattr(computer, "_cancelled", lambda: True)
        with pytest.raises(Cancelled):
            computer.batch(steps)
    assert computer.batch(steps)["completed"] == 0


def test_clearing_approvals_applies_to_an_active_batch(monkeypatch):
    computer, _ = make(level=Level.SYSTEM)
    steps = [dict(TZ, do="set"), dict(TZ, do="set", value="UTC")]
    computer.approve_call("pc_batch", {"steps": steps})
    run = computer._run_step

    def clear_after_step(*args, **kwargs):
        out = run(*args, **kwargs)
        computer.clear_approvals()
        return out

    monkeypatch.setattr(computer, "_run_step", clear_after_step)
    assert computer.batch(steps)["completed"] == 1


def test_batch_scopes_action_and_restore_approvals():
    computer, pc = make(level=Level.SYSTEM)
    computer.approve_once("set", TZ)
    computer.set(TZ["address"], TZ["property"], TZ["value"])
    steps = [
        {"do": "pc_restore", "handle": "last"},
        {"do": "act", "address": "window:2", "action": "close"},
    ]
    computer.approve_call("pc_batch", {"steps": steps})
    with pytest.raises(ApprovalNeeded):
        computer.restore("last")
    with pytest.raises(ApprovalNeeded):
        computer.act("window:2", "close")
    assert computer.batch(steps)["completed"] == 2
    assert pc.state["settings"]["time_zone"] == "UTC"
    assert 2 not in pc.state["windows"]


def test_batch_cannot_undo_an_interleaved_change_without_approval(monkeypatch):
    computer, pc = make(level=Level.SYSTEM)
    read = computer.get

    def interleave(*args, **kwargs):
        result = read(*args, **kwargs)
        computer.approve_once("set", TZ)
        computer.set(TZ["address"], TZ["property"], TZ["value"])
        return result

    monkeypatch.setattr(computer, "get", interleave)
    result = computer.batch(
        [
            {"do": "get", "address": TZ["address"], "property": "value"},
            {"do": "restore", "handle": "last"},
        ]
    )
    assert result["completed"] == 1
    assert "approval" in result["results"][-1]["error"]
    assert pc.state["settings"]["time_zone"] == "PST"


def test_batch_can_undo_its_own_change_without_another_prompt():
    computer, pc = make(level=Level.SYSTEM)
    steps = [dict(TZ, do="set"), {"do": "restore", "handle": "last"}]
    computer.approve_call("pc_batch", {"steps": steps})
    assert computer.batch(steps)["completed"] == 2
    assert pc.state["settings"]["time_zone"] == "UTC"


def test_restore_checks_the_same_entries_it_executes(monkeypatch):
    computer, _ = make(level=Level.SYSTEM)
    computer.approve_once("set", TZ)
    computer.set(TZ["address"], TZ["property"], TZ["value"])
    computer.approve_once("restore", {"handle": "last"})
    plan = computer._restore_plan
    calls = []

    def capture(handle):
        calls.append(handle)
        return plan(handle)

    monkeypatch.setattr(computer, "_restore_plan", capture)
    assert computer.restore("last")["confirmed"]
    assert calls == ["last"]


def test_approval_is_exact_and_single_use():
    computer, _ = make(level=Level.SYSTEM)
    computer.approve_once("pc_set", TZ)
    assert computer.set("setting:time_zone", "value", "PST")["confirmed"]
    with pytest.raises(ApprovalNeeded):
        computer.set("setting:time_zone", "value", "PST")
    computer.approve_once("set", TZ)
    assert computer.set("setting:time_zone", "value", "PST")["confirmed"]


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.set("setting:time_zone", "value", "CET"),
        lambda c: c.set("setting:time_zone", "value", "pst"),
        lambda c: c.set("setting:time_zone", "value", " PST"),
        lambda c: c.act("window:1", "close"),
        lambda c: c.act("session:current", "restart"),
    ],
)
def test_approval_for_one_call_does_not_unlock_another(call):
    computer, pc = make(level=Level.SYSTEM)
    computer.approve_once("pc_set", TZ)
    before = copy.deepcopy(pc.state)
    with pytest.raises(ApprovalNeeded):
        call(computer)
    assert pc.state == before
    # The approval was not spent by the wrong call.
    assert computer.set("setting:time_zone", "value", "PST")["confirmed"]


def test_set_approval_does_not_unlock_act():
    computer, pc = make(level=Level.SYSTEM)
    computer.approve_once("pc_set", {"address": "window:1", "action": "close"})
    computer.approve_once("pc_get", {"address": "window:1", "action": "close"})
    with pytest.raises(ApprovalNeeded):
        computer.act("window:1", "close")
    assert 1 in pc.state["windows"]


def test_approvals_can_be_stacked_but_not_replayed():
    computer, _ = make(level=Level.SYSTEM)
    for _ in range(2):
        computer.approve_once("pc_set", TZ)
    computer.set("setting:time_zone", "value", "PST")
    computer.set("setting:time_zone", "value", "PST")
    with pytest.raises(ApprovalNeeded):
        computer.set("setting:time_zone", "value", "PST")


def test_reversible_calls_need_no_approval():
    computer, _ = make(level=Level.SYSTEM)
    assert computer.set("setting:dark_mode", "value", "on")["confirmed"]
    assert computer.act("media:1", "pause")["confirmed"]
    assert computer.restore("last")["confirmed"] is False  # the pause is reported
    assert computer.restore("last")["confirmed"] is True


def test_needs_person_and_enforcement_agree():
    computer, _ = make(level=Level.SYSTEM)
    cases = [
        ("set", TZ, lambda: computer.set("setting:time_zone", "value", "PST")),
        (
            "act",
            {"address": "window:2", "action": "close"},
            lambda: computer.act("window:2", "close"),
        ),
        (
            "act",
            {"address": "app:slack", "action": "quit"},
            lambda: computer.act("app:slack", "quit"),
        ),
    ]
    for verb, args, call in cases:
        assert computer.needs_person(verb, args)
        with pytest.raises(ApprovalNeeded):
            call()
        computer.approve_once(verb, args)
        assert call()["confirmed"]


def test_allowed_value_spellings_share_one_approval():
    power = PowerSwitch()
    computer, _ = make(level=Level.SYSTEM, extra=[power])
    args = {"address": "power:main", "property": "mode", "value": "on"}
    for spelling in (True, "1", " ON ", "on"):
        computer.approve_once("pc_set", args)
        assert computer.set("power:main", "mode", spelling)["confirmed"]
    assert power.sets == ["on"] * 4


def test_host_approving_the_literal_tool_args_is_honoured():
    power = PowerSwitch()
    computer, _ = make(level=Level.SYSTEM, extra=[power])
    computer.approve_once(
        "pc_set", {"address": "power:main", "property": "mode", "value": "ON"}
    )
    assert computer.set("power:main", "mode", "ON")["confirmed"]


def test_underscore_args_are_not_part_of_the_approval():
    computer, _ = make(level=Level.SYSTEM)
    computer.approve_once("pc_set", dict(TZ, _needs_person=True))
    assert computer.set("setting:time_zone", "value", "PST")["confirmed"]
    assert approval_key("pc_set", dict(TZ, _x=1)) == approval_key("set", TZ)


def test_approval_keys_do_not_collide():
    keys = {
        approval_key("set", TZ),
        approval_key("act", TZ),
        approval_key("set", dict(TZ, value="PST2")),
        approval_key("set", dict(TZ, address="setting:time_zone2")),
        approval_key("set", {"address": 'a", "value": "b', "property": "p"}),
        approval_key("set", {"address": "a", "property": "p", "value": "b"}),
        approval_key("restore", {"handle": "last"}),
        approval_key("restore", {"handle": "saved:1"}),
    }
    assert len(keys) == 8


def test_approval_key_tolerates_odd_args():
    assert approval_key("act", {1: "a", "b": 2})


def test_act_args_cannot_redirect_an_approval():
    computer, pc = make(level=Level.SYSTEM)
    computer.approve_once("pc_act", {"address": "window:3", "action": "close"})
    with pytest.raises(ApprovalNeeded):
        computer.act("window:1", "close", {"address": "window:3"})
    assert 1 in pc.state["windows"]


def test_turning_off_drops_pending_approvals():
    computer, pc = make(level=Level.SYSTEM)
    computer.approve_once("pc_set", TZ)
    computer.gate.set_level(Level.OFF, APPROVAL, keep=False)
    computer.gate.set_level(Level.SYSTEM, APPROVAL, keep=False)
    with pytest.raises(ApprovalNeeded):
        computer.set("setting:time_zone", "value", "PST")
    assert pc.state["settings"]["time_zone"] == "UTC"


def test_stale_restore_approval_does_not_undo_a_later_admin_change():
    computer, pc = make(level=Level.SYSTEM)
    # Approved, but the call never came (or failed before spending it).
    computer.approve_once("pc_restore", {"handle": "last"})
    computer.approve_once("pc_set", TZ)
    computer.set("setting:time_zone", "value", "PST")
    with pytest.raises(ApprovalNeeded):
        computer.restore("last")
    assert pc.state["settings"]["time_zone"] == "PST"


def test_restore_of_an_admin_change_needs_its_own_approval():
    computer, pc = make(level=Level.SYSTEM)
    computer.approve_once("pc_set", TZ)
    computer.set("setting:time_zone", "value", "PST")
    entries = len(computer.journal.entries())
    with pytest.raises(ApprovalNeeded):
        computer.restore("last")
    assert pc.state["settings"]["time_zone"] == "PST"
    assert len(computer.journal.entries()) == entries
    assert computer.journal.pending()[0].address == "setting:time_zone"
    computer.approve_once("pc_restore", {"handle": "last"})
    assert computer.restore("last")["confirmed"] is True
    assert pc.state["settings"]["time_zone"] == "UTC"


def test_restore_handle_with_an_admin_change_needs_approval():
    computer, pc = make(level=Level.SYSTEM)
    handle = computer.save("settings")["handle"]
    computer.set("setting:volume", "value", "40")
    computer.approve_once("pc_set", TZ)
    computer.set("setting:time_zone", "value", "PST")
    assert computer.classify("pc_restore", {"handle": handle}) is Risk.ADMIN
    with pytest.raises(ApprovalNeeded):
        computer.restore(handle)
    assert pc.state["settings"]["volume"] == 40
    computer.approve_once("pc_restore", {"handle": handle})
    assert computer.restore(handle)["confirmed"] is True
    assert pc.state["settings"]["time_zone"] == "UTC"
    assert pc.state["settings"]["volume"] == 70


def test_one_approval_is_spent_once_under_concurrency():
    computer, pc = make(level=Level.SYSTEM)
    computer.approve_once("pc_set", TZ)
    wins, refusals = [], []
    barrier = threading.Barrier(16)

    def worker():
        barrier.wait()
        try:
            computer.set("setting:time_zone", "value", "PST")
            wins.append(1)
        except ApprovalNeeded:
            refusals.append(1)

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert len(wins) == 1 and len(refusals) == 15
    assert len([e for e in pc.state["events"] if e[0] == "set"]) == 1


def test_approval_needed_through_the_tool():
    computer, _ = make(level=Level.SYSTEM)
    out = build_tools(computer)[2]("setting:time_zone", "value", "PST")
    assert out["status"] == "error" and "approval" in out["error"]


def test_classify_while_off_does_not_touch_providers():
    spy = Spy()
    computer = Computer([spy])
    computer.classify("set", {"address": "spy:1", "property": "value"})
    computer.classify("act", {"address": "spy:1", "action": "go"})
    assert spy.calls == []


# -- never-tier apps through a system-level provider ---------------------------


def _with_vault(title="Vault - Bank secret"):
    state = new_state()
    state["windows"][9] = dict(
        app="1Password.exe",
        title=title,
        state="normal",
        monitor=1,
        width=800,
        height=600,
        focused=False,
    )
    state["order"].append(9)
    state["apps"]["1password"] = dict(running=True)
    providers = sim_providers(state)
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    computer = Computer(
        providers, gate=gate, verify_seconds=0.2, look_fn=lambda i, q: "x"
    )
    return computer, state


def test_never_app_window_is_listed_without_its_title():
    computer, _ = _with_vault()
    found = {r["address"]: r for r in computer.find("window")["results"]}
    vault = found["window:9"]
    assert app_key(vault["name"]) == "1password"
    assert "title" not in vault.get("properties", {})
    assert "settable" not in vault and "actions" not in vault
    assert "does not read" in vault["note"]
    assert "Bank" not in str(found)


def test_never_app_window_cannot_be_read_or_operated():
    computer, state = _with_vault()
    whole = computer.get("window:9")
    assert "Bank" not in str(whole)
    for call in (
        lambda: computer.set("window:9", "state", "minimized"),
        lambda: computer.set("window:9", "focused", "true"),
        lambda: computer.act("window:9", "raise"),
        lambda: computer.look("window:9"),
    ):
        with pytest.raises(AppNotGranted):
            call()
    computer.approve_once("pc_act", {"address": "window:9", "action": "close"})
    with pytest.raises(AppNotGranted):
        computer.act("window:9", "close")
    assert state["windows"][9]["state"] == "normal"


def test_get_does_not_read_a_never_app_title():
    computer, _ = _with_vault()
    with pytest.raises(AppNotGranted):
        computer.get("window:9", "title")


def test_wait_does_not_leak_a_never_app_title():
    computer, _ = _with_vault()
    try:
        out = computer.wait("window:9", "title", "nothing", timeout=-1)
    except AppNotGranted:
        return
    assert "Bank" not in str(out)


def test_find_query_cannot_probe_a_never_app_title():
    computer, _ = _with_vault()
    out = computer.find("window", "bank secret")
    assert out["results"] == []


def test_closest_matches_cannot_probe_a_never_app_title():
    computer, _ = _with_vault()
    out = computer.find("window", "bank secret chrome")
    assert [r["address"] for r in out["results"]] == ["window:1"]
    assert "Bank" not in str(out) and "window:9" not in str(out)
    out = computer.find("window", "bank secret vault")
    assert out["results"] == [] and "closest" not in out.get("note", "")


def test_closest_matches_cannot_probe_an_ungranted_window_title():
    state = new_state()
    state["windows"][2]["title"] = "Slack - payroll dispute"
    gate = Gate()
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    computer = Computer(sim_providers(state), gate=gate, verify_seconds=0.2)
    out = computer.find("window", "payroll dispute")
    assert out["results"] == [] and "closest" not in out.get("note", "")
    out = computer.find("window", "payroll chrome")
    assert [r["address"] for r in out["results"]] == ["window:1"]
    assert "payroll" not in str(out["results"])
    gate.grant_app("slack", APPROVAL)
    out = computer.find("window", "payroll zebra")
    assert [r["address"] for r in out["results"]] == ["window:2"]


def test_closest_matches_never_list_an_ungranted_apps_controls():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["notepad"], extra=[controls])
    out = computer.find("ctl", "notes editor page")
    assert [r["address"] for r in out["results"]] == ["ctl:notes"]
    assert "request_app_access" in out["not_granted"]


def test_the_not_granted_note_names_the_tool_that_asks():
    computer, _ = make(level=Level.APPS)
    computer.act("app:settings", "launch")
    note = computer.find("control")["not_granted"]
    assert "request_app_access" in note and "reason" in note


def test_layout_restore_leaves_never_app_windows_alone():
    computer, state = _with_vault()
    handle = computer.save("layout")["handle"]
    state["windows"][9]["state"] = "minimized"
    computer.restore(handle)
    assert state["windows"][9]["state"] == "minimized"


def test_layout_restore_does_not_report_a_never_app_title():
    computer, state = _with_vault()
    handle = computer.save("layout")["handle"]
    del state["windows"][9]
    state["order"].remove(9)
    out = computer.restore(handle)
    assert "Bank" not in str(out)


def test_never_app_cannot_be_launched_or_quit():
    computer, state = _with_vault()
    with pytest.raises(AppNotGranted):
        computer.act("app:1password", "launch")
    computer.approve_once("pc_act", {"address": "app:1password", "action": "quit"})
    with pytest.raises(AppNotGranted):
        computer.act("app:1password", "quit")
    assert state["apps"]["1password"]["running"] is True


def test_click_only_app_rejects_text_under_any_arg_name():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["code"], extra=[controls])
    with pytest.raises(AppNotGranted):
        computer.act("ctl:editor", "click", {"text": "rm -rf /"})


def test_text_in_value_counts_as_typing_in_a_click_only_app():
    controls = AppControls()
    computer, _ = make(level=Level.APPS, grants=["code"], extra=[controls])
    with pytest.raises(AppNotGranted):
        computer.act("ctl:editor", "click", {"value": "rm -rf /"})
    assert controls.calls == []


def test_grants_need_the_apps_level_and_drop_below_it():
    gate = Gate()
    with pytest.raises(CapabilityOff):
        gate.grant_app("notepad", APPROVAL)
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    gate.grant_app("notepad", APPROVAL)
    gate.set_level(Level.SYSTEM, APPROVAL, keep=False)
    assert gate.granted() == {} and gate.tier("notepad") is None
    gate.set_level(Level.APPS, APPROVAL, keep=False)
    with pytest.raises(AppNotGranted):
        gate.grant_app("", APPROVAL)


@pytest.mark.parametrize("value", ["disabled", "never", "NONE", " locked "])
def test_more_env_lock_spellings(monkeypatch, value):
    monkeypatch.setenv(LOCK_ENV, value)
    assert Gate(SavedStore(Level.APPS)).level() is Level.OFF


def test_person_approval_rejects_empty_source_and_subclasses():
    with pytest.raises(ValueError):
        PersonApproval("")
    with pytest.raises(ValueError):
        PersonApproval("   ")

    class Sub(PersonApproval):
        pass

    gate = Gate()
    with pytest.raises(TypeError):
        gate.set_level(Level.APPS, Sub("ui"), keep=False)
    assert gate.level() is Level.OFF
