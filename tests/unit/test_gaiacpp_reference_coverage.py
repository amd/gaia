# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check gaiacpp's flags, settings and tool tables against the native agent."""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN = REPO_ROOT / "cpp" / "agents" / "gaiacpp" / "main.cpp"
TYPES = REPO_ROOT / "cpp" / "src" / "types.cpp"
PAGE = REPO_ROOT / "docs" / "cpp" / "gaiacpp-reference.mdx"
FEATURES = REPO_ROOT / "docs" / "cpp" / "gaiacpp-features.mdx"
REGISTRY = REPO_ROOT / "cpp" / "src" / "model_registry.cpp"


def _section(path: Path, start: str, end: str) -> str:
    text = path.read_text(encoding="utf-8")
    assert start in text, f"{path.name} no longer holds {start!r}: update this test"
    return text.split(start, 1)[1].split(end, 1)[0]


def _missing(names: set, text: str) -> list:
    spans = "\n".join(re.findall(r"`([^`\n]+)`", text))
    return sorted(
        n for n in names if not re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", spans)
    )


def test_every_flag_has_a_cli_entry():
    flags = set(
        re.findall(r'a == "(-[^"]+)"', _section(MAIN, "Cli parseArgs(", "\n}\n"))
    )
    assert len(flags) > 50, "parseArgs no longer compares flags this way"
    cli = _section(PAGE, "## Ways to run it", "## Where settings come from")
    entries = "\n".join(re.findall(r"^\| (.*?) \|", cli, re.M))
    # The delimiter and the alias are explained in the --print and --effort rows.
    inline = {"--", "--reasoning-effort"}
    assert not _missing(flags & inline, cli)
    assert not _missing(flags - inline, entries), "add a flag or command table entry"


def test_every_settings_key_is_on_the_page():
    known = re.search(
        r"known = \{(.*?)\};", _section(MAIN, "warnUnknownSettings(", "\n}\n"), re.S
    )
    assert known, "warnUnknownSettings no longer lists its keys this way"
    extra = set(re.findall(r'"(\w+)"', known.group(1)))
    config = set(
        re.findall(
            r'\{"(\w+)",', _section(TYPES, "json AgentConfig::toJson() const", "\n}\n")
        )
    )
    assert extra and len(config) > 20
    assert not _missing(extra | config, PAGE.read_text(encoding="utf-8"))


def test_image_generation_availability_and_approvals():
    fixture = REPO_ROOT / "tests" / "fixtures" / "gaiacpp_tools.json"
    gated = json.loads(fixture.read_text(encoding="utf-8"))["gated"]
    tools = PAGE.read_text(encoding="utf-8").split("## Built-in tools", 1)[1]
    rows = re.findall(r"^\| Images \| (.*?) \| (.*?) \| (.*?) \|$", tools, re.M)
    for name in ("generate_image", "list_sd_models"):
        matches = [
            (policy, when) for names, policy, when in rows if f"`{name}`" in names
        ]
        assert len(matches) == 1, f"expected one Images row for {name}"
        policy, when = matches[0]
        assert policy.startswith("Ask" if name in gated else "Free"), name
        if name == "generate_image":
            assert re.search(r"\bfull[ -]tier\b", when, re.I), when


def _tools() -> set:
    # cpp/tests/test_gaia_agent.cpp keeps this list equal to the agent's tools.
    fixture = REPO_ROOT / "tests" / "fixtures" / "gaiacpp_tools.json"
    return set(json.loads(fixture.read_text(encoding="utf-8"))["tools"])


def _rows(section: str) -> list:
    rows = re.findall(r"^\| (.*) \|$", section, re.M)
    return [[cell.strip() for cell in row.split(" | ")] for row in rows][1:]


def _features() -> tuple:
    """The models column and the tools behind each feature, by feature name."""
    table = _section(FEATURES, "## Every feature", "## Which models get what")
    tools = FEATURES.read_text(encoding="utf-8").split("## Tools behind", 1)[1]
    models = {row[0]: row[5] for row in _rows(table) if len(row) == 6}
    return models, dict(_rows(tools))


def test_every_tool_is_in_the_reference_table():
    table = _section(PAGE, "## Built-in tools", "To find recently changed files")
    assert not _missing(_tools(), table), "add a row to Built-in tools"


def test_every_tool_belongs_to_a_feature():
    features, behind = _features()
    assert not _missing(_tools(), "\n".join(behind.values())), "add it to a feature"
    listed = re.findall(r"`(\w+)`", "\n".join(behind.values()))
    assert len(listed) == len(set(listed)), "a tool is listed under two features"
    assert not set(listed) - _tools(), "a listed tool no longer exists"
    assert not set(behind) - set(features), "feature names differ between the tables"


def test_larger_only_matches_the_code():
    withheld = set(
        re.findall(
            r'"(\w+)"', _section(REGISTRY, "& compactWithheldTools() {", "\n}\n")
        )
    )
    assert len(withheld) > 10
    # Withheld from smaller models outside that list, or limited to one cloud model.
    withheld.add("delegate_task")
    elsewhere = {"Learn from corrections", "Developer mode"}
    models, behind = _features()
    for feature, tools in behind.items():
        names = set(re.findall(r"`(\w+)`", tools))
        if feature in elsewhere:
            continue
        expected = "Larger only" if names & withheld else "All"
        assert models[feature] == expected, feature
        assert expected == "All" or names <= withheld, f"split {feature}"


def test_starting_settings_match_the_code():
    words = {
        "memory": "Memory",
        "document_search": "documents",
        "image_reading": "reading images",
        "skills": "skills",
        "media": "ictures and sound",
        "helpers": "helpers",
        "web": "web",
    }
    modes = json.loads(
        (REPO_ROOT / "src" / "gaia" / "harness_modes.json").read_text(encoding="utf-8")
    )
    table = _section(FEATURES, "## What is on to start with", "- With skills off")
    rows = {row[0].strip("*").lower(): row for row in _rows(table)}
    auto = modes["auto"]
    assert f"{auto['light_max_ram_gb']} GB or less" in rows["light"][1]
    assert f"up to {auto['light_models_max_ram_gb']} GB" in rows["light"][1]
    assert f"Up to {auto['balanced_max_ram_gb']} GB" in rows["balanced"][1]
    assert f"More than {auto['balanced_max_ram_gb']} GB" in rows["full"][1]
    for mode, row in rows.items():
        for part, word in words.items():
            assert (word in row[2]) != modes["modes"][mode][part], (mode, part)


def test_no_app_column_asks_for_a_flag():
    # The desktop and terminal apps start gaiacpp themselves and pass none of these.
    table = _section(FEATURES, "## Every feature", "## Which models get what")
    asks = [
        row[0] for row in _rows(table) if len(row) == 6 and "`--" in row[2] + row[3]
    ]
    assert not asks, "say No, or name the app's own setting"


def test_private_chat_covers_both_kinds_of_saved_data():
    table = _section(FEATURES, "## Every feature", "## Which models get what")
    flags = next(row[4] for row in _rows(table) if row[0] == "Private chat")
    assert not _missing({"--no-memory", "--no-session-persistence"}, flags)
