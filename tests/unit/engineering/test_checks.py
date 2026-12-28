# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A model response, a skipped suite or a screenshot alone cannot certify a repair."""

import sys
from pathlib import Path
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


def test_existing_api_contract_also_runs_for_a_developer_setting_change():
    test = "tests/unit/chat/ui/test_server.py"
    companion = "tests/unit/test_developer_mode.py"
    files = ("src/gaia/developer_mode.py", "tests/unit/test_regression.py")
    candidate = SimpleNamespace(base="a" * 40, files=files, diff="")
    selected = checks.plan(candidate)
    repo = SimpleNamespace(
        repo="cache",
        git=lambda *args, **kwargs: "\0".join(
            [test, companion, "tests/unit/unrelated.py"]
        ),
    )
    checks.include_existing(repo, candidate, selected)
    assert set(selected["pytest"]) == {
        files[1],
        companion,
        test + "::TestDeveloperModeSetting",
    }


@pytest.mark.parametrize(
    "replacement",
    [
        "assert True",
        "pass",
        "assert task.count >= 0",
        "assert other.count == 0",
        "assert task.count == False",
        "assert task.count == 0 or True",
        "return\n    assert task.count == 0",
    ],
)
def test_a_behavior_change_cannot_remove_or_weaken_the_existing_test(replacement):
    original = "def test_contract():\n    assert task.count == 1"
    assert (
        checks._contract(original)[0]
        != checks._contract("def test_contract():\n    " + replacement)[0]
    )
    assert checks._contract(original)[0] == checks._contract(original[:-1] + "0")[0]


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


def test_packaged_host_uses_only_an_explicit_test_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(checks.sys, "frozen", True, raising=False)
    monkeypatch.delenv("GAIA_ENGINEERING_PYTHON", raising=False)
    test = tmp_path / "test_public.py"
    test.write_text("def test_synthetic(): assert True\n", encoding="utf-8")
    with checks.isolated_profile() as env:
        assert checks.python_tests(tmp_path, [test.name], env).status == "unavailable"
        monkeypatch.setenv("GAIA_ENGINEERING_PYTHON", sys.executable)
        assert checks.python_tests(tmp_path, [test.name], env) == checks.Check(
            "pytest", "passed", 1
        )


def test_native_dependency_discovery_preserves_only_system_paths(tmp_path, monkeypatch):
    from gaia.engineering.isolation import isolated_profile

    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "system"))
    monkeypatch.setenv("VCPKG_ROOT", str(tmp_path / "vcpkg"))
    monkeypatch.setenv("VCPKG_BINARY_SOURCES", "private-source")
    monkeypatch.setenv("FIREWORKS_API_KEY", "private-cloud")
    monkeypatch.setenv("GH_TOKEN", "private-git")
    monkeypatch.setattr(checks.shutil, "which", lambda _: "cmake")
    calls = []

    def build(cmd, folder, env, timeout):
        calls.append(cmd)
        assert env["ProgramFiles(x86)"] == str(tmp_path / "system")
        assert env["VCPKG_ROOT"] == str(tmp_path / "vcpkg")
        assert "private-" not in str(env)
        assert Path(env["USERPROFILE"]) == Path(env["TMP"])
        return "failed", "private-local-path"

    with isolated_profile() as env:
        monkeypatch.setattr(checks.sys, "platform", "win32")
        monkeypatch.setattr(checks, "run", build)
        assert checks.build_native(tmp_path, env, "tests_mock") == (
            "build_failed",
            None,
        )
    assert len(calls) == 1
    assert any("/MP4" in option for option in calls[0])


def test_visual_results_are_bounded_and_never_return_dom_text(tmp_path):
    import json

    from PIL import Image

    name = "phone-light"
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
    image = Image.new("RGB", (390, 844), "white")
    image.paste("black", (20, 20, 180, 50))
    image.save(png)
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


def test_real_screenshot_pixels_reject_blank_wrong_theme_and_wrong_size(tmp_path):
    from PIL import Image

    path = tmp_path / "chat-dark.png"
    image = Image.new("RGB", (1280, 800), "white")
    image.save(path)
    assert visual._image_issue(path, "chat-light", 1280, 800) == "empty"
    image.paste("black", (200, 200, 900, 700))
    image.save(path)
    assert visual._image_issue(path, "chat-dark", 1280, 800) == "theme"
    assert visual._image_issue(path, "chat-light", 1280, 800) is None
    with pytest.raises(ValueError, match="size"):
        visual._image_issue(path, "phone-dark", 390, 844)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    with pytest.raises(ValueError, match="Invalid screenshot"):
        visual._image_issue(path, "chat-dark", 1280, 800)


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
