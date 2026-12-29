# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Who may do what: the capability level, per-app grants, and app tiers.

Computer use is off until a person turns it on. Nothing in this module lets
the agent raise its own level or grant itself an app: those methods take a
:class:`PersonApproval`, which only the UI and the interactive CLI construct
after a real person has answered a prompt.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Dict, Optional

from gaia.computer.errors import AppNotGranted, CapabilityOff
from gaia.computer.model import Level
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Forces computer use off for everyone on this machine, whatever is saved.
LOCK_ENV = "GAIA_COMPUTER_USE"

#: What a grant allows, by kind of app.
TIER_FULL = "full"
#: Full control, but every action is approved by a person (system settings).
TIER_CONFIRM = "confirm"
TIER_CLICK = "click"
TIER_VIEW = "view"
TIER_NEVER = "never"

#: Apps GAIA's own tools drive better and more safely, and apps where a click
#: can run a file or a command (the file manager and its Run box).
_VIEW_ONLY = frozenset(
    {
        "chrome",
        "msedge",
        "firefox",
        "brave",
        "opera",
        "vivaldi",
        "arc",
        "safari",
        "iexplore",
        "explorer",
        "nautilus",
        "dolphin",
        "finder",
    }
)
# Keep editor windows distinct from shells and remote sessions for
# structured observations. Their input tier is still click-only.
_EDITORS = frozenset(
    {
        "code",
        "code - insiders",
        "vscodium",
        "cursor",
        "devenv",
        "idea64",
        "pycharm64",
        "webstorm64",
        "clion64",
        "rider64",
        "sublime_text",
        "notepad++",
    }
)

#: Apps where typing is running commands, or reaches another computer.
_CLICK_ONLY = (
    frozenset(
        {
            "windowsterminal",
            "wt",
            "cmd",
            "powershell",
            "pwsh",
            "powershell_ise",
            "conhost",
            "openconsole",
            "bash",
            "wsl",
            "mintty",
            "putty",
            "wezterm-gui",
            "gnome-terminal",
            "konsole",
            "iterm2",
            "terminal",
            "alacritty",
            "kitty",
            "mstsc",
            "msrdc",
            "anydesk",
            "teamviewer",
            "vmconnect",
            "vmware",
            "virtualboxvm",
        }
    )
    | _EDITORS
)
#: Apps that change how the PC behaves: changes beyond scrolling need a person.
_CONFIRM = frozenset(
    {"systemsettings", "control", "gnome-control-center", "systempreferences"}
)
#: Current and legacy GAIA hosts. Quitting one could end the active request.
GAIA_APPS = frozenset(
    {"gaia", "gaia-agent", "gaia-ui", "gaia-tui", "gaia-cli", "gaiacpp"}
)

#: Never granted: credentials, money, security prompts, things that type for
#: you, hosts that carry many unrelated windows, and GAIA itself.
_NEVER = frozenset(
    {
        "1password",
        "bitwarden",
        "keepass",
        "keepassxc",
        "lastpass",
        "dashlane",
        "protonpass",
        "nordpass",
        "enpass",
        "keeper",
        "keychain access",
        "credentialuibroker",
        "consent",
        "lockapp",
        "logonui",
        "securityhealthui",
        "sechealthui",
        "securityhealthservice",
        *GAIA_APPS,
        "taskmgr",
        "regedit",
        "mmc",
        "rundll32",
        "dllhost",
        "osk",
        "tabtip",
        "textinputhost",
        "quicken",
        "robinhood",
        "coinbase",
        "binance",
        "metatrader",
        "thinkorswim",
        "exodus",
        "ledger live",
        "electrum",
    }
)
#: A name containing one of these is treated as a credential or money app.
_NEVER_WORDS = (
    "password",
    "passwd",
    "vault",
    "wallet",
    "keychain",
    "authenticator",
    "keepass",
    "1password",
    "bitwarden",
    "lastpass",
)


def app_key(name: str) -> str:
    """Normalise an executable or app name: ``"C:\\x\\Chrome.EXE"`` -> ``"chrome"``."""
    base = os.path.basename(str(name or "").replace("\\", "/")).strip().lower()
    for suffix in (".exe", ".app", ".desktop"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    return base


def tier_of(app: str) -> str:
    """The most a grant for *app* can allow. The strictest matching tier wins."""
    key = app_key(app)
    if key in _NEVER or any(word in key for word in _NEVER_WORDS):
        return TIER_NEVER
    if key in _VIEW_ONLY:
        return TIER_VIEW
    if key in _CLICK_ONLY:
        return TIER_CLICK
    if key in _CONFIRM:
        return TIER_CONFIRM
    return TIER_FULL


def visual_table_source(app: str) -> bool:
    """Whether a separately granted app may expose a structured image table."""
    tier = tier_of(app)
    return tier == TIER_FULL or (tier == TIER_CLICK and app_key(app) in _EDITORS)


@dataclass(frozen=True)
class PersonApproval:
    """Proof that a person, not the model, answered a prompt.

    Constructed only by code that has just received a real person's answer
    (the UI's permission endpoint, the TUI prompt, the interactive CLI). Tool
    code never builds one.
    """

    source: str

    def __post_init__(self) -> None:
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("PersonApproval needs the name of the prompt it came from")


def _is_approval(value: object) -> bool:
    # Exact type: a subclass or lookalike object is not proof of anything.
    return type(value) is PersonApproval  # pylint: disable=unidiomatic-typecheck


class CapabilityStore:
    """Where the saved level lives. The default keeps it in memory only."""

    def load(self) -> Level:
        return Level.OFF

    def read_saved(self) -> Level:
        """Return the persisted level or raise when its value is unknown."""
        return self.load()

    def save(self, level: Level) -> None:
        """Persist *level*. The in-memory store keeps nothing."""


class Gate:
    """The capability level and this session's app grants. Thread-safe."""

    def __init__(
        self, store: Optional[CapabilityStore] = None, how_to_raise: str = ""
    ) -> None:
        self._store = store or CapabilityStore()
        #: What a refusal tells the model to do, where the host has no tool to ask.
        self._how_to_raise = how_to_raise
        self._lock = threading.Lock()
        self._session_level: Optional[Level] = None
        self._grants: Dict[str, str] = {}
        self._epoch = 0

    # -- level ---------------------------------------------------------------

    @staticmethod
    def locked_off() -> bool:
        """True when an administrator has forced computer use off."""
        value = os.environ.get(LOCK_ENV, "").strip().lower()
        return value in (
            "off",
            "0",
            "false",
            "no",
            "disabled",
            "never",
            "none",
            "locked",
        )

    def level(self) -> Level:
        """The level in force right now."""
        if self.locked_off():
            return Level.OFF
        with self._lock:
            if self._session_level is not None:
                return self._session_level
        return Level(self._store.load())

    def set_level(self, level: Level, approval: PersonApproval, *, keep: bool) -> Level:
        """Change the level. *keep* saves it; otherwise it lasts for this session."""
        if not _is_approval(approval):
            raise TypeError("set_level needs a PersonApproval from a real prompt")
        level = Level(
            level
        )  # rejects anything that is not a level before changing state
        if level is not Level.OFF and self.locked_off():
            raise CapabilityOff(level.value, "off")
        with self._lock:
            self._session_level = level
            self._epoch += 1
            if level is not Level.APPS:
                self._grants.clear()
        if keep or level is Level.OFF:
            self._store.save(level)
        logger.info(
            "Computer use set to %s (%s, keep=%s)", level.value, approval.source, keep
        )
        return level

    @property
    def epoch(self) -> int:
        """Changes every time the level is set; approvals do not outlive it."""
        with self._lock:
            return self._epoch

    def require(self, needed: Level) -> None:
        """Raise :class:`CapabilityOff` unless the level in force covers *needed*.

        Off refuses everything, whatever a provider claims to need.
        """
        current = self.level()
        if current is Level.OFF or not current.allows(Level(needed)):
            shown = needed if needed is not Level.OFF else Level.SYSTEM
            raise CapabilityOff(Level(shown).value, current.value, self._how_to_raise)

    # -- apps ----------------------------------------------------------------

    def grant_app(self, app: str, approval: PersonApproval) -> str:
        """Grant *app* for this session. Returns the tier granted."""
        if not _is_approval(approval):
            raise TypeError("grant_app needs a PersonApproval from a real prompt")
        self.require(Level.APPS)
        tier = tier_of(app)
        if tier == TIER_NEVER or not app_key(app):
            raise AppNotGranted(
                app or "unknown", "GAIA never controls this kind of app"
            )
        with self._lock:
            self._grants[app_key(app)] = tier
        return tier

    def deny_app(self, app: str) -> None:
        """Take back this session's grant for *app*."""
        with self._lock:
            self._grants.pop(app_key(app), None)

    def granted(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._grants)

    def tier(self, app: str) -> Optional[str]:
        """The tier granted for *app* this session, or ``None``."""
        if not self.level().allows(Level.APPS):
            return None
        with self._lock:
            return self._grants.get(app_key(app))

    def require_app(
        self, app: Optional[str], *, acting: bool, typing: bool = False
    ) -> None:
        """Raise unless *app* is granted for what the call is about to do.

        A resource that cannot name its app is refused: a gate that opens when
        it is unsure is not a gate.
        """
        self.require(Level.APPS)
        if not app:
            raise AppNotGranted(
                "unknown", "the app behind this window could not be identified"
            )
        if tier_of(app) == TIER_NEVER:
            raise AppNotGranted(app, "GAIA never controls this kind of app")
        tier = self.tier(app)
        if tier is None:
            raise AppNotGranted(app)
        if acting and tier == TIER_VIEW:
            raise AppNotGranted(
                app,
                "browsers are view-only here; use the browser tools to act on pages",
            )
        if typing and tier == TIER_CLICK:
            raise AppNotGranted(
                app,
                "terminals and code editors are click-only here; use the shell tools to type",
            )
