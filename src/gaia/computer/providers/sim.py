# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A simulated PC.

Tests and evals drive the real engine, gate, journal and tools against this
instead of someone's desktop. It is deliberately awkward in the ways real PCs
are: one setting has no API and must be changed through an app's controls, one
cannot be restored, one needs administrator rights, and one change can be made
to silently not stick.
"""

from __future__ import annotations

import copy
import functools
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.computer.errors import MUTE_NOT_VOLUME, NotFound, NotSupported
from gaia.computer.model import (
    ActionSpec,
    Level,
    PropertySpec,
    Provider,
    Resource,
    Risk,
    slider_value,
    split_address,
)

WINDOW_STATES = ("normal", "minimized", "maximized")


def new_state() -> Dict[str, Any]:
    """A fresh simulated PC."""
    return {
        "windows": {
            1: dict(
                app="chrome",
                title="Chrome",
                state="normal",
                monitor=1,
                width=1400,
                height=900,
                focused=True,
            ),
            2: dict(
                app="slack",
                title="Slack",
                state="normal",
                monitor=1,
                width=1000,
                height=800,
                focused=False,
            ),
            3: dict(
                app="discord",
                title="Discord",
                state="normal",
                monitor=1,
                width=1300,
                height=700,
                focused=False,
            ),
            4: dict(
                app="vscode",
                title="VS Code",
                state="maximized",
                monitor=2,
                width=1920,
                height=1080,
                focused=False,
            ),
            5: dict(
                app="spotify",
                title="Spotify",
                state="minimized",
                monitor=1,
                width=900,
                height=600,
                focused=False,
            ),
        },
        "order": [1, 2, 3, 4, 5],
        "settings": dict(
            wallpaper="C:/Pictures/beach.jpg",
            dark_mode="off",
            mute="off",
            volume=70,
            night_light="off",
            do_not_disturb="off",
            screen_timeout=20,
            time_zone="UTC",
            firewall="on",
        ),
        "displays": {
            1: dict(name="Built-in", brightness=80, resolution="2560x1440"),
            2: dict(name="External", brightness=60, resolution="1920x1080"),
        },
        "media": {1: dict(app="spotify", title="Song", playing=True)},
        "devices": {
            "speakers": dict(type="audio output", default=True, connected=True),
            "headphones": dict(type="audio output", default=False, connected=True),
            "usb_drive": dict(type="storage", connected=True, ejected=False),
        },
        "apps": {
            a: dict(running=a in ("chrome", "slack", "discord", "vscode", "spotify"))
            for a in (
                "chrome",
                "slack",
                "discord",
                "vscode",
                "spotify",
                "settings",
                "notepad",
            )
        },
        "session": dict(locked=False),
        "next_window": 6,
        "events": [],
    }


#: Settings with no API; they exist only as switches in the Settings app.
NO_API = ("night_light", "do_not_disturb")

_SETTING_SPECS = {
    "wallpaper": PropertySpec("value", settable=True),
    "dark_mode": PropertySpec("value", settable=True, values=("on", "off")),
    "mute": PropertySpec("value", settable=True, values=("on", "off")),
    "volume": PropertySpec("value", settable=True),
    "screen_timeout": PropertySpec("value", settable=True),
    "time_zone": PropertySpec("value", settable=True, risk=Risk.ADMIN),
    "firewall": PropertySpec(
        "value",
        settable=True,
        risk=Risk.REFUSED,
        description="Security features stay with the user.",
    ),
}


def _num(key: Any) -> Optional[int]:
    """An ASCII integer key, or None. ``str.isdigit`` also accepts '²' and '١'."""
    text = str(key)
    return int(text) if text.isascii() and text.isdecimal() else None


def _locked(method):
    """Run a provider method under the PC's lock, as one OS would serialise it."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:  # pylint: disable=protected-access
            return method(self, *args, **kwargs)

    return wrapper


def _changes(method):
    """A locked method that changes the PC: the state file follows it."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:  # pylint: disable=protected-access
            try:
                return method(self, *args, **kwargs)
            finally:
                self.write_state_file()

    return wrapper


#: Tables keyed by a number, which JSON can only write as text.
_NUMBERED = ("windows", "displays", "media")


def load_state(path: Path) -> Dict[str, Any]:
    """The simulated PC saved at *path*, laid over a fresh one."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(
            f"The simulated PC's state file {path} could not be read: {e}. "
            "Fix or delete it."
        ) from e
    if not isinstance(saved, dict):
        raise ValueError(
            f"The simulated PC's state file {path} must hold a JSON object."
        )
    state = new_state()
    state.update(saved)
    for table in _NUMBERED:
        state[table] = {int(k): v for k, v in state[table].items()}
    state["order"] = [int(n) for n in state["order"]]
    return state


#: Other words for a setting, as the Windows catalogue has them
#: (tests/unit/computer keeps the two in step).
SETTING_ALIASES: Dict[str, Tuple[str, ...]] = {
    "wallpaper": (
        "wallpaper",
        "background picture",
        "desktop picture",
        "desktop image",
    ),
    "volume": ("sound level", "speaker volume", "loudness", "audio"),
    "mute": ("sound", "silence", "speaker mute", "audio"),
    "do_not_disturb": (
        "notifications",
        "focus",
        "quiet hours",
        "dnd",
        "silence notifications",
    ),
}


def _match(query: str, *texts: Any) -> bool:
    if not query:
        return True
    hay = " ".join(str(t) for t in texts).lower().replace("_", " ")
    return all(word in hay for word in query.lower().replace("_", " ").split())


class SimPC(Provider):
    """System-level resources of the simulated PC."""

    kinds = ("setting", "window", "display", "media", "device", "app", "session")
    level = Level.SYSTEM
    scopes = ("layout",)
    layout_kinds = ("window",)

    def __init__(
        self,
        state: Optional[Dict[str, Any]] = None,
        state_file: Optional[Path] = None,
    ) -> None:
        self.state = state if state is not None else new_state()
        #: Rewritten after every change, so a test can read what really changed.
        self.state_file = state_file
        #: Addresses whose next ``set`` is accepted but does not take effect.
        self.sticky: set = set()
        #: When False, the wallpaper cannot be put back (as with a rotating one).
        self.wallpaper_restorable = True
        self._lock = threading.RLock()

    def write_state_file(self) -> None:
        """Write the state to the state file, whole or not at all."""
        if self.state_file is None:
            return
        with self._lock:
            text = json.dumps(self.state, indent=1, default=str)
        partial = self.state_file.with_name(self.state_file.name + ".part")
        partial.write_text(text, encoding="utf-8")
        os.replace(partial, self.state_file)

    # -- describe ------------------------------------------------------------

    def _resource(self, kind: str, key: Any) -> Resource:
        s = self.state
        address = f"{kind}:{key}"
        if kind == "setting":
            if key not in s["settings"]:
                raise NotFound(address)
            r = Resource(address, key.replace("_", " "), {"value": s["settings"][key]})
            if key in NO_API:
                r.note = (
                    "This PC has no API for this setting. Change it with the switch in "
                    "the Settings app: launch app:settings, then pc_find kind 'control'."
                )
            elif key != "firewall":
                r.settable = ["value"]
            if key == "volume":
                r.note = MUTE_NOT_VOLUME
            return r
        if kind == "window":
            w = s["windows"].get(_num(key))
            if w is None:
                raise NotFound(address)
            props = dict(w, order=s["order"].index(int(key)) + 1)
            return Resource(
                address,
                w["title"],
                props,
                ["state", "monitor", "focused"],
                ["close", "raise"],
                content=["title"],
                public=[
                    "app",
                    "state",
                    "monitor",
                    "width",
                    "height",
                    "order",
                    "focused",
                ],
            )
        if kind == "display":
            d = s["displays"].get(_num(key))
            if d is None:
                raise NotFound(address)
            return Resource(address, d["name"], dict(d), ["brightness"])
        if kind == "media":
            m = s["media"].get(_num(key))
            if m is None:
                raise NotFound(address)
            return Resource(address, m["title"], dict(m), [], ["play", "pause", "next"])
        if kind == "device":
            d = s["devices"].get(key)
            if d is None:
                raise NotFound(address)
            audio = d["type"] == "audio output"
            return Resource(
                address,
                key.replace("_", " "),
                dict(d),
                ["default"] if audio else [],
                [] if audio else ["eject"],
            )
        if kind == "app":
            a = s["apps"].get(key)
            if a is None:
                raise NotFound(address)
            return Resource(address, key, dict(a), [], ["launch", "quit"])
        if kind == "session" and key == "current":
            return Resource(
                address, "this session", dict(s["session"]), [], ["lock", "restart"]
            )
        raise NotFound(address)

    @_locked
    def describe(self, address: str) -> Resource:
        kind, key = split_address(address)
        return self._resource(kind, key)

    @_locked
    def find(self, kind: str, query: str) -> List[Resource]:
        s = self.state
        keys = {
            "setting": list(s["settings"]),
            "window": list(s["order"]),
            "display": list(s["displays"]),
            "media": list(s["media"]),
            "device": list(s["devices"]),
            "app": list(s["apps"]),
            "session": ["current"],
        }[kind]
        out = []
        for key in keys:
            r = self._resource(kind, key)
            state = "running" if kind == "app" and r.properties.get("running") else ""
            aliases = SETTING_ALIASES.get(key, ()) if kind == "setting" else ()
            if _match(query, r.name, key, state, *aliases, *r.properties.values()):
                out.append(r)
        return out

    # -- specs ---------------------------------------------------------------

    @_locked
    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        kind, key = split_address(address)
        r = self._resource(kind, key)
        if kind == "setting":
            if name != "value":
                return None
            if key in NO_API:
                return PropertySpec("value", settable=False)
            spec = _SETTING_SPECS[key]
            if key == "wallpaper" and not self.wallpaper_restorable:
                return PropertySpec("value", settable=True, restorable=False)
            return spec
        if name not in r.properties:
            return None
        if kind == "window" and name == "state":
            return PropertySpec("state", settable=True, values=WINDOW_STATES)
        return PropertySpec(name, settable=name in r.settable)

    @_locked
    def action_spec(self, address: str, name: str) -> Optional[ActionSpec]:
        kind, key = split_address(address)
        if name not in self._resource(kind, key).actions:
            return None
        risky = (kind, name) in {
            ("app", "quit"),
            ("window", "close"),
            ("session", "restart"),
        }
        return ActionSpec(name, Risk.CONSEQUENTIAL if risky else Risk.REVERSIBLE)

    # -- verbs ---------------------------------------------------------------

    @_locked
    def get(self, address: str, name: str) -> Any:
        r = self.describe(address)
        if name not in r.properties:
            raise NotSupported(f"{address} has no property {name!r}.")
        return r.properties[name]

    @_changes
    def set(self, address: str, name: str, value: Any) -> Any:
        kind, key = split_address(address)
        s = self.state
        s["events"].append(("set", address, name, value))
        if address in self.sticky:
            self.sticky.discard(address)
            return value
        if kind == "setting":
            if key in ("volume", "screen_timeout"):
                value = int(float(value))
            if key == "wallpaper":
                s["events"].append(
                    (
                        "desktop_clear",
                        all(
                            w["state"] == "minimized"
                            for w in s["windows"].values()
                            if w["monitor"] == 1
                        ),
                    )
                )
            s["settings"][key] = value
        elif kind == "window":
            w = s["windows"][int(key)]
            if name == "monitor":
                value = int(float(value))
                if value not in s["displays"]:
                    raise NotSupported(f"There is no monitor {value}.")
            if name == "focused":
                value = str(value).lower() in ("true", "on", "1", "yes")
                if value:
                    for other in s["windows"].values():
                        other["focused"] = False
                    s["order"].remove(int(key))
                    s["order"].insert(0, int(key))
            w[name] = value
        elif kind == "display":
            value = max(0, min(100, int(float(value))))
            s["displays"][int(key)]["brightness"] = value
        elif kind == "device":
            value = str(value).lower() in ("true", "on", "1", "yes")
            if value:
                for d in s["devices"].values():
                    if d["type"] == "audio output":
                        d["default"] = False
            s["devices"][key]["default"] = value
        return value

    @_changes
    def act(self, address: str, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        kind, key = split_address(address)
        s = self.state
        s["events"].append(("act", address, action))
        if kind == "media":
            if action in ("play", "pause"):
                s["media"][int(key)]["playing"] = action == "play"
            return {"confirmed": True, "playing": s["media"][int(key)]["playing"]}
        if kind == "app" and action == "launch":
            s["apps"][key]["running"] = True
            if not any(w["app"] == key for w in s["windows"].values()):
                n = s["next_window"]
                s["next_window"] += 1
                s["windows"][n] = dict(
                    app=key,
                    title=key.title(),
                    state="normal",
                    monitor=1,
                    width=1100,
                    height=800,
                    focused=False,
                )
                s["order"].insert(0, n)
            return {"confirmed": True, "running": True}
        if kind == "app" and action == "quit":
            s["apps"][key]["running"] = False
            for n in [n for n, w in s["windows"].items() if w["app"] == key]:
                del s["windows"][n]
                s["order"].remove(n)
            return {"confirmed": True, "running": False}
        if kind == "window" and action == "close":
            n = int(key)
            s["apps"][s["windows"][n]["app"]]["running"] = False
            del s["windows"][n]
            s["order"].remove(n)
            return {"confirmed": True}
        if kind == "window" and action == "raise":
            self.set(address, "focused", True)
            return {"confirmed": True}
        if kind == "device" and action == "eject":
            s["devices"][key].update(ejected=True, connected=False)
            return {"confirmed": True}
        if kind == "session":
            s["session"]["locked"] = action == "lock"
            return {"confirmed": True}
        raise NotSupported(f"{address} cannot {action}.")

    @_locked
    def app_of(self, address: str) -> Optional[str]:
        kind, key = split_address(address)
        if kind == "app":
            return key if key in self.state["apps"] else None
        window = self.state["windows"].get(_num(key)) if kind == "window" else None
        return window["app"] if window else None

    def capture_image(self, address: str) -> bytes:
        self.describe(address)
        return b"\xff\xd8sim-jpeg"

    # -- layout --------------------------------------------------------------

    @_locked
    def capture(self, scope: str) -> Any:
        return copy.deepcopy((self.state["windows"], self.state["order"]))

    @_changes
    def restore(self, scope: str, state: Any, skip: Any = None) -> Dict[str, Any]:
        windows, order = state
        skipped = []
        for n, saved in windows.items():
            live = self.state["windows"].get(n)
            if live is None:
                skipped.append(f"window:{n}: closed since the layout was saved")
                continue
            if skip is not None and skip(f"window:{n}"):
                continue
            live.update(
                state=saved["state"], monitor=saved["monitor"], focused=saved["focused"]
            )
        if any(w["focused"] for n, w in windows.items() if n in self.state["windows"]):
            for n, live in self.state["windows"].items():
                if n not in windows:
                    live["focused"] = False
        current = self.state["order"]
        self.state["order"] = [n for n in order if n in current] + [
            n for n in current if n not in order
        ]
        return {"confirmed": True, "skipped": skipped}


class SimControls(Provider):
    """The switches inside the simulated Settings app. Needs the 'apps' level."""

    kinds = ("control",)
    level = Level.APPS

    def __init__(self, pc: SimPC) -> None:
        self.pc = pc

    def _open(self) -> bool:
        return any(w["app"] == "settings" for w in self.pc.state["windows"].values())

    def _names(self) -> List[str]:
        return list(NO_API) + ["dark_mode", "volume"] if self._open() else []

    def app_of(self, address: str) -> Optional[str]:
        return "settings"

    def describe(self, address: str) -> Resource:
        _, key = split_address(address)
        name = key.split("/")[-1]
        if name not in self._names():
            raise NotFound(address, "Open the app first, then pc_find kind 'control'.")
        return Resource(
            address,
            name.replace("_", " ").title(),
            {
                "role": "slider" if name == "volume" else "switch",
                **({"minimum": 0, "maximum": 100} if name == "volume" else {}),
                "value": self.pc.state["settings"][name],
                "window": "Settings",
            },
            [],
            ["type"] if name == "volume" else ["toggle"],
        )

    def find(self, kind: str, query: str) -> List[Resource]:
        return [
            r
            for r in (self.describe(f"control:settings/{n}") for n in self._names())
            if _match(query, r.name, r.address)
        ]

    def property_spec(self, address: str, name: str) -> Optional[PropertySpec]:
        return PropertySpec(name) if name in self.describe(address).properties else None

    def action_spec(self, address: str, name: str) -> Optional[ActionSpec]:
        if name not in self.describe(address).actions:
            return None
        return ActionSpec(name, typing=name == "type")

    def get(self, address: str, name: str) -> Any:
        return self.describe(address).properties[name]

    def act(self, address: str, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        name = split_address(address)[1].split("/")[-1]
        settings = self.pc.state["settings"]
        if name == "volume":
            number = slider_value(str(args.get("value", "")), 0, 100)
            if not number.is_integer():
                raise NotSupported("Volume needs a whole number.")
            settings[name] = int(number)
        else:
            settings[name] = "off" if settings[name] == "on" else "on"
        self.pc.state["events"].append(("act", address, action))
        self.pc.write_state_file()
        return {"confirmed": True, "now": settings[name]}


def sim_providers(
    state: Optional[Dict[str, Any]] = None, state_file: Optional[str] = None
) -> List[Provider]:
    """The providers of one simulated PC, in the order the engine should try them.

    With *state_file*, the PC starts from that JSON file when it exists and
    rewrites it after every change.
    """
    path = Path(state_file) if state_file else None
    if path is not None and state is None and path.exists():
        state = load_state(path)
    pc = SimPC(state, path)
    pc.write_state_file()
    return [pc, SimControls(pc)]
