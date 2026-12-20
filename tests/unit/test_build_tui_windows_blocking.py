# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
A Windows-only TUI regression must turn the TUI check red.

The Windows test leg used to be advisory (``continue-on-error``) and skipped the
``tui/test`` integration suite, so a break that only showed on Windows merged
with every check green (#4791). These assertions keep it a blocking, full run.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOW = (
    Path(__file__).resolve().parents[2] / ".github" / "workflows" / "build_tui.yml"
)


@pytest.fixture(scope="module")
def test_job() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["test"]


def test_windows_is_a_matrix_leg(test_job):
    matrix = test_job["strategy"]["matrix"]
    oses = set(matrix.get("os", [])) | {i.get("os") for i in matrix.get("include", [])}
    assert {"ubuntu-latest", "macos-latest", "windows-latest"} <= oses


def test_no_leg_is_advisory(test_job):
    assert (
        "continue-on-error" not in test_job
    ), "a test leg can fail without failing the run"
    for leg in test_job["strategy"]["matrix"].get("include", []):
        assert not leg.get("advisory"), leg


def test_every_os_runs_the_whole_suite_under_race(test_job):
    run = next(s for s in test_job["steps"] if s.get("name") == "Run tests (race)")
    assert "if" not in run
    cmd = run["run"]
    assert "go test ./..." in cmd and "-race" in cmd
    assert "runner.os" not in cmd, "the test command branches per OS"
    assert "grep -v" not in cmd, "a package is filtered out of the run"


def test_platform_installer_checks_share_only_the_binaries_and_version():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    binaries = jobs["installer-binaries"]
    assert binaries["with"]["installers"] is False
    assert "test" in binaries["needs"]
    for name, platforms in (
        ("installers", {"darwin-arm64", "linux-x64"}),
        ("installers-intel", {"darwin-x64"}),
    ):
        job = jobs[name]
        assert (
            job["uses"] == binaries["uses"] == "./.github/workflows/tui_installers.yml"
        )
        assert set(job["with"]["platforms"].split()) == platforms
        assert job["with"]["build_binaries"] is False
        assert set(job["needs"]) == {"installer-binaries", "installer-version"}

    windows = jobs["windows-setup"]
    assert set(windows["needs"]) == {"installer-binaries", "installer-version"}
    assert "needs.installer-binaries.outputs.binaries_ok" in windows["if"]


def test_unused_windows_legs_cannot_cancel_a_sibling_freeze():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    core = yaml.safe_load(
        WORKFLOW.with_name("build_core.yml").read_text(encoding="utf-8")
    )
    group = core["jobs"]["freeze"]["concurrency"]["group"]
    # Both calls use the same prefix and omit win32-x64. The want/skip
    # expression therefore resolves to the same value for both calls.
    assert "-${{ inputs.platforms }}-" in group
    requests = [
        jobs[j]["with"]["platforms"] for j in ("installers", "installers-intel")
    ]
    assert len(set(requests)) == 2
    assert all("win32-x64" not in request.split() for request in requests)


def test_full_tui_gate_requires_both_installer_smoke_results():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    gate = jobs["tui-result"]
    assert gate["if"] == "always()"
    assert {
        "installer-binaries",
        "installers",
        "installers-intel",
        "windows-setup",
    } <= set(gate["needs"])
    script = gate["steps"][0]["run"]
    check = script.split('if [ "$FULL" = true ]; then', 1)[1]
    assert "for job in installers installers-intel" in check
    assert '.[$j].outputs.installers_ok == "true"' in check
    assert check.index("failed=1") < check.index('exit "$failed"')
