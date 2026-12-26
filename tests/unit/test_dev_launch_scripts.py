# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Dev launchers expose the checkout's gaia-agent compatibility wrapper.

The TUI and wrapper run a separate native engine. Set GAIA_GAIACPP_PATH
to choose a local gaiacpp build while developing.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_BIN = REPO_ROOT / "scripts" / "dev" / "bin"
LAUNCHERS = {
    "run-tui.sh": REPO_ROOT / "scripts" / "dev" / "run-tui.sh",
    "run-tui.bat": REPO_ROOT / "scripts" / "dev" / "run-tui.bat",
}


class TestAgentShim:
    @pytest.mark.parametrize("name", ["gaia-agent", "gaia-agent.cmd"])
    def test_shim_exists(self, name):
        """One per platform — a POSIX shell has no use for the .cmd and vice versa."""
        assert (DEV_BIN / name).is_file()

    @pytest.mark.parametrize("name", ["gaia-agent", "gaia-agent.cmd"])
    def test_shim_runs_the_native_launcher(self, name):
        body = (DEV_BIN / name).read_text(encoding="utf-8")
        assert re.search(r"-m\s+gaiapy\s+", body)

    @pytest.mark.parametrize("module", ["gaiapy", "gaiapy.server"])
    def test_stdio_launcher_without_ui_extra(self, tmp_path, module):
        """Both the current and legacy command can dispatch without FastAPI."""
        env = os.environ.copy()
        env.update(
            HOME=str(tmp_path),
            USERPROFILE=str(tmp_path),
            GAIA_HOME=str(tmp_path / ".gaia"),
        )
        env["PYTHONPATH"] = os.pathsep.join(
            str(REPO_ROOT / path) for path in ("src", "hub/agents/gaia/python")
        )
        probe = """
import os, runpy, sys
sys.modules["fastapi"] = None
from gaia import harness_cli

def launch(argv):
    assert argv == ["native-test", "--stdio", "--model", "test-model"]
    raise SystemExit(41)

harness_cli.resolve_gaiacpp = lambda: "native-test"
harness_cli.run_program = launch
harness_cli.native_command = lambda argv: (argv, {})
os.execve = lambda executable, argv, env: launch(argv)
module = sys.argv[1]
sys.argv = [module, "--model", "test-model"]
runpy.run_module(module, run_name="__main__")
"""
        result = subprocess.run(
            [sys.executable, "-c", probe, module],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 41, result.stderr

    @pytest.mark.parametrize("name", ["gaia-agent", "gaia-agent.cmd"])
    def test_shim_exports_the_checkout_on_pythonpath(self, name):
        """The child is a fresh interpreter and inherits none of the parent's path."""
        body = (DEV_BIN / name).read_text(encoding="utf-8")
        assert "PYTHONPATH" in body, f"{name} must set PYTHONPATH"
        for package_root in ("src", "gaia"):
            assert package_root in body, (
                f"{name} must put {package_root} on PYTHONPATH, or the agent "
                "imports a different checkout's source."
            )


class TestPosixExecutability:
    """Mode is checked in git, not on disk — Windows checkouts report 0666.

    Both commands must be executable when invoked from a POSIX shell.
    """

    @pytest.mark.parametrize(
        "relative", ["scripts/dev/bin/gaia-agent", "scripts/dev/run-tui.sh"]
    )
    def test_committed_mode_is_executable(self, relative):
        result = subprocess.run(
            ["git", "ls-files", "-s", "--", relative],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            pytest.skip(f"{relative} is not tracked by git here")
        mode = result.stdout.split()[0]
        assert mode == "100755", (
            f"{relative} is committed as {mode}; it must be 100755. "
            "Fix with: git update-index --chmod=+x " + relative
        )


class TestLaunchScripts:
    @pytest.mark.parametrize("name", sorted(LAUNCHERS))
    def test_launcher_prepends_the_shim_directory(self, name):
        """Prepended, not appended: an installed gaia-agent must not win."""
        body = LAUNCHERS[name].read_text(encoding="utf-8")
        assert re.search(
            r"PATH\s*=.*scripts[\\/]dev[\\/]bin", body
        ), f"{name} must expose the checkout's gaia-agent shim on PATH."

    @pytest.mark.parametrize("name", sorted(LAUNCHERS))
    def test_launcher_does_not_promise_a_dev_mode_env_var(self, name):
        """GAIA_GAIA_AGENT_MODE selects a DAEMON sidecar build.

        The flagship is spawned directly over stdio and never consults it, so
        setting it here did nothing while reading as the load-bearing line.
        """
        body = LAUNCHERS[name].read_text(encoding="utf-8")
        assert "GAIA_GAIA_AGENT_MODE" not in body, (
            f"{name} sets GAIA_GAIA_AGENT_MODE, which only affects the daemon "
            "sidecar path. The TUI spawns the flagship as a subprocess and "
            "ignores it."
        )
