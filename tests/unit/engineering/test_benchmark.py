# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Independent grading must never count an agent-written test or a green baseline."""

import subprocess
from types import SimpleNamespace

import pytest

from gaia.engineering import benchmark
from gaia.engineering.checks import Check
from gaia.engineering.repository import Repository
from gaia.engineering.service import EngineeringService
from gaia.engineering.source_guide import guide


def test_correction_guide_returns_only_checked_paths_and_current_lines():
    from gaia.engineering.candidate import Candidate
    from gaia.engineering.source_guide import correction_guide

    files = ("src/gaia/app.py", "tests/unit/test_app.py")
    diff = """diff --git a/src/gaia/app.py b/src/gaia/app.py
@@ -18,2 +20,3 @@ def private_example():
+print('private-output')
+@@ -1 +888 @@
+diff --git a/private.py b/private.py
@@ -55 +57 @@ private-context
diff --git a/tests/unit/test_app.py b/tests/unit/test_app.py
@@ -0,0 +1,9 @@
+# private-output
"""
    result = correction_guide(Candidate("a" * 32, "b" * 40, "c" * 40, files, diff))
    assert "src/gaia/app.py lines 20-22, 57-57" in result
    assert "tests/unit/test_app.py lines 1-9" in result
    assert "private" not in result and "888" not in result


def test_correction_guide_distinguishes_extra_lines_from_new_regressions():
    from gaia.engineering.candidate import Candidate
    from gaia.engineering.source_guide import correction_guide

    paths = ("tests/unit/test_existing.py", "tests/unit/test_fresh.py")
    diff = """diff --git a/tests/unit/test_existing.py b/tests/unit/test_existing.py
@@ -20 +20,2 @@ private-example
-assert result == 1
+assert result == 0
+assert private_example is None
@@ -35,2 +36 @@
-private-example
-private-example
+private-example
diff --git a/tests/unit/test_fresh.py b/tests/unit/test_fresh.py
new file mode 100644
@@ -0,0 +1,2 @@
+# private-example
+# private-example
"""
    guide = correction_guide(Candidate("a" * 32, "b" * 40, "c" * 40, paths, diff))
    assert "20-21 (+1 in existing test)" in guide
    assert "36-36 (-1 in existing test)" in guide
    assert "test_fresh.py lines 1-2 (new test)" in guide
    assert "private" not in guide and "assert" not in guide


def test_installed_benchmarks_match_the_public_gaia_fixes():
    from gaia.eval import flagship_tasks

    original = {t.id: t for t in flagship_tasks.load_suite("gaia-fixes")}
    for task in benchmark.tasks():
        assert task.prompt == original[task.id].prompt
        assert task.gaiafix == original[task.id].gaiafix


def test_pinned_cases_and_opt_out(tmp_path, monkeypatch):
    cases = benchmark.tasks()
    assert [case.id for case in cases] == list(benchmark.CASES)
    with pytest.raises(ValueError, match="Unknown"):
        benchmark.tasks("other")
    monkeypatch.setitem(benchmark.CASES, cases[0].id, "0" * 64)
    with pytest.raises(ValueError, match="inputs changed"):
        benchmark.tasks()
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "0")
    with pytest.raises(PermissionError):
        benchmark.run(None, explicit=True)


def test_neither_unreproduced_nor_unverifiable_tasks_count(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    service = EngineeringService(tmp_path, developer_mode=True)
    monkeypatch.setattr(benchmark, "snapshots", lambda *a: object())
    monkeypatch.setattr(
        benchmark, "trial", lambda *a: pytest.fail("No model call for an invalid task")
    )
    for state in (Check("pytest", "passed", 1), Check("pytest", "failed", 0, 2)):
        monkeypatch.setattr(benchmark, "grade", lambda *a: state)
        with pytest.raises(RuntimeError, match="Cannot reproduce"):
            benchmark.run(service)
    for trials in (0, True, 1.0):
        with pytest.raises(ValueError, match="one to five"):
            benchmark.run(service, trials=trials)


@pytest.mark.parametrize("reason", ["skipped", "error", "failed", "timeout"])
def test_green_reference_cannot_rescue_unproven_baseline(tmp_path, monkeypatch, reason):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    service = EngineeringService(tmp_path, developer_mode=True)
    monkeypatch.setattr(benchmark, "snapshots", lambda *a: object())
    results = iter([Check("pytest", reason, 0, 1), Check("pytest", "passed", 1)])
    monkeypatch.setattr(benchmark, "grade", lambda *a: next(results))
    monkeypatch.setattr(benchmark, "trial", lambda *a: pytest.fail("Invalid baseline"))
    with pytest.raises(RuntimeError, match="Cannot reproduce") as exc:
        benchmark.run(service)
    assert "Published fix passed (1 passed, 0 failed)" in str(exc.value)
    if reason == "timeout":
        assert "Original timeout" in str(exc.value)


def test_control_diagnostic_excludes_unknown_status_and_non_numeric_counts():
    for result in (
        Check("pytest", "private-output"),
        Check("pytest", "failed", "private-count", 1),
        Check("pytest", "failed", True, 1),
    ):
        assert benchmark._summary(result) == "unknown"


def test_search_and_hidden_test_overlay_only_use_pinned_git_objects(tmp_path):
    repo = Repository(tmp_path / "fixture")
    work = tmp_path / "work"
    source = "src/gaia/frobnicate.py"
    tests = "tests/unit/test_frobnicate.py"
    (work / source).parent.mkdir(parents=True)
    (work / tests).parent.mkdir(parents=True)

    def git(*args):
        return subprocess.run(
            [
                "git",
                "-c",
                "user.name=Tester",
                "-c",
                "user.email=bot@example.invalid",
                *args,
            ],
            cwd=work,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-q")
    (work / source).write_text("def normalize_label(label):\n    return label\n")
    broken = "src/gaia/broken.py"
    (work / broken).write_text("def invalid(private_syntax:\n")
    hidden = "src/gaia/eval/grader.py"
    (work / hidden).parent.mkdir()
    (work / hidden).write_text("def normalize_label():\n    return 'private'\n")
    (work / tests).write_text("def test_placeholder():\n    assert True\n")
    git("add", ".")
    git("commit", "-qm", "base")
    before = git("rev-parse", "HEAD")
    (work / source).write_text(
        "def normalize_label(label):\n    return label.strip()\n"
    )
    (work / tests).write_text(
        "from src.gaia.frobnicate import normalize_label\n"
        "def test_review():\n    assert normalize_label(' z ') == 'z'\n"
    )
    git("commit", "-qam", "solution")
    merged = git("rev-parse", "HEAD")
    (work / tests).write_text("def test_mocked():\n    assert True\n")
    (work / source).write_text("def normalize_label(label):\n    return label\n")
    git("commit", "-qam", "bad patch")
    bad = git("rev-parse", "HEAD")
    (work / source).write_text(
        "def normalize_label(label):\n    return 'private-2211'\n"
    )
    (work / "src/gaia/private_name.py").write_text("normalize_label()")
    git("clone", "--bare", "--quiet", str(work), str(repo.repo))
    task = SimpleNamespace(
        id="local",
        gaiafix=dict(
            base=before, merge=merged, reference_files=[source], tests=[tests]
        ),
    )
    hint = guide(repo, before, "Fix normalize_label for this sample.")
    assert source in hint and "near lines 1" in hint
    assert "private" not in hint and "test_frobnicate" not in hint
    direct = guide(
        repo,
        before,
        f"Fix normalize_label in {source}. Also see {broken} and {hidden}.",
    )
    assert source in direct and "normalize_label lines 1-2" in direct
    assert broken in direct and "invalid syntax near line 1" in direct
    assert hidden not in direct and "return" not in direct and "private" not in direct
    assert not guide(repo, before, "not_an_identifier")
    assert benchmark.grade(repo, task).failed == 1
    assert benchmark.grade(repo, task, (repo, merged)).passed == 1
    assert benchmark.grade(repo, task, (repo, bad)).failed == 1
