# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Release builds restore no Actions cache.

Any job that runs on main's cache scope can write that cache, including jobs that
run an agent on issue or PR text, so a release that restored it could ship what
such a job planted. These tests walk every workflow a release reaches and check
each cache is off for tag pushes and manual dispatches.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_ENTRY_POINTS = (
    "publish.yml",
    "release_components.yml",
    "release_agent_gaia.yml",
    "release_skills.yml",
    "build_agents.yml",
    # Dispatch-only routes that publish or deploy outside the tag pipeline.
    "build_agent_package.yml",
    "agent_hub_worker_ci.yml",
)
COND = "!(github.ref_type == 'tag' || github.event_name == 'workflow_dispatch')"
LOCAL_CALL = re.compile(r"^\./\.github/workflows/(?P<name>[\w.-]+\.ya?ml)$")
LOCAL_ACTION = re.compile(r"^\./(?P<path>\.github/actions/[\w.-]+)$")


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def reachable() -> list[str]:
    seen, todo = [], list(RELEASE_ENTRY_POINTS)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.append(name)
        for job in (load(name).get("jobs") or {}).values():
            m = LOCAL_CALL.match(job.get("uses", ""))
            if m:
                todo.append(m["name"])
    return sorted(seen)


def _steps(name: str):
    """(where, step) for every step a workflow runs, local composite actions included."""
    for job_id, job in (load(name).get("jobs") or {}).items():
        todo = [(f"{name}:{job_id}", step) for step in job.get("steps") or []]
        while todo:
            where, step = todo.pop(0)
            yield where, step
            m = LOCAL_ACTION.match(step.get("uses", ""))
            if m:
                action = ROOT / m["path"] / "action.yml"
                runs = yaml.safe_load(action.read_text(encoding="utf-8"))["runs"]
                todo += [(f"{where}>{m['path']}", s) for s in runs.get("steps") or []]


def cache_sites(name: str):
    """(step, where the cache switch lives) for every cache a step can restore."""
    for where, step in _steps(name):
        uses = step.get("uses", "")
        inputs = step.get("with") or {}
        label = f"{where}:{step.get('name', uses)}"
        if uses.startswith(("actions/cache@", "actions/cache/restore@")):
            yield label, str(step.get("if", ""))
        elif uses.startswith(("actions/setup-go@", "astral-sh/setup-uv@")):
            # setup-go and setup-uv cache by default, so the switch must be present.
            key = "cache" if "setup-go" in uses else "enable-cache"
            yield label, str(inputs.get(key, ""))
        elif uses.startswith(("actions/setup-node@", "actions/setup-python@")):
            if "cache" in inputs:
                yield label, str(inputs["cache"])


def test_the_walk_reaches_the_installer_and_tui_builds():
    names = reachable()
    for expected in ("build-installers.yml", "build_core.yml", "tui_installers.yml"):
        assert expected in names


@pytest.mark.parametrize("name", reachable())
def test_every_cache_a_release_reaches_is_off_for_releases(name):
    for label, switch in cache_sites(name):
        assert COND in switch.replace("${{ ", "").replace(" }}", ""), label


def test_the_check_sees_an_ungated_cache(tmp_path, monkeypatch):
    (tmp_path / "publish.yml").write_text(
        "on: push\njobs:\n  b:\n    runs-on: x\n    steps:\n"
        "      - uses: actions/setup-node@v7\n        with:\n          cache: npm\n"
        "      - uses: actions/setup-go@v7\n"
        "      - uses: astral-sh/setup-uv@v7\n",
        encoding="utf-8",
    )
    (tmp_path / "release_components.yml").write_text(
        "on: push\njobs: {}\n", encoding="utf-8"
    )
    monkeypatch.setattr(sys.modules[__name__], "WORKFLOWS", tmp_path)
    sites = list(cache_sites("publish.yml"))
    assert len(sites) == 3
    assert not any(COND in switch for _, switch in sites)
