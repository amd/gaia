# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The resource model: everything on the PC is a resource with properties and actions.

A provider answers for one or more kinds of resource. The engine
(:mod:`gaia.computer.engine`) never knows what a wallpaper or a window is; it
only knows resources, so a new capability is a new provider or a new entry,
never a new verb.
"""

from __future__ import annotations

import math
import re
from contextlib import nullcontext
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from gaia.computer.errors import NotSupported

# A click needs a complete, single observation of the native tab strip.
MAX_TAB_ITEMS = 32


def slider_value(text: str, minimum: float, maximum: float) -> float:
    """Validate an absolute slider value without guessing units or clipping."""
    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text.strip()):
        raise NotSupported("Use a numeric slider value without units.")
    value = float(text)
    if (
        not all(map(math.isfinite, (minimum, maximum, value)))
        or not minimum <= value <= maximum
    ):
        raise NotSupported(f"Slider value must be between {minimum} and {maximum}.")
    return value


class Risk(str, Enum):
    """How much a call can cost the user. Ordered from harmless to never."""

    READ = "read"
    REVERSIBLE = "reversible"
    #: The old state cannot be put back automatically (say so, then ask).
    UNRESTORABLE = "unrestorable"
    #: Pay, send, delete for good, restart, sign out, quit with unsaved work.
    CONSEQUENTIAL = "consequential"
    #: Needs the operating system's own administrator prompt.
    ADMIN = "admin"
    REFUSED = "refused"

    @property
    def rank(self) -> int:
        """Position from harmless (0) to never, for picking the worst of several."""
        return list(Risk).index(self)


#: Risks that always need a person's answer, whatever the permission mode.
NEEDS_PERSON = frozenset({Risk.UNRESTORABLE, Risk.CONSEQUENTIAL, Risk.ADMIN})


class Level(str, Enum):
    """How much of computer use the user has turned on."""

    OFF = "off"
    #: Operating-system operations only. No pointer, keys or app windows.
    SYSTEM = "system"
    #: Adds reading and operating the windows of apps the user grants.
    APPS = "apps"

    def allows(self, needed: "Level") -> bool:
        order = (Level.OFF, Level.SYSTEM, Level.APPS)
        return order.index(self) >= order.index(needed)


#: What each level lets GAIA do, in words a person is shown before choosing it.
LEVEL_SUMMARY = {
    Level.SYSTEM: (
        "change this PC's settings (such as dark mode, volume and the wallpaper), "
        "its windows, apps, devices and media, but not see or press anything "
        "inside an app's window"
    ),
    Level.APPS: (
        "change this PC's settings, windows, apps, devices and media, and also "
        "read and press the controls inside the windows of apps you allow, one "
        "app at a time"
    ),
}


@dataclass(frozen=True)
class PropertySpec:
    """One property of a resource."""

    name: str
    settable: bool = False
    #: Allowed values, when the set is small and fixed.
    values: Tuple[Any, ...] = ()
    risk: Risk = Risk.REVERSIBLE
    #: False when the previous value cannot be restored by setting it back.
    restorable: bool = True
    #: True when setting it enters text into an app (blocked in click-only apps).
    typing: bool = False
    description: str = ""


@dataclass(frozen=True)
class ActionSpec:
    """One action a resource can take."""

    name: str
    risk: Risk = Risk.REVERSIBLE
    #: True when it enters text or keystrokes into an app.
    typing: bool = False
    description: str = ""
    #: Provider verifies wheel movement on a scroll pane, never a value field.
    viewport_only: bool = False
    #: Provider verifies a Settings sidebar item and its selection after input.
    navigation_only: bool = False
    #: An app's transient query field, never a setting or document.
    search_only: bool = False


@dataclass
class Resource:
    """A thing on the PC, as the model sees it."""

    address: str
    name: str = ""
    #: Current values, kept short. Long text belongs behind ``get``.
    properties: Dict[str, Any] = field(default_factory=dict)
    settable: List[str] = field(default_factory=list)
    actions: List[str] = field(default_factory=list)
    #: Anything the model must know before acting, e.g. "no API on this OS".
    note: str = ""
    #: Properties that are an app's own content (a window title, a field's
    #: text). Shown only once the user has granted that app.
    content: List[str] = field(default_factory=list)
    #: The only properties shown when the resource belongs to an app GAIA never
    #: touches (a password manager). Empty shows none: unmarked means hidden.
    public: List[str] = field(default_factory=list)

    @property
    def kind(self) -> str:
        return self.address.partition(":")[0]

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"address": self.address}
        if self.name:
            out["name"] = self.name
        if self.properties:
            out["properties"] = self.properties
        if self.settable:
            out["settable"] = self.settable
        if self.actions:
            out["actions"] = self.actions
        if self.note:
            out["note"] = self.note
        return out


def split_address(address: str) -> Tuple[str, str]:
    """``"window:42"`` -> ``("window", "42")``. Raises ``ValueError`` when malformed."""
    kind, sep, key = str(address or "").partition(":")
    if not sep or not kind or not key:
        raise ValueError(f"malformed address {address!r}; expected 'kind:key'")
    return kind, key


class Provider:
    """Answers the verbs for one or more kinds of resource.

    Subclasses override what they support. Every method runs on a tool worker
    thread and may be called concurrently; a provider that wraps a
    thread-bound API (COM, UI Automation) marshals onto its own thread.
    """

    #: Resource kinds this provider answers for, e.g. ``("setting",)``.
    kinds: Tuple[str, ...] = ()
    #: The lowest level at which this provider's resources may be used.
    level: Level = Level.SYSTEM
    #: True when every resource belongs to an app (windows, apps, controls). A
    #: resource whose app cannot be named is then refused, never assumed safe.
    app_bound: bool = False
    #: Set by the engine: ``app -> bool``, whether the user granted that app.
    #: A provider checks it before reading anything out of an app's window.
    visible_to: Optional[Callable[[str], bool]] = None

    def available(self) -> bool:
        """Whether this provider works on this machine, checked once at start."""
        return True

    def find(self, kind: str, query: str) -> List[Resource]:
        """Every resource of *kind* matching *query* (empty matches all)."""
        raise NotSupported(f"{type(self).__name__} does not support find.")

    def describe(self, address: str) -> Resource:
        """The resource at *address*. Raises :class:`NotFound`."""
        raise NotSupported(f"{type(self).__name__} does not support describe.")

    def property_spec(
        self, address: str, name: str  # pylint: disable=unused-argument
    ) -> Optional[PropertySpec]:
        """The spec for a property, or ``None`` when the resource has no such property."""
        return None

    def action_spec(
        self, address: str, name: str  # pylint: disable=unused-argument
    ) -> Optional[ActionSpec]:
        """The spec for an action, or ``None`` when the resource has no such action."""
        return None

    def get(self, address: str, name: str) -> Any:
        """Read one property."""
        raise NotSupported(f"{type(self).__name__} does not support get.")

    def set(self, address: str, name: str, value: Any) -> Any:
        """Change one property. Returns the value a read-back should show.

        Do not verify here; the engine reads back through :meth:`get`.
        """
        raise NotSupported(f"{type(self).__name__} does not support set.")

    def act(self, address: str, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Perform an action. Returns ``{"confirmed": bool, ...}`` with what changed."""
        raise NotSupported(f"{type(self).__name__} does not support act.")

    def bind_target(
        self, address: str, identity: str
    ):  # pylint: disable=unused-argument
        """Keep a dynamic resource bound across read, write and verification."""
        return nullcontext()

    def identity(self, address: str) -> str:  # pylint: disable=unused-argument
        """What the resource at *address* is right now, beyond its address.

        Addresses that get reused (a numbered control) return something stable
        about the thing itself, so an approval for one cannot be spent on
        whatever takes its number later. Empty when the address is enough.
        """
        return ""

    def app_of(self, address: str) -> Optional[str]:  # pylint: disable=unused-argument
        """The app a resource belongs to, for per-app grants. ``None`` when not app-bound."""
        return None

    # -- state capture, for save/restore -------------------------------------

    #: Scopes this provider can capture, e.g. ``("layout",)``.
    scopes: Sequence[str] = ()
    #: The kinds a layout capture covers. Empty means every kind in ``kinds``.
    layout_kinds: Tuple[str, ...] = ()

    def capture(self, scope: str) -> Any:
        """An opaque snapshot of *scope*."""
        raise NotSupported(f"{type(self).__name__} does not support capture.")

    def restore(self, scope: str, state: Any, skip: Any = None) -> Dict[str, Any]:
        """Put *scope* back. Returns ``{"confirmed": bool, ...}``.

        *skip* is ``address -> bool``; a resource it returns True for must be
        left exactly as it is. Report resources by address, never by title.
        """
        raise NotSupported(f"{type(self).__name__} does not support restore.")

    def close(self) -> None:
        """Release anything held (threads, handles)."""
