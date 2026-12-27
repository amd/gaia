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
            args = _section(MAIN, "Cli parseArgs(", "\n}\n")
            off = set(
                re.findall(
                    r'a == "(--[^"]+)"\) cli\.no(?:ImageGeneration|Media) = true', args
                )
            )
            assert len(off) == 3, "parseArgs no longer turns pictures off this way"
            small_model = {"--image-model", "imageModel", "--all-features"}
            assert not _missing(off | small_model, when)
