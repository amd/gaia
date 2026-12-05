# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A summary check fails when a child job was cancelled or timed out.

Electron's "Test Summary" only failed on a child result of `failure`, so 11 of 12
sampled cancelled runs showed it green while the Agent UI Vitest job never
finished. The MCP and C++ summaries skipped themselves when a child was cancelled,
and the MCPAgent summary also passed on a failed matrix. A skipped check reads
as passing. Each now skips only when the whole run was
cancelled (a newer run reports) and otherwise fails on anything but success or an
expected skip.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"

SUMMARIES = {
    "test_electron.yml": "test-summary",
    "test_mcp.yml": "mcp-test-summary",
    "test_agent_mcp_server.yml": "test-summary",
    "build_cpp.yml": "cpp-build-summary",
}

posix_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="runs the workflow's bash step",
)


def _job(workflow: str) -> dict:
    data = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    return data["jobs"][SUMMARIES[workflow]]


@pytest.mark.parametrize("workflow", sorted(SUMMARIES))
def test_the_summary_skips_only_a_cancelled_run(workflow: str):
    gate = str(_job(workflow).get("if", ""))
    assert "!cancelled()" in gate, f"{workflow}: a superseded run must not report"
    assert "always()" not in gate, f"{workflow}: always() reports on a cancelled run"
    assert (
        "result != 'cancelled'" not in gate
    ), f"{workflow}: skipping on a cancelled child reads as a pass"


def _exit_code(workflow: str, results: dict[str, str]) -> int:
    script = _job(workflow)["steps"][0]["run"]

    def result_of(match: re.Match) -> str:
        return results.get(match.group(1), "success")

    script = re.sub(r"\$\{\{\s*needs\.([\w-]+)\.result\s*\}\}", result_of, script)
    assert "${{" not in script, f"{workflow}: an expression this test cannot render"
    return subprocess.run(
        [shutil.which("bash"), "-e", "-c", script],
        capture_output=True,
        text=True,
        check=False,
    ).returncode


@posix_bash
@pytest.mark.parametrize(
    "workflow, results, passes",
    [
        ("test_electron.yml", {}, True),
        ("test_electron.yml", {"test-webui-vitest": "cancelled"}, False),
        ("test_electron.yml", {"test-sigterm-quit": "failure"}, False),
        (
            "test_electron.yml",
            {
                "test-electron-framework": "skipped",
                "test-webui-vitest": "skipped",
                "test-apps-integration": "skipped",
                "test-sigterm-quit": "skipped",
            },
            True,
        ),
        ("test_mcp.yml", {}, True),
        ("test_mcp.yml", {"test-mcp-windows": "cancelled"}, False),
        (
            "test_mcp.yml",
            {"test-mcp-windows": "skipped", "test-mcp-linux": "skipped"},
            True,
        ),
        ("test_agent_mcp_server.yml", {}, True),
        ("test_agent_mcp_server.yml", {"test-mcp-agent": "skipped"}, True),
        ("test_agent_mcp_server.yml", {"test-mcp-agent": "failure"}, False),
        ("test_agent_mcp_server.yml", {"test-mcp-agent": "cancelled"}, False),
        ("build_cpp.yml", {}, True),
        (
            "build_cpp.yml",
            {
                "build-and-test": "cancelled",
                "install-test": "skipped",
                "shared-lib-test": "skipped",
            },
            False,
        ),
        (
            "build_cpp.yml",
            {
                "build-and-test": "skipped",
                "install-test": "skipped",
                "shared-lib-test": "skipped",
            },
            True,
        ),
        # The STX integration lane stays warn-only, as before.
        ("build_cpp.yml", {"integration-test": "failure"}, True),
    ],
)
def test_the_summary_verdict(workflow: str, results: dict[str, str], passes: bool):
    assert (_exit_code(workflow, results) == 0) is passes
