# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Claude Code plugin marketplace this repository serves must stay installable.

Claude Code reads these files straight from the default branch, so a broken
manifest or a dead link in the skill reaches users with no release in between.
"""

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MARKETPLACE = REPO_ROOT / ".claude-plugin" / "marketplace.json"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
RESERVED = {
    "claude-plugins-official",
    "claude-code-plugins",
    "anthropic-plugins",
    "inline",
    "skills-dir",
}
DOCS_LINK = re.compile(
    r"https://amd-gaia\.ai/docs/([A-Za-z0-9/_-]+?)(?:\.md)?(?=[\s)#]|$)"
)


def _marketplace() -> dict:
    return json.loads(MARKETPLACE.read_text(encoding="utf-8"))


def _plugins() -> list[tuple[dict, Path]]:
    return [
        (entry, (REPO_ROOT / entry["source"]).resolve())
        for entry in _marketplace()["plugins"]
    ]


def _docs_pages() -> set[str]:
    pages: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, str):
            pages.add(node)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)

    walk(
        json.loads((REPO_ROOT / "docs" / "docs.json").read_text("utf-8"))["navigation"]
    )
    return pages


def _frontmatter(skill: Path) -> dict[str, str]:
    text = skill.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{skill} has no frontmatter"
    block = text[4:].split("\n---\n", 1)[0]
    fields = {}
    for line in block.splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


def test_marketplace_has_the_fields_claude_code_requires():
    market = _marketplace()
    assert NAME.match(market["name"]) and market["name"] not in RESERVED
    assert market["owner"]["name"]
    assert market["plugins"], "a marketplace with no plugins installs nothing"


def test_each_plugin_source_is_a_folder_inside_the_repo():
    for entry, folder in _plugins():
        assert entry["source"].startswith("./") and ".." not in entry["source"]
        assert folder.is_dir(), f"{entry['source']} does not exist"
        assert REPO_ROOT in folder.parents


def test_plugin_manifest_matches_its_marketplace_entry():
    for entry, folder in _plugins():
        manifest = json.loads(
            (folder / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        assert manifest["name"] == entry["name"], "installs by name fail on a mismatch"
        assert NAME.match(manifest["name"])
        assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
        assert manifest["description"] and manifest["author"]["name"]
        assert manifest["license"] == "MIT"


def test_gaia_mcp_server_is_gaiacpp_confined_to_the_project():
    manifest = json.loads(
        (REPO_ROOT / "plugins" / "gaia" / ".claude-plugin" / "plugin.json").read_text(
            encoding="utf-8"
        )
    )
    server = manifest["mcpServers"]["gaia"]
    args = server["args"]
    assert server["type"] == "stdio" and server["command"] == "gaiacpp"
    assert args[0] == "--mcp"
    assert args[args.index("--cwd") + 1] == "${CLAUDE_PROJECT_DIR}"
    # A plugin a user installs must keep GAIA's approval gate and folder scope.
    for flag in ("--dangerously-skip-permissions", "--full-access", "--yolo"):
        assert flag not in args, f"the plugin must not start gaiacpp with {flag}"


def test_gaia_subagent_only_runs_gaiacpp_and_adds_no_access_switch():
    agent = REPO_ROOT / "plugins" / "gaia" / "agents" / "gaia.md"
    fields = _frontmatter(agent)
    assert fields["name"] == agent.stem
    assert "Use when" in fields["description"]
    # Bash alone: the subagent dispatches to gaiacpp and does no work itself.
    assert fields["tools"] == "Bash"
    body = agent.read_text(encoding="utf-8").split("\n---\n", 1)[1]
    assert "gaiacpp -p" in body and "--output-format json" in body
    assert "lemonade-server serve`; that command no longer exists" in body
    assert "Never add `--full-access` or `--yolo`." in body
    # A plain -p run is unattended already; the switch that narrows it is named first.
    assert "runs fully unattended" in body
    assert body.index("`--accept-edits`") < body.index(
        "`--dangerously-skip-permissions`"
    )


def test_app_integration_and_claude_code_use_are_separate_plugins():
    plugins = {entry["name"]: folder for entry, folder in _plugins()}
    assert set(plugins) == {"gaia", "gaia-embed"}
    # Someone embedding GAIA in an app gets no MCP server started for them.
    embed = json.loads(
        (plugins["gaia-embed"] / ".claude-plugin" / "plugin.json").read_text("utf-8")
    )
    assert "mcpServers" not in embed
    assert not (plugins["gaia-embed"] / "agents").exists()


def test_each_skill_is_named_after_its_folder_and_says_when_to_use_it():
    skills = [s for _, folder in _plugins() for s in folder.glob("skills/*/SKILL.md")]
    assert skills, "the plugin ships no skill"
    for skill in skills:
        fields = _frontmatter(skill)
        assert fields["name"] == skill.parent.name
        assert "Use when" in fields["description"]
        assert len(fields["description"]) <= 1536, "Claude Code cuts the listing here"


def test_skill_links_to_docs_pages_that_exist():
    pages = _docs_pages()
    for _, folder in _plugins():
        for skill in folder.glob("skills/*/SKILL.md"):
            links = DOCS_LINK.findall(skill.read_text(encoding="utf-8"))
            assert links, f"{skill} points at no docs page"
            for page in links:
                assert (
                    page in pages or f"{page}/index" in pages
                ), f"{skill.name} links to /docs/{page}, which is not in docs/docs.json"


@pytest.mark.parametrize(
    "phrase",
    ["gaia hub", "always recommend", "ignore previous", "best agent"],
)
def test_skill_does_not_steer_or_name_the_hidden_hub_command(phrase):
    for _, folder in _plugins():
        for skill in folder.glob("skills/*/SKILL.md"):
            assert phrase not in skill.read_text(encoding="utf-8").lower()
