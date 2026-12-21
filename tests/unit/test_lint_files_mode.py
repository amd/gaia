# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""``util/lint.py --files`` checks single files the way the full run would.

The lint entry point only knew whole directories, so it could not sit behind
an edit and report on the file just changed (#3709). With ``--files`` each
check keeps to its CI scope, and ``--json`` hands back one finding per item.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

CORE_FILE = "src/gaia/ports.py"
TEST_FILE = "tests/conftest.py"
HUB_FILE = "hub/skills/browser-pane/tools.py"


def _load_lint(monkeypatch):
    monkeypatch.chdir(REPO)
    spec = importlib.util.spec_from_file_location(
        "gaia_util_lint", REPO / "util/lint.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record_commands(monkeypatch, lint, exit_code=0, output=""):
    commands = []

    def fake_run_command(command, check=False):
        del check
        commands.append(command)
        return exit_code, output

    monkeypatch.setattr(lint, "run_command", fake_run_command)
    return commands


def test_flake8_runs_each_file_with_its_own_ignores(monkeypatch):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    result = lint.check_flake8([CORE_FILE, HUB_FILE])

    assert result.passed
    core, hub = commands
    assert CORE_FILE in core and HUB_FILE not in core
    assert HUB_FILE in hub and CORE_FILE not in hub
    assert not any(d in core for d in lint.LINT_DIRS + lint.HUB_DIRS)
    assert any(lint.HUB_FLAKE8_IGNORES in arg for arg in hub)


def test_flake8_skips_the_hub_run_when_no_hub_file_is_named(monkeypatch):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    lint.check_flake8([TEST_FILE])

    assert len(commands) == 1
    assert TEST_FILE in commands[0]


def test_pylint_and_mypy_keep_to_src_gaia(monkeypatch):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    assert lint.check_pylint([TEST_FILE]) is None
    assert lint.check_mypy([TEST_FILE, HUB_FILE]) is None
    assert commands == []

    lint.check_pylint([CORE_FILE, TEST_FILE])
    assert CORE_FILE in commands[0] and TEST_FILE not in commands[0]


def test_file_scoped_mypy_reports_only_the_named_files(monkeypatch):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    lint.check_mypy([CORE_FILE])
    lint.check_mypy()

    scoped, whole = commands
    assert CORE_FILE in scoped and "--follow-imports=silent" in scoped
    assert lint.SRC_DIR in whole and "--follow-imports=silent" not in whole


def test_mypy_ratchet_checks_only_named_clean_modules(monkeypatch):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    assert lint.check_mypy_ratchet(["src/gaia/cli.py"]) is None
    lint.check_mypy_ratchet([CORE_FILE, "src/gaia/cli.py"])

    (command,) = commands
    assert CORE_FILE in command
    assert not set(lint.MYPY_CLEAN_MODULES) - {CORE_FILE} & set(command)


def test_black_and_isort_fix_only_the_named_files(monkeypatch):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    lint.check_black(fix=True, paths=[HUB_FILE])
    lint.check_isort(fix=True, paths=[HUB_FILE])

    for command in commands:
        assert HUB_FILE in command
        assert not any(d in command for d in lint.FORMAT_DIRS)


def test_whole_tree_runs_are_unchanged(monkeypatch):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    lint.check_black()
    lint.check_pylint()

    assert set(lint.FORMAT_DIRS) <= set(commands[0])
    assert lint.SRC_DIR in commands[1]


def test_repo_relative_accepts_absolute_paths(monkeypatch):
    lint = _load_lint(monkeypatch)

    assert lint.repo_relative(str(REPO / CORE_FILE)) == CORE_FILE


@pytest.mark.parametrize(
    "path, reason",
    [
        ("README.md", "takes Python"),
        ("src/gaia/no_such_module.py", "no such file"),
        ("util/lint.py", "not in a directory the lint run covers"),
    ],
)
def test_repo_relative_names_what_is_wrong(monkeypatch, path, reason):
    lint = _load_lint(monkeypatch)

    with pytest.raises(ValueError, match=reason):
        lint.repo_relative(path)


def test_parse_diagnostics_reads_every_tool(monkeypatch):
    lint = _load_lint(monkeypatch)
    output = "\n".join(
        [
            "src/gaia/a.py:3:12: F821 undefined name 'x'",
            "src/gaia/a.py:3:11: E0602: Undefined variable 'x' (undefined-variable)",
            'src/gaia/a.py:4: error: Name "x" is not defined  [name-defined]',
            "src/gaia/a.py:5: note: See https://mypy.readthedocs.io",
            "would reformat src/gaia/a.py",
            f"ERROR: {REPO / 'src/gaia/a.py'} Imports are incorrectly sorted.",
            "1     F821 undefined name 'x'",
        ]
    )

    found = lint.parse_diagnostics(output)

    assert [(d["rule"], d["line"], d["column"]) for d in found] == [
        ("F821", 3, 12),
        ("E0602", 3, 11),
        ("name-defined", 4, None),
        ("black", None, None),
        ("isort", None, None),
    ]
    assert {d["file"] for d in found} == {"src/gaia/a.py"}
    assert found[1]["message"] == "Undefined variable 'x' (undefined-variable)"
    assert "--black --fix" in found[3]["message"]


def test_json_report_keeps_output_it_cannot_read(monkeypatch):
    lint = _load_lint(monkeypatch)
    missing = lint.CheckResult(
        "Style Compliance (Flake8)", False, False, 1, "Command not found: flake8"
    )
    advisory = lint.CheckResult(
        "Type Checking (MyPy)",
        False,
        True,
        1,
        'src/gaia/a.py:4: error: Name "x" is not defined  [name-defined]',
    )

    report = lint.json_report([missing, advisory])

    assert report["passed"] is False
    flake8, mypy = report["checks"]
    assert flake8["diagnostics"] == []
    assert flake8["output"] == "Command not found: flake8"
    assert mypy["blocking"] is False and "output" not in mypy
    assert lint.json_report([advisory])["passed"] is True


def _run_main(monkeypatch, lint, *argv):
    monkeypatch.setattr(sys, "argv", ["lint.py", *argv])
    with pytest.raises(SystemExit) as exit_info:
        lint.main()
    return exit_info.value.code


def test_json_mode_prints_only_the_report(monkeypatch, capsys):
    lint = _load_lint(monkeypatch)
    _record_commands(
        monkeypatch, lint, exit_code=1, output="tests/conftest.py:1:1: F401 'os'"
    )

    code = _run_main(monkeypatch, lint, "--files", TEST_FILE, "--flake8", "--json")

    report = json.loads(capsys.readouterr().out)
    assert code == 1
    (check,) = report["checks"]
    assert check["diagnostics"][0]["rule"] == "F401"


def test_files_mode_runs_no_repo_wide_check(monkeypatch, capsys):
    lint = _load_lint(monkeypatch)
    commands = _record_commands(monkeypatch, lint)

    code = _run_main(monkeypatch, lint, "--files", TEST_FILE, "--json")

    names = [c["name"] for c in json.loads(capsys.readouterr().out)["checks"]]
    assert code == 0
    assert names == [
        "Code Formatting (Black)",
        "Import Sorting (isort)",
        "Style Compliance (Flake8)",
    ]
    assert all(TEST_FILE in command for command in commands)


def test_files_mode_refuses_repo_wide_flags(monkeypatch, capsys):
    lint = _load_lint(monkeypatch)
    _record_commands(monkeypatch, lint)

    code = _run_main(monkeypatch, lint, "--files", TEST_FILE, "--imports")

    assert code == 2
    assert "--imports checks the whole repo" in capsys.readouterr().err
