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

import os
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


def _run_summary(
    workflow: str, results: dict[str, str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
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
        env={**os.environ, **(env or {})},
    )


def _exit_code(workflow: str, results: dict[str, str]) -> int:
    return _run_summary(workflow, results).returncode


@posix_bash
@pytest.mark.parametrize(
    "workflow, results, passes",
    [
        ("test_electron.yml", {}, True),
        ("test_electron.yml", {"test-webui-vitest": "cancelled"}, False),
        ("test_electron.yml", {"test-sigterm-quit": "failure"}, False),
        ("test_electron.yml", {"test-covered-window": "failure"}, False),
        (
            "test_electron.yml",
            {
                "test-electron-framework": "skipped",
                "test-webui-vitest": "skipped",
                "test-apps-integration": "skipped",
                "test-sigterm-quit": "skipped",
                "test-covered-window": "skipped",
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
        # Compilation no longer depends on the availability of lab hardware.
        ("build_cpp.yml", {"integration-build": "failure"}, False),
        ("build_cpp.yml", {"integration-build": "cancelled"}, False),
        # The STX integration lane stays warn-only, as before.
        ("build_cpp.yml", {"integration-test": "failure"}, True),
    ],
)
def test_the_summary_verdict(workflow: str, results: dict[str, str], passes: bool):
    assert (_exit_code(workflow, results) == 0) is passes


@posix_bash
@pytest.mark.parametrize(
    "kind, detail, says",
    [
        (
            "tests",
            "failed tests: IntegrationHealthTest.CheckMemory",
            "tests failed on stxp-01, not the runner -- failed tests: "
            "IntegrationHealthTest.CheckMemory",
        ),
        (
            "runner-setup",
            "could not load Gemma-4-E4B-it-GGUF (llama-server failed to start)",
            "runner stxp-01 could not load Gemma-4-E4B-it-GGUF "
            "(llama-server failed to start). A runner fault, not this change",
        ),
        (
            "build",
            "could not build the integration tests: a compile error in this "
            "change, or a toolchain the runner blocks",
            "stxp-01 could not build the integration tests: a compile error in "
            "this change, or a toolchain the runner blocks",
        ),
        ("", "", "failed on stxp-01 before it could say why"),
    ],
)
def test_the_stx_warning_says_whether_the_runner_or_the_tests_failed(
    kind: str, detail: str, says: str
):
    run = _run_summary(
        "build_cpp.yml",
        {"integration-test": "failure"},
        {
            "STX_FAILURE_KIND": kind,
            "STX_FAILURE_DETAIL": detail,
            "STX_RUNNER": "stxp-01",
        },
    )
    assert run.returncode == 0, "the STX lane stays non-blocking"
    assert says in run.stdout
    assert "runner infrastructure issue" not in run.stdout


def test_the_stx_job_reports_the_kind_of_failure_and_keeps_the_server_log():
    job = yaml.safe_load((WORKFLOWS / "build_cpp.yml").read_text(encoding="utf-8"))[
        "jobs"
    ]["integration-test"]
    assert set(job["outputs"]) == {"failure_kind", "failure_detail", "runner"}
    steps = {s.get("name"): s for s in job["steps"]}
    classify = steps["Classify the failure"]
    assert classify["id"] == "classify" and "!cancelled()" in classify["if"]
    run_tests = steps["Start Lemonade Server and run integration tests"]["run"]
    # Installed Lemonade logs to %TEMP%; the artifact reads the workspace.
    assert '$env:TEMP "lemonade-server.log"' in run_tests
    assert "Tee-Object -FilePath cpp-integration-ctest.log" in run_tests
    phases = [
        'Set-Content -Path integration-phase.txt -Value "pull $env:GAIA_CPP_TOOL_MODEL"',
        "lemonade pull $env:GAIA_CPP_TOOL_MODEL",
        'Set-Content -Path integration-phase.txt -Value "load $env:GAIA_CPP_TOOL_MODEL"',
        'Invoke-RestMethod -Method Post -Uri "$env:GAIA_CPP_BASE_URL/load"',
        'Set-Content -Path integration-phase.txt -Value "tests"',
        "ctest @common",
    ]
    positions = [run_tests.index(phase) for phase in phases]
    assert positions == sorted(positions)
    # 2>&1 on a native command under ErrorAction Stop aborts the step mid-log.
    assert "2>&1 |" not in run_tests
    # A blocked compiler or test program is named from the logs these two steps keep.
    for step in (
        "Ensure C++ build tools are available",
        "Configure and build integration tests",
    ):
        assert "Tee-Object -FilePath cpp-integration-build.log" in steps[step]["run"]
    assert "cpp-integration-build.log" in classify["run"]
    assert "CppFailureKind.ps1" in classify["run"]
    uploaded = steps["Upload server logs"]["with"]["path"]
    assert "lemonade-server.log" in uploaded and "cpp-integration-ctest.log" in uploaded
    summary = _job("build_cpp.yml")["steps"][0]["env"]
    assert summary["STX_FAILURE_KIND"].strip() == (
        "${{ needs.integration-test.outputs.failure_kind }}"
    )
