# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The app-help catalog names only what the guides and the Agent UI really have."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from gaia.agents.tools import app_help

REPO = Path(__file__).resolve().parents[2]
WEBUI = REPO / "src" / "gaia" / "apps" / "webui" / "src"


def _builder():
    spec = importlib.util.spec_from_file_location(
        "build_app_help", REPO / "util" / "build_app_help.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _english() -> dict:
    source = (WEBUI / "i18n" / "locales" / "en.ts").read_text(encoding="utf-8")
    pairs = re.findall(
        r"^\s*'([^']+)':\s*(?:'((?:[^'\\]|\\.)*)'|\"([^\"]*)\")", source, re.M
    )
    return {
        key: (single or double).replace("\\'", "'") for key, single, double in pairs
    }


def _app_help_ts() -> str:
    return (WEBUI / "utils" / "appHelp.ts").read_text(encoding="utf-8")


def test_the_catalog_is_what_the_guides_say_today():
    builder = _builder()
    built = builder.render(builder.build())
    assert builder.CATALOG.read_text(encoding="utf-8") == built, (
        "docs/guides changed without the app-help catalog. "
        "Run: python util/build_app_help.py"
    )


def test_gaiacpps_catalog_is_current():
    """gaiacpp compiles the same catalog in."""
    builder = _builder()
    built = builder.render(builder.build())
    for path, text in builder._outputs(built).items():
        assert path.read_text(encoding="utf-8") == text, (
            f"{path.relative_to(REPO)} is behind the app-help catalog. "
            "Run: python util/build_app_help.py"
        )


def test_a_different_instruction_of_the_same_size_changes_the_reference(monkeypatch):
    from gaia.agents.tools.app_help_tools import AppHelpToolsMixin

    builder = _builder()
    original = AppHelpToolsMixin._app_help

    def instruction(text):
        def answer(agent, topic):
            result = original(agent, topic)
            if result["sections"]:
                result["sections"][0]["text"] = text
            return result

        monkeypatch.setattr(AppHelpToolsMixin, "_app_help", answer)
        return builder.render_cases()

    assert instruction("Turn it on.") != instruction("Turn it up.")


def test_the_answers_gaiacpp_is_held_to_cover_every_topic_on_every_surface(tmp_path):
    out = tmp_path / "cases.json"
    subprocess.run(
        [sys.executable, str(REPO / "util" / "build_app_help.py"), "--cases", str(out)],
        check=True,
    )
    cases = json.loads(out.read_text(encoding="utf-8"))["cases"]
    builder = _builder()
    assert [(c["topic"], c["surface"]) for c in cases] == [
        (topic, surface)
        for topic in builder.CASE_TOPICS
        for surface in builder.CASE_SURFACES
    ]
    for case in cases:
        for section in case["result"]["sections"]:
            assert section.get("text", "").strip(), (case["topic"], case["surface"])
    found = {c["topic"] for c in cases if c["result"]["sections"]}
    assert found == set(builder.CASE_TOPICS) - {"xyzzy frobnicate"}


@pytest.mark.parametrize(
    "line",
    [
        "Run `gaia chat --ui --working-dir <path>` in the folder.",
        "Pass `--agent <id>` to choose the agent.",
    ],
)
def test_inline_code_keeps_placeholder_arguments(line):
    builder = _builder()
    assert builder._clean([line]) == line


@pytest.mark.parametrize(
    "command",
    [
        "gaia chat --ui --working-dir <path>",
        "gaia-cli chat --agent <id>",
    ],
)
def test_fenced_code_keeps_placeholder_arguments(command):
    builder = _builder()
    block = ["```bash", command, "```"]
    assert builder._clean(block) == "\n".join(block)


def test_jsx_tags_outside_code_are_still_stripped():
    builder = _builder()
    lines = [
        '<Frame title="Folders">',
        "Run `gaia chat --ui --working-dir <path>` in the folder.",
        "</Frame>",
    ]
    assert (
        builder._clean(lines)
        == "Run `gaia chat --ui --working-dir <path>` in the folder."
    )


def test_every_guide_under_agent_ui_is_in_the_catalog():
    builder = _builder()
    listed = {path for path, _ in builder.GUIDES}
    on_disk = {
        p.relative_to(REPO).as_posix()
        for p in (REPO / "docs" / "guides" / "agent-ui").glob("*.mdx")
    }
    assert on_disk <= listed, f"guides the catalog skips: {sorted(on_disk - listed)}"


def test_settings_tabs_are_the_apps_tabs_with_the_apps_labels():
    store = (WEBUI / "stores" / "chatStore.ts").read_text(encoding="utf-8")
    union = re.search(r"export type SettingsSection =(.*?);", store, re.S).group(1)
    assert set(app_help.SETTINGS_TABS) == set(re.findall(r"'([a-z]+)'", union))
    english = _english()
    for tab, label in app_help.SETTINGS_TABS.items():
        assert english[f"settings.section.{tab}"] == label


def test_every_place_and_control_is_called_what_the_app_calls_it():
    english = _english()
    for name, entry in {**app_help.PLACES, **app_help.CONTROLS}.items():
        label = english.get(entry.label_key)
        assert label, f"{name}: the app has no string {entry.label_key!r}"
        assert entry.name.split(" › ")[-1] == label, name


def test_python_and_the_app_agree_on_places_and_controls():
    source = _app_help_ts()
    places = set(re.findall(r"^\s*'((?:settings|page)\.[a-z_.]+)':", source, re.M))
    assert places == set(app_help.PLACES)
    listed = re.search(r"APP_CONTROL_IDS = \[(.*?)\]", source, re.S).group(1)
    assert set(re.findall(r"'([a-z_]+)'", listed)) == set(app_help.CONTROLS)


def test_a_place_inside_a_tab_is_in_that_tab_in_the_app():
    for place, section in re.findall(
        r"'(settings\.[a-z_.]+)': \{ section: '([a-z]+)'", _app_help_ts()
    ):
        assert place.split(".")[1] == section
        assert section in app_help.SETTINGS_TABS


def test_every_setting_a_button_lands_on_exists_in_the_app():
    targets = set(re.findall(r"target: '([^']+)'", _app_help_ts()))
    assert targets, "no place lands on a setting any more"
    screens = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (WEBUI / "components").rglob("*.tsx")
        if "__tests__" not in p.parts
    )
    for target in targets:
        name = re.fullmatch(r'\[data-settings-target="([a-z-]+)"\]', target)
        assert name, f"{target} is not a data-settings-target selector"
        # A SettingsDisclosure sets the attribute from its ``targetId``.
        declared = (
            f'data-settings-target="{name.group(1)}"',
            f'targetId="{name.group(1)}"',
        )
        assert any(form in screens for form in declared), target


def test_no_security_setting_is_a_control():
    assert not set(app_help.CONTROLS) & app_help.NEVER_CONTROLS
    for control in app_help.CONTROLS.values():
        assert control.place in app_help.PLACES


@pytest.mark.parametrize(
    "topic, title_part",
    [
        ("turn on dark mode", "Settings › General"),
        ("turn off memory", "Settings › Memory"),
        ("connect Gmail", "Connectors"),
        ("switch model", "Settings › Model provider"),
        ("what does full access mean", "Permissions"),
        ("pin a chat", "Your chats"),
        ("where are the logs", "Logs"),
        ("disk usage", "disk usage by folder"),
        ("how do I find large files", "Find large files"),
        ("export a chat", "Export a chat"),
        ("How do I make GAIA's text bigger?", "Text size and zoom"),
        ("bigger text", "Text size and zoom"),
        ("larger font", "Text size and zoom"),
        ("change the font size", "Text size and zoom"),
        ("text too small to read", "Text size and zoom"),
        ("zoom in", "Text size and zoom"),
    ],
)
def test_a_question_finds_its_guide_section(topic, title_part):
    controls = app_help.controls_for(topic)
    prefer = [app_help.CONTROLS[c].place for c in controls]
    found = app_help.search(topic, ("agent_ui",), prefer + app_help.named_places(topic))
    assert any(title_part in section.title for section in found), [
        s.title for s in found
    ]


def test_sending_feedback_help_shows_where_to_start():
    topic = "How can I send feedback?"
    found = app_help.search(topic, ("agent_ui",), app_help.named_places(topic))
    assert "speech-bubble button" in found[0].text
    assert "sidebar" in found[0].text and "**Settings**" in found[0].text
    assert "**Send**" in found[0].text


def test_feedback_help_explains_what_gaia_masks():
    topic = "What does GAIA mask before sending feedback?"
    found = app_help.search(topic, ("agent_ui",), app_help.named_places(topic))
    assert any("keys it recognizes" in section.text for section in found)


def test_feedback_file_help_explains_what_to_check():
    topic = "Can GAIA remove private details from files and screenshots?"
    found = app_help.search(topic, ("agent_ui",), app_help.named_places(topic))
    assert "GAIA can't remove names" in found[0].text
    assert "Clear the checkbox" in found[0].text


def test_internet_off_help_includes_the_limits_of_the_filter():
    topic = "What does Internet off block?"
    found = app_help.search(topic, ("agent_ui",), app_help.named_places(topic))
    answer = found[0].text
    assert "filter" in answer and "firewall" in answer
    assert "scripts" in answer.lower() and "Local only" in answer


def test_search_keeps_to_the_app_it_is_asked_about():
    assert {s.app for s in app_help.search("switch model", ("tui",))} == {"tui"}
    assert app_help.search("zxqv", ("agent_ui", "tui")) == []


def test_finding_files_on_my_computer_explains_folder_access():
    results = app_help.search("find files on my computer", ("agent_ui",))
    text = "\n".join(section.text for section in results)
    assert "**Add a folder**" in text
    assert "**Deny**" in text
    assert "deep search across all drives" not in text


def test_three_results_are_three_subjects():
    titles = [s.title for s in app_help.search("undo file changes", ("agent_ui",))]
    assert len(titles) == len(set(titles)) == app_help.MAX_SECTIONS


def test_a_choice_offers_what_the_app_labels_it():
    english = _english()
    themes = ("settings.theme.light", "settings.theme.dark", "settings.theme.system")
    assert app_help.CONTROLS["appearance"].choices == tuple(english[k] for k in themes)
    card = app_help.app_help_card(["appearance"], [])
    assert '"Appearance" (Light, Dark, Match system)' in app_help.describe_card(card)


def test_settings_groups_match_the_app():
    source = (WEBUI / "components" / "settings" / "settingsGroups.ts").read_text(
        encoding="utf-8"
    )
    english = _english()
    groups = re.findall(
        r"id: '(\w+)',\s+label: '([\w.]+)',\s+shown: \[([^\]]+)\]", source
    )
    own_page = source[source.index("const OWN_PAGE") :]
    own_page = re.findall(r"(\w+): '(\w+)'", own_page[: own_page.index("};")])
    want = {
        english[label]: re.findall(r"'(\w+)'", shown)
        + [tab for tab, home in own_page if home == group]
        for group, label, shown in groups
    }
    assert {name: list(tabs) for name, tabs in app_help.SETTINGS_GROUPS.items()} == want


@pytest.mark.parametrize(
    "text, tabs",
    [
        ("**Settings → Models → Model provider** picks it", ("settings.model",)),
        ("Settings › Model provider, by its older path", ("settings.model",)),
        ("Settings › Models", ("settings.agent",)),
        ("Settings → General → Updates", ("settings.general",)),
        ("Settings → Safety and privacy → Privacy", ("settings.privacy",)),
        ("Settings › Advanced › Custom model ID", ("settings.advanced",)),
        ("Settings → Apps → Installed apps", ()),
    ],
)
def test_a_path_in_the_guide_names_its_tab(text, tabs):
    assert app_help._tabs_named(text) == tabs


def test_every_settings_tab_is_a_place_a_button_can_open():
    """A tab the guides name but the card can't open made app_help raise."""
    missing = [
        t for t in app_help.SETTINGS_TABS if f"settings.{t}" not in app_help.PLACES
    ]
    assert not missing, f"add a place in app_help.PLACES for: {missing}"


def test_every_place_a_guide_section_names_is_a_place():
    for section in app_help.load_sections():
        assert set(section.places) <= set(app_help.PLACES), section.title
