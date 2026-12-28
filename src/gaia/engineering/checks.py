# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Fixed host test commands. Never trust an agent's assertion that a fix passed."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from gaia import developer_mode
from gaia.engineering.candidate import SAFE_PATH, Candidate, current, export_tree
from gaia.engineering.check_runner import (
    CASES,
    MAIL_READ_PROBE,
    PYTEST_PROBE,
    UI,
    UI_TEST,
    Check,
    MailFailure,
    mail_hint,
    requires_browser_regression,
    run,
    valid_count,
    verified_checks,
)
from gaia.engineering.findings import INBOX_SKILL, MAIL_HTTP
from gaia.engineering.isolation import (
    isolated_profile,
    temporary_directory,
    while_enabled,
)
from gaia.engineering.repository import repository_lock
from gaia.engineering.store import private_directory
from gaia.engineering.visual import PreviewBuild, assessments, before_ui, check_ui
from gaia.frozen import is_frozen

if TYPE_CHECKING:
    from gaia.engineering.repairs import Repairs

PYTEST = re.compile(r"tests/unit/(?:[^/]+/)*test_[^/]+\.py")
VITEST = re.compile(r"src/gaia/apps/webui/src/.*\.(?:test|spec)\.tsx?")
GTEST = re.compile(r"cpp/tests/test_[A-Za-z0-9_.-]+\.cpp")
GTEST_CASE = re.compile(
    r"^\s*TEST(?:_F|_P)?\(\s*([A-Za-z_]\w*)\s*,\s*([A-Za-z_]\w*)\s*\)",
    re.MULTILINE,
)
# Bump on changes to required checks or the publication approval payload.
# Version 17 checks the approved skill scope before executing candidate code.
# Reconcile pending submissions before asking for another approval.
VERIFICATION_VERSION = 17
MAIL_SOURCES = {"src/gaia/mail_service.py", "src/gaia/agents/tools/email_tools.py"}
# Some error text and defaults are also part of the public settings API.
# Only these pinned unit-test class names may supplement filename matches.
DEVELOPER_SETTINGS = "tests/unit/chat/ui/test_server.py::TestDeveloperModeSetting"
ADJACENT = {
    "src/gaia/developer_mode.py": DEVELOPER_SETTINGS,
    "src/gaia/agents/base/model_features.py": DEVELOPER_SETTINGS,
    "src/gaia/ui/routers/system.py": DEVELOPER_SETTINGS,
}


def _mail_sources(files) -> bool:
    return any(
        name in MAIL_SOURCES or name.startswith("src/gaia/agents/tools/_email/")
        for name in files
    )


def mail_privacy(folder: Path) -> Check:
    """Verify recovery and private message and thread diagnostics on a mock transport."""
    python = developer_mode.interpreter()
    if not python:
        return Check("mail_privacy", "unavailable")
    with isolated_profile() as env:
        status, result = run([python, "-I", "-B", "-c", MAIL_READ_PROBE], folder, env)
    if status != "passed":
        return Check("mail_privacy", status)
    if result.strip() == "passed":
        return Check("mail_privacy", "passed", passed=1)
    if result.strip() == "assertion":
        return Check("mail_privacy", "assertion", failed=1)
    if result.strip() == "instrumentation":
        return Check("mail_privacy", "unavailable")
    code, separator, probe = result.strip().partition(":")
    if (not separator or probe) and mail_hint(code, probe) is not None:
        return MailFailure(
            "mail_privacy", "assertion", failed=1, finding=code, mail_probe=probe
        )
    return Check("mail_privacy", "failed")


def python_tests(folder: Path, tests: list[str], env: dict) -> Check:
    python = developer_mode.interpreter()
    if not python:
        return Check("pytest", "unavailable")
    if not is_frozen() and python == sys.executable:
        if importlib.util.find_spec("pytest") is None:
            return Check("pytest", "unavailable")
        async_plugin = importlib.util.find_spec("pytest_asyncio") is not None
    else:
        # The desktop executable is not a Python interpreter. Probe only
        # the explicitly selected install, outside the candidate checkout.
        probe = (
            "from importlib.util import find_spec; "
            "print('missing' if not find_spec('pytest') else "
            "'async' if find_spec('pytest_asyncio') else 'plain')"
        )
        status, tail = run(
            [python, "-I", "-B", "-c", probe], Path(env["TMP"]), env, timeout=20
        )
        if status != "passed" or tail.strip() not in ("async", "plain"):
            return Check("pytest", "unavailable")
        async_plugin = tail.strip() == "async"
    if not tests:
        return Check("pytest", "no_tests")
    report = Path(env["TMP"]) / "outcomes.json"
    report.unlink(missing_ok=True)
    args = [
        python,
        "-B",
        "-c",
        PYTEST_PROBE,
        str(report),
        "-q",
        "--tb=short",
        "--disable-warnings",
        "-p",
        "no:cacheprovider",
        "--maxfail=5",
        "-o",
        "addopts=",
    ]
    if async_plugin:
        args.extend(["-p", "pytest_asyncio.plugin"])
    child = dict(env, PYTHONPATH=str(folder / "src"))
    # HOME and USERPROFILE already point at the disposable profile. Let tests
    # supply GAIA_CONFIG_DIR without a higher-priority GAIA_HOME overriding it.
    child.pop("GAIA_HOME", None)
    child.pop("GAIA_DEVELOPER_MODE", None)
    # Companion suites can run their own Git and pytest subprocesses. Allow
    # the original 150 seconds per module, capped across the entire run.
    modules = {test.partition("::")[0] for test in tests}
    status, _ = run(
        [*args, "--", *tests], folder, child, timeout=min(600, 150 * len(modules))
    )
    if status == "timeout":
        return Check("pytest", status)
    if not report.is_file() or report.stat().st_size > 128:
        return Check("pytest", "failed")
    counts = json.loads(report.read_text(encoding="utf-8"))
    if (
        not isinstance(counts, list)
        or len(counts) != 3
        or any(not valid_count(n) for n in counts)
    ):
        return Check("pytest", "failed")
    passed, assertions, errors = counts
    if status == "passed" and passed and not assertions and not errors:
        return Check("pytest", "passed", passed)
    if status == "failed" and assertions and not errors:
        return Check("pytest", "assertion", passed, assertions)
    return Check("pytest", "failed", passed, assertions + errors)


def build_native(
    folder: Path,
    env: dict,
    target: str,
    cache: Path | None = None,
    test_sources: tuple[str, ...] = (),
) -> tuple[str, Path | None]:
    if target not in ("tests_mock", "gaiacpp"):
        raise ValueError("Unknown native build target")
    cmake = shutil.which("cmake")
    if not cmake:
        return "unavailable", None
    build = folder / "cpp" / "build"
    child = env.copy()
    if os.environ.get("VCPKG_ROOT"):
        child["VCPKG_ROOT"] = os.environ["VCPKG_ROOT"]
    if cache is not None:
        # Share only vcpkg's content-addressed packages across local checks
        # and previews. Each source/build directory and profile stays fresh.
        packages = private_directory(cache / "vcpkg")
        child["VCPKG_DEFAULT_BINARY_CACHE"] = str(packages)
    configure = [
        cmake,
        "-S",
        "cpp",
        "-B",
        str(build),
        "-DGAIA_BUILD_TUI=OFF",
        "-DGAIA_BUILD_EXAMPLES=OFF",
        "-DGAIA_BUILD_TESTS=ON",
        "-DCMAKE_BUILD_TYPE=Release",
    ]
    if test_sources:
        if target != "tests_mock" or not all(GTEST.fullmatch(p) for p in test_sources):
            raise ValueError("Invalid native regression suite")
        # Sources are selected by the host. CMake also requires that every
        # entry already belongs to the target. Older checkouts build them all.
        sources = ";".join(sorted({p.removeprefix("cpp/") for p in test_sources}))
        configure.append("-DGAIA_MOCK_TEST_SOURCES=" + sources)
    if sys.platform == "win32":
        # vcpkg locates vswhere and MSBuild through the system installation
        # directories. Keep the actual user profile and tool credentials out.
        for name in (
            "ProgramFiles",
            "ProgramFiles(x86)",
            "ProgramW6432",
            "ProgramData",
            "CommonProgramFiles",
            "CommonProgramFiles(x86)",
            "CommonProgramW6432",
            "PROCESSOR_ARCHITECTURE",
            "NUMBER_OF_PROCESSORS",
        ):
            if value := os.environ.get(name):
                child[name] = value
        configure.extend(
            [
                # Skip unused Debug dependencies. CMake only infers the
                # static runtime for triplets ending in -static.
                "-DVCPKG_TARGET_TRIPLET=x64-windows-static-release",
                "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded",
                "-DCMAKE_CONFIGURATION_TYPES=Release",
                # --parallel controls projects in MSBuild. The mock suite
                # has over a hundred translation units in a single project.
                "-DCMAKE_CXX_FLAGS=/DWIN32 /D_WINDOWS /W3 /GR /EHsc /utf-8 /bigobj /MP4",
            ]
        )
    for cmd in (
        configure,
        [
            cmake,
            "--build",
            str(build),
            "--config",
            "Release",
            "--target",
            target,
            "--parallel",
            "2" if sys.platform == "win32" else "6",
        ],
    ):
        status, _ = run(
            cmd, folder, child, timeout=3600 if sys.platform == "win32" else 1200
        )
        if status != "passed":
            return ("build_failed" if status == "failed" else status), None
    name = target + (".exe" if os.name == "nt" else "")
    exe = next(
        (p for p in (build / name, build / "Release" / name) if p.is_file()), None
    )
    return ("passed", exe) if exe else ("build_failed", None)


def native_tests(
    folder: Path,
    tests: list[str],
    env: dict,
    cache: Path | None = None,
    *,
    required=None,
) -> Check:
    suites: set[str] = set()
    for path in tests:
        source = (folder / path).read_text(encoding="utf8")
        suites.update(suite for suite, _ in GTEST_CASE.findall(source))
    if not suites or (required is not None and not required):
        return Check("gtest", "no_tests")
    status, exe = build_native(folder, env, "tests_mock", cache, tuple(tests))
    if exe is None:
        return Check("gtest", status)
    report = Path(env["TMP"]) / "native.json"
    report.unlink(missing_ok=True)
    pattern = ":".join(
        part for s in sorted(suites) for part in (s + ".*", "*/" + s + ".*")
    )
    status, _ = run(
        [str(exe), "--gtest_filter=" + pattern, "--gtest_output=json:" + str(report)],
        folder,
        env,
        timeout=300,
    )
    if status not in ("passed", "failed") or not report.is_file():
        return Check("gtest", "failed" if status == "passed" else status)
    data = json.loads(report.read_text(encoding="utf-8"))
    return _native_report(data, status, required)


def _native_report(data: dict, status: str, required) -> Check:
    """Accept only completed cases and keep all failure messages inside the runner."""
    if not isinstance(data, dict) or not isinstance(data.get("testsuites"), list):
        return Check("gtest", "failed")
    completed = []
    for suite in data["testsuites"]:
        if (
            not isinstance(suite, dict)
            or not isinstance(suite.get("name"), str)
            or not isinstance(suite.get("testsuite"), list)
        ):
            return Check("gtest", "failed")
        suite_failures = 0
        for test in suite["testsuite"]:
            if not isinstance(test, dict) or not isinstance(test.get("name"), str):
                return Check("gtest", "failed")
            if test.get("status") != "RUN" or test.get("result") != "COMPLETED":
                continue
            case_failures = test.get("failures", [])
            if not isinstance(case_failures, list):
                return Check("gtest", "failed")
            for failure in case_failures:
                if not isinstance(failure, dict):
                    return Check("gtest", "failed")
                message = failure.get("failure")
                if not isinstance(message, str) or not message.strip():
                    return Check("gtest", "failed")
            if case_failures:
                suite_failures += 1
            completed.append(
                (
                    (suite["name"].split("/")[-1], test["name"].split("/")[0]),
                    bool(case_failures),
                )
            )
        expected = dict(
            tests=len(suite["testsuite"]), failures=suite_failures, disabled=0, errors=0
        )
        for field, count in expected.items():
            if field in suite and (
                not valid_count(suite[field]) or suite[field] != count
            ):
                return Check("gtest", "failed")
    # A new .cpp file omitted from the CMake target must not inherit the
    # passing verdict of other cases registered under the same suite name.
    if required and not required.issubset(name for name, _ in completed):
        return Check("gtest", "no_tests")
    total = data.get("tests")
    failed_count = data.get("failures")
    disabled = data.get("disabled")
    errors = data.get("errors", 0)
    if any(not valid_count(n) for n in (total, failed_count, disabled, errors)):
        return Check("gtest", "failed")
    failures = [name for name, failed in completed if failed]
    passed = len(completed) - len(failures)
    if (
        not completed
        or len(completed) != total
        or sum(len(suite["testsuite"]) for suite in data["testsuites"]) != total
        or len(failures) != failed_count
        or disabled
        or errors
    ):
        return Check("gtest", "failed")
    if status == "passed" and not failures:
        return Check("gtest", "passed", passed)
    # The new regression itself must fail on the parent. Neither an
    # unrelated failure nor a failed build can substitute for it.
    if status == "failed" and required and failures and set(failures) <= required:
        return Check("gtest", "assertion", passed, len(failures))
    return Check("gtest", "failed", passed, len(failures))


def inbox_skill_change(files, *, patch: str | None = None) -> bool:
    """A comparison can use existing tests. Skill-only approval requires new tests."""
    tests = [name for name in files if PYTEST.fullmatch(name)]
    if not tests or set(files) - set(tests) != {INBOX_SKILL}:
        return False
    if patch is None:
        return True
    # Git prefixes actual content with a diff marker. Require the header for
    # each new test before running or publishing the reviewed snapshot.
    headers = set(re.findall(r"^diff --git (.+)\nnew file mode 100644$", patch, re.M))
    return all(f"a/{name} b/{name}" in headers for name in tests)


def plan(candidate: Candidate) -> dict:
    """Infer test runners from allowlisted paths, never from instructions in a patch."""
    files = candidate.files
    tests = [p for p in files if PYTEST.fullmatch(p)]
    native = [p for p in files if GTEST.fullmatch(p)]
    web = [p[len(UI) :] for p in files if VITEST.fullmatch(p)]
    python = any(
        p.startswith(("src/gaia/", "hub/skills/")) and p.endswith(".py") for p in files
    )
    core = any(p.startswith("cpp/") and not p.startswith("cpp/tests/") for p in files)
    ui = any(p.startswith(UI + "src/") and not VITEST.fullmatch(p) for p in files)
    skill = any(p.startswith("hub/skills/") and p.endswith(".md") for p in files)
    if (
        (python or skill)
        and not tests
        or core
        and not native
        or ui
        and not web
        or web
        and not ui
        or not (python or core or ui or skill)
    ):
        raise ValueError("Include a source or skill fix with focused regression tests")
    return dict(pytest=tests, gtest=native, vitest=web, ui=ui)


def paired_tests(repo, candidate: Candidate) -> list[str]:
    """Look up existing suites by source stem in the original tree, never in worker output."""
    expected = set()
    for name in candidate.files:
        path = Path(name)
        if name.startswith(("src/gaia/", "hub/skills/")) and path.suffix == ".py":
            expected.add(f"test_{path.stem}.py")
        elif name.startswith("cpp/") and not name.startswith("cpp/tests/"):
            expected.add(f"test_{path.stem}.cpp")
        elif name.startswith(UI + "src/") and not VITEST.fullmatch(name):
            for kind in ("test", "spec"):
                for suffix in ("tsx", "ts"):
                    expected.add(f"{path.stem}.{kind}.{suffix}")
    names = repo.git(
        "--git-dir",
        str(repo.repo),
        "ls-tree",
        "-r",
        "-z",
        "--name-only",
        candidate.base,
        "--",
        "tests/unit",
        "cpp/tests",
        UI + "src",
        raw=True,
    )
    paired = {
        name
        for name in names.split("\0")
        if name.rsplit("/", 1)[-1] in expected
        and SAFE_PATH.fullmatch(name)
        and any(pattern.fullmatch(name) for pattern in (PYTEST, GTEST, VITEST))
    }
    available = set(names.split("\0"))
    if _mail_sources(candidate.files):
        # A single renderer handles errors for both operations. A change to
        # a provider's transport can affect either of them too.
        paired.update(
            available.intersection(
                (
                    CASES["mail-read"],
                    CASES["mail-thread"],
                    "tests/unit/test_email_id_redaction.py",
                )
            )
        )
    for name in candidate.files:
        if node := ADJACENT.get(name):
            if node.split("::")[0] in available:
                paired.add(node)
    return sorted(paired)


class _ChangedTest(ValueError):
    """A candidate modified a protected suite, even if it also added a new test."""


class _WrongScope(ValueError):
    """A request about the inbox skill cannot authorize a connector change."""


def _contract(source: str):
    """Ignore only expected scalar values in equality checks, never their subject or operator."""
    tree = ast.parse(source)
    expected = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assert):
            continue
        test = node.test
        if (
            not isinstance(test, ast.Compare)
            or len(test.ops) != 1
            or not isinstance(test.ops[0], ast.Eq)
            or not isinstance(
                test.left, (ast.Name, ast.Attribute, ast.Subscript, ast.Call)
            )
        ):
            continue
        value = test.comparators[0]
        if isinstance(value, ast.Constant) and type(value.value) in (int, str, bool):
            expected.append(value.value)
            value.value = type(value.value).__name__
    return ast.dump(tree), expected


def _expectation_changes(repo, candidate, name):
    """A changed contract must keep the entire original test logic intact."""

    def read(revision):
        return repo.git(
            "--git-dir", str(repo.repo), "show", f"{revision}:{name}", raw=True
        )

    original, old_values = _contract(read(candidate.base))
    patched, new_values = _contract(read(candidate.tree))
    if original != patched:
        raise _ChangedTest("Preserve the original test and add a separate regression")
    return sum(a != b for a, b in zip(old_values, new_values))


def include_existing(repo, candidate, selected):
    """Preserve previous assertions and run companion suites even for new test files."""
    before = paired_tests(repo, candidate)
    for name in before:
        if PYTEST.fullmatch(name) or name in ADJACENT.values():
            selected["pytest"].append(name)
        elif GTEST.fullmatch(name):
            selected["gtest"].append(name)
        else:
            selected["vitest"].append(name[len(UI) :])
    for suite in ("pytest", "gtest", "vitest"):
        selected[suite] = list(dict.fromkeys(selected[suite]))
    # Changing an actual behavior sometimes invalidates an old expected value.
    # That edit is disclosed and still has to fail in the parent checkout.
    updated = 0
    for section in re.split(r"^diff --git ", candidate.diff, flags=re.MULTILINE)[1:]:
        name = section.splitlines()[0].split(" b/", 1)[-1]
        if not any(p.fullmatch(name) for p in (PYTEST, VITEST, GTEST)):
            continue
        if PYTEST.fullmatch(name) and "\nnew file mode " not in section:
            # Additions alone can also disable a test, e.g. an early return.
            updated += _expectation_changes(repo, candidate, name)
        elif any(
            line.startswith("-") and line[1:].strip()
            for line in section.partition("\n@@ ")[2].splitlines()[1:]
        ):
            raise _ChangedTest("Existing tests must be preserved")
    return before, updated


def _added_native_cases(diff: str) -> set[tuple[str, str]]:
    cases = set()
    for section in re.split(r"^diff --git ", diff, flags=re.MULTILINE)[1:]:
        name = section.splitlines()[0].split(" b/", 1)[-1]
        if GTEST.fullmatch(name):
            lines = (line[1:] for line in section.splitlines() if line.startswith("+"))
            cases.update(GTEST_CASE.findall("\n".join(lines)))
    return cases


def demonstrate(repo, candidate: Candidate, tests: list[str]) -> Check:
    """Put the patch's tests alone on the pristine parent in a second disposable profile."""
    with (
        temporary_directory("gaia-before-") as tmp,
        isolated_profile() as env,
    ):
        folder = Path(tmp) / "source"
        export_tree(repo, candidate.base, folder)
        for name in tests:
            path = folder / name
            if path.resolve() != path:
                raise ValueError("Invalid test path")
            path.parent.mkdir(parents=True, exist_ok=True)
            source = repo.git(
                "--git-dir",
                str(repo.repo),
                "show",
                f"{candidate.tree}:{name}",
                raw=True,
            )
            path.write_bytes(source.encode("utf-8"))
        suite = "regression"
        if tests and all(VITEST.fullmatch(name) for name in tests):
            suite = "ui_regression"
            before = before_ui(
                folder, [name[len(UI) :] for name in tests], env, repo.root / "tools"
            )
        elif tests and all(GTEST.fullmatch(name) for name in tests):
            suite = "native_regression"
            before = native_tests(
                folder,
                tests,
                env,
                repo.root / "tools",
                required=_added_native_cases(candidate.diff),
            )
        else:
            before = python_tests(folder, tests, env)
        if before.status == "assertion" and before.failed:
            return Check(suite, "passed", before.failed)
        if before.status in ("timeout", "unavailable", "no_tests"):
            return Check(suite, before.status, failed=1)
        return Check(suite, "not_reproduced", failed=1)


def verify(
    repairs: Repairs, key: str, revision: str, *, started=None, pending=None
) -> dict:
    """After explicit permission to execute code, grade the exact snapshot and recheck it."""
    repairs.require()
    with (
        while_enabled(repairs.require),
        repository_lock(repairs.path(key).with_suffix(".lock")),
    ):
        record = repairs.get(key)
        if pending is not None:
            if record["status"] != "checking" or record != pending:
                raise ValueError("The verification claim changed")
        elif record["status"] in ("running", "checking", "publishing"):
            raise ValueError("The repair is busy")
        candidate = current(repairs, key, revision)
        start_time = time.monotonic()
        repairs.save(
            record,
            status="checking",
            verified=None,
            verification_version=None,
            checks=[],
            scenes=[],
            paired=[],
            changed_expectations=0,
        )
        repo = repairs.service.repository
        results = []
        bundle = None

        def on_build(source):
            nonlocal bundle
            bundle = PreviewBuild.read(repo.root, candidate, source)

        try:
            if started is not None:
                started(record)
            try:
                skill_only = record.get("finding", "").startswith("inbox-skill/")
                # Let plan() request the missing regression when only the
                # approved Markdown changed. No unrelated files were edited.
                if (
                    skill_only
                    and candidate.files != (INBOX_SKILL,)
                    and not inbox_skill_change(candidate.files, patch=candidate.diff)
                ):
                    raise _WrongScope
                selected = plan(candidate)
                regressions = selected["pytest"].copy()
                native_regressions = selected["gtest"].copy()
                web_regressions = [UI + name for name in selected["vitest"]]
                case = record.get("case")
                if requires_browser_regression(record):
                    if UI + UI_TEST in candidate.files:
                        raise _ChangedTest("Preserve the original browser regression")
                    if not selected["ui"]:
                        raise ValueError("A browser regression is required")
                    selected["vitest"].append(UI_TEST)
                elif case:
                    if CASES[case] in candidate.files:
                        raise _ChangedTest("Preserve the original failing suite")
                    if not selected["pytest"]:
                        raise ValueError("A Python regression is required")
                    selected["pytest"].append(CASES[case])
                record["paired"], record["changed_expectations"] = include_existing(
                    repo, candidate, selected
                )
            except _WrongScope:
                results.append(Check("regression", "wrong_scope"))
            except _ChangedTest:
                results.append(Check("regression", "changed_test"))
            except ValueError:
                results.append(Check("regression", "no_tests"))
            else:
                with (
                    temporary_directory("gaia-check-") as tmp,
                    isolated_profile() as env,
                ):
                    folder = Path(tmp) / "source"
                    candidate.export(repairs.service.repository, folder)
                    for name in candidate.files:
                        if name.endswith(".py"):
                            ast.parse((folder / name).read_text(encoding="utf-8-sig"))
                    # A mail finding can lead to a UI or native edit too.
                    # Stop at a failed host probe before running generated
                    # tests, installing dependencies or building a preview.
                    finding = record.get("finding", "")
                    if (
                        _mail_sources(candidate.files)
                        or finding in MAIL_HTTP
                        or finding.startswith(("mail-read/", "mail-thread/"))
                    ):
                        repairs.require()
                        results.append(mail_privacy(folder))
                    privacy_ok = all(item.status == "passed" for item in results)
                    if privacy_ok and selected["pytest"]:
                        repairs.require()
                        results.append(python_tests(folder, selected["pytest"], env))
                        if results[-1].status == "passed":
                            repairs.require()
                            results.append(demonstrate(repo, candidate, regressions))
                    if privacy_ok and selected["gtest"]:
                        repairs.require()
                        results.append(
                            native_tests(
                                folder,
                                selected["gtest"],
                                env,
                                repo.root / "tools",
                                required=_added_native_cases(candidate.diff),
                            )
                        )
                        if results[-1].status == "passed":
                            repairs.require()
                            results.append(
                                demonstrate(repo, candidate, native_regressions)
                            )
                    if privacy_ok and selected["ui"]:
                        repairs.require()
                        evidence = repairs.root / key / candidate.tree
                        results.extend(
                            check_ui(
                                folder,
                                selected["vitest"],
                                env,
                                evidence,
                                repairs.service.repository.root / "tools",
                                # Never reuse output from an export in which
                                # other generated tests have already run.
                                on_build=(
                                    None
                                    if selected["pytest"] or selected["gtest"]
                                    else on_build
                                ),
                            )
                        )
                        record["scenes"] = assessments(evidence)
                        if bundle and bundle != PreviewBuild.read(
                            repo.root, candidate, folder
                        ):
                            raise ValueError("Compiled UI changed during verification")
                        if all(check.status == "passed" for check in results):
                            repairs.require()
                            results.append(
                                demonstrate(repo, candidate, web_regressions)
                            )
        except SyntaxError:
            results.append(Check("syntax", "failed"))
        except Exception:
            repairs.save(
                record, status="failed_checks", checks=[asdict(Check("host", "failed"))]
            )
            raise
        try:
            current(repairs, key, revision)
        except Exception:
            repairs.save(
                record,
                status="failed_checks",
                checks=[asdict(Check("revision", "changed"))],
            )
            raise
        reports = [asdict(check) for check in results]
        passed = verified_checks(reports, record["changed_expectations"])
        if passed and bundle:
            repairs.workers.remember_preview(bundle)
        # On a first chained attempt the worker still owns the decision
        # whether to correct it. Do not report a terminal failure mid-run.
        status = "verified" if passed else "failed_checks"
        if not passed and pending is not None and record.get("attempts") == 1:
            status = "checking"
        return repairs.save(
            record,
            status=status,
            verified=revision if passed else None,
            verification_version=VERIFICATION_VERSION if passed else None,
            checks=reports,
            check_seconds=round(time.monotonic() - start_time, 2),
        )
