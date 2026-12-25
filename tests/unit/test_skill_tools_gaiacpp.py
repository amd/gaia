# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A bundled skill never sends gaiacpp after a tool it doesn't have.

Loading a skill, gaiacpp says which of its *declared* tools are missing. So each
tool a skill's text names must exist there, or be declared.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from gaia.skills import parse_skill_file

ROOT = Path(__file__).resolve().parents[2]
SKILLS = sorted(p.parent for p in (ROOT / "hub" / "skills").glob("*/SKILL.md"))
GAIACPP = frozenset(
    json.loads((ROOT / "tests/fixtures/gaiacpp_tools.json").read_text("utf-8"))["tools"]
)

# Declared by a skill and missing from gaiacpp, which says so when it loads the
# skill. A new name here means a skill that works less well on the default agent.
MISSING_IN_GAIACPP = frozenset("""
    add_slide analyze_transcript browser_dialog browser_eval browser_logs
    browser_press browser_screenshot browser_viewport build_deck
    build_deck_from_markdown cancel_calendar_event chart_into_workbook
    check_calendar_availability check_mailbox_access create_calendar_event
    create_draft create_table deck_outline_from_markdown dev_server
    dictate_document discard_draft dump_document export_slide_image
    export_transcript fetch_rss forward_message generate_music
    generate_sound_effect get_file_info get_generation_history get_thread
    index_directory insert_data inventory_data_files
    list_audio_generation_models list_blueprints list_calendar_events
    list_connected_mailboxes list_drafts list_files list_inbox list_mail_folders
    list_tables list_waiting_on_you outline_from_blueprint query_data rag_status
    read_email refine_transcript reply_to_message request_user_input
    search_email send_draft send_now series_from_workbook show_checklist
    show_how_to show_itinerary show_loan_calculator show_recipe
    show_tip_calculator show_workout sign_in_cli summarize_document
    text_to_speech transcribe_media triage_logs update_calendar_event
    update_deck_prefs update_draft update_slide verify_deck verify_document
    verify_workbook
    """.split())
# Named only to say it isn't used.
RULED_OUT = {
    "analyze-recording": {"summarize_document"},
    "daily-brief": {"text_to_speech"},
}

NAME = r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+"


def _renamed() -> frozenset[str]:
    """Python tool names gaiacpp explains under its own names."""
    source = (ROOT / "cpp/src/skill_library.cpp").read_text("utf-8")
    table = re.search(r"kRenamed = \{(.*?)\};", source, re.S)
    assert table, "kRenamed moved out of skill_library.cpp"
    return frozenset(re.findall(r'"(\w+)"', table.group(1)))


def _python_tools() -> frozenset[str]:
    names: set[str] = set()
    for folder in (ROOT / "src/gaia", ROOT / "hub/agents/gaia/python/gaiapy"):
        for path in folder.rglob("*.py"):
            names.update(
                re.findall(
                    r"^\s*@tool\b.*?^\s*(?:async )?def (\w+)",
                    path.read_text("utf-8"),
                    re.S | re.M,
                )
            )
    return frozenset(names)


def undeclared(name: str, body: str, declared: set[str], known: frozenset[str]):
    """Tools ``body`` names that gaiacpp has not, and would not say so."""
    named = set(re.findall(rf"\b{NAME}\b", body)) & known
    prose = re.sub(r"```.*?```", "", body, flags=re.S)
    named |= set(re.findall(rf"\b({NAME})\(", prose))
    return sorted(named - GAIACPP - _renamed() - declared - RULED_OUT.get(name, set()))


def _declared(skill) -> set[str]:
    return {t.name for t in skill.gaia.tools} | set(skill.gaia.tools_required)


@pytest.fixture(scope="module")
def known() -> frozenset[str]:
    tools = _python_tools()
    assert {"search_web", "sign_in_cli", "query_documents"} <= tools
    return tools | {n for s in SKILLS for n in _declared(parse_skill_file(s))}


@pytest.mark.parametrize("skill_dir", SKILLS, ids=lambda p: p.name)
def test_every_tool_a_skill_names_exists_or_is_said_to_be_missing(skill_dir, known):
    skill = parse_skill_file(skill_dir)
    gone = undeclared(skill.name, skill.body, _declared(skill), known)
    assert not gone, (
        f"{skill.name} tells gaiacpp to use {', '.join(gone)}, which it doesn't "
        "have. Name a tool it has, or add the tool to tools_required so loading "
        "the skill says it is missing."
    )


def test_no_new_tool_goes_missing_from_gaiacpp():
    declared = {n for s in SKILLS for n in _declared(parse_skill_file(s))}
    assert declared - GAIACPP - _renamed() == MISSING_IN_GAIACPP


def test_the_check_sees_an_unknown_tool():
    known = frozenset({"sign_in_cli"})
    assert undeclared("x", "Use `sign_in_cli`.", set(), known) == ["sign_in_cli"]
    assert undeclared("x", "Call `look_at_page(url)`.", set(), known) == [
        "look_at_page"
    ]
    assert undeclared("x", "Use `sign_in_cli`.", {"sign_in_cli"}, known) == []
