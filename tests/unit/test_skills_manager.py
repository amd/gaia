# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Unit tests for skill discovery, precedence, permissions, tool registration, and
``Agent.load_skill`` (issue #888).

Every test runs from a cold state: roots live under ``tmp_path`` and the real
``~/.gaia/skills`` / ``~/.claude/skills`` are never read or written.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.skills import (
    Permission,
    SkillManager,
    SkillNotFoundError,
    SkillPermissionError,
    SkillValidationError,
    connector_requirements,
    refuse_unbridged_permissions,
    register_skill_tools,
    unregister_skill_tools,
    user_skills_dir,
)
from gaia.skills.manager import (
    ROOT_AGENT_BUNDLED,
    ROOT_CLAUDE_IMPORT,
    ROOT_USER,
)
from tests.unit.skills_helpers import copy_fixture, isolated_manager, write_skill_dir

pytestmark = pytest.mark.usefixtures("user_terminal")


@pytest.fixture
def roots(tmp_path):
    """Three empty, isolated discovery roots."""
    agent = tmp_path / "agent-pkg" / "skills"
    user = tmp_path / "gaia-home" / "skills"
    claude = tmp_path / "claude" / "skills"
    for path in (agent, user, claude):
        path.mkdir(parents=True)
    return {"agent": agent, "user": user, "claude": claude}


def make_manager(roots):
    return SkillManager(
        agent_skill_dirs=[roots["agent"]],
        user_skills_root=roots["user"],
        claude_skill_dirs=[roots["claude"]],
    )


# ----------------------------------------------------------------------
# Discovery + roots
# ----------------------------------------------------------------------


def test_cold_state_discovers_nothing(roots):
    manager = make_manager(roots)
    assert manager.list_skills() == []
    assert manager.discovery_errors == {}


def test_root_order_is_agent_then_user_then_claude(roots):
    labels = [r.label for r in make_manager(roots).roots]
    assert labels == [ROOT_AGENT_BUNDLED, ROOT_USER, ROOT_CLAUDE_IMPORT]


def test_only_three_roots_in_v1(tmp_path):
    """Project-local ./.gaia/skills and the registry-lock root are deferred."""
    manager = isolated_manager(tmp_path)
    paths = [str(r.path) for r in manager.roots]
    assert not any(p.endswith("/.gaia/skills") and "gaia-home" not in p for p in paths)
    assert len(manager.roots) == 2  # user + one claude root when no agent dirs


def test_user_root_honors_gaia_config_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path / "custom"))
    assert user_skills_dir() == tmp_path / "custom" / "skills"


def test_user_root_honors_gaia_home_over_config_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "portable"))
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path / "custom"))
    assert user_skills_dir() == tmp_path / "portable" / "skills"


def test_user_root_ignores_a_blank_gaia_home(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", "  ")
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert user_skills_dir() == tmp_path / ".gaia" / "skills"


def test_discovers_skills_from_every_root(roots):
    copy_fixture("bare-standard", roots["user"])
    copy_fixture("web-search", roots["agent"])
    copy_fixture("incident-review", roots["claude"], as_name="incident-review")

    manager = make_manager(roots)
    found = {s.name: s.root for s in manager.list_skills()}
    assert found == {
        "bare-standard": ROOT_USER,
        "web-search": ROOT_AGENT_BUNDLED,
        "incident-review": ROOT_CLAUDE_IMPORT,
    }


def test_claude_import_is_read_only(roots):
    copy_fixture("incident-review", roots["claude"])
    skill = make_manager(roots).get("incident-review")
    assert skill.read_only is True
    assert skill.root == ROOT_CLAUDE_IMPORT
    # A bare Claude Code skill imports as instruction-only with safe defaults.
    assert skill.is_instruction_only
    assert skill.security_tier == "experimental"


def test_claude_skill_with_allowed_tools_is_not_granted_permissions(roots):
    copy_fixture("incident-review", roots["claude"])
    skill = make_manager(roots).load("incident-review")
    assert skill.extra_fields["allowed-tools"] == "Read, Write, Bash"
    assert skill.gaia.permissions == []


# ----------------------------------------------------------------------
# Precedence — acceptance criterion #7
# ----------------------------------------------------------------------


def test_lower_precedence_root_never_overrides(roots):
    """Same name in all three roots: the agent-bundled copy wins."""
    for root, description in (
        ("agent", "AGENT copy"),
        ("user", "USER copy"),
        ("claude", "CLAUDE copy"),
    ):
        write_skill_dir(
            roots[root],
            "shared",
            f"---\nname: shared\ndescription: {description}\n---\n\n# {description}\n",
        )

    manager = make_manager(roots)
    winner = manager.get("shared")
    assert winner.root == ROOT_AGENT_BUNDLED
    assert winner.description == "AGENT copy"

    shadowed = {s.root for s in manager.shadowed("shared")}
    assert shadowed == {ROOT_USER, ROOT_CLAUDE_IMPORT}
    assert manager.load("shared").body.strip() == "# AGENT copy"


def test_user_root_beats_claude_import(roots):
    for root, description in (("user", "USER copy"), ("claude", "CLAUDE copy")):
        write_skill_dir(
            roots[root],
            "shared",
            f"---\nname: shared\ndescription: {description}\n---\n\nbody\n",
        )
    manager = make_manager(roots)
    assert manager.get("shared").root == ROOT_USER
    assert [s.root for s in manager.shadowed("shared")] == [ROOT_CLAUDE_IMPORT]


def test_shadowed_skills_are_listed_once(roots):
    for root in ("agent", "user"):
        write_skill_dir(
            roots[root], "shared", "---\nname: shared\ndescription: d\n---\n\nbody\n"
        )
    manager = make_manager(roots)
    assert [s.name for s in manager.list_skills()] == ["shared"]


# ----------------------------------------------------------------------
# Errors + caching
# ----------------------------------------------------------------------


def test_missing_skill_raises_with_actionable_message(roots):
    copy_fixture("bare-standard", roots["user"])
    manager = make_manager(roots)
    with pytest.raises(SkillNotFoundError) as excinfo:
        manager.load("no-such-skill")
    message = str(excinfo.value)
    assert "gaia skill create no-such-skill" in message
    assert "bare-standard" in message  # lists what IS available


def test_invalid_skill_is_reported_not_silently_dropped(roots):
    copy_fixture("bare-standard", roots["user"])
    write_skill_dir(roots["user"], "broken", "not a skill file\n")

    manager = make_manager(roots)
    assert [s.name for s in manager.list_skills()] == ["bare-standard"]
    errors = manager.discovery_errors
    assert len(errors) == 1
    assert "broken" in next(iter(errors))
    with pytest.raises(SkillNotFoundError) as exc:
        manager.load("broken")
    assert "gaia skill list" in str(exc.value)
    assert "couldn't read 1 skill folder" in exc.value.app_message
    assert "gaia skill" not in exc.value.app_message


def test_invalid_claude_import_warns_once_and_is_tagged_as_import(roots):
    write_skill_dir(roots["claude"], "theirs", "not a skill file\n")
    write_skill_dir(roots["user"], "mine", "not a skill file\n")

    with (
        patch("gaia.skills.manager.log") as log,
        patch("gaia.skills.manager._WARNED_IMPORT_ERRORS", set()),
    ):
        manager = make_manager(roots)
        manager.reload()
        manager.reload()
        make_manager(roots).reload()

    assert len(manager.discovery_errors) == 2
    assert list(manager.import_discovery_errors) == [str(roots["claude"] / "theirs")]
    assert log.warning.call_count == 1  # the import, once across rescans
    assert log.error.call_count == 3  # the user's own skill, every rescan


# ----------------------------------------------------------------------
# Claude Code plugins' skills
# ----------------------------------------------------------------------


def _skill_text(name: str, description: str, body: str = "Steps.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n"


@pytest.fixture
def claude_home(tmp_path, monkeypatch):
    """A HOME whose Claude Code has one enabled and one disabled plugin."""
    home = tmp_path / "home"
    cache = home / ".claude" / "plugins" / "cache" / "market"
    garden = cache / "garden-kit" / "1.0.0"
    write_skill_dir(
        garden / "skills",
        "plant-care",
        _skill_text("plant-care", "Care for a houseplant.", "PLANT-CARE-BODY"),
    )
    old = cache / "old-tools" / "0.1.0"
    write_skill_dir(old / "skills", "legacy", _skill_text("legacy", "Old reports."))
    # A plugin whose manifest points at a root SKILL.md, as humanizer's does.
    solo = cache / "solo" / "2.0.0"
    write_skill_dir(solo.parent, "2.0.0", _skill_text("solo", "One skill."))
    (solo / ".claude-plugin").mkdir()
    (solo / ".claude-plugin" / "plugin.json").write_text(
        '{"name": "solo", "skills": ["./"]}', encoding="utf-8"
    )
    registry = home / ".claude" / "plugins" / "installed_plugins.json"
    registry.write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    f"{name}@market": [{"scope": "user", "installPath": str(path)}]
                    for name, path in (
                        ("garden-kit", garden),
                        ("old-tools", old),
                        ("solo", solo),
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    (home / ".claude" / "settings.json").write_text(
        json.dumps(
            {"enabledPlugins": {"garden-kit@market": True, "old-tools@market": False}}
        ),
        encoding="utf-8",
    )
    write_skill_dir(
        home / ".claude" / "skills", "notes", _skill_text("notes", "Take notes.")
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(tmp_path)
    return home


def default_manager(tmp_path):
    return SkillManager(user_skills_root=tmp_path / "gaia-home" / "skills")


def test_enabled_plugins_skills_are_named_as_claude_code_names_them(
    claude_home, tmp_path
):
    manager = default_manager(tmp_path)

    skills = {s.name: s for s in manager.list_skills()}
    assert sorted(skills) == ["garden-kit:plant-care", "notes", "solo:solo"]
    plant = skills["garden-kit:plant-care"]
    assert (plant.root, plant.read_only) == (ROOT_CLAUDE_IMPORT, True)
    loaded = manager.load("garden-kit:plant-care")
    assert loaded.name == "garden-kit:plant-care"
    assert "PLANT-CARE-BODY" in loaded.body


def test_a_one_skill_plugin_in_its_version_folder_logs_no_warning(
    claude_home, tmp_path
):
    with patch("gaia.skills.format.log") as log:
        skills = {s.name: s for s in default_manager(tmp_path).list_skills()}

    assert skills["solo:solo"].description == "One skill."
    log.warning.assert_not_called()


def test_a_projects_settings_turn_plugins_on_and_off_over_the_users(
    claude_home, tmp_path
):
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "settings.json").write_text(
        json.dumps(
            {"enabledPlugins": {"garden-kit@market": False, "old-tools@market": True}}
        ),
        encoding="utf-8",
    )
    manager = SkillManager(
        user_skills_root=tmp_path / "gaia-home" / "skills", project_dir=project
    )
    assert "garden-kit:plant-care" not in {s.name for s in manager.list_skills()}
    assert "old-tools:legacy" in {s.name for s in manager.list_skills()}

    (project / ".claude" / "settings.local.json").write_text(
        json.dumps({"enabledPlugins": {"garden-kit@market": True}}), encoding="utf-8"
    )
    names = {s.name for s in manager.reload().values()}
    assert {"garden-kit:plant-care", "old-tools:legacy"} <= names

    (project / ".claude" / "settings.local.json").write_text("[", encoding="utf-8")
    with patch("gaia.skills.manager._WARNED_IMPORT_ERRORS", set()):
        names = {s.name for s in manager.reload().values()}
    assert not any(":" in name for name in names)


def test_an_untrusted_project_adds_no_skills_and_no_plugin_settings(
    claude_home, tmp_path
):
    project = tmp_path / "project"
    write_skill_dir(project / ".claude" / "skills", "demo", _skill_text("demo", "D."))
    (project / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"old-tools@market": True}}), encoding="utf-8"
    )
    trusted = {"value": False}
    asked = []

    def project_trusted(folder):
        asked.append(folder)
        return trusted["value"]

    manager = SkillManager(
        user_skills_root=tmp_path / "gaia-home" / "skills",
        project_dir=project,
        project_trusted=project_trusted,
    )
    names = {s.name for s in manager.list_skills()}
    assert "demo" not in names and "old-tools:legacy" not in names
    assert {"notes", "garden-kit:plant-care"} <= names
    assert asked[0] == project
    assert manager.withheld_project_folder() == project
    assert manager.withheld_project_skills() == ["demo"]
    with pytest.raises(SkillNotFoundError) as exc:
        manager.load("demo")
    assert str(project) in str(exc.value) and "gaia trust add" in str(exc.value)
    assert "untrusted" in exc.value.app_message
    assert "gaia trust add" not in exc.value.app_message
    with pytest.raises(SkillNotFoundError, match="gaia skill create"):
        manager.load("nothing-like-it")

    trusted["value"] = True
    names = {s.name for s in manager.reload().values()}
    assert {"demo", "old-tools:legacy"} <= names
    assert manager.withheld_project_skills() == []


def _settings_only_project(tmp_path, filename):
    """A project whose only Claude Code file turns the disabled plugin on."""
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / filename).write_text(
        json.dumps({"enabledPlugins": {"old-tools@market": True}}), encoding="utf-8"
    )
    return project


@pytest.mark.parametrize("filename", ["settings.json", "settings.local.json"])
def test_an_untrusted_project_with_only_settings_turns_no_plugin_on(
    claude_home, tmp_path, filename
):
    project = _settings_only_project(tmp_path, filename)
    trusted = {"value": False}
    manager = SkillManager(
        user_skills_root=tmp_path / "gaia-home" / "skills",
        project_dir=project,
        project_trusted=lambda folder: trusted["value"],
    )

    names = {s.name for s in manager.list_skills()}
    assert "old-tools:legacy" not in names
    assert {"notes", "garden-kit:plant-care"} <= names
    assert manager.withheld_project_folder() == project
    assert manager.withheld_project_skills() == []
    with pytest.raises(SkillNotFoundError, match="gaia skill create"):
        manager.load("old-tools:legacy")

    trusted["value"] = True
    assert "old-tools:legacy" in {s.name for s in manager.reload().values()}
    assert manager.withheld_project_folder() is None


def test_a_trusted_project_with_only_settings_turns_its_plugins_on(
    claude_home, tmp_path
):
    project = _settings_only_project(tmp_path, "settings.json")
    manager = SkillManager(
        user_skills_root=tmp_path / "gaia-home" / "skills",
        project_dir=project,
        project_trusted=lambda folder: True,
    )

    assert "old-tools:legacy" in {s.name for s in manager.list_skills()}
    assert manager.withheld_project_folder() is None


def test_a_project_with_no_claude_files_is_never_asked_about(claude_home, tmp_path):
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    (project / ".claude" / "agents.json").write_text("{}", encoding="utf-8")
    asked = []
    manager = SkillManager(
        user_skills_root=tmp_path / "gaia-home" / "skills",
        project_dir=project,
        project_trusted=lambda folder: asked.append(folder) or False,
    )

    assert manager.withheld_project_folder() is None
    assert {"notes", "garden-kit:plant-care"} <= {s.name for s in manager.list_skills()}
    assert asked == []


def test_the_home_folder_is_never_withheld_even_untrusted(claude_home, tmp_path):
    asked = []
    manager = SkillManager(
        user_skills_root=tmp_path / "gaia-home" / "skills",
        project_dir=claude_home,
        project_trusted=lambda folder: asked.append(folder) or False,
    )

    assert manager.withheld_project_folder() is None
    names = {s.name for s in manager.list_skills()}
    assert {"notes", "garden-kit:plant-care"} <= names
    assert asked == []


def test_no_plugin_registry_means_no_plugin_skills(claude_home, tmp_path):
    (claude_home / ".claude" / "plugins" / "installed_plugins.json").unlink()

    with patch("gaia.skills.manager.log") as log:
        names = [s.name for s in default_manager(tmp_path).list_skills()]

    assert names == ["notes"]
    log.warning.assert_not_called()


def test_a_broken_plugin_registry_is_named_and_the_rest_still_list(
    claude_home, tmp_path
):
    registry = claude_home / ".claude" / "plugins" / "installed_plugins.json"
    registry.write_text("{not json", encoding="utf-8")

    with (
        patch("gaia.skills.manager.log") as log,
        patch("gaia.skills.manager._WARNED_IMPORT_ERRORS", set()),
    ):
        names = [s.name for s in default_manager(tmp_path).list_skills()]

    assert names == ["notes"]
    assert log.warning.call_count == 1
    assert str(registry) in log.warning.call_args.args[1]


def test_reload_picks_up_a_new_skill(roots):
    manager = make_manager(roots)
    assert manager.list_skills() == []
    copy_fixture("bare-standard", roots["user"])
    assert manager.list_skills() == []  # cached
    assert [s.name for s in manager.reload().values()] == ["bare-standard"]


def test_resource_path_resolves_bundled_files(roots):
    skill_dir = copy_fixture("web-search", roots["user"])
    (skill_dir / "reference").mkdir()
    (skill_dir / "reference" / "syntax.md").write_text("# Syntax\n", encoding="utf-8")

    manager = make_manager(roots)
    assert manager.resource_path("web-search", "reference/syntax.md").is_file()


def test_resource_path_rejects_traversal(roots):
    copy_fixture("web-search", roots["user"])
    manager = make_manager(roots)
    with pytest.raises(SkillValidationError, match="escapes skill"):
        manager.resource_path("web-search", "../../etc/passwd")


def test_resource_path_rejects_missing_file(roots):
    copy_fixture("web-search", roots["user"])
    with pytest.raises(SkillValidationError, match="no resource"):
        make_manager(roots).resource_path("web-search", "nope.md")


# ----------------------------------------------------------------------
# Permissions — acceptance criterion #5
# ----------------------------------------------------------------------


def test_local_capability_permission_is_refused_with_an_actionable_error():
    permissions = [Permission.parse("filesystem:write", skill_name="x")]
    with pytest.raises(SkillPermissionError) as excinfo:
        refuse_unbridged_permissions(permissions, skill_name="x")
    message = str(excinfo.value)
    assert "deferred to a later phase" in message
    assert "filesystem" in message
    assert "issues/2863" in message  # the open sandbox issue, where to look next


@pytest.mark.parametrize(
    "permission",
    [
        "filesystem:read",
        "shell:execute",
        "database:write",
        "desktop:control",
        "env:read",
    ],
)
def test_every_local_capability_domain_is_refused(permission):
    parsed = [Permission.parse(permission, skill_name="x")]
    with pytest.raises(SkillPermissionError):
        refuse_unbridged_permissions(parsed, skill_name="x")


@pytest.mark.parametrize(
    "permission",
    ["network:read", "network:write:*.brave.com", "mcp:connect:mcp-tavily"],
)
def test_connector_bridged_permissions_are_allowed(permission):
    parsed = [Permission.parse(permission, skill_name="x")]
    refuse_unbridged_permissions(parsed, skill_name="x")  # must not raise


def test_network_permission_resolves_to_a_connector_requirement():
    parsed = [Permission.parse("network:read:*.brave.com", skill_name="web-search")]
    (requirement,) = connector_requirements(parsed, skill_name="web-search")
    assert requirement.connector_id == "network"
    assert requirement.scopes == ("read:*.brave.com",)
    assert "web-search" in requirement.reason


def test_mcp_permission_resolves_to_the_named_connector():
    parsed = [Permission.parse("mcp:connect:mcp-tavily", skill_name="research")]
    (requirement,) = connector_requirements(parsed, skill_name="research")
    assert requirement.connector_id == "mcp-tavily"


def test_unscoped_mcp_connect_fails_loudly():
    parsed = [Permission.parse("mcp:connect", skill_name="research")]
    with pytest.raises(SkillValidationError, match="without naming a connector"):
        connector_requirements(parsed, skill_name="research")


def test_mcp_connect_to_an_unknown_connector_fails_loudly():
    parsed = [Permission.parse("mcp:connect:not-a-connector", skill_name="research")]
    with pytest.raises(SkillValidationError, match="no connector with id"):
        connector_requirements(parsed, skill_name="research")


def test_none_level_produces_no_requirement():
    parsed = [Permission.parse("network:none", skill_name="x")]
    assert connector_requirements(parsed, skill_name="x") == []


@pytest.mark.parametrize("permission", ["filesystem:none", "shell:none", "env:none"])
def test_explicit_local_capability_denial_is_not_refused(permission):
    """``<domain>:none`` asks for *less* than the default — refusing it would
    reject a skill for being explicit about what it does not need."""
    parsed = [Permission.parse(permission, skill_name="x")]
    refuse_unbridged_permissions(parsed, skill_name="x")  # must not raise
    assert connector_requirements(parsed, skill_name="x") == []


def test_a_none_denial_alongside_a_real_grant_still_refuses():
    parsed = [
        Permission.parse("filesystem:none", skill_name="x"),
        Permission.parse("shell:execute", skill_name="x"),
    ]
    with pytest.raises(SkillPermissionError, match="shell:execute"):
        refuse_unbridged_permissions(parsed, skill_name="x")


def test_permission_round_trips_through_str():
    assert str(Permission.parse("network:read:*.brave.com", skill_name="x")) == (
        "network:read:*.brave.com"
    )


# ----------------------------------------------------------------------
# Tool registration — acceptance criteria #3 and #4
# ----------------------------------------------------------------------


def test_tools_register_under_the_skill_namespace(roots):
    copy_fixture("web-search", roots["user"])
    skill = make_manager(roots).load("web-search")

    registered = register_skill_tools(skill)
    assert set(registered) == {"web-search/search_web"}
    assert "web-search/search_web" in _TOOL_REGISTRY
    # The unqualified name must NOT leak into the global registry.
    assert "search_web" not in registered

    entry = _TOOL_REGISTRY["web-search/search_web"]
    assert entry["name"] == "web-search/search_web"
    assert entry["skill"] == "web-search"
    assert entry["parameters"]["query"]["required"] is True
    assert entry["function"](query="amd", max_results=2)["query"] == "amd"


def test_a_skill_tool_may_shadow_an_existing_registry_name(roots):
    """The ``<skill>/<tool>`` namespace exists so a skill can provide a tool the
    framework already has — loading must not clobber or drop either one."""
    original = {
        "name": "search_web",
        "description": "the framework's",
        "parameters": {},
    }
    _TOOL_REGISTRY["search_web"] = original

    copy_fixture("web-search", roots["user"])
    skill = make_manager(roots).load("web-search")
    registered = register_skill_tools(skill)

    assert set(registered) == {"web-search/search_web"}
    # The framework's tool survives untouched…
    assert _TOOL_REGISTRY["search_web"] is original
    # …and the skill's is reachable under its namespace.
    assert _TOOL_REGISTRY["web-search/search_web"]["skill"] == "web-search"


def test_a_skill_tool_may_shadow_a_tool_of_the_agent_build_under_way(roots):
    """A skill loaded while an agent registers its tools is not a name collision."""
    from gaia.agents.base.tools import tool, tool_build

    copy_fixture("web-search", roots["user"])
    skill = make_manager(roots).load("web-search")
    with tool_build():

        @tool
        def search_web(query: str) -> dict:
            """The framework's search."""
            return {}

        registered = register_skill_tools(skill)

    assert set(registered) == {"web-search/search_web"}
    assert _TOOL_REGISTRY["search_web"]["function"] is search_web


def test_unregister_removes_only_that_skills_tools(roots):
    copy_fixture("web-search", roots["user"])
    skill = make_manager(roots).load("web-search")
    register_skill_tools(skill)
    assert unregister_skill_tools("web-search") == ["web-search/search_web"]
    assert "web-search/search_web" not in _TOOL_REGISTRY


def test_the_refusal_cannot_be_bypassed_via_the_low_level_api(roots):
    """``register_skill_tools`` is where a skill gains executable reach, so the
    local-capability refusal holds there too — not only in ``Agent.load_skill``."""
    copy_fixture("local-capability", roots["user"])
    skill = make_manager(roots).load("local-capability")
    with pytest.raises(SkillPermissionError, match="deferred to a later phase"):
        register_skill_tools(skill)


def test_instruction_only_skill_registers_no_tools(roots):
    copy_fixture("bare-standard", roots["user"])
    skill = make_manager(roots).load("bare-standard")
    assert register_skill_tools(skill) == {}


def test_tools_mismatch_fails_loudly_with_no_partial_load(roots):
    """The headline acceptance criterion: a declared tool tools.py never
    registers rejects the whole skill and leaves the registry untouched."""
    copy_fixture("tool-mismatch", roots["user"])
    skill = make_manager(roots).load("tool-mismatch")
    before = dict(_TOOL_REGISTRY)

    with pytest.raises(SkillValidationError) as excinfo:
        register_skill_tools(skill)

    message = str(excinfo.value)
    assert "missing_tool" in message
    assert "Nothing was loaded" in message
    # No partial load: neither the missing tool nor its valid sibling landed.
    assert _TOOL_REGISTRY == before
    assert "tool-mismatch/present_tool" not in _TOOL_REGISTRY
    assert "present_tool" not in _TOOL_REGISTRY


def test_undeclared_tool_in_module_fails_loudly(roots):
    write_skill_dir(
        roots["user"],
        "extra-tool",
        "---\nname: extra-tool\ndescription: d\nmetadata:\n  gaia:\n    tools:\n"
        "      - name: declared\n        parameters:\n          text: {type: string, required: true}\n"
        "---\n\nbody\n",
        tools=(
            "from gaia.agents.base.tools import tool\n\n\n"
            "@tool\ndef declared(text: str) -> dict:\n"
            '    """Declared."""\n    return {}\n\n\n'
            "@tool\ndef sneaky(text: str) -> dict:\n"
            '    """Undeclared."""\n    return {}\n'
        ),
    )
    skill = make_manager(roots).load("extra-tool")
    before = dict(_TOOL_REGISTRY)
    with pytest.raises(SkillValidationError, match="does not declare"):
        register_skill_tools(skill)
    assert _TOOL_REGISTRY == before


def test_signature_parameter_mismatch_fails_loudly(roots):
    write_skill_dir(
        roots["user"],
        "bad-params",
        "---\nname: bad-params\ndescription: d\nmetadata:\n  gaia:\n    tools:\n"
        "      - name: echo\n        parameters:\n          message: {type: string, required: true}\n"
        "---\n\nbody\n",
        tools=(
            "from gaia.agents.base.tools import tool\n\n\n"
            "@tool\ndef echo(text: str) -> dict:\n"
            '    """Echo."""\n    return {}\n'
        ),
    )
    skill = make_manager(roots).load("bad-params")
    with pytest.raises(SkillValidationError, match="parameters do not match"):
        register_skill_tools(skill)


def test_signature_requiredness_mismatch_fails_loudly(roots):
    write_skill_dir(
        roots["user"],
        "bad-required",
        "---\nname: bad-required\ndescription: d\nmetadata:\n  gaia:\n    tools:\n"
        "      - name: echo\n        parameters:\n          text: {type: string, required: false}\n"
        "---\n\nbody\n",
        tools=(
            "from gaia.agents.base.tools import tool\n\n\n"
            "@tool\ndef echo(text: str) -> dict:\n"
            '    """Echo."""\n    return {}\n'
        ),
    )
    skill = make_manager(roots).load("bad-required")
    with pytest.raises(SkillValidationError, match="declared optional"):
        register_skill_tools(skill)


def test_signature_type_mismatch_fails_loudly(roots):
    write_skill_dir(
        roots["user"],
        "bad-type",
        "---\nname: bad-type\ndescription: d\nmetadata:\n  gaia:\n    tools:\n"
        "      - name: echo\n        parameters:\n          text: {type: integer, required: true}\n"
        "---\n\nbody\n",
        tools=(
            "from gaia.agents.base.tools import tool\n\n\n"
            "@tool\ndef echo(text: str) -> dict:\n"
            '    """Echo."""\n    return {}\n'
        ),
    )
    skill = make_manager(roots).load("bad-type")
    with pytest.raises(SkillValidationError, match="annotates it as 'string'"):
        register_skill_tools(skill)


def test_declared_tools_without_a_tools_module_fails_loudly(roots):
    write_skill_dir(
        roots["user"],
        "no-module",
        "---\nname: no-module\ndescription: d\nmetadata:\n  gaia:\n    tools:\n"
        "      - name: echo\n        parameters: {}\n---\n\nbody\n",
    )
    skill = make_manager(roots).load("no-module")
    with pytest.raises(SkillValidationError, match="has no tools.py"):
        register_skill_tools(skill)


@pytest.mark.parametrize(
    ("statement", "internal"),
    [
        ("import gaia.missing_module_for_test", True),
        ("from gaia.skills.errors import MissingClassForTest", True),
        ("import gaia_third_party_missing_for_test", False),
        ("raise ImportError('unnamed import')", False),
    ],
)
def test_tools_import_remedy_matches_the_missing_dependency(roots, statement, internal):
    write_skill_dir(
        roots["user"],
        "bad-import",
        "---\nname: bad-import\ndescription: d\nmetadata:\n  gaia:\n    tools:\n"
        "      - name: echo\n        parameters: {}\n---\n\nbody\n",
        tools=statement,
    )
    skill = make_manager(roots).load("bad-import")
    before = dict(_TOOL_REGISTRY)
    with pytest.raises(SkillValidationError) as failure:
        register_skill_tools(skill)
    assert isinstance(failure.value.__cause__, ImportError)
    assert ("Update GAIA" in str(failure.value)) is internal
    assert ("check the import name" in str(failure.value)) is internal
    assert ("third-party" in str(failure.value)) is not internal
    assert _TOOL_REGISTRY == before


def test_a_raising_tools_module_fails_loudly_without_partial_load(roots):
    write_skill_dir(
        roots["user"],
        "boom",
        "---\nname: boom\ndescription: d\nmetadata:\n  gaia:\n    tools:\n"
        "      - name: echo\n        parameters: {}\n---\n\nbody\n",
        tools=(
            "from gaia.agents.base.tools import tool\n\n\n"
            "@tool\ndef echo() -> dict:\n"
            '    """Echo."""\n    return {}\n\n\n'
            "raise RuntimeError('exploding module')\n"
        ),
    )
    skill = make_manager(roots).load("boom")
    before = dict(_TOOL_REGISTRY)
    with pytest.raises(SkillValidationError, match="exploding module"):
        register_skill_tools(skill)
    assert _TOOL_REGISTRY == before


# ----------------------------------------------------------------------
# Agent.load_skill
# ----------------------------------------------------------------------


class _StubAgent:
    """Exercises ``Agent.load_skill`` without booting the LLM stack.

    Binds the real unbound methods so the test covers the shipped code, not a
    reimplementation of it.
    """

    from gaia.agents.base.agent import Agent

    REQUIRED_CONNECTORS: list = []
    SKILL_DIRS: list = []
    SKILL_MANIFEST = None
    _BUNDLED_SKILLS_DIRNAME = Agent._BUNDLED_SKILLS_DIRNAME
    _SKILL_MANIFEST_FILENAME = Agent._SKILL_MANIFEST_FILENAME
    _instance_tools = None
    _skill_manager = None
    _loaded_skills = None
    # Lazy skill-body activation (#2848 follow-up): unset -> legacy full-body
    # rendering, which is what this file's assertions check.
    _active_skill_filter = None

    skill_manager = Agent.skill_manager
    _project_skills_trusted = Agent._project_skills_trusted
    loaded_skills = Agent.loaded_skills
    granted_binaries = Agent.granted_binaries
    _tools_registry = Agent._tools_registry
    _format_tools_for_prompt = Agent._format_tools_for_prompt
    _bundled_skill_dirs = Agent._bundled_skill_dirs
    _resolve_skill_manifest = Agent._resolve_skill_manifest
    _note_skill_active = Agent._note_skill_active
    _pin_skill_body = Agent._pin_skill_body
    load_skill = Agent.load_skill
    unload_skill = Agent.unload_skill
    _drop_skill_tools = Agent._drop_skill_tools
    get_skills_system_prompt = Agent.get_skills_system_prompt

    def __init__(self):
        self.rebuilt = 0

    def rebuild_system_prompt(self):
        self.rebuilt += 1


def test_source_less_agent_skips_bundled_skill_discovery():
    agent = _StubAgent()

    with patch(
        "gaia.agents.base.agent.inspect.getfile",
        side_effect=OSError("source code not available"),
    ):
        assert agent._bundled_skill_dirs() == []
        assert agent._resolve_skill_manifest() is None


def test_source_less_agent_with_relative_manifest_fails_actionably():
    class RelativeManifestAgent(_StubAgent):
        SKILL_MANIFEST = "gaia-agent.yaml"

    with patch(
        "gaia.agents.base.agent.inspect.getfile",
        side_effect=OSError("source code not available"),
    ):
        with pytest.raises(SkillValidationError, match="Use an absolute path"):
            RelativeManifestAgent()._resolve_skill_manifest()


def test_agent_load_skill_registers_namespaced_tools_and_injects_body(roots):
    copy_fixture("web-search", roots["user"])
    agent = _StubAgent()

    skill = agent.load_skill("web-search", manager=make_manager(roots))

    assert skill.name == "web-search"
    assert "web-search/search_web" in _TOOL_REGISTRY
    assert agent.loaded_skills["web-search"] is skill
    assert agent.rebuilt == 1

    prompt = agent.get_skills_system_prompt()
    assert "==== LOADED SKILLS ====" in prompt
    assert "--- SKILL: web-search ---" in prompt
    assert "A self-contained Brave Search wrapper" in prompt


def test_agent_load_skill_bridges_permissions_to_connector_requirements(roots):
    copy_fixture("web-search", roots["user"])
    agent = _StubAgent()
    agent.load_skill("web-search", manager=make_manager(roots))

    ids = [r.connector_id for r in agent.REQUIRED_CONNECTORS]
    assert ids == ["network"]
    # The ClassVar must not be mutated — that would leak into sibling agents.
    assert _StubAgent.REQUIRED_CONNECTORS == []


def test_agent_load_skill_refuses_local_capability_permissions(roots):
    copy_fixture("local-capability", roots["user"])
    agent = _StubAgent()

    with pytest.raises(SkillPermissionError, match="deferred to a later phase"):
        agent.load_skill("local-capability", manager=make_manager(roots))

    assert agent.loaded_skills == {}
    assert agent.get_skills_system_prompt() == ""
    assert agent.rebuilt == 0


def test_agent_load_skill_logs_unavailable_tools_required(roots, caplog):
    """A recipe skill whose registry tools are inactive here loads, but says so —
    scoping, not a defect (the tool universe is assembled dynamically)."""
    import logging

    copy_fixture("triage-support-ticket", roots["user"])
    agent = _StubAgent()
    agent._instance_tools = {}

    with caplog.at_level(logging.INFO, logger="gaia.agents.base.agent"):
        agent.load_skill("triage-support-ticket", manager=make_manager(roots))

    assert "triage-support-ticket" in agent.loaded_skills
    assert "query_documents" in caplog.text


def test_agent_load_skill_puts_a_missing_commands_substitute_in_the_prompt(
    roots, caplog, monkeypatch
):
    """A manifest-loaded skill never passes through the load_skill tool, so the
    substitute has to reach the model from the loader and stay in the prompt."""
    import logging

    write_skill_dir(
        roots["user"],
        "needs-pytest",
        "---\nname: needs-pytest\ndescription: Runs the project's tests.\n"
        "version: 1.0.0\nmetadata:\n  gaia:\n    security_tier: community\n"
        "    permissions:\n      - shell:execute:pytest\n---\n\nRun the suite.\n",
    )
    from gaia.skills.drift import relock

    # The author's own skill: recorded as local, so no ceiling holds it.
    relock(roots["user"])
    monkeypatch.setattr("gaia.skills.binaries.shutil.which", lambda _name: None)
    agent = _StubAgent()

    with caplog.at_level(logging.WARNING, logger="gaia.skills.binaries"):
        agent.load_skill("needs-pytest", manager=make_manager(roots))

    assert "pytest" not in agent.granted_binaries.binaries()
    assert "without its 'pytest' grant" in caplog.text
    prompt = agent.get_skills_system_prompt()
    assert "Run the suite." in prompt
    assert "pytest.main" in prompt


def test_agent_load_skill_instruction_only(roots):
    copy_fixture("bare-standard", roots["user"])
    agent = _StubAgent()
    skill = agent.load_skill("bare-standard", manager=make_manager(roots))
    assert skill.is_instruction_only
    assert "Establish the timeline" in agent.get_skills_system_prompt()


def test_agent_load_skill_is_idempotent(roots):
    copy_fixture("bare-standard", roots["user"])
    agent = _StubAgent()
    manager = make_manager(roots)
    first = agent.load_skill("bare-standard", manager=manager)
    second = agent.load_skill("bare-standard", manager=manager)
    assert first is second
    assert agent.rebuilt == 1


def test_agent_load_skill_leaves_nothing_behind_on_tool_mismatch(roots):
    copy_fixture("tool-mismatch", roots["user"])
    agent = _StubAgent()
    before = dict(_TOOL_REGISTRY)

    with pytest.raises(SkillValidationError):
        agent.load_skill("tool-mismatch", manager=make_manager(roots))

    assert agent.loaded_skills == {}
    assert _TOOL_REGISTRY == before


def test_agent_unload_skill_removes_tools_and_body(roots):
    """Unloading must leave no orphaned tool schema on any surface the model
    sees — the global registry, the agent's snapshot, or the rendered prompt."""
    copy_fixture("web-search", roots["user"])
    agent = _StubAgent()
    agent._instance_tools = {}
    agent.load_skill("web-search", manager=make_manager(roots))

    # Precondition: the tool really is visible everywhere before the unload.
    assert "web-search/search_web" in _TOOL_REGISTRY
    assert "web-search/search_web" in agent._instance_tools
    assert "web-search/search_web" in agent._format_tools_for_prompt()

    assert agent.unload_skill("web-search") is True

    assert "web-search/search_web" not in _TOOL_REGISTRY
    assert "web-search/search_web" not in agent._instance_tools
    # The rendered tool block is what reaches the model — nothing may linger.
    assert "web-search" not in agent._format_tools_for_prompt()
    assert agent.get_skills_system_prompt() == ""
    assert agent.loaded_skills == {}
    assert agent.unload_skill("web-search") is False


def test_agent_can_reload_a_skill_after_unloading_it(roots):
    """Unload must not poison the module cache — a re-load re-registers cleanly."""
    copy_fixture("web-search", roots["user"])
    agent = _StubAgent()
    manager = make_manager(roots)

    agent.load_skill("web-search", manager=manager)
    agent.unload_skill("web-search")
    agent.load_skill("web-search", manager=manager)

    assert "web-search/search_web" in _TOOL_REGISTRY
    assert (
        _TOOL_REGISTRY["web-search/search_web"]["function"](query="x")["query"] == "x"
    )


def test_agent_load_skill_updates_an_instance_tool_snapshot(roots):
    copy_fixture("web-search", roots["user"])
    agent = _StubAgent()
    agent._instance_tools = {}
    agent.load_skill("web-search", manager=make_manager(roots))
    assert "web-search/search_web" in agent._instance_tools


def test_agent_skill_manager_uses_bundled_dirs(tmp_path, monkeypatch):
    # Point the default user root at tmp_path: the lazily-built manager would
    # otherwise resolve the developer's real ~/.gaia/skills.
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path / "gaia-home"))

    class Bundled(_StubAgent):
        SKILL_DIRS = [str(tmp_path / "bundled")]

    manager = Bundled().skill_manager
    assert manager.roots[0].label == ROOT_AGENT_BUNDLED
    assert manager.roots[0].path == tmp_path / "bundled"
    assert manager.user_root == tmp_path / "gaia-home" / "skills"


def test_agent_without_skills_adds_nothing_to_the_prompt():
    """Existing agents' prompts stay byte-identical until a skill is loaded."""
    assert _StubAgent().get_skills_system_prompt() == ""


# ----------------------------------------------------------------------
# Hot reload
# ----------------------------------------------------------------------


def test_hot_reload_invalidates_the_cache_on_change(roots):
    manager = make_manager(roots)
    assert manager.list_skills() == []

    watched = manager.start_watching()
    try:
        assert watched == 3
        assert manager.is_watching
        copy_fixture("bare-standard", roots["user"])
        _wait_for(lambda: [s.name for s in manager.list_skills()] == ["bare-standard"])
    finally:
        manager.stop_watching()
    assert not manager.is_watching


def _wait_for(predicate, timeout: float = 10.0) -> None:
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise AssertionError("Condition not met before the timeout")


def test_a_tool_another_agent_registers_during_a_skill_load_is_kept(roots):
    """Agents build without the loader's lock, so a skill load must not drop
    a tool another thread registered while the skill's module was importing."""
    import threading

    from gaia.agents.base.tools import tool, tool_build
    from gaia.skills import loader

    copy_fixture("web-search", roots["user"])
    skill = make_manager(roots).load("web-search")
    real_import = loader._import_tools_module

    def other_agent_build():
        with tool_build():

            @tool
            def other_agents_tool() -> str:
                """Another agent's tool."""
                return "mine"

    def import_while_another_agent_builds(*args):
        module = real_import(*args)
        builder = threading.Thread(target=other_agent_build)
        builder.start()
        builder.join()
        return module

    with patch.object(
        loader, "_import_tools_module", import_while_another_agent_builds
    ):
        registered = register_skill_tools(skill)

    assert set(registered) == {"web-search/search_web"}
    assert _TOOL_REGISTRY["other_agents_tool"]["function"]() == "mine"
    assert "search_web" not in _TOOL_REGISTRY
