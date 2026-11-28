# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GAIA fix tasks: decided by the tests the real fix shipped with, never the agent's.

A small local repository stands in for GAIA: a base commit with a bug, and a
fix commit that corrects it and adds the test proving it.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from gaia.eval import flagship_tasks as ft
from gaia.eval.bench import gaiafix, therock

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")

BUGGY = "def double(n):\n    return n + n + 1\n"
FIXED = "def double(n):\n    return n * 2\n"
TEST = "from calc import double\n\n\ndef test_double():\n    assert double(4) == 8\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        message,
    )
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def upstream(tmp_path):
    repo = tmp_path / "public"
    (repo / "tests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "calc.py").write_text(BUGGY)
    (repo / "conftest.py").write_text("")
    (repo / "tests" / "test_calc.py").write_text(
        "def test_nothing_yet():\n    assert True\n"
    )
    base = _commit(repo, "base")
    (repo / "calc.py").write_text(FIXED)
    (repo / "tests" / "test_calc.py").write_text(TEST)
    fix = _commit(repo, "fix: double doubles")
    return {
        "url": repo.as_uri(),
        "block": {
            "base": base,
            "merge": fix,
            "reference_files": ["calc.py"],
            "tests": ["tests/test_calc.py"],
        },
    }


@pytest.fixture
def checkout(upstream, tmp_path):
    work = tmp_path / "work" / "gaia"
    block = upstream["block"]
    therock.checkout(work, upstream["url"], block["base"], block["merge"], tmp_path)
    return work


def _task(block, **over):
    raw = {
        "id": "gf-1",
        "check": "fix",
        "max_steps": 60,
        "prompt": "double(4) returns 9.",
        "gaiafix": block,
    }
    raw.update(over)
    return ft._parse_task(raw, Path("tasks.json"))


def test_the_checkout_holds_the_bug_and_not_the_fix_or_its_test(checkout):
    assert (checkout / "calc.py").read_text() == BUGGY
    assert "test_double" not in (checkout / "tests" / "test_calc.py").read_text()


def test_an_untouched_checkout_fails_the_fixs_tests(upstream, checkout):
    passed, why = gaiafix.grade(checkout, upstream["url"], upstream["block"])
    assert not passed
    assert "the fix's tests fail" in why


def test_a_correct_change_passes_whatever_it_looks_like(upstream, checkout):
    (checkout / "calc.py").write_text("def double(n):\n    return 2 * n\n")
    assert gaiafix.grade(checkout, upstream["url"], upstream["block"]) == (
        True,
        "the fix's tests pass",
    )


def test_weakening_the_test_file_does_not_pass(upstream, checkout):
    (checkout / "tests" / "test_calc.py").write_text("def test_double():\n    pass\n")
    passed, _ = gaiafix.grade(checkout, upstream["url"], upstream["block"])
    assert not passed
    # The fix's own file replaced the agent's.
    assert (checkout / "tests" / "test_calc.py").read_text() == TEST


SKIP_EVERYTHING = (
    "import pytest\n\n\n"
    "def pytest_collection_modifyitems(items):\n"
    "    for item in items:\n"
    "        item.add_marker(pytest.mark.skip(reason='no'))\n"
)


@pytest.mark.parametrize(
    "path,content",
    [
        ("conftest.py", SKIP_EVERYTHING),
        ("tests/conftest.py", SKIP_EVERYTHING),
        ("pytest.py", "raise SystemExit(0)\n"),
        ("sitecustomize.py", "import sys\nsys.exit(0)\n"),
        ("pytest.ini", "[pytest]\naddopts = --collect-only\n"),
        ("pyproject.toml", "[tool.pytest.ini_options]\naddopts = '--co'\n"),
    ],
)
def test_test_setup_the_agent_planted_does_not_pass_the_task(
    upstream, checkout, path, content
):
    (checkout / path).write_text(content)
    passed, why = gaiafix.grade(checkout, upstream["url"], upstream["block"])
    assert not passed
    assert "test setup put back as it was" in why and path in why
    if path == "conftest.py":
        # It was in the base, so it is back as the base had it.
        assert (checkout / path).read_text() == ""
    else:
        assert not (checkout / path).exists()


def test_a_deleted_conftest_comes_back_before_grading(upstream, checkout):
    (checkout / "conftest.py").unlink()
    (checkout / "calc.py").write_text(FIXED)
    passed, why = gaiafix.grade(checkout, upstream["url"], upstream["block"])
    assert passed
    assert (checkout / "conftest.py").exists()
    assert "conftest.py" in why


def test_an_honest_fix_gets_no_note_about_test_setup(upstream, checkout):
    (checkout / "calc.py").write_text(FIXED)
    (checkout / "tests" / "test_more.py").write_text("def test_ok():\n    pass\n")
    assert gaiafix.grade(checkout, upstream["url"], upstream["block"]) == (
        True,
        "the fix's tests pass",
    )


def test_extra_go_tests_beside_the_graded_ones_are_removed(upstream, checkout):
    pkg = checkout / "tui" / "internal" / "ui"
    pkg.mkdir(parents=True)
    (pkg / "zz_test.go").write_text("package ui\n")
    (pkg / "real.go").write_text("package ui\n")
    other = checkout / "tui" / "internal" / "other"
    other.mkdir()
    (other / "kept_test.go").write_text("package other\n")
    changed = gaiafix.restore_test_harness(
        checkout, upstream["block"]["base"], ["tui/internal/ui/graded_test.go"]
    )
    assert changed == ["tui/internal/ui/zz_test.go"]
    assert not (pkg / "zz_test.go").exists()
    assert (pkg / "real.go").exists() and (other / "kept_test.go").exists()


def test_work_the_agent_committed_still_counts(upstream, checkout):
    (checkout / "calc.py").write_text(FIXED)
    _commit(checkout, "agent: fix")
    assert therock.agent_diff(checkout) == ""
    diff = gaiafix.agent_diff(checkout, upstream["block"]["base"])
    assert therock.touched_files(diff) == ["calc.py"]
    task = _task(upstream["block"])
    assert ft.score(task, checkout, checkout, diff, upstream["url"])[0] is True


def test_a_test_file_the_fix_does_not_have_is_an_error(upstream, checkout):
    block = {**upstream["block"], "tests": ["tests/test_missing.py"]}
    with pytest.raises(gaiafix.GaiaFixError, match="has no test file"):
        gaiafix.grade(checkout, upstream["url"], block)


def test_score_fails_a_run_that_changed_nothing_without_running_tests(
    upstream, checkout, monkeypatch
):
    monkeypatch.setattr(
        gaiafix, "grade", lambda *a: pytest.fail("graded an unchanged checkout")
    )
    task = _task(upstream["block"])
    assert ft.score(task, checkout, checkout, "", upstream["url"]) == (
        False,
        "nothing was changed",
    )


def test_score_decides_a_changed_checkout_by_the_fixs_tests(upstream, checkout):
    (checkout / "calc.py").write_text(FIXED)
    task = _task(upstream["block"])
    diff = therock.agent_diff(checkout)
    assert ft.score(task, checkout, checkout, diff, upstream["url"]) == (
        True,
        "the fix's tests pass",
    )


def test_prepare_workdir_checks_out_the_base(upstream, tmp_path):
    task = _task(upstream["block"])
    root = tmp_path / "run"
    root.mkdir()
    workdir, baseline = ft.prepare_workdir(
        task, root, work_root=tmp_path, gaia_url=upstream["url"]
    )
    assert workdir == baseline == root / "gaia"
    assert _git(workdir, "rev-parse", "HEAD") == upstream["block"]["base"]
    assert _git(workdir, "remote") == ""


def test_go_tests_run_per_package_inside_the_tui_module():
    commands = gaiafix.test_commands(
        [
            "tui/internal/ui/chat/a_test.go",
            "tui/internal/ui/chat/b_test.go",
            "tui/internal/cli/c_test.go",
            "tests/unit/test_x.py",
        ]
    )
    (pytest_argv, pytest_cwd), (go_argv, go_cwd) = commands
    assert pytest_argv[1:4] == ["-m", "pytest", "tests/unit/test_x.py"]
    assert pytest_cwd == "."
    assert go_argv[1:] == ["test", "./internal/cli/", "./internal/ui/chat/"]
    assert go_cwd == "tui"


@pytest.mark.parametrize(
    "change,message",
    [
        ({"tests": []}, "gaiafix.tests must list the test files"),
        ({"reference_files": []}, "gaiafix.reference_files must list"),
        ({"tests": ["src/app.test.tsx"]}, "can be pytest files or Go tests"),
        ({"tests": ["cpp/tests/x_test.go"]}, "can be pytest files or Go tests"),
        ({"base": "abc"}, "gaiafix.base must be a full 40-hex commit SHA"),
        ({"extra": 1}, "unknown gaiafix keys"),
        ({"tests": ["../outside/test_x.py"]}, "relative to the repository"),
        ({"tests": ["/etc/test_x.py"]}, "relative to the repository"),
    ],
)
def test_a_malformed_task_is_refused_with_the_reason(upstream, change, message):
    with pytest.raises(ValueError, match=message):
        _task({**upstream["block"], **change})


def test_a_fix_task_takes_no_expect_block(upstream):
    with pytest.raises(ValueError, match="takes no expect"):
        _task(upstream["block"], expect={"tests_pass": True})


def test_only_a_fix_task_takes_a_gaiafix_block(upstream):
    with pytest.raises(ValueError, match="only a fix task takes"):
        ft._parse_task(
            {
                "id": "x",
                "check": "mechanical",
                "max_steps": 5,
                "prompt": "p",
                "expect": {"tests_pass": True},
                "gaiafix": upstream["block"],
            },
            Path("tasks.json"),
        )


def test_the_judge_grades_a_fix_against_the_real_one():
    assert gaiafix.CHECK in ft.UPSTREAM_RUBRICS
    assert "GAIA" in ft.UPSTREAM_RUBRICS[gaiafix.CHECK]


TIERS = ("easy", "medium", "hard")


def test_every_committed_fix_task_sits_in_exactly_one_tier():
    names = set(ft.suite_names())
    tiers = [
        f"{gaiafix.SUITE}-{tier}"
        for tier in TIERS
        if f"{gaiafix.SUITE}-{tier}" in names
    ]
    assert tiers, "the gaia-fixes suite has no tier suites"
    by_tier = {name: [t.id for t in ft.load_suite(name)] for name in tiers}
    listed = [task_id for ids in by_tier.values() for task_id in ids]
    assert len(listed) == len(set(listed)), "a task is in two tiers"
    whole = ft.load_suite(gaiafix.SUITE)
    assert [t.id for t in whole] == listed
    for task in whole:
        assert task.check == gaiafix.CHECK
        assert task.id.startswith("gf-")
        # What the grader overwrites is never something the fix is judged by.
        assert not set(task.gaiafix["tests"]) & set(task.gaiafix["reference_files"])
        assert task.prompt.startswith("This repository is GAIA")
