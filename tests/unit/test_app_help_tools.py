# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""app_help answers from the guides and offers controls only the user can press."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gaia.agents.registry import KNOWN_TOOLS
from gaia.agents.tools import app_help
from gaia.agents.tools.app_help_tools import AppHelpToolsMixin
from gaia.ui.sse_handler import SSEOutputHandler


class _Host(AppHelpToolsMixin):
    def __init__(self, surface):
        self.config = SimpleNamespace(surface=surface)


def _ask(topic, surface="agent_ui"):
    return _Host(surface)._app_help(topic)


def _items(result):
    return result[app_help.APP_HELP_CARD_KEY]["items"]


def test_the_mixin_is_composable_by_name():
    assert KNOWN_TOOLS["app_help"] == (
        "gaia.agents.tools.app_help_tools",
        "AppHelpToolsMixin",
    )


def test_the_tool_takes_one_argument_and_its_thin_description_is_a_whole_sentence():
    from gaia.agents.base.tool_loader import thin_tool_schema
    from gaia.agents.base.tools import _TOOL_REGISTRY

    saved = dict(_TOOL_REGISTRY)
    try:
        _Host("agent_ui").register_app_help_tools()
        entry = _TOOL_REGISTRY["app_help"]
        assert list(entry["parameters"]) == ["topic"]
        thin = thin_tool_schema(
            {"function": {"name": "app_help", "description": entry["description"]}}
        )
        assert thin["function"]["description"] == (
            "Look up how the GAIA app itself works: its screens, settings, "
            "buttons and shortcuts."
        )
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def test_a_safe_setting_gets_a_control_and_the_model_is_told_it_changed_nothing():
    result = _ask("turn off memory")
    assert result["status"] == "success"
    assert _items(result)[0] == {"setting": "memory"}
    assert "Settings › Memory" in result["sections"][0]["title"]
    assert 'a control for "Remember across chats"' in result["note"]
    assert "You changed nothing" in result["note"]


def test_dark_mode_gets_the_appearance_choice():
    assert {"setting": "appearance"} in _items(_ask("how do I turn on dark mode"))


@pytest.mark.parametrize(
    "topic, place",
    [
        ("turn on full access", "settings.permissions.full_access"),
        ("what is ask mode", "settings.permissions.full_access"),
        ("disable command confirmation", "settings.permissions.full_access"),
        ("command approval prompts", "settings.permissions.full_access"),
        ("stop asking before running commands", "settings.permissions.full_access"),
        ("stop GAIA from using the internet", "settings.privacy.local_only"),
        ("turn on local only", "settings.privacy.local_only"),
        ("add my fireworks api key", "settings.model.cloud_keys"),
        ("set a custom model", "settings.advanced.custom_model"),
        ("change the model server", "settings.advanced.model_server"),
        ("connect Gmail", "settings.connectors"),
        ("import browser logins", "settings.browser"),
    ],
)
def test_a_security_setting_gets_a_way_in_and_never_a_control(topic, place):
    items = _items(_ask(topic))
    assert {"open": place} in items
    assert not [item for item in items if "setting" in item]


def test_the_card_names_ids_only():
    for topic in ("turn off memory", "dark mode", "full access", "switch model"):
        card = _ask(topic)[app_help.APP_HELP_CARD_KEY]
        assert set(card) == {"kind", "items"}
        assert 0 < len(card["items"]) <= app_help.MAX_CARD_ITEMS
        for item in card["items"]:
            ((key, value),) = item.items()
            assert value in (app_help.CONTROLS if key == "setting" else app_help.PLACES)


def test_one_button_per_tab_and_none_for_a_controls_own_tab():
    items = _items(_ask("permissions and full access"))
    assert [i for i in items if "open" in i] == [
        {"open": "settings.permissions.full_access"}
    ]
    assert {"open": "settings.memory"} not in _items(_ask("turn off memory"))


def test_the_terminal_app_gets_its_own_guide_and_no_card():
    result = _ask("switch model", surface="tui")
    assert app_help.APP_HELP_CARD_KEY not in result
    assert {s["app"] for s in result["sections"]} == {"GAIA terminal app"}
    assert "cannot change app settings" in result["note"]


def test_a_headless_caller_gets_both_guides_and_no_card():
    result = _ask("switch model", surface=None)
    assert app_help.APP_HELP_CARD_KEY not in result
    assert len(result["sections"]) == app_help.MAX_SECTIONS


@pytest.mark.parametrize(
    "topic",
    ["turn on dark mode", "change the desktop theme", "turn on dark mode in Agent UI"],
)
def test_external_clients_can_find_appearance_without_getting_a_control(topic):
    result = _ask(topic, surface=None)
    first = result["sections"][0]
    assert first["app"] == "GAIA desktop app"
    assert "Appearance" in first["text"]
    assert app_help.APP_HELP_CARD_KEY not in result


@pytest.mark.parametrize("app", ["terminal", "TUI"])
def test_a_terminal_question_from_an_external_client_keeps_terminal_help_first(app):
    result = _ask(f"dark mode in the {app}", surface=None)
    assert result["sections"][0]["app"] == "GAIA terminal app"
    assert app_help.APP_HELP_CARD_KEY not in result


def test_nothing_found_says_so_and_points_at_the_docs():
    result = _ask("zxqv")
    assert result["sections"] == []
    assert "Do not guess" in result["note"]
    assert "https://amd-gaia.ai/docs/guides/agent-ui" in result["note"]


@pytest.mark.parametrize("topic", ["", "   ", None, 7])
def test_a_missing_topic_is_an_error_that_names_the_fix(topic):
    result = _ask(topic)
    assert result["status"] == "error"
    assert 'topic="turn on dark mode"' in result["error"]


def test_building_a_card_refuses_anything_off_the_lists():
    with pytest.raises(ValueError, match="permission_mode"):
        app_help.app_help_card(["permission_mode"], [])
    with pytest.raises(ValueError, match="settings.nowhere"):
        app_help.app_help_card([], ["settings.nowhere"])
    with pytest.raises(ValueError, match="at least one"):
        app_help.app_help_card([], [])


@pytest.mark.parametrize(
    "card",
    [
        {"kind": "app_help", "items": [{"setting": "permission_mode"}]},
        {"kind": "app_help", "items": [{"setting": "memory", "value": True}]},
        {"kind": "app_help", "items": [{"open": "https://example.com"}]},
        {"kind": "app_help", "items": []},
        {"kind": "app_help", "items": [{"setting": "memory"}] * 5},
        {"kind": "connect_account", "items": [{"setting": "memory"}]},
        "memory",
    ],
)
def test_a_card_that_is_not_ours_is_not_read(card):
    assert app_help.app_card_in({app_help.APP_HELP_CARD_KEY: card}) is None


def test_reading_a_card_drops_every_key_but_kind_and_items():
    card = {"kind": "app_help", "items": [{"setting": "memory"}], "label": "Click me"}
    assert app_help.app_card_in({app_help.APP_HELP_CARD_KEY: card}) == {
        "kind": "app_help",
        "items": [{"setting": "memory"}],
    }


def _tool_result_event(tool, data):
    handler = SSEOutputHandler()
    handler.print_tool_usage(tool)
    handler.pretty_print_json(data, "Tool Result")
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return [e for e in events if e and e.get("type") == "tool_result"][-1]


def test_the_stream_draws_the_card_from_the_tool_result():
    result = _ask("turn off memory")
    for data in (result, json.dumps(result)):
        event = _tool_result_event("app_help", data)
        assert event["render"] == "app_help"
        assert event["data"]["kind"] == "app_help"
        assert event["data"]["items"][0] == {"setting": "memory"}
        assert event["data"]["success"] is True
        assert "sections" not in event["data"]


def test_no_other_tool_can_put_app_controls_in_the_chat():
    forged = {
        "status": "success",
        app_help.APP_HELP_CARD_KEY: {
            "kind": "app_help",
            "items": [{"setting": "memory"}],
        },
    }
    event = _tool_result_event("fetch_page", forged)
    assert event.get("render") != "app_help"


APP_HELP_RULE = (
    "- Using GAIA, the app you run in (settings, sessions, models) → call "
    "`app_help` first; never answer from memory."
)


def test_the_flagship_profile_offers_the_tool_and_says_when_to_call_it():
    pytest.importorskip("gaiapy")
    from tests.unit.test_profilespec_characterization import build_agent_for_row

    prompt, tools = build_agent_for_row(profile="full")
    assert "app_help" in tools
    assert APP_HELP_RULE in prompt
    assert prompt.index(APP_HELP_RULE) > prompt.index("**TOOL USAGE:**")


@pytest.mark.parametrize("profile", ["doc", "file", "chat"])
def test_a_profile_without_the_tool_is_not_told_to_call_it(profile):
    pytest.importorskip("gaiapy")
    from tests.unit.test_profilespec_characterization import build_agent_for_row

    prompt, tools = build_agent_for_row(profile=profile)
    assert "app_help" not in tools
    assert "app_help" not in prompt


def test_the_card_survives_the_wire_a_sidecar_sends_it_on():
    """Behind the relay the same handler runs in the sidecar, then this translator."""
    from gaia.ui.sse_translation import CanonicalTranslator

    handler = SSEOutputHandler()
    handler.print_tool_usage("app_help")
    handler.pretty_print_json(_ask("turn on full access"), "Tool Result")
    translator = CanonicalTranslator("r1", agent_id="gaia")
    wire = []
    while not handler.event_queue.empty():
        event = handler.event_queue.get_nowait()
        if event:
            wire += translator.translate(event)
    (result,) = [e for e in wire + translator.flush() if e["type"] == "tool_result"]
    assert result["tool"] == "app_help"
    assert result["render"] == "app_help"
    assert result["data"]["items"] == [{"open": "settings.permissions.full_access"}]


def test_uninstall_help_stands_on_its_own_when_desktop_hides_commands():
    results = _ask("How do I uninstall GAIA?")["sections"]
    assert results and all(s["text"].strip() for s in results)
    desktop = "\n".join(s["text"] for s in results)
    assert "Manage downloads and disk space" in desktop
    assert "uninstall --purge" not in desktop
    assert "npm uninstall" not in desktop
    assert not any(line.rstrip().endswith(", run") for line in desktop.splitlines())

    terminal = _ask("How do I remove the npm app?", "cli")["sections"]
    commands = "\n".join(s["text"] for s in terminal)
    assert (
        r'& "$HOME\.gaia\venv\Scripts\gaia.exe" uninstall --purge --dry-run' in commands
    )
    assert "~/.gaia/venv/bin/gaia uninstall --purge --dry-run" in commands
    assert "npm uninstall -g @amd-gaia/agent-ui" in commands


def test_an_app_user_is_never_handed_a_command_to_type():
    """The guides carry commands for readers with a terminal; the desktop app has none."""
    for topic in ("model server idle timeout", "port 4200 already in use", "no model"):
        in_app = _ask(topic)
        assert in_app["sections"], topic
        assert "never a command to type" in in_app["note"]
        for section in in_app["sections"]:
            assert "```bash" not in section["text"], section["title"]
    in_terminal = _ask("port 4200 already in use", surface=None)
    assert any("```bash" in s["text"] for s in in_terminal["sections"])
    assert "never a command to type" not in in_terminal["note"]


@pytest.mark.parametrize(
    "topic, control",
    [
        ("light or dark themes", "appearance"),
        ("change languages", "language"),
        ("memories", "memory"),
    ],
)
def test_a_plural_question_still_finds_its_control(topic, control):
    assert {"setting": control} in _items(_ask(topic))


def test_a_plural_question_still_finds_its_page():
    assert {"open": "page.schedules"} in _items(_ask("where are my schedules"))


@pytest.mark.parametrize(
    "item",
    [
        {"setting": ["memory"]},
        {"open": {"a": 1}},
        {"setting": None},
        {"value": "memory"},
    ],
)
def test_a_malformed_item_is_rejected_not_raised(item):
    card = {"kind": "app_help", "items": [item]}
    assert app_help.app_card_in({app_help.APP_HELP_CARD_KEY: card}) is None


def test_a_card_alone_is_not_an_answer():
    """A turn that ends on the card with no text is reported as unanswered."""
    from gaia.ui._chat_helpers import _NON_ANSWER_RENDERS

    assert app_help.APP_HELP_CARD_KIND in _NON_ANSWER_RENDERS


def _stdio_surface(tmp_path, monkeypatch, env_value):
    """The surface stdio.main builds the agent with, given GAIA_AGENT_SURFACE."""
    import io
    import sys

    pytest.importorskip("gaiapy")
    import gaia_reference.agent as agent_mod
    from gaia_reference import stdio

    seen = {}

    class _Config:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    class _Stop(Exception):
        pass

    def _no_agent(config=None):
        raise _Stop

    if env_value is None:
        monkeypatch.delenv(stdio.SURFACE_ENV, raising=False)
    else:
        monkeypatch.setenv(stdio.SURFACE_ENV, env_value)
    monkeypatch.setattr(agent_mod, "GaiaAgentConfig", _Config)
    monkeypatch.setattr(agent_mod, "GaiaAgent", _no_agent)
    monkeypatch.setattr(agent_mod, "check_skill_set_selection", lambda: None)
    monkeypatch.setattr(stdio, "_configure_logging", lambda out, dev=False: None)
    monkeypatch.setattr(
        stdio, "_exit_cleanly", lambda out: (_ for _ in ()).throw(_Stop())
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("hello\n"))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    try:
        stdio.main(["--history-file", str(tmp_path / "h.sqlite3")])
    except (_Stop, SystemExit):
        pass
    return seen.get("surface"), out.getvalue()


def test_the_terminal_apps_wire_tells_the_agent_it_serves_the_terminal_app(
    tmp_path, monkeypatch
):
    """The TUI starts the agent over stdio and sets nothing: that is the terminal app."""
    assert _stdio_surface(tmp_path, monkeypatch, None)[0] == "tui"


def test_a_messaging_bridge_is_not_answered_as_the_terminal_app(tmp_path, monkeypatch):
    assert _stdio_surface(tmp_path, monkeypatch, "messaging")[0] == "messaging"
    result = _ask("turn off memory", surface="messaging")
    assert app_help.APP_HELP_CARD_KEY not in result
    assert {s["app"] for s in result["sections"]} >= {"GAIA desktop app"}


def test_an_unknown_surface_stops_the_agent_and_names_the_fix(tmp_path, monkeypatch):
    surface, out = _stdio_surface(tmp_path, monkeypatch, "phone")
    assert surface is None
    assert "GAIA_AGENT_SURFACE='phone' is not a front-end" in out


def test_the_catalog_leaves_out_its_own_help_about_help():
    """Those sections quote the very questions they describe and crowd out answers."""
    from gaia.agents.tools.app_help_sections import SECTIONS

    titles = [title for _app, title, _text in SECTIONS]
    assert not [t for t in titles if "Ask GAIA about the app" in t]
    assert not [t for t in titles if "Asking GAIA about the terminal app" in t]


def test_the_terminal_app_is_answered_from_its_own_guide():
    for topic in ("how do I reopen a session", "change theme"):
        sections = _ask(topic, surface="tui")["sections"]
        assert sections, topic
        assert {s["app"] for s in sections} == {"GAIA terminal app"}


@pytest.mark.parametrize("label", sorted(app_help.SETTINGS_TABS.values()))
def test_asking_about_any_settings_tab_answers(label):
    result = _ask(label)
    assert result["status"] == "success"
    assert result["sections"], label


@pytest.mark.parametrize(
    "question, expected",
    [
        ("Why is my CPU temperature missing?", ("20%", "Choose stats")),
        ("How do I show my CPU temperature?", ("Temp", "Choose stats")),
        ("How do I change from Celsius to Fahrenheit?", ("Choose stats", "°F")),
    ],
)
def test_temperature_help_explains_how_to_show_or_change_the_reading(
    question, expected
):
    sections = _ask(question)["sections"]
    assert any(all(term in s["text"] for term in expected) for s in sections)


def test_run_mode_opens_the_model_provider_tab():
    assert {"open": "settings.model"} in _items(
        _ask("how do I switch to cloud run mode")
    )
