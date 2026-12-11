# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Claude CI jobs must not start subagents.

A one-shot CI session ends while a background subagent is still working, so the
review it was writing is lost and the job posts nothing.
"""

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "claude.yml"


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


def test_every_claude_job_blocks_subagents():
    all_args = list(_claude_args(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))))
    assert all_args, "found no claude_args in claude.yml"
    for args in all_args:
        assert {"Agent", "Task"} <= _disallowed(args), args


def test_the_check_reads_a_missing_flag_as_allowed():
    assert _disallowed("--max-turns 100 --allowedTools Read,Bash") == set()
    assert _disallowed("--disallowedTools Agent") == {"Agent"}
