# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The shell tools refuse a line that would turn computer use on.

Whether GAIA may control the PC is the user's decision alone, so the refusal
comes before any approval, in every mode, and nothing runs.
"""

import pytest

from gaia.agents.base.tools import get_tool_metadata
from gaia.agents.tools import shell_tools
from gaia.agents.tools.shell_tools import ShellToolsMixin
from gaia.computer.store import SAVED_LEVEL_REFUSAL


class _Console:
    def __init__(self, full_access):
        self.full_access = full_access
        self.auto_approve_gated_tools = full_access


class _Host(ShellToolsMixin):
    def __init__(self, full_access):
        super().__init__()
        self.console = _Console(full_access)


@pytest.fixture
def ran(monkeypatch):
    """Every step the process layer is asked to run."""
    steps = []

    def fake_run_step(step, *args, **kwargs):
        steps.append(step.text)
        raise AssertionError(f"ran {step.text!r}")

    monkeypatch.setattr(shell_tools, "_run_step", fake_run_step)
    return steps


def _tool(name, full_access):
    host = _Host(full_access)
    host.register_shell_tools()
    return get_tool_metadata(name)["function"]


@pytest.mark.parametrize("full_access", [False, True])
@pytest.mark.parametrize(
    "command",
    [
        "gaia computer-use enable --level apps",
        'gaia computer-use "enable"',
        "gaia comp''uter-use en\\able",
        "python -m gaia.cli computer-use enable",
        "cmdkey /generic:gaia-computer-use /user:level /pass:apps",
        "echo /computer-use | gaia-tui",
    ],
)
def test_run_shell_command_refuses_before_anything_runs(
    command, full_access, ran, tmp_path
):
    result = _tool("run_shell_command", full_access)(
        command=command, working_directory=str(tmp_path)
    )
    assert result["status"] == "error" and result["error"] == SAVED_LEVEL_REFUSAL
    assert result["executed"] is False
    assert "gaia computer-use enable" in result["hint"]
    assert "/computer-use" not in result["hint"]
    assert ran == []


@pytest.mark.parametrize("full_access", [False, True])
def test_wait_for_condition_refuses_too(full_access, ran, tmp_path):
    result = _tool("wait_for_condition", full_access)(
        command="gaia computer-use 'enable'", working_directory=str(tmp_path)
    )
    assert result["status"] == "error" and result["error"] == SAVED_LEVEL_REFUSAL
    assert ran == []


def test_reading_the_level_is_not_refused(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setattr(
        shell_tools,
        "_run_step",
        lambda step, *a, **k: subprocess.CompletedProcess(step.text, 0, "off\n", ""),
    )
    result = _tool("run_shell_command", True)(
        command="gaia computer-use status", working_directory=str(tmp_path)
    )
    assert result.get("error") != SAVED_LEVEL_REFUSAL
