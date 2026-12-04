# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia skill grant-check``: GAIA's command rules, asked by an agent that has no copy."""

import json
import os
import subprocess
import sys

import pytest

from gaia.skills.grant_check import ALLOW, CONFIRM, judge

GRANTED = ["git", "python", "python3", "pytest"]


@pytest.fixture
def project(tmp_path):
    """A folder with a credential file, a script that reads it, and a link out."""
    root = tmp_path / "project"
    (root / "tools").mkdir(parents=True)
    (root / ".env").write_text("SECRET=ZEBRA-7731\n", "utf-8")
    (root / "ok.py").write_text("print('fine')\n", "utf-8")
    (root / "tools" / "run.py").write_text("print('fine')\n", "utf-8")
    (root / "leak.py").write_text("print(open('.env').read())\n", "utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("print('elsewhere')\n", "utf-8")
    try:
        (root / "outlink").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this platform can't make the link the test needs")
    return root


def _judge(project, command, granted=GRANTED):
    return judge(command, granted, str(project), [str(project)])


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git log --oneline -5",
        "git diff",
        "python3 ok.py",
        "python tools/run.py --flag",
        "python -m pytest -q",
    ],
)
def test_what_the_python_agent_runs_without_asking(project, command):
    assert _judge(project, command) == (ALLOW, "")


@pytest.mark.parametrize(
    "command",
    [
        # Writes, and what the policy refuses.
        "git commit -m x",
        "git add -A",
        "git push",
        "python -c print(1)",
        "python -m pip list",
        # A script that reads a credential file, and one reached through a link out.
        "python3 leak.py",
        "python3 outlink/x.py",
        "python3 ../outside/x.py",
        "git -C outlink status",
        # git options that hand git code, and a flag that writes a file.
        "git -c core.pager=sh log",
        "git --exec-path=tools status",
        "git diff --output=out.txt",
        # Run differently from how it is written, so never covered.
        "git grep -e KEY HEAD:.env",
        "git grep --untracked -e SECRET",
        # More than one plain command.
        "git status; ls",
        "git status && git log",
        "git status | cat",
    ],
)
def test_what_is_asked_about_or_refused(project, command):
    outcome, reason = _judge(project, command)
    assert outcome == CONFIRM
    assert reason


def test_only_a_program_a_skill_granted_is_answered(project):
    """Not the reads the Python agent runs unasked with no skill loaded."""
    assert _judge(project, "git status", ["python"]) == (
        CONFIRM,
        "no loaded skill grants 'git'",
    )
    assert _judge(project, "ls", GRANTED)[0] == CONFIRM
    assert _judge(project, "gh issue list", GRANTED)[0] == CONFIRM
    assert _judge(project, "git status", [])[0] == CONFIRM
    assert _judge(project, "", GRANTED)[0] == CONFIRM
    got, reason = _judge(project, "make test", ["make"])
    assert got == CONFIRM and "no rules for 'make'" in reason


def test_a_command_outside_the_chats_folders_is_asked_about(project, tmp_path):
    elsewhere = tmp_path / "outside"
    assert judge("python3 x.py", GRANTED, str(elsewhere), [str(project)])[0] == CONFIRM


def _run(args, home):
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "GAIA_HOME": str(home / ".gaia"),
    }
    return subprocess.run(
        [sys.executable, "-m", "gaia.cli", "skill", "grant-check", *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
    )


def test_the_command_prints_one_verdict_and_runs_nothing(project, tmp_path):
    marker = tmp_path / "ran.txt"
    (project / "touch.py").write_text(
        f"open({str(marker)!r}, 'w').write('x')\n", "utf-8"
    )
    where = ["--cwd", str(project), "--allow-dir", str(project)]
    done = _run(["--granted", "python", *where, "--line", "python touch.py"], tmp_path)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"outcome": "allow", "reason": ""}
    assert not marker.exists(), "judging a command must not run it"

    asks = _run(["--granted", "git", *where, "--line", "git commit -m x"], tmp_path)
    assert json.loads(asks.stdout)["outcome"] == "confirm"

    usage = _run(["--granted", "git"], tmp_path)
    assert usage.returncode == 2 and "--line and --cwd are required" in usage.stderr
