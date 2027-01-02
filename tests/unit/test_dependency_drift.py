# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for dependency version diagnosis and its nightly workflow wiring."""

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "dependency-drift-canary.yml"
MODULE_PATH = REPO / "util" / "dependency_drift.py"
SPEC = importlib.util.spec_from_file_location("dependency_drift", MODULE_PATH)
dependency_drift = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dependency_drift)


def _load_import_test_module():
    path = REPO / "tests" / "unit" / "test_import_all_modules.py"
    spec = importlib.util.spec_from_file_location("test_import_all_modules", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _versions(path: Path, packages: list[dict[str, str]]) -> None:
    path.write_text(json.dumps({"packages": packages}), encoding="utf-8")


def test_version_comparison_normalizes_names_and_reports_add_remove_and_updates(
    tmp_path,
):
    previous_path = tmp_path / "previous.json"
    current_path = tmp_path / "current.json"
    _versions(
        previous_path,
        [
            {"name": "httpx", "version": "0.28.1"},
            {"name": "old-package", "version": "1.0"},
            {"name": "unchanged", "version": "2.0"},
        ],
    )
    _versions(
        current_path,
        [
            {"name": "HTTPX", "version": "0.29.0"},
            {"name": "new-package", "version": "3.0"},
            {"name": "unchanged", "version": "2.0"},
        ],
    )

    changes = dependency_drift.compare_versions(
        dependency_drift.load_versions(previous_path),
        dependency_drift.load_versions(current_path),
    )

    assert changes == [
        {"name": "HTTPX", "previous": "0.28.1", "current": "0.29.0"},
        {"name": "new-package", "previous": None, "current": "3.0"},
        {"name": "old-package", "previous": "1.0", "current": None},
    ]


def test_report_names_missing_baseline_and_each_failed_surface(tmp_path):
    current = tmp_path / "current.json"
    _versions(current, [{"name": "gaia", "version": "0.1"}])

    report = dependency_drift.render_report(
        platform="macos-x64",
        python_version="3.10",
        baseline_status="first-run",
        previous_path=tmp_path / "previous.json",
        current_path=current,
        outcomes={"install": "failure", "imports": "skipped", "init": "skipped"},
    )

    assert "no successful canary baseline exists yet" in report
    assert "Install: **failure**" in report
    assert "Module imports: **skipped**" in report
    assert "Offline `gaia init` plan: **skipped**" in report


def test_report_fails_if_a_restored_baseline_is_missing(tmp_path):
    current = tmp_path / "current.json"
    _versions(current, [{"name": "gaia", "version": "0.1"}])

    with pytest.raises(ValueError, match="could not read dependency versions"):
        dependency_drift.render_report(
            platform="linux-x64",
            python_version="3.13",
            baseline_status="restored",
            previous_path=tmp_path / "missing.json",
            current_path=current,
            outcomes={"install": "success", "imports": "success", "init": "success"},
        )


def test_issue_summary_includes_available_reports_and_names_missing_artifacts(tmp_path):
    reports = tmp_path / "reports"
    artifact = reports / "dependency-drift-linux-x64-py3.10"
    artifact.mkdir(parents=True)
    (artifact / "report.md").write_text(
        "### linux-x64, Python 3.10\n\nInstall: **failure**\n",
        encoding="utf-8",
    )
    output = tmp_path / "issue.md"

    dependency_drift.summarize(
        reports_root=reports,
        output=output,
        commit="abc123",
        run_url="https://github.com/amd/gaia/actions/runs/123",
        workflow_result="failure",
    )

    body = output.read_text(encoding="utf-8")
    assert "linux-x64, Python 3.10" in body
    assert "dependency-drift-windows-x64-py3.13" in body
    assert "https://github.com/amd/gaia/actions/runs/123" in body


def _workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_workflow_runs_only_on_schedule_or_manual_dispatch():
    workflow = _workflow()
    assert set(workflow[True]) == {"schedule", "workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}


def test_matrix_covers_supported_platforms_and_python_floor_and_ceiling():
    job = _workflow()["jobs"]["canary"]
    matrix = job["strategy"]["matrix"]

    assert set(matrix["python-version"]) == {"3.10", "3.13"}
    assert set(matrix["platform"]) == {
        "linux-x64",
        "windows-x64",
        "macos-arm64",
        "macos-x64",
    }
    assert {row["platform"] for row in matrix["include"]} == {
        "linux-x64",
        "windows-x64",
        "macos-arm64",
        "macos-x64",
    }
    intel = next(row for row in matrix["include"] if row["platform"] == "macos-x64")
    assert intel["os"] == "macos-15-intel"
    assert job["strategy"]["fail-fast"] is False


def test_workflow_uses_fresh_prerelease_installs_and_real_smokes():
    job = _workflow()["jobs"]["canary"]
    steps = job["steps"]
    install = next(step for step in steps if step.get("id") == "install")
    imports = next(step for step in steps if step.get("id") == "imports")
    init = next(step for step in steps if step.get("id") == "init")
    baseline = next(step for step in steps if step.get("id") == "baseline")
    text = WORKFLOW.read_text(encoding="utf-8")

    assert "--pre" in install["run"] and "--upgrade" in install["run"]
    assert "--no-cache-dir" in install["run"]
    assert ".[rag,ui,mcp]" in install["run"]
    assert "tests/unit/test_import_all_modules.py" in imports["run"]
    assert "init --profile chat --plan --json" in init["run"]
    assert "actions/cache" not in text and "cache: " not in text
    assert baseline["continue-on-error"] is True

    for step_id in ("baseline", "install", "imports", "init"):
        step = next(step for step in steps if step.get("id") == step_id)
        assert "timeout-minutes" in step

    fail_step = next(
        step for step in steps if "Fail if any canary check" in step.get("name", "")
    )
    assert '"baseline:$BASELINE_OUTCOME"' not in fail_step["run"]

    imports_env = imports.get("env", {})
    assert imports_env.get("GAIA_DEPENDENCY_DRIFT_CANARY") == "1"


def test_dependency_drift_env_disables_optional_import_allowlist(monkeypatch):
    module = _load_import_test_module()
    failure = {"type": "ModuleNotFoundError", "missing": "mcp.server"}
    monkeypatch.setenv("GAIA_DEPENDENCY_DRIFT_CANARY", "1")
    assert module._is_optional_extra_missing(failure) is False
    monkeypatch.delenv("GAIA_DEPENDENCY_DRIFT_CANARY")
    assert module._is_optional_extra_missing(failure) is True


def test_issues_are_only_updated_on_scheduled_main_runs():
    workflow = _workflow()
    issue_job = workflow["jobs"]["report"]
    assert "github.event_name == 'schedule'" in issue_job["if"]
    assert "github.ref == 'refs/heads/main'" in issue_job["if"]
    uses = [step.get("uses", "") for step in issue_job["steps"]]
    assert "./.github/actions/auto-issue" in uses
    action_step = next(
        step
        for step in issue_job["steps"]
        if step.get("uses") == "./.github/actions/auto-issue"
    )
    assert action_step["with"]["update"] == "edit"
    assert any(
        step.get("with", {}).get("mode") == "resolve" for step in issue_job["steps"]
    )
