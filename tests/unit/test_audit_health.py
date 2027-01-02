# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A failed audit night files one issue, and a green rotation closes it.

The rotation confirmed it started each audit but never that it finished, so the
doc walkthrough failed every rotation night for months unseen (#8575).
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "audit" / "audit_health.py"
ROTATION_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "claude-audit-rotation.yml"

NOW = datetime(2026, 12, 5, 10, 20, tzinfo=timezone.utc)
CODE = "claude-nightly-audit.yml"
SECURITY = "claude-security-audit.yml"
WALK = "claude-weekly-doc-walkthrough.yml"


@pytest.fixture(scope="module")
def health():
    spec = importlib.util.spec_from_file_location("audit_health", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run(day: int, conclusion: str, run_id: int = 1, hour: int = 10):
    return {
        "id": run_id,
        "created_at": f"2026-12-{day:02d}T{hour:02d}:24:00Z",
        "conclusion": conclusion,
        "event": "workflow_dispatch",
        "displayTitle": f"Audit — rotation night {20000 + day}",
    }


def _check(health, tmp_path: Path, histories: dict, capsys) -> tuple[dict, str]:
    body = tmp_path / "body.md"
    health.main(
        ["--repo", "amd/gaia", "--body-file", str(body)],
        history_of=lambda wf: histories.get(wf, []),
        now=NOW,
    )
    out = dict(
        line.split("=", 1) for line in capsys.readouterr().out.splitlines() if line
    )
    return out, body.read_text(encoding="utf-8") if body.exists() else ""


def test_all_green_closes_the_issue(health, tmp_path, capsys):
    histories = {
        CODE: [_run(3, "success")],
        SECURITY: [_run(4, "success")],
        WALK: [_run(2, "success")],
    }
    out, body = _check(health, tmp_path, histories, capsys)
    assert out == {"failed": "false", "new": "false"}
    assert body == ""


def test_last_nights_failure_is_new_and_named(health, tmp_path, capsys):
    histories = {
        CODE: [_run(3, "success")],
        SECURITY: [_run(4, "failure", run_id=47314779409)],
        WALK: [_run(2, "success")],
    }
    out, body = _check(health, tmp_path, histories, capsys)
    assert out == {"failed": "true", "new": "true"}
    assert "security audit" in body
    assert "https://github.com/amd/gaia/actions/runs/47314779409" in body
    assert "doc walkthrough" not in body


def test_a_failure_the_last_check_saw_is_not_reported_again(health, tmp_path, capsys):
    # Failed three nights ago: the previous check already filed or commented.
    histories = {WALK: [_run(2, "failure")], CODE: [_run(3, "success")]}
    out, body = _check(health, tmp_path, histories, capsys)
    assert out == {"failed": "true", "new": "false"}
    assert "doc walkthrough" in body


def test_only_the_newest_run_counts(health, tmp_path, capsys):
    histories = {WALK: [_run(2, "success", run_id=2), _run(1, "failure", run_id=1)]}
    out, _ = _check(health, tmp_path, histories, capsys)
    assert out["failed"] == "false"
    # Order in the input does not matter.
    histories = {WALK: [_run(1, "success", run_id=1), _run(4, "failure", run_id=2)]}
    out, _ = _check(health, tmp_path, histories, capsys)
    assert out == {"failed": "true", "new": "true"}


@pytest.mark.parametrize(
    "conclusion", ["failure", "cancelled", "timed_out", "startup_failure"]
)
def test_any_unfinished_conclusion_is_a_failure(health, tmp_path, capsys, conclusion):
    out, _ = _check(health, tmp_path, {CODE: [_run(4, conclusion)]}, capsys)
    assert out["failed"] == "true"


def test_an_audit_with_no_rotation_history_is_not_a_failure(health, tmp_path, capsys):
    out, _ = _check(health, tmp_path, {}, capsys)
    assert out == {"failed": "false", "new": "false"}


def test_cutoff_run_with_synthesis_is_reported_as_filed_not_missing(
    health, tmp_path, capsys
):
    histories = {
        CODE: [
            {
                **_run(4, "failure", run_id=99),
                "jobs": [
                    {"name": "audit (docs, normal)", "conclusion": "failure"},
                    {"name": "synthesize", "conclusion": "success"},
                ],
            }
        ]
    }
    out, body = _check(health, tmp_path, histories, capsys)
    assert out == {"failed": "true", "new": "true"}
    assert "cut off" in body.lower()
    assert (
        "findings were filed" in body.lower()
        or "synthesis filed findings" in body.lower()
    )
    assert "never filed" not in body.lower()


def test_the_rotation_reports_and_resolves_the_one_key():
    steps = yaml.safe_load(ROTATION_WORKFLOW.read_text(encoding="utf-8"))["jobs"][
        "dispatch"
    ]["steps"]
    by_name = {s.get("name"): s for s in steps}
    check = by_name["Check each audit's last rotation run"]
    assert "scripts/audit/audit_health.py" in check["run"]
    assert "!cancelled()" in check["if"], "a failed dispatch must not skip the check"

    report = by_name["File or update the failed-audit issue"]
    resolve = by_name[
        "Close the failed-audit issue once every audit's last run is green"
    ]
    assert report["with"]["mode"] == "report"
    assert "steps.health.outputs.new == 'true'" in report["if"]
    assert resolve["with"]["mode"] == "resolve"
    assert "steps.health.outputs.failed == 'false'" in resolve["if"]
    assert report["with"]["key"] == resolve["with"]["key"] == "claude-audit-failed"
