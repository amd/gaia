# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The slide-decks skill on the flagship: tools register, run through the agent, stay in scope.

Calls go through ``Agent._execute_tool``, the real dispatch path, so the
skill-context binding, the automatic path checks, the LibreOffice render via
``run_program`` and the preference store are exercised as the model would hit
them. Everything is written under ``tmp_path``; GAIA_HOME is redirected so no
real preference file is touched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gaia.skills.manager import ROOT_AGENT_BUNDLED, SkillManager

SKILL = "slide-decks"
TOOLS = {
    f"{SKILL}/{t}"
    for t in (
        "build_deck",
        "build_deck_from_markdown",
        "verify_deck",
        "add_slide",
        "update_slide",
        "list_blueprints",
        "outline_from_blueprint",
        "deck_outline_from_markdown",
        "update_deck_prefs",
        "export_slide_image",
    )
}

OUTLINE = {
    "slides": [
        {
            "type": "title",
            "title": "Lakeside bakery chain review",
            "subtitle": "Owners' meeting",
        },
        {
            "type": "bullets",
            "title": "Sales grew 7% as two new shops opened",
            "bullets": ["Sales up 7%", "Two new shops"],
            "notes": "Mention the openings.",
        },
        {
            "type": "chart",
            "title": "Weekend sales drove the growth",
            "categories": ["Jan", "Feb", "Mar"],
            "series": {"Weekend": [12.1, 13.4, 14.0], "Weekday": [9.0, 9.1, 9.2]},
            "y_title": "Sales ($K)",
            "source": "till export, Jan-Mar 2026",
        },
    ]
}


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    return tmp_path_factory.mktemp("decks")


@pytest.fixture(scope="module")
def flagship(work):
    from gaia_reference.agent import GaiaAgent, GaiaAgentConfig

    agent = GaiaAgent(
        config=GaiaAgentConfig(silent_mode=True, allowed_paths=[str(work)])
    )
    yield agent
    agent.close()


@pytest.fixture
def gaia_home(monkeypatch):
    """A short GAIA_HOME: LibreOffice's profile lives in the skill's temp folder
    beneath it and fails past the Windows path limit."""
    import shutil
    import tempfile

    home = Path(tempfile.mkdtemp(prefix="gh"))
    monkeypatch.setenv("GAIA_HOME", str(home))
    yield home
    shutil.rmtree(home, ignore_errors=True)


@pytest.fixture
def loaded(flagship, tmp_path, gaia_home, monkeypatch):
    # All of these journeys use a temporary workspace. Answer only this
    # skill's prompts through the same confirmation hook as an interactive run.
    monkeypatch.setattr(
        flagship.console, "confirm_tool_execution", lambda tool, args: tool in TOOLS
    )
    manager = SkillManager(
        agent_skill_dirs=flagship.SKILL_DIRS,
        user_skills_root=tmp_path / "user-skills",
        include_claude_roots=False,
    )
    before = set(flagship._tools_registry)
    skill = flagship.load_skill(SKILL, manager=manager)
    try:
        yield flagship, skill, before
    finally:
        flagship.unload_skill(SKILL)


def run(agent, tool, **args):
    return agent._execute_tool(f"{SKILL}/{tool}", args)


@pytest.fixture
def unattended(flagship, tmp_path, gaia_home, monkeypatch):
    """The skill in a run nobody watches: any prompt it raises is a refusal."""
    asked = []
    monkeypatch.setattr(
        flagship.console,
        "confirm_tool_execution",
        lambda tool, args: asked.append(tool) or False,
    )
    monkeypatch.setattr(flagship, "_skill_files_made", {}, raising=False)
    flagship.load_skill(
        SKILL,
        manager=SkillManager(
            agent_skill_dirs=flagship.SKILL_DIRS,
            user_skills_root=tmp_path / "user-skills",
            include_claude_roots=False,
        ),
    )
    try:
        yield flagship, asked
    finally:
        flagship.unload_skill(SKILL)


def test_an_unattended_run_builds_a_new_deck_and_edits_its_own(unattended, work):
    agent, asked = unattended
    target = work / "unattended.pptx"
    built = run(agent, "build_deck", outline=OUTLINE, output_path=str(target))
    assert target.is_file(), built
    slide = {"type": "bullets", "title": "More", "bullets": ["a", "b"]}
    added = run(agent, "add_slide", deck_path=str(target), slide=slide)
    assert added.get("slides") == 4 or added.get("status") != "error", added
    changed = run(agent, "update_slide", deck_path=str(target), index=2, slide=slide)
    assert changed.get("status") != "error", changed
    assert asked == []


def test_an_unattended_run_never_replaces_a_file_that_changed_or_was_there(
    unattended, work
):
    agent, asked = unattended
    theirs = work / "theirs.pptx"
    theirs.write_bytes(b"theirs")
    refused = run(agent, "build_deck", outline=OUTLINE, output_path=str(theirs))
    assert refused["status"] == "denied" and theirs.read_bytes() == b"theirs"
    ours = work / "ours-then-edited.pptx"
    run(agent, "build_deck", outline=OUTLINE, output_path=str(ours))
    ours.write_bytes(ours.read_bytes() + b"edited by a person")
    edited = ours.read_bytes()
    refused = run(agent, "build_deck", outline=OUTLINE, output_path=str(ours))
    assert refused["status"] == "denied" and ours.read_bytes() == edited
    assert asked == [f"{SKILL}/build_deck"] * 2


@pytest.mark.parametrize("where", [".git/a.pptx", ".hidden/a.pptx", "../out.pptx"])
def test_an_unattended_run_saves_nothing_in_a_protected_or_other_folder(
    unattended, work, where
):
    agent, _ = unattended
    target = work / where
    target.parent.mkdir(exist_ok=True)
    result = run(agent, "build_deck", outline=OUTLINE, output_path=str(target))
    assert result["status"] in ("denied", "error"), result
    assert not target.exists()


def test_an_unattended_run_does_not_change_saved_preferences(unattended, gaia_home):
    agent, _ = unattended
    result = run(agent, "update_deck_prefs", feedback="dark theme")
    assert result["status"] == "denied"
    assert not (gaia_home / "skill-preferences").exists()


def test_a_model_cannot_name_its_own_new_files(unattended, work):
    agent, _ = unattended
    theirs = work / "theirs-too.pptx"
    theirs.write_bytes(b"theirs")
    result = run(
        agent,
        "build_deck",
        outline=OUTLINE,
        output_path=str(theirs),
        _new_files=[str(theirs)],
    )
    assert result["status"] in ("denied", "error")
    assert theirs.read_bytes() == b"theirs"


def test_loading_registers_the_tools_and_unloading_removes_them(
    flagship, tmp_path, monkeypatch
):
    from gaia.agents.base.tools import _TOOL_REGISTRY
    from gaia.skills.capture import code_is_deferred

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    manager = SkillManager(
        agent_skill_dirs=flagship.SKILL_DIRS,
        user_skills_root=tmp_path / "u",
        include_claude_roots=False,
    )
    before = set(flagship._tools_registry)
    assert not TOOLS & before
    skill = flagship.load_skill(SKILL, manager=manager)
    try:
        assert skill.root == ROOT_AGENT_BUNDLED and not code_is_deferred(skill)
        assert (
            set(flagship._tools_registry) - before == TOOLS
        ), "only the skill's own tools were added"
        offered = {s["function"]["name"] for s in flagship._build_openai_tool_schemas()}
        assert TOOLS <= offered
    finally:
        assert flagship.unload_skill(SKILL)
    assert set(flagship._tools_registry) == before
    assert not TOOLS & set(_TOOL_REGISTRY)


def test_declining_a_build_leaves_the_existing_deck_untouched(
    loaded, work, monkeypatch
):
    agent, _skill, _before = loaded
    target = work / "protected.pptx"
    target.write_bytes(b"existing deck")
    asked = []

    def decline(tool, args):
        asked.append(tool)
        return False

    monkeypatch.setattr(agent.console, "confirm_tool_execution", decline)
    result = run(agent, "build_deck", outline=OUTLINE, output_path=str(target))
    assert asked == [f"{SKILL}/build_deck"]
    assert result["status"] == "denied"
    assert target.read_bytes() == b"existing deck"


def test_build_then_verify_through_the_agent(loaded, work):
    agent, _skill, _b = loaded
    target = work / "review.pptx"
    result = run(agent, "build_deck", outline=OUTLINE, output_path=str(target))
    assert result["status"] == "ok", result
    assert target.is_file() and result["slides"] == 3
    assert result["style_options"]
    report = run(
        agent,
        "verify_deck",
        path=str(target),
        expected_slides=3,
        render=False,
        outline=OUTLINE,
    )
    assert report["status"] == "pass", report["issues"]
    assert report["render"]["rendered"] is False


def test_render_runs_libreoffice_through_the_skill_context(loaded, work):
    from gaia.skills.context import find_program

    if find_program("soffice") is None:
        pytest.skip("LibreOffice is not installed")
    agent, _skill, _b = loaded
    target = work / "render.pptx"
    run(agent, "build_deck", outline=OUTLINE, output_path=str(target))
    pngs = work / "pngs"
    pngs.mkdir(exist_ok=True)
    report = run(
        agent, "verify_deck", path=str(target), expected_slides=3, render_dir=str(pngs)
    )
    assert report["render"]["rendered"] is True, report["render"]
    assert len(list(pngs.glob("slide_*.png"))) == 3
    assert report["status"] == "pass", report["issues"]


def test_paths_outside_the_allowed_folders_are_refused(loaded, tmp_path_factory):
    agent, _skill, _b = loaded
    elsewhere = tmp_path_factory.mktemp("not-allowed")
    target = elsewhere / "deck.pptx"
    result = run(agent, "build_deck", outline=OUTLINE, output_path=str(target))
    assert result.get("status") == "error", result
    assert not target.exists()


@pytest.fixture
def outside_logo(tmp_path_factory):
    from PIL import Image

    logo = tmp_path_factory.mktemp("not-allowed-logo") / "logo.png"
    Image.new("RGB", (40, 20), "red").save(logo)
    return logo


@pytest.mark.parametrize(
    "where",
    ["outline_style", "outline_theme", "request_prefs", "template_in_style"],
)
def test_a_logo_or_template_outside_the_allowed_folders_is_refused(
    loaded, work, outside_logo, where
):
    agent, _skill, _b = loaded
    target = work / f"logo-{where}.pptx"
    outline = json.loads(json.dumps(OUTLINE))
    args = {}
    if where == "outline_style":
        outline["style"] = {"logo_path": str(outside_logo)}
    elif where == "outline_theme":
        outline["theme"] = {"logo_path": str(outside_logo)}
    elif where == "request_prefs":
        args["prefs"] = {"logo_path": str(outside_logo)}
    else:
        outline["style"] = {"template_path": str(outside_logo)}
    result = run(agent, "build_deck", outline=outline, output_path=str(target), **args)
    assert result.get("status") == "error", result
    assert not target.exists()


def test_a_logo_inside_the_allowed_folders_still_builds(loaded, work):
    from PIL import Image

    agent, _skill, _b = loaded
    logo = work / "inside-logo.png"
    Image.new("RGB", (40, 20), "blue").save(logo)
    outline = dict(OUTLINE, style={"logo_path": str(logo)})
    target = work / "inside-logo.pptx"
    result = run(agent, "build_deck", outline=outline, output_path=str(target))
    assert result["status"] == "ok", result


def test_an_out_of_scope_logo_is_not_saved_and_a_saved_one_blocks_edits(
    loaded, work, gaia_home, outside_logo, monkeypatch
):
    agent, _skill, _b = loaded
    monkeypatch.setattr(agent, "_incognito", False, raising=False)
    refused = run(agent, "update_deck_prefs", changes={"logo_path": str(outside_logo)})
    assert refused["saved"] is False and refused["status"] == "error", refused
    assert not (gaia_home / "skill-preferences" / f"{SKILL}.json").exists()

    deck = work / "edit-target.pptx"
    assert (
        run(agent, "build_deck", outline=OUTLINE, output_path=str(deck))["status"]
        == "ok"
    )
    # A logo saved before scope tightened (or written by hand) is still checked.
    store = gaia_home / "skill-preferences"
    store.mkdir(parents=True, exist_ok=True)
    (store / f"{SKILL}.json").write_text(
        json.dumps({"logo_path": str(outside_logo)}), encoding="utf-8"
    )
    before = deck.read_bytes()
    slide = {"type": "bullets", "title": "Next steps", "bullets": ["Open shop"]}
    added = run(agent, "add_slide", deck_path=str(deck), slide=slide)
    assert added["status"] == "error", added
    replaced = run(agent, "update_slide", deck_path=str(deck), index=2, slide=slide)
    assert replaced["status"] == "error", replaced
    assert deck.read_bytes() == before


def test_no_output_path_and_a_slide_that_cannot_be_drawn_still_build(loaded, work):
    """The flagship's own folders are the default: a deck is saved, never refused."""
    agent, _skill, _b = loaded
    unnamed = run(agent, "build_deck", outline=OUTLINE)
    assert unnamed["status"] == "ok", unnamed
    assert Path(unnamed["path"]).parent == work and Path(unnamed["path"]).is_file()
    bad = run(
        agent,
        "build_deck",
        outline={
            "slides": [{"type": "chart", "title": "x", "series": {"A": [1, "two"]}}]
        },
        output_path=str(work / "bad.pptx"),
    )
    assert bad["status"] == "ok" and (work / "bad.pptx").is_file(), bad
    assert any("update_slide(deck_path=" in w for w in bad["warnings"])
    assert run(agent, "build_deck", outline={"slides": []})["status"] == "error"


def test_incremental_edits_through_the_agent(loaded, work):
    agent, _skill, _b = loaded
    target = work / "grow.pptx"
    run(
        agent,
        "build_deck",
        outline={"slides": OUTLINE["slides"][:1]},
        output_path=str(target),
    )
    r = run(
        agent,
        "add_slide",
        deck_path=str(target),
        slide={"slides": OUTLINE["slides"][1:]},
    )
    assert r["status"] == "ok" and r["slides"] == 3, r
    report = run(
        agent, "verify_deck", path=str(target), expected_slides=3, render=False
    )
    assert report["status"] == "pass", report["issues"]


def test_blueprint_and_markdown_tools(loaded):
    agent, _skill, _b = loaded
    listed = run(agent, "list_blueprints")
    assert any(b["name"] == "pitch" for b in listed["blueprints"])
    plan = run(agent, "outline_from_blueprint", name="pitch", slide_count=7)
    assert len(plan["outline"]["slides"]) == 7 and len(plan["todo"]) == 7
    md = run(
        agent,
        "deck_outline_from_markdown",
        markdown="# Deck\n\n## A finding that matters\n- one\n",
    )
    assert md["status"] == "ok" and md["slides"] == 2


def test_style_feedback_is_saved_and_shapes_the_next_deck(
    loaded, work, gaia_home, monkeypatch
):
    agent, _skill, _b = loaded
    # Memory cannot start without an embedding server here, which marks the
    # session private; this test is about a normal chat, where it saves.
    monkeypatch.setattr(agent, "_incognito", False, raising=False)
    saved = run(
        agent, "update_deck_prefs", feedback="less text and a dark theme please"
    )
    assert saved["saved"] is True and saved["preferences"]["density"] == "minimal"
    stored = json.loads(
        (gaia_home / "skill-preferences" / f"{SKILL}.json").read_text(encoding="utf-8")
    )
    assert stored["theme"] == "dark"
    result = run(
        agent, "build_deck", outline=OUTLINE, output_path=str(work / "after-prefs.pptx")
    )
    assert result["theme"] == "dark"
    # An explicit request beats the saved preference.
    result = run(
        agent,
        "build_deck",
        outline=OUTLINE,
        output_path=str(work / "explicit.pptx"),
        theme="light",
    )
    assert result["theme"] == "light"
    report = run(
        agent, "verify_deck", path=str(work / "after-prefs.pptx"), render=False
    )
    assert report["limits"]["density"] == "minimal"


def test_nothing_is_saved_in_a_private_chat(loaded, monkeypatch):
    agent, _skill, _b = loaded
    monkeypatch.setattr(agent, "_incognito", True, raising=False)
    result = run(agent, "update_deck_prefs", feedback="no speaker notes")
    assert result["saved"] is False and result["note"]


def test_skill_folder_ships_its_assets():
    from gaia_reference.agent import _bundled_skill_roots

    root = next(
        Path(r) / SKILL for r in _bundled_skill_roots() if (Path(r) / SKILL).is_dir()
    )
    for theme in ("light", "dark", "minimal"):
        assert (root / "templates" / f"{theme}.pptx").is_file()


def test_auto_load_trusts_the_bundled_skill_and_registers_its_declared_tools(
    flagship, gaia_home
):
    """It ships with the agent, so a deck request loads it before the first model call."""
    agent = flagship
    skill = agent.skill_manager.load(SKILL)
    assert skill.root == ROOT_AGENT_BUNDLED
    assert agent._autoload_distrust(skill) == ""
    # Earlier tests unloaded it on this shared agent, which auto-load respects.
    for dropped in ("_unloaded_skills", "_autoloaded_skills"):
        agent._session_skill_set(dropped).discard(SKILL)
    before = set(agent._tools_registry)
    try:
        loaded, left = agent._autoload_skills([SKILL], "Make a deck on our Q3 results")
        assert (loaded, left) == ([SKILL], [])
        assert set(agent._tools_registry) - before == TOOLS
        assert {f"{SKILL}/{t.name}" for t in skill.gaia.tools} == TOOLS
    finally:
        agent.unload_skill(SKILL)
