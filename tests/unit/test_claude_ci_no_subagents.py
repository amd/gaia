# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Claude CI jobs must not start subagents.

A one-shot CI session ends while a background subagent is still working, so the
review it was writing is lost and the job posts nothing.
"""

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _claude_args(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "claude_args" and isinstance(value, str):
                yield value
            else:
                yield from _claude_args(value)
    elif isinstance(node, list):
        for item in node:
            yield from _claude_args(item)


def _disallowed(args: str) -> set[str]:
    tokens = args.split()
    found = set()
    for i, tok in enumerate(tokens[:-1]):
        if tok == "--disallowedTools":
            found.update(tokens[i + 1].split(","))
    return found


def _workflows_with_claude_args():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        args = list(_claude_args(yaml.safe_load(path.read_text(encoding="utf-8"))))
        if args:
            yield pytest.param(args, id=path.name)


@pytest.mark.parametrize("all_args", list(_workflows_with_claude_args()))
def test_every_claude_job_blocks_subagents(all_args):
    for args in all_args:
        assert {"Agent", "Task"} <= _disallowed(args), args


# `claude -p` at the start of a line, or `claude --print` anywhere: the
# one-turn PowerShell probes spell it -p today, and a future --print call
# must be checked too.
CLAUDE_P = re.compile(r"^\s*claude -p\b|\bclaude --print\b")


def _direct_claude_commands(node):
    """Each `claude -p` shell command in a run: block, continuations joined."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "run" and isinstance(value, str):
                lines = value.splitlines()
                for i, line in enumerate(lines):
                    if not CLAUDE_P.search(line):
                        continue
                    command = [line]
                    j = i
                    while lines[j].rstrip().endswith("\\") and j + 1 < len(lines):
                        j += 1
                        command.append(lines[j])
                    yield "\n".join(command)
            else:
                yield from _direct_claude_commands(value)
    elif isinstance(node, list):
        for item in node:
            yield from _direct_claude_commands(item)


def test_direct_claude_calls_block_subagents():
    commands = [
        command
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for command in _direct_claude_commands(
            yaml.safe_load(path.read_text(encoding="utf-8"))
        )
    ]
    assert commands, "found no direct `claude -p` calls to check"
    for command in commands:
        assert {"Agent", "Task"} <= _disallowed(command), command


def test_the_check_reads_a_missing_flag_as_allowed():
    assert _disallowed("--max-turns 100 --allowedTools Read,Bash") == set()
    assert _disallowed("--disallowedTools Agent") == {"Agent"}
