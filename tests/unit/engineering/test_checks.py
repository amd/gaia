# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A model response, a skipped suite or a screenshot alone cannot certify a repair."""

from types import SimpleNamespace

import pytest

from gaia.engineering import checks, coder, visual
from gaia.engineering.findings import Finding
from gaia.engineering.repairs import Repairs
from gaia.engineering.service import EngineeringService


@pytest.mark.parametrize(
    "names",
    [
        ("src/gaia/app.py",),
        ("src/gaia/apps/webui/src/app.tsx",),
        ("cpp/src/agent.cpp", "tests/unit/test_example.py"),
        ("hub/skills/inbox-triage/SKILL.md",),
        ("tests/unit/test_example.py",),
    ],
)
def test_a_real_regression_check_is_required(names):
    with pytest.raises(ValueError, match="regression"):
        checks.plan(SimpleNamespace(files=names))


def test_allowlisted_host_plans_use_only_matching_test_files():
    plan = checks.plan(
        SimpleNamespace(
            files=(
                "src/gaia/developer_mode.py",
                "tests/unit/test_example.py",
                "cpp/src/agent.cpp",
                "cpp/tests/test_agent.cpp",
                "src/gaia/apps/webui/src/app.tsx",
                "src/gaia/apps/webui/src/app.test.tsx",
            )
        )
    )
    assert plan == dict(
        pytest=["tests/unit/test_example.py"],
        gtest=["cpp/tests/test_agent.cpp"],
        ui=True,
        vitest=["src/app.test.tsx"],
    )


def test_the_single_correction_uses_categories_not_test_output(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    repairs = Repairs(EngineeringService(tmp_path / "jobs", developer_mode=True))
    finding = Finding("inbox", "duplicate")
    record = repairs.create(finding, "gaia")
    calls = []

    def edit(task, **kwargs):
        calls.append((task, kwargs["previous_tree"]))
        return coder.FixResult(
            "local",
            "opaque",
            "a" * 40,
            "gaia",
            coder.NATIVE_MODEL,
            0,
            changed_files=["src/gaia/app.py"],
            answer="private-output",
        )

    monkeypatch.setattr(coder, "start_fix", edit)
    monkeypatch.setattr(
        "gaia.engineering.repairs.capture", lambda *a: SimpleNamespace(tree="b" * 40)
    )

    def verify(manager, key, revision):
        return manager.save(
            manager.get(key),
            status="failed_checks",
            checks=[dict(status="assertion", suite="pytest", failed=1, passed=0)],
        )

    monkeypatch.setattr(checks, "verify", verify)
    result = repairs.repair(record, finding.task(), run_tests=True)
    assert len(calls) == 2 and result.attempts == 2 and result.exit_code == 1
    assert "independent test failed" in calls[1][0]
    assert calls[1][1] == "b" * 40
    assert "private-output" not in str(calls) + str(repairs.list())
    assert repairs.get(record["fix_id"])["status"] == "failed_checks"


def test_visual_results_are_bounded_and_never_return_dom_text(tmp_path):
    import json

    name = visual.SCENES[0]
    file = tmp_path / (name + ".json")
    data = dict(
        width=390,
        height=844,
        checked=3,
        clipped=1,
        overflow=50,
        issues=["layout"],
        text="private-name",
    )
    file.write_text(json.dumps(data))
    png = tmp_path / (name + ".png")
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    inspected = visual.assessments(tmp_path)
    assert inspected[0]["issues"] == ["layout"] and "private-name" not in str(inspected)
    file.write_text(json.dumps(dict(data, issues=["untrusted-detail"])))
    with pytest.raises(ValueError, match="Invalid visual"):
        visual.assessments(tmp_path)
    with pytest.raises(ValueError, match="Unknown screenshot"):
        visual.screenshot(tmp_path, "../outside")
    png.write_bytes(b"not a png")
    with pytest.raises(ValueError, match="Invalid screenshot"):
        visual.screenshot(tmp_path, name)


def test_missing_browser_or_empty_scene_set_fails(monkeypatch, tmp_path):
    ui = tmp_path / checks.UI
    (ui / "visual").mkdir(parents=True)
    monkeypatch.setattr(
        visual, "build_ui", lambda *a: checks.Check("build", "passed", 1)
    )
    monkeypatch.setattr(visual, "run", lambda *a, **kw: ("passed", ""))
    checks_run = visual.check_ui(
        tmp_path, [], {}, tmp_path / "shots", tmp_path / "cache"
    )
    assert checks_run[-1] == checks.Check("ui", "failed", 0, 6)
