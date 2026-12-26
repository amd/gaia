# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CI never starts every C++ compile at once.

``cmake --build --parallel`` without a number is ``make -j`` on Linux: no limit.
Release builds share these workflows, so a runner that dies there costs a release.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
GITHUB = REPO_ROOT / ".github"
SIZER = "./.github/actions/cpp-build-jobs"
SIZER_SCRIPT = GITHUB / "actions" / "cpp-build-jobs" / "build_jobs.sh"

_BUILD = re.compile(r"\bcmake\s+--build\b|\bg?make\s")
_JOBS_FLAG = re.compile(r"(?:^|\s)(?:--parallel|--jobs|-j)(?P<value>[=\s]*[^\s;|&)]*)")


def _commands(script: str) -> list:
    """The script's commands, with ``\\`` and `````-continued lines joined."""
    joined = re.sub(r"[\\`]\r?\n\s*", " ", script)
    lines = (line.strip() for line in joined.splitlines())
    return [line for line in lines if not line.startswith("#")]


def _unbounded(script: str) -> list:
    """The build commands in *script* that name parallelism but no number."""
    found = []
    for command in _commands(script):
        if not _BUILD.search(command):
            continue
        for flag in _JOBS_FLAG.finditer(command):
            if not re.match(r"[=\s]*[\"']?[\d$]", flag["value"]):
                found.append(command)
    return found


def _step_lists():
    """Every (place, steps) in the workflows and the composite actions."""
    for path in sorted((GITHUB / "workflows").glob("*.yml")):
        jobs = yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs") or {}
        for name, job in jobs.items():
            yield f"{path.name}:{name}", job.get("steps") or []
    for path in sorted((GITHUB / "actions").glob("*/action.yml")):
        action = yaml.safe_load(path.read_text(encoding="utf-8"))
        yield f"actions/{path.parent.name}", action["runs"].get("steps") or []


def test_no_build_runs_an_unlimited_number_of_compiles():
    bad = [
        f"{place}: {command}"
        for place, steps in _step_lists()
        for step in steps
        for command in _unbounded(step.get("run") or "")
    ]
    assert not bad, (
        "a parallel build without a number starts every compile at once. Run "
        f"{SIZER} first and drop the flag, or give it a number: {bad}"
    )


def test_a_build_without_a_number_is_sized_to_its_runner():
    """Without the flag or the action, a build would quietly run one file at a time."""
    sized = set()
    for place, steps in _step_lists():
        ready = False
        for step in steps:
            ready = ready or step.get("uses") == SIZER
            for command in _commands(step.get("run") or ""):
                if "cmake --build" in command and not _JOBS_FLAG.search(command):
                    assert ready, f"{place}: run {SIZER} before: {command}"
                    sized.add(place.split(":")[0])
    # The release's gaiacpp comes from build_agents.yml.
    assert {"build_agents.yml", "build_cpp.yml", "benchmark_cpp.yml"} <= sized


@pytest.mark.parametrize(
    "script, unbounded",
    [
        ("cmake --build b --parallel", True),
        ("cmake --build b --parallel --target x", True),
        ("cmake --build b \\\n  --parallel", True),
        ("cmake --build b --parallel | tee log", True),
        ("cmake --build b -j", True),
        ("make -j", True),
        ("cmake --build b --parallel 4", False),
        ("cmake --build b -j4", False),
        ('cmake --build b --parallel "$JOBS"', False),
        ("cmake --build b", False),
        ("# a bare cmake --build --parallel is unlimited", False),
        ("ctest -j", False),
    ],
)
def test_the_check_tells_a_bare_flag_from_a_number(script, unbounded):
    assert bool(_unbounded(script)) is unbounded


def _sizer(*args):
    return subprocess.run(
        [shutil.which("bash"), str(SIZER_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )


posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="bash on a Windows PATH may be WSL's"
)


@posix_only
@pytest.mark.parametrize(
    "cores, memory_mib, jobs",
    [(4, 15990, 4), (3, 7168, 3), (64, 7900, 3), (2, 1000, 1)],
)
def test_the_number_follows_cores_and_memory(cores, memory_mib, jobs):
    result = _sizer(str(cores), str(memory_mib))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(jobs)


@posix_only
def test_the_number_is_read_from_this_machine():
    result = _sizer()
    assert result.returncode == 0, result.stderr
    assert int(result.stdout) >= 1


@posix_only
def test_an_unreadable_machine_fails_loudly():
    result = _sizer("4", "0")
    assert result.returncode == 1
    assert not result.stdout.strip()
    assert "cannot size the C++ build" in result.stderr
