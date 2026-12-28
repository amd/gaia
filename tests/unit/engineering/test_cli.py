# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise the CLI from a clean profile, including explicit refusal."""

import os
import subprocess
import sys
from pathlib import Path

import gaia
from gaia.engineering.store import JobStore

# The child must import this checkout, not whichever worktree was pip-installed.
_SRC = str(Path(gaia.__file__).resolve().parents[1])


def cli(*args, text=""):
    return subprocess.run(
        [sys.executable, "-m", "gaia.cli", "engineering", *args],
        input=text,
        text=True,
        capture_output=True,
        timeout=25,
        env={**os.environ, "GAIA_DEVELOPER_MODE": "1", "PYTHONPATH": _SRC},
    )


def test_cli_requires_own_explicit_flag_even_with_mode_environment(tmp_path):
    result = cli("--root", str(tmp_path / "profile"), "connect", "codex")
    assert result.returncode != 0
    assert "developer mode" in result.stderr
    assert not (tmp_path / "profile").exists()


def test_locked_off_blocks_repairs_and_checks_before_a_store_exists(tmp_path):
    root = tmp_path / "private"
    for action in (
        ["doctor"],
        ["setup"],
        ["fix", "broken"],
        ["benchmark", "--inbox", "a" * 32, "--allow-code"],
    ):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "gaia.cli",
                "engineering",
                "--root",
                str(root),
                "--developer-mode",
                *action,
            ],
            capture_output=True,
            text=True,
            timeout=25,
            env={**os.environ, "GAIA_DEVELOPER_MODE": "0", "PYTHONPATH": _SRC},
        )
        assert result.returncode == 1
        assert "locked off" in result.stderr
    assert not root.exists()


def test_cli_denial_then_snapshot_share_and_revoke(tmp_path):
    context = tmp_path / "selected.txt"
    context.write_text("violet-otter-92")
    root = tmp_path / "profile"
    args = (
        "--developer-mode",
        "--root",
        str(root),
        "share",
        "codex",
        "--summary",
        "Inbox duplicates reported by private-marker-5038",
        "--context-file",
        str(context),
    )
    denied = cli(*args, text="NO\n")
    assert denied.returncode != 0
    assert list((root / "jobs").iterdir()) == []
    approved = cli(*args, text="SHARE\n")
    assert approved.returncode == 0, approved.stderr
    jobs = list((root / "jobs").iterdir())
    assert len(jobs) == 1
    store = JobStore(root)
    snapshot = store.context(jobs[0].name, "codex")
    assert "artificial inbox" in snapshot["evidence"][0]["text"]
    for marker in ("violet-otter-92", "private-marker-5038"):
        assert marker not in str(snapshot)
        assert marker not in approved.stdout and marker not in denied.stdout
    revoked = cli("--developer-mode", "--root", str(root), "revoke", jobs[0].name)
    assert revoked.returncode == 0
    assert store.read(jobs[0].name)["grant"]["revoked"]
