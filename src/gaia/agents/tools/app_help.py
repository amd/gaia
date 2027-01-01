# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What GAIA knows about its own apps, and what it may put in the chat for them.

The guide text is ``app_help_sections.py``, built from ``docs/guides`` by
``util/build_app_help.py``. This module adds the two lists a guide cannot
state: the places a button can open and the controls a chat may show. The
Agent UI holds the same two lists (``src/gaia/apps/webui/src/utils/appHelp.ts``)
and ``tests/unit/test_app_help_catalog.py`` keeps them equal.

A card carries names only. The app decides what each name draws and reads a
control's value itself, so nothing a model writes reaches a setting.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from gaia.agents.base.tool_outcome import tool_result_dict
from gaia.agents.tools.app_help_sections import SECTIONS

#: The card's render key, and its payload's ``kind``.
APP_HELP_CARD_KIND = "app_help"

#: Where the tool's result carries the card.
APP_HELP_CARD_KEY = "app_card"

#: The only tool whose result may carry the card.
APP_HELP_TOOL = "app_help"

#: Most items one card holds, and most of each kind the search adds.
MAX_CARD_ITEMS = 4
MAX_CONTROLS = 2
MAX_PLACES = 2

#: Guide sections one call returns.
MAX_SECTIONS = 3

AGENT_UI_DOCS = "https://amd-gaia.ai/docs/guides/agent-ui"
TUI_DOCS = "https://amd-gaia.ai/docs/guides/tui"

#: Settings tabs by id, with the label the Agent UI shows (``settings.section.*``).
SETTINGS_TABS: Dict[str, str] = {
    "general": "General",
    "setup": "Setup",
    "agent": "Agent",
    "model": "Model provider",
    "features": "Features",
    "images": "Image creation",
    "permissions": "Permissions",
    "skills": "Skills",
    "connectors": "Connectors",
    "messaging": "Messaging",
    "devices": "Phones and tablets",
    "automations": "Automations",
    "memory": "Memory",
    "privacy": "Privacy",
    "browser": "Browser",
    "notifications": "Notifications",
    "voice": "Read aloud",
    "advanced": "Advanced",
    "developer": "Developer",
    "about": "About",
}

#: The Settings menu: each group's label and the tabs in it, the one it opens on first
#: (``settingsGroups.ts``).
SETTINGS_GROUPS: Dict[str, Tuple[str, ...]] = {
    "General": ("general", "about"),
    "Models": ("agent", "model", "images", "voice", "setup"),
    "Abilities": ("features", "skills", "automations", "browser"),
    "Connectors": ("connectors", "messaging", "devices"),
    "Memory": ("memory",),
    "Notifications": ("notifications",),
    "Safety and privacy": ("permissions", "privacy"),
    "Advanced": ("advanced", "developer"),
}


def _path_to(section: str) -> str:
    """How to reach a tab from the menu, as "Settings › Group › Tab"."""
    group = next(name for name, tabs in SETTINGS_GROUPS.items() if section in tabs)
    label = SETTINGS_TABS[section]
    return f"Settings › {label}" if label == group else f"Settings › {group} › {label}"


@dataclass(frozen=True)
class Place:
    """Somewhere in the Agent UI a button can open."""

    name: str
    keywords: Tuple[str, ...] = ()
    #: The Agent UI string (``en.ts``) the last part of ``name`` repeats.
    label_key: str = ""


@dataclass(frozen=True)
class Control:
    """A setting the chat may show a switch or a choice for."""

    name: str
    label_key: str
    place: str
    keywords: Tuple[str, ...]
    #: What a choice offers, as the app labels it; empty for a switch.
    choices: Tuple[str, ...] = ()


def _tab(section: str, *keywords: str) -> Place:
    return Place(_path_to(section), keywords, f"settings.section.{section}")


def _within(section: str, setting: str, label_key: str, *keywords: str) -> Place:
    return Place(f"{_path_to(section)} › {setting}", keywords, label_key)


#: Every place a card may open. The first match wins a tie, so a place for one
#: setting sits above the tab that holds it.
PLACES: Dict[str, Place] = {
    "settings.permissions.full_access": _within(
        "permissions",
        "Start new chats in full access",
        "settings.permissions.fullAccess",
        "full access",
        "permission mode",
        "ask mode",
        "ask before",
        "auto approve",
        "always allow",
        "command confirmation",
        "command approval",
        "stop asking command",
    ),
    "settings.privacy.local_only": _within(
        "privacy",
        "Local only",
        "settings.privacy.localOnlyTitle",
        "local only",
        "internet access",
        "internet",
        "offline",
        "block cloud",
        "stay on this pc",
    ),
    "settings.model.cloud_keys": _within(
        "model",
        "Cloud keys",
        "settings.setup.cloudKeys",
        "api key",
        "cloud provider",
        "fireworks",
        "gateway",
        "cloud model",
    ),
    "settings.model.models": _within(
        "model",
        "Models on this PC",
        "settings.models.title",
        "download model",
        "switch model",
        "change model",
        "another model",
        "local model",
    ),
    "settings.advanced.custom_model": _within(
        "advanced",
        "Custom model ID",
        "settings.advanced.customTitle",
        "custom model",
        "hugging face",
    ),
    "settings.advanced.model_server": _within(
        "advanced",
        "Model server settings",
        "settings.advanced.serverTitle",
        "model server",
        "lemonade",
        "backend",
        "vulkan",
    ),
    "settings.general": _tab("general", "shortcut", "color", "palette", "tray"),
    "settings.setup": _tab("setup", "setup again", "run setup"),
    "settings.agent": _tab(
        "agent", "context size", "thinking level", "gaiacpp", "agent program"
    ),
    "settings.model": _tab(
        "model",
        "model provider",
        "run mode",
        "where gaia runs",
        "switch to cloud",
        "switch to local",
        "local or cloud",
        "gateway",
        "model",
    ),
    "settings.features": _tab(
        "features", "features", "light mode", "lightweight", "use less memory"
    ),
    "settings.images": _tab("images", "image creation", "image size", "picture"),
    "settings.permissions": _tab("permissions", "permission"),
    "settings.skills": _tab("skills", "skill"),
    "settings.connectors": _tab(
        "connectors",
        "connector",
        "gmail",
        "google",
        "outlook",
        "microsoft",
        "connect account",
        "calendar",
        "github",
    ),
    "settings.messaging": _tab("messaging", "discord", "messaging"),
    "settings.devices": _tab("devices", "pair a phone", "paired device", "tablet"),
    "settings.automations": _tab("automations", "automation", "reminder", "alert"),
    "settings.memory": _tab("memory"),
    "settings.browser": _tab(
        "browser", "browser logins", "browsing history", "browser settings"
    ),
    "settings.privacy": _tab("privacy", "privacy", "delete all chats", "undo history"),
    "settings.notifications": _tab(
        "notifications", "notification", "banner", "badge", "keep awake"
    ),
    "settings.voice": _tab("voice", "read aloud", "voice", "speak"),
    "settings.advanced": _tab("advanced", "mcp", "log", "beta", "roll back"),
    "settings.developer": _tab("developer", "developer mode", "developer screen"),
    "settings.about": _tab("about", "version", "what's new"),
    "page.memory": Place(
        "Memory",
        ("memory dashboard", "what you remember", "remembered", "forget"),
        "sidebar.memory",
    ),
    "page.documents": Place(
        "Document library",
        ("document library", "indexed document", "library"),
        "docs.title",
    ),
    "page.schedules": Place(
        "Scheduled",
        ("schedule", "scheduled task", "every morning"),
        "sidebar.schedules",
    ),
}

#: The whole list of controls a chat may show. Each is changed by the user's
#: click in the app, never by a tool.
CONTROLS: Dict[str, Control] = {
    "memory": Control(
        "Remember across chats",
        "settings.memory.remember",
        "settings.memory",
        ("memory", "remember", "remembering"),
    ),
    "appearance": Control(
        "Appearance",
        "settings.appearance",
        "settings.general",
        ("dark mode", "light mode", "dark theme", "light theme", "theme", "appearance"),
        ("Light", "Dark", "Match system"),
    ),
    "language": Control(
        "Language",
        "settings.language",
        "settings.general",
        (
            "language",
            "arabic",
            "portuguese",
            "right to left",
            "spanish",
            "español",
            "german",
            "deutsch",
        ),
        (
            "English",
            "العربية (Arabic)",
            "Português do Brasil",
            "Español Latino Americano",
            "Deutsch",
        ),
    ),
    "resource_usage": Control(
        "Show resource usage in chats",
        "resources.settings",
        "settings.general",
        ("resource usage", "resource strip", "cpu usage", "gpu usage", "ram usage"),
    ),
}

#: Settings that widen what GAIA may do or where data goes. None may ever be a
#: control: each is reached through a place, where Settings explains it in full.
NEVER_CONTROLS: FrozenSet[str] = frozenset(
    {
        "permission_mode",
        "full_access",
        "network_policy",
        "local_only",
        "internet_access",
        "folder_access",
        "api_keys",
        "cloud_providers",
        "custom_model",
        "flagship_agent",
        "model_server",
        "mcp_servers",
        "connectors",
        "dynamic_tools",
        "developer_mode",
    }
)

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an and are as at be can do does for from gaia how i in is it me my of on or "
    "s set setting settings so t that the this to turn use what where which with "
    "you your app enable disable".split()
)
_SETTINGS_MENTION = re.compile(
    r"Settings\*{0,2}\s*(?:→|›|>)\s*\*{0,2}([A-Z][A-Za-z& ]+)"
    r"(?:\s*(?:→|›|>)\s*([A-Z][A-Za-z& ]+))?"
)


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed"):
        return word[:-2]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    # "switches" loses "es"; "themes" and "schedules" lose only the "s".
    if len(word) > 4 and word.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _tokens(text: str) -> List[str]:
    return [_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP]


@dataclass(frozen=True)
class Section:
    """One catalog entry, with its words counted for search."""

    app: str
    title: str
    text: str
    title_words: FrozenSet[str]
    counts: Dict[str, int]
    length: int
    #: Settings tabs the title is about, and those the title or text names.
    title_places: Tuple[str, ...] = ()
    places: Tuple[str, ...] = ()


@lru_cache(maxsize=1)
def load_sections() -> Tuple[Section, ...]:
    """The catalog with its words counted, built once."""
    sections = []
    for app, title, text in SECTIONS:
        words = _tokens(text)
        sections.append(
            Section(
                app=app,
                title=title,
                text=text,
                title_words=frozenset(_tokens(title)),
                counts=dict(Counter(words)),
                length=len(words) or 1,
                title_places=_tabs_named(title),
                places=_tabs_named(f"{title}\n{text}"),
            )
        )
    return tuple(sections)


def search(
    topic: str,
    apps: Sequence[str],
    prefer: Sequence[str] = (),
    limit: int = MAX_SECTIONS,
) -> List[Section]:
    """The guide sections that best match *topic*, best first (BM25, titles weighted).

    *prefer* names places the topic is about: their tab's name joins the search
    words, and the guide's own section on that tab ranks first.
    """
    # In order, so the query is the same on every run (and in gaiacpp's port).
    tabs = list(dict.fromkeys(tab_of(pid) for pid in prefer))
    # A topic that names a tab by another word ("Gmail") is also about the tab.
    labels = " ".join(SETTINGS_TABS.get(tab.partition(".")[2], "") for tab in tabs)
    query = list(dict.fromkeys(_tokens(f"{topic} {labels}")))
    pool = [s for s in load_sections() if s.app in apps]
    if not query or not pool:
        return []
    average = sum(s.length for s in pool) / len(pool)
    idf = {}
    for word in query:
        holders = sum(1 for s in pool if word in s.counts or word in s.title_words)
        if holders:
            idf[word] = math.log(1 + (len(pool) - holders + 0.5) / (holders + 0.5))
    scored = []
    for section in pool:
        score = 0.0
        long = 1.2 * (0.25 + 0.75 * section.length / average)
        for word, weight in idf.items():
            seen = section.counts.get(word, 0)
            score += weight * seen * 2.2 / (seen + long)
            if word in section.title_words:
                score += weight * 1.5
        if any(tab in section.title_places for tab in tabs):
            score = score * 1.5 + 2 * max(idf.values(), default=1.0)
        if score > 0:
            scored.append((score, section))
    scored.sort(key=lambda pair: -pair[0])
    best: List[Section] = []
    for _, section in scored:
        # One piece of a long section, so three results cover three subjects.
        if all(section.title != taken.title for taken in best):
            best.append(section)
    return best[:limit]


def _matches(keywords: Sequence[str], words: FrozenSet[str]) -> int:
    """How many of *keywords* have every word in *words*, longer phrases counting more."""
    total = 0
    for phrase in keywords:
        parts = _tokens(phrase)
        if parts and all(part in words for part in parts):
            total += len(parts)
    return total


def controls_for(topic: str, *, mixed_guides: bool = False) -> List[str]:
    """Controls *topic* names, best match first."""
    words = frozenset(_tokens(topic))
    # A desktop setting can guide a search without showing a card. Keep an
    # explicit terminal question focused on the terminal guide.
    if mixed_guides and (
        words & {"terminal", "tui", "cli", "shell", "console"}
        or {"command", "line"} <= words
    ):
        return []
    scored = [(_matches(c.keywords, words), cid) for cid, c in CONTROLS.items()]
    ranked = sorted((s for s in scored if s[0] > 0), key=lambda pair: -pair[0])
    return [cid for _, cid in ranked[:MAX_CONTROLS]]


def tab_of(place: str) -> str:
    """The Settings tab, or the page, *place* is in."""
    return ".".join(place.split(".")[:2])


def _tabs_named(text: str) -> Tuple[str, ...]:
    """Settings tabs *text* names as "Settings › Group › Tab" or "Settings › Tab", in order."""
    # Longest first, so a label that starts another is never read as it.
    labels = sorted(SETTINGS_TABS.items(), key=lambda pair: -len(pair[1]))
    found = []
    for first, second in _SETTINGS_MENTION.findall(text):
        group = SETTINGS_GROUPS.get(first.strip(), ())
        # A group alone, or with a setting rather than a tab after it, is its first tab.
        tab = (
            next(
                (t for t, label in labels if t in group and second.startswith(label)),
                "",
            )
            or next((t for t, label in labels if first.startswith(label)), "")
            or next(iter(group), "")
        )
        # A tab with no place yet has no button to offer.
        if f"settings.{tab}" in PLACES:
            found.append(f"settings.{tab}")
    return tuple(dict.fromkeys(found))


def named_places(topic: str) -> List[str]:
    """Places *topic* names by keyword, best match first."""
    words = frozenset(_tokens(topic))
    scored = [(_matches(p.keywords, words), pid) for pid, p in PLACES.items()]
    return [pid for score, pid in sorted(scored, key=lambda pair: -pair[0]) if score]


def places_for(
    named: Sequence[str], sections: Sequence[Section], shown: Sequence[str]
) -> List[str]:
    """Places to offer: those the topic *named*, then those its best section names.

    A control's own home is left to the control, which already links there.
    """
    homes = {CONTROLS[cid].place for cid in shown}
    picked: List[str] = []
    for pid in list(named) + list(sections[0].places if sections else ()):
        # One button per tab: a setting inside a tab already opens that tab.
        if pid in homes or any(tab_of(p) == tab_of(pid) for p in picked):
            continue
        picked.append(pid)
    return picked[:MAX_PLACES]


def app_help_card(controls: Sequence[str], places: Sequence[str]) -> Dict[str, Any]:
    """The card showing *controls* and buttons for *places*.

    Raises:
        ValueError: a name is not on the lists above, or there is nothing to show.
    """
    unknown = [c for c in controls if c not in CONTROLS] + [
        p for p in places if p not in PLACES
    ]
    if unknown:
        raise ValueError(
            f"an app-help card can name only {sorted(CONTROLS)} as controls and "
            f"the places in gaia/agents/tools/app_help.py, not {unknown}"
        )
    items: List[Dict[str, str]] = [{"setting": c} for c in dict.fromkeys(controls)]
    items += [{"open": p} for p in dict.fromkeys(places)]
    if not items:
        raise ValueError("an app-help card needs at least one control or place")
    return {"kind": APP_HELP_CARD_KIND, "items": items[:MAX_CARD_ITEMS]}


def app_card_in(result: Any) -> Optional[Dict[str, Any]]:
    """The well-formed app-help card a tool result carries, else ``None``."""
    data = tool_result_dict(result)
    card = data.get(APP_HELP_CARD_KEY) if data else None
    if not isinstance(card, dict) or card.get("kind") != APP_HELP_CARD_KIND:
        return None
    items = card.get("items")
    if not isinstance(items, list) or not 0 < len(items) <= MAX_CARD_ITEMS:
        return None
    for item in items:
        if not isinstance(item, dict) or len(item) != 1:
            return None
        ((kind, name),) = item.items()
        if not isinstance(name, str):
            return None
        known = {"setting": CONTROLS, "open": PLACES}.get(kind, {})
        if name not in known:
            return None
    return {"kind": APP_HELP_CARD_KIND, "items": items}


def describe_card(card: Dict[str, Any]) -> str:
    """What *card* puts on screen, in words for the model."""
    parts = []
    for item in card["items"]:
        if "setting" in item:
            control = CONTROLS[item["setting"]]
            offers = f" ({', '.join(control.choices)})" if control.choices else ""
            parts.append(f'a control for "{control.name}"{offers}')
        else:
            parts.append(f'a button that opens "{PLACES[item["open"]].name}"')
    return "; ".join(parts)
