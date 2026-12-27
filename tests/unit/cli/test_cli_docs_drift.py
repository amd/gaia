# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Every leaf `gaia <subcommand>` must appear, full path, in docs/reference/cli.mdx.

#4250: nested commands like `gaia mcp serve` and `gaia eval code` existed in
the parser with zero mention in the CLI reference. Matching on bare
`add_parser()` names (`list`, `get`, `set`, `start`, `stop`, ...) would produce
dozens of false positives from nested parsers whose parent section already
covers them, so this walks the parser to the leaf and checks the full
`gaia <parent> <child>` path — the same form `cli.mdx` already writes commands
in (`gaia config get`, `gaia mcp start`, `gaia slack setup`, ...).

Commands still missing when this test was written are pre-existing debt,
listed in ``_ALLOWLISTED_UNDOCUMENTED`` so this test can catch *new* drift
without requiring every gap to be closed in one PR. Shrink the allowlist as
each is documented; nothing may be added to it going forward.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CLI_DOC = REPO_ROOT / "docs" / "reference" / "cli.mdx"

# Pre-existing gaps (#4250 fixed `mcp serve` / `eval code`; these remain).
_ALLOWLISTED_UNDOCUMENTED = {
    ("connectors", "activations", "activate"),
    ("connectors", "activations", "deactivate"),
    ("connectors", "activations", "list"),
    ("connectors", "grants", "list"),
    ("connectors", "grants", "revoke"),
    ("connectors", "list"),
    ("connectors", "status"),
    ("connectors", "test"),
    ("schedule", "remove"),
    ("slack", "connect"),
    ("slack", "decline"),
}


def _iter_leaf_commands(
    parser: argparse.ArgumentParser,
    prefix: tuple[str, ...] = (),
    seen: set[int] | None = None,
) -> Iterator[tuple[str, ...]]:
    """Yield only the leaf command paths — the ones a user actually runs."""
    if seen is None:
        seen = set()

    subparsers_action = next(
        (a for a in parser._actions if isinstance(a, argparse._SubParsersAction)),
        None,
    )
    if subparsers_action is None:
        if prefix:
            yield prefix
        return

    for name, child in subparsers_action.choices.items():
        if id(child) in seen:
            continue
        seen.add(id(child))
        yield from _iter_leaf_commands(child, prefix + (name,), seen)


def _is_hidden(path: tuple[str, ...]) -> bool:
    """Commands kept for scripts but hidden from help need no reference section."""
    from gaia.cli import HIDDEN_AGENT_COMMANDS, HIDDEN_TOP_LEVEL_COMMANDS

    if path[0] in HIDDEN_TOP_LEVEL_COMMANDS:
        return True
    return path[0] == "agent" and len(path) > 1 and path[1] in HIDDEN_AGENT_COMMANDS


def _discover_leaf_commands() -> list[tuple[str, ...]]:
    from gaia.cli import build_parser  # deferred — runs cli.py module side-effects

    return sorted(
        path
        for path in set(_iter_leaf_commands(build_parser()))
        if not _is_hidden(path)
    )


def test_every_leaf_command_is_documented():
    cli_text = CLI_DOC.read_text(encoding="utf-8")
    leaves = _discover_leaf_commands()
    assert len(leaves) > 50, "discovery walk found suspiciously few commands"

    undocumented = [
        path
        for path in leaves
        if path not in _ALLOWLISTED_UNDOCUMENTED
        and f"gaia {' '.join(path)}" not in cli_text
    ]
    assert not undocumented, (
        "New undocumented subcommand(s) — add a section to docs/reference/cli.mdx "
        f"(or, if truly out of scope, to the allowlist with a reason): {undocumented}"
    )


def test_allowlist_has_no_stale_entries():
    """An allowlisted command that got documented (or removed) must be dropped."""
    cli_text = CLI_DOC.read_text(encoding="utf-8")
    leaves = set(_discover_leaf_commands())
    stale = [
        path
        for path in _ALLOWLISTED_UNDOCUMENTED
        if path not in leaves or f"gaia {' '.join(path)}" in cli_text
    ]
    assert not stale, f"Allowlist entries no longer belong there: {stale}"


def test_global_options_exclusion_list_matches_the_parser():
    """The "Global Options" table names the commands that reject its flags.

    ``--logging-level`` / ``--claude-model`` / ``--no-lemonade-check`` live on the
    shared ``parent_parser``, which only some top-level subparsers pull in. The
    section used to claim "All commands support these", so a user hit
    ``unrecognized arguments`` on a third of the CLI. Pin the real list here — a
    subcommand gaining or losing ``parents=[parent_parser]`` must update the doc.
    """
    from gaia.cli import HIDDEN_TOP_LEVEL_COMMANDS, build_parser

    top = next(
        a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)
    )
    rejecting = {
        name
        for name, sub in top.choices.items()
        if name not in HIDDEN_TOP_LEVEL_COMMANDS
        and "--no-lemonade-check"
        not in {opt for action in sub._actions for opt in action.option_strings}
    }
    assert rejecting, "no subcommand rejects the flag — parent_parser wiring changed"

    cli_text = CLI_DOC.read_text(encoding="utf-8")
    section = cli_text.split("## Global Options", 1)[1].split("\n---", 1)[0]

    missing = sorted(n for n in rejecting if f"`gaia {n}`" not in section)
    assert not missing, (
        "Commands reject the shared flags but aren't listed as exceptions in the "
        f"'Global Options' section of docs/reference/cli.mdx: {missing}"
    )

    accepting = set(top.choices) - rejecting - set(HIDDEN_TOP_LEVEL_COMMANDS)
    overclaimed = sorted(n for n in accepting if f"`gaia {n}`" in section)
    assert not overclaimed, (
        "Listed as rejecting the shared flags, but the parser accepts them: "
        f"{overclaimed}"
    )


# `gaia chat` options its table still omits. Shrink this; never add to it.
_CHAT_OPTIONS_NOT_IN_TABLE = {
    "--base-url",
    "--claude-model",
    "--config",
    "--list-tools",
    "--logging-level",
    "--max-steps",
    "--no-lemonade-check",
    "--stream",
    "--use-claude",
}


@pytest.mark.parametrize(
    "command, start, end, known_gaps",
    [
        (("init",), "### Init Command\n", "\n### ", set()),
        (("chat",), "### Chat Command\n", "\n### ", _CHAT_OPTIONS_NOT_IN_TABLE),
        (("skill", "add"), '<Tab title="add">\n', "</Tab>", set()),
    ],
    ids=["init", "chat", "skill-add"],
)
def test_option_table_lists_every_flag(command, start, end, known_gaps):
    from gaia.cli import build_parser

    parser = build_parser()
    for name in command:
        subparsers = next(
            a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
        )
        parser = subparsers.choices[name]

    cli_text = CLI_DOC.read_text(encoding="utf-8")
    assert cli_text.count(start) == 1, f"{start!r} no longer marks one section"
    section = cli_text.split(start, 1)[1].split(end, 1)[0]
    option_cells = [
        line.split("|")[1]
        for line in section.splitlines()
        if line.lstrip().startswith("| `-")
    ]
    documented = set(re.findall(r"--[a-z][a-z-]*", " ".join(option_cells)))

    missing = {
        action.option_strings[0]
        for action in parser._actions
        if action.option_strings
        and action.dest != "help"
        and action.help != argparse.SUPPRESS
        and not documented.intersection(action.option_strings)
    }
    assert missing == known_gaps, (
        f"`gaia {' '.join(command)}` options and its table in docs/reference/cli.mdx "
        f"disagree. Undocumented: {sorted(missing - known_gaps)}; "
        f"now documented, so drop from the known gaps: {sorted(known_gaps - missing)}"
    )
