# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GAIA's own merged fixes as tasks, decided by the tests each fix shipped with.

A task names two commits of this repository: ``base`` (the fix's parent) and
``merge`` (the fix), plus the test files the fix added or changed. The agent
gets a checkout of ``base`` the way :mod:`therock` builds one: no remote, and
a history that cannot contain the fix. After the agent has exited,
:func:`grade` writes the fix's own test files over the checkout and runs them.
They fail on ``base`` (``util/validate_gaia_fix_tasks.py`` checks that for
every task), so they pass only when the agent fixed the behaviour.

The agent's edits to those test files, and to whatever decides how a test run
behaves (``conftest.py``, pytest settings, Go test files beside the graded
ones), are replaced before grading, never trusted.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import List, Mapping, Sequence, Tuple

from gaia.eval.bench.git_runner import run_git

SUITE = "gaia-fixes"
#: Merged features replayed the same way: same check, same ``gaiafix`` block.
FEATURE_SUITE = "gaia-features"
#: Every suite of tasks this module grades, with the tiers each one is split into.
SUITE_TIERS = {
    SUITE: ("easy", "medium", "hard"),
    FEATURE_SUITE: ("medium", "hard", "advanced"),
}
CHECK = "fix"
KEYS = frozenset({"base", "merge", "reference_files", "tests"})
#: The whole grading run; one task's tests take seconds.
TESTS_TIMEOUT_S = 900
_GO_MODULE = "tui"
#: Files that decide how a test run behaves, wherever they sit.
_HARNESS_FILES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        "tox.ini",
        "setup.cfg",
        "pyproject.toml",
        "pytest.py",
        "sitecustomize.py",
        "usercustomize.py",
    }
)
_GO_MODULE_FILES = frozenset({f"{_GO_MODULE}/go.mod", f"{_GO_MODULE}/go.sum"})


class GaiaFixError(RuntimeError):
    """A task's tests could not be fetched or run as pinned."""


class TestsDidNotRun(GaiaFixError):
    """Every graded test was skipped, so this PC says nothing about the fix."""


def import_roots(workdir: Path) -> Tuple[str, ...]:
    """Where ``gaia`` and the hub agents import from inside the task's checkout.

    The host's ``gaia`` is an editable install of a checkout that already holds
    the fix; without these first on ``PYTHONPATH`` the agent's own runs import it.
    """
    roots = [workdir / "src", *sorted((workdir / "hub" / "agents").glob("*/python"))]
    return tuple(str(r) for r in roots if r.is_dir())


def _is_python(path: str) -> bool:
    return path.endswith(".py")


def _is_go(path: str) -> bool:
    return path.endswith("_test.go") and path.startswith(f"{_GO_MODULE}/")


def validate(block: Mapping[str, object], where: str) -> None:
    unknown = set(block) - KEYS
    if unknown:
        raise ValueError(f"{where}: unknown gaiafix keys {sorted(unknown)}")
    for key in ("base", "merge"):
        sha = block.get(key)
        if not (
            isinstance(sha, str)
            and len(sha) == 40
            and all(c in "0123456789abcdef" for c in sha)
        ):
            raise ValueError(f"{where}: gaiafix.{key} must be a full 40-hex commit SHA")
    for key, what in (
        ("reference_files", "the source files the fix touches"),
        ("tests", "the test files the fix added or changed"),
    ):
        value = block.get(key)
        if not (
            isinstance(value, list) and value and all(isinstance(v, str) for v in value)
        ):
            raise ValueError(f"{where}: gaiafix.{key} must list {what}")
    for name in [*block["tests"], *block["reference_files"]]:  # type: ignore[misc]
        # Repository paths, judged the same on every OS: on Windows "/etc/x"
        # has no drive, so Path would not call it absolute.
        posix, windows = PurePosixPath(name), PureWindowsPath(name)
        parts = posix.parts
        if (
            posix.is_absolute()
            or windows.is_absolute()
            or windows.drive
            or ".." in parts
            or ".." in windows.parts
            or not parts
        ):
            raise ValueError(
                f"{where}: gaiafix paths are relative to the repository; got {name!r}"
            )
    unsupported = [t for t in block["tests"] if not (_is_python(t) or _is_go(t))]  # type: ignore[union-attr]
    if unsupported:
        raise ValueError(
            f"{where}: gaiafix.tests can be pytest files or Go tests under "
            f"{_GO_MODULE}/; got {unsupported}"
        )


def _git(args: Sequence[str], cwd: Path | None = None) -> str:
    return run_git(args, cwd, GaiaFixError, "GAIA fix tasks need git on PATH.")


def overlay_tests(workdir: Path, url: str, merge: str, tests: Sequence[str]) -> None:
    """Write each of *tests* as the fix commit has it into *workdir*."""
    with tempfile.TemporaryDirectory(prefix="gaia-fix-ref-") as tmp:
        repo = Path(tmp) / "ref.git"
        _git(["init", "--quiet", "--bare", str(repo)])
        _git(["fetch", "--quiet", "--no-tags", "--depth=1", url, merge], cwd=repo)
        for name in tests:
            target = workdir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            # Bytes straight from the object store: no checkout to convert them.
            proc = subprocess.run(
                [shutil.which("git") or "git", "show", f"{merge}:{name}"],
                cwd=repo,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=120,
                check=False,
            )
            if proc.returncode != 0:
                raise GaiaFixError(
                    f"the fix {merge} has no test file {name}: "
                    f"{proc.stderr.decode('utf-8', 'replace').strip()[:200]}"
                )
            target.write_bytes(proc.stdout)


def test_commands(tests: Sequence[str]) -> List[Tuple[List[str], str]]:
    """``(argv, cwd relative to the checkout)`` for each test runner the task needs."""
    commands: List[Tuple[List[str], str]] = []
    python = [t for t in tests if _is_python(t)]
    if python:
        commands.append(
            (
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    *python,
                    "-q",
                    "-rs",
                    "-p",
                    "no:cacheprovider",
                ],
                ".",
            )
        )
    packages = sorted(
        {
            "./" + Path(t).parent.relative_to(_GO_MODULE).as_posix() + "/"
            for t in tests
            if _is_go(t)
        }
    )
    if packages:
        commands.append(([shutil.which("go") or "go", "test", *packages], _GO_MODULE))
    return commands


def _last_line(proc: subprocess.CompletedProcess) -> str:
    # The runner's summary is the end of stdout; stderr ends in warnings.
    for stream in (proc.stdout, proc.stderr):
        lines = (stream or "").strip().splitlines()
        if lines:
            return lines[-1][:300]
    return "no output"


def run_tests(workdir: Path, tests: Sequence[str]) -> Tuple[bool, str]:
    """Run the task's tests in *workdir*; the checkout's own conftest pins ``gaia`` to it."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    for argv, cwd in test_commands(tests):
        try:
            proc = subprocess.run(
                argv,
                cwd=str(workdir / cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                timeout=TESTS_TIMEOUT_S,
                check=False,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return False, f"the fix's tests did not finish within {TESTS_TIMEOUT_S}s"
        except FileNotFoundError as exc:
            raise GaiaFixError(
                f"cannot run {argv[0]}: {exc}. Install it and run the suite again."
            ) from exc
        # pytest exits 5 for a skipped module and 0 for skipped tests.
        if (
            argv[1:3] == ["-m", "pytest"]
            and proc.returncode in (0, 5)
            and not re.search(r"\b\d+ passed\b", proc.stdout)
        ):
            skipped = re.search(r"^SKIPPED .*$", proc.stdout, re.M)
            raise TestsDidNotRun(
                "the fix's tests did not run on this PC: "
                f"{skipped.group(0)[:300] if skipped else _last_line(proc)}. "
                "Install what they need and run the task again."
            )
        if proc.returncode != 0:
            return False, f"the fix's tests fail: {_last_line(proc)}"
    return True, "the fix's tests pass"


def agent_diff(workdir: Path, base: str) -> str:
    """Everything the agent changed since *base*, committed or not, new files included."""
    _git(["add", "--all", "--intent-to-add"], cwd=workdir)
    return _git(["-c", "core.quotepath=off", "diff", "--no-color", base], cwd=workdir)


def restore_test_harness(workdir: Path, base: str, tests: Sequence[str]) -> List[str]:
    """Put back what decides how tests run, as *base* had it; returns what changed.

    A conftest, a pytest setting, a module that shadows the runner, or one more
    Go test file in a graded package can make the fix's tests pass or skip
    without the behaviour being fixed. Each goes back to *base*, and one
    *base* never had is removed.
    """
    at_base = set(
        _git(["ls-tree", "-r", "--name-only", base], cwd=workdir).splitlines()
    )
    graded = set(tests)
    go_dirs = {Path(t).parent.as_posix() for t in tests if _is_go(t)}

    def decides_the_run(path: str) -> bool:
        name = Path(path).name
        if name in _HARNESS_FILES or path in _GO_MODULE_FILES:
            return True
        return name.endswith("_test.go") and Path(path).parent.as_posix() in go_dirs

    present = set(
        _git(
            ["ls-files", "--cached", "--others", "--exclude-standard"], cwd=workdir
        ).splitlines()
    )
    watched = {p for p in at_base | present if decides_the_run(p)} - graded
    restore = sorted(watched & at_base)
    remove = sorted(watched - at_base)
    changed = []
    if restore:
        dirty = _git(["diff", "--name-only", base, "--", *restore], cwd=workdir)
        changed += dirty.splitlines()
        _git(["checkout", "--quiet", base, "--", *restore], cwd=workdir)
    for name in remove:
        target = workdir / name
        if target.is_file() or target.is_symlink():
            target.unlink()
            changed.append(name)
    return sorted(changed)


def grade(workdir: Path, url: str, block: Mapping[str, object]) -> Tuple[bool, str]:
    """Decide a finished task: the fix's tests, run against the agent's code."""
    tests = list(block["tests"])  # type: ignore[arg-type]
    reset = restore_test_harness(workdir, str(block["base"]), tests)
    overlay_tests(workdir, url, str(block["merge"]), tests)
    passed, why = run_tests(workdir, tests)
    if reset:
        why += f"; test setup put back as it was: {', '.join(reset[:4])}"
    return passed, why
