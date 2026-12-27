# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A repository's ``.claude/skills`` reach the model only once the user trusts it.

A cloned repo's skills are its author's instructions. gaiacpp leaves the
project's skill root out unless ``project_trust.json`` says ``trusted``
(``SkillLibrary::defaultRoots``); a declined folder and one never asked about
both answer "no such skill". The flagship matches that in ``list_skills`` and
``load_skill``, and explains the trust requirement for the current surface. Skills
from GAIA itself and from ``~/.gaia/skills`` are not the repo's, so trust does
not touch them.

Run in ``auto`` with a local model: the case where no prompt asks about trust.
"""

from __future__ import annotations

import pytest

from gaia.agents.base import project_map
from gaia.project_context import PROJECT_CONTEXT_ENV
from gaia.project_trust import DECLINED, TRUSTED, remember_folder_trust

pytestmark = pytest.mark.usefixtures("user_terminal")

BODY = "ZZ-REPO-SKILL-BODY-ZZ"
USER_BODY = "ZZ-USER-SKILL-BODY-ZZ"


def _skill(folder, name, body):
    folder = folder / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Steps for {name}.\n---\n\n{body}\n",
        encoding="utf-8",
    )


@pytest.fixture
def repo(monkeypatch, tmp_path):
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    _skill(root / ".claude" / "skills", "demo", BODY)
    monkeypatch.setenv(project_map.PROJECT_ROOT_ENV, str(root))
    monkeypatch.delenv(PROJECT_CONTEXT_ENV, raising=False)
    project_map.clear_project_map_cache()
    yield root
    project_map.clear_project_map_cache()


def _tool(agent, tool_name, **kwargs):
    return agent._tools_registry[tool_name]["function"](**kwargs)


def _listed(agent):
    return {s["name"]: s for s in _tool(agent, "list_skills")["skills"]}


def _refused(agent, folder):
    result = _tool(agent, "load_skill", name="demo")
    assert result["status"] == "error", result
    assert result["error_type"] == "SkillNotFoundError"
    assert str(folder) in result["error"]
    assert "demo" not in agent.loaded_skills
    assert BODY not in agent._prompt_text()
    listing = _tool(agent, "list_skills")
    assert "demo" not in {s["name"] for s in listing["skills"]}
    withheld = listing["project_skills_withheld"]
    assert str(folder) in withheld
    if agent.config.surface == "agent_ui":
        assert "withheld 1 project skill" in withheld
        assert "untrusted" in withheld and "untrusted" in result["error"]
        assert "gaia trust add" not in str(listing) + str(result)
    else:
        assert "gaia trust add" in result["error"]
        assert "gaia trust add" in withheld


def test_a_trusted_folder_s_skill_is_listed_and_loads(repo, flagship):
    remember_folder_trust(repo, TRUSTED)
    agent, _model, _doc = flagship
    assert _listed(agent)["demo"]["root"] == "claude-project"
    result = _tool(agent, "load_skill", name="demo")
    assert result["status"] == "success", result
    assert BODY in agent._prompt_text()


@pytest.mark.parametrize("surface", ["cli", "agent_ui"])
def test_a_declined_folder_s_skill_is_not_found_and_names_the_fix(
    repo, flagship, surface
):
    remember_folder_trust(repo, DECLINED)
    agent, _model, _doc = flagship
    agent.config.surface = surface
    _refused(agent, repo)


def test_a_folder_never_asked_about_is_treated_as_untrusted(repo, flagship):
    """gaiacpp's projectTrusted is false with no entry; so is ours."""
    agent, _model, _doc = flagship
    _refused(agent, repo)


def test_trusting_the_folder_mid_chat_lets_the_skill_load(repo, flagship):
    agent, _model, _doc = flagship
    _refused(agent, repo)
    remember_folder_trust(repo, TRUSTED)  # what `gaia trust add` writes
    assert _tool(agent, "load_skill", name="demo")["status"] == "success"


def test_a_skills_folder_outside_any_repo_needs_trust_too(
    monkeypatch, make_flagship, tmp_path
):
    monkeypatch.delenv(project_map.PROJECT_ROOT_ENV, raising=False)
    monkeypatch.delenv(PROJECT_CONTEXT_ENV, raising=False)
    project_map.clear_project_map_cache()
    work = tmp_path / "loose"
    _skill(work / ".claude" / "skills", "demo", BODY)
    agent, _model, _doc = make_flagship(work)
    _refused(agent, work)
    remember_folder_trust(work, TRUSTED)
    assert _tool(agent, "load_skill", name="demo")["status"] == "success"


def test_user_and_bundled_skills_load_in_a_declined_folder(repo, flagship, tmp_path):
    remember_folder_trust(repo, DECLINED)
    _skill(tmp_path / "home" / "skills", "my-notes", USER_BODY)
    agent, _model, _doc = flagship
    listed = _listed(agent)
    assert listed["my-notes"]["root"] == "user"
    assert any(s["root"] == "agent-bundled" for s in listed.values())
    assert _tool(agent, "load_skill", name="my-notes")["status"] == "success"
    assert USER_BODY in agent._prompt_text()


def test_project_context_full_is_the_user_s_own_say_so(repo, flagship):
    """The setting that lists the repo's skills in the prompt also lets them load."""
    remember_folder_trust(repo, DECLINED)
    agent, _model, _doc = flagship
    agent.config.project_context = "full"
    assert _tool(agent, "load_skill", name="demo")["status"] == "success"
