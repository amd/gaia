# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every "Settings › X" in the code and docs names a page the app shows."""

import re
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_WEBUI = "src/gaia/apps/webui"
_GROUPS = _ROOT / _WEBUI / "src/components/settings/settingsGroups.ts"
_LOCALES = _ROOT / _WEBUI / "src/i18n/locales"

_SCAN = ["src", "cpp", "hub", "tui", "docs"]
_SUFFIXES = {".py", ".ts", ".tsx", ".cpp", ".h", ".go", ".md", ".mdx", ".css"}
# Written for the version they describe, or kept to read replies older versions saved.
# The phone app has its own Settings list, with its own page names.
_SKIP = re.compile(
    r"docs/(releases|plans)/|CHANGELOG\.md$|/tests?/|__tests__/|_test\.go$|src/gaia/apps/mobile/"
    r"|app_help_sections\.py$|/visual/|utils/failedTurn\.ts$|/node_modules/"
)

# Between two words of a path: spaces, or the join of two string literals or comment lines.
_GAP = r"(?:\s|[\"'`]\s*\+?\s*[rfbu]*[\"'`]|\n\s*(?:#|//|\*))*"
_ARROW = r"(?:›|→|->|>|»|\\u203a)"
_PATH = re.compile(
    rf"(?P<before>[\w']*[ ]?)\bSettings[*_`]*{_GAP}{_ARROW}{_GAP}[*_`]*"
    rf"(?P<page>[A-Z][A-Za-z]*(?:{_GAP}(?:&|and\b){_GAP}[A-Za-z]+)?)"
    rf"(?:[*_`]*{_GAP}{_ARROW}{_GAP}[*_`]*(?P<sub>[A-Z][a-z]+(?:[ ][a-z]+)*))?"
)
# The operating system's own Settings.
_OS_BEFORE = {"System ", "Windows ", "Sound "}
# "Settings › Group › Tab" describes the shape of a path.
_PLACEHOLDERS = {"Group", "Tab"}
# Also the phone's own Settings app (iOS "Settings › GAIA").
_OS_PAGES = {"Apps", "Personalization", "System", "Audio", "Privacy & Security", "GAIA"}


def _messages(locale: str) -> dict:
    pairs = re.findall(
        r"^\s*'([\w.\-]+)':\s*(?:'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\")",
        (_LOCALES / f"{locale}.ts").read_text(encoding="utf-8"),
        re.M,
    )
    return {key: single or double for key, single, double in pairs}


def _pages() -> dict:
    """Each Settings page's name, with the names of the pages under it."""
    text = _GROUPS.read_text(encoding="utf-8")
    table = text[text.index("SETTINGS_GROUPS: ") : text.index("const OWN_PAGE")]
    own = text[text.index("const OWN_PAGE") : text.index("export const sectionLabel")]
    english = _messages("en")
    pages = {
        gid: (english[label], set())
        for gid, label in re.findall(r"id: '(\w+)',\s*label: '([\w.]+)'", table)
    }
    for section, gid in re.findall(r"(\w+): '(\w+)'", own):
        pages[gid][1].add(english[f"settings.section.{section}"])
    return dict(pages.values())


def _stale(text: str, pages: dict) -> list:
    """(offset, path) of every Settings path in *text* that the app doesn't have."""
    children = {name: parent for parent, subs in pages.items() for name in subs}
    found = []
    for m in _PATH.finditer(text):
        page = re.sub(rf"{_GAP}(&|and){_GAP}", r" \1 ", m["page"])
        if m["before"] in _OS_BEFORE or page in _OS_PAGES | _PLACEHOLDERS:
            continue
        # "Settings > Models and try again": the "and" starts the next clause.
        name = page if page in pages else page.split(" ")[0]
        sub = m["sub"] or ""
        wrong_parent = next(
            (c for c in children if sub.startswith(c) and children[c] != name), None
        )
        if name not in pages or wrong_parent:
            found.append((m.start(), " ".join(m.group(0).split())))
    return found


def test_the_table_is_read():
    pages = _pages()
    assert {"General", "Models", "Safety and privacy", "Advanced"} <= set(pages)
    assert {"Model provider", "Setup"} <= pages["Models"]


def test_every_settings_path_names_a_page_that_exists():
    pages = _pages()
    listed = subprocess.run(
        ["git", "ls-files", *_SCAN],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.splitlines()
    stale = []
    for name in listed:
        path = _ROOT / name
        if path.suffix not in _SUFFIXES or _SKIP.search(name) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if "Settings" not in text:
            continue
        stale += [
            f"{name}:{text.count(chr(10), 0, at) + 1}: {what}"
            for at, what in _stale(text, pages)
        ]
    assert not stale, (
        f"Settings has these pages: {sorted(pages)}. These point elsewhere:\n  "
        + "\n  ".join(stale)
    )


@pytest.mark.parametrize("locale", ["de", "es-419", "pt-BR", "ar"])
def test_a_translation_names_the_page_the_english_names(locale):
    pages = _pages()
    english, translated = _messages("en"), _messages(locale)
    shown = {name for page, subs in pages.items() for name in {page} | subs}
    labels = {}
    for key, name in english.items():
        if re.match(r"settings\.(section|group)\.\w+$", key) and name in shown:
            labels.setdefault(name, set()).add(translated[key])
    checked, wrong = 0, []
    for key, text in english.items():
        for m in _PATH.finditer(text):
            page = m["page"] if m["page"] in pages else m["page"].split(" ")[0]
            if m["before"] in _OS_BEFORE or page not in pages:
                continue
            sub = next((s for s in pages[page] if (m["sub"] or "").startswith(s)), None)
            for name in filter(None, (page, sub)):
                checked += 1
                if not any(label in translated[key] for label in labels[name]):
                    wrong.append(
                        f"{key}: no {sorted(labels[name])} in {translated[key]!r}"
                    )
    assert checked > 20
    assert not wrong, "\n  ".join(["Settings pages named wrongly:", *wrong])


@pytest.mark.parametrize(
    "text",
    [
        "under Settings › Agent, or edit config.json",
        "Settings > Model provider",
        '"Open Settings > "\n    "Privacy to change it"',
        "**Settings → Features**",
        "Settings › Abilities › Model provider",
    ],
)
def test_a_page_that_moved_is_caught(text):
    assert _stale(text, _pages())


@pytest.mark.parametrize(
    "text",
    [
        "Settings › Models",
        "Settings > Models and try again",
        "Settings > Safety and privacy",
        '"Settings > Models > "\n    "Setup and press Run setup again"',
        "System Settings > Privacy & Security",
        "Windows Settings → Apps → Installed apps",
    ],
)
def test_a_real_page_passes(text):
    assert not _stale(text, _pages())
