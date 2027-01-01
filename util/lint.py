# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Cross-platform linting script for GAIA project.
Runs every lint check on Linux, macOS and Windows; CI runs this same script.
Used by CI and can be run locally for consistency.
"""

import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class CheckResult:
    """Result of a linting check."""

    name: str
    passed: bool
    is_warning: bool  # Non-blocking check
    issues: int
    output: str


# Configuration
SRC_DIR = "src/gaia"
TEST_DIR = "tests"
PYLINT_CONFIG = ".pylintrc"
# Disabled checks:
# C0103: Invalid name (convention)
# C0301: Line too long (handled by black)
# W0246: Useless parent delegation
# W0221: Arguments differ from overridden method
# E1102: Not callable
# R0401: Cyclic import
# E0401: Import error (handled separately)
# W0718: Broad exception
# W0212: Protected access (common in intra-package imports of _helper functions)
DISABLED_CHECKS = "C0103,C0301,W0246,W0221,E1102,R0401,E0401,W0718,W0212"
EXCLUDE_DIRS = (
    ".git,__pycache__,venv,.venv,.mypy_cache,.tox,.eggs,_build,buck-out,node_modules"
)
# The hub packages GAIA ships. Keep them in the same blocking lint surface as
# the core source and tests; otherwise a hub-only change can pass without any
# style check examining the code that will be published.
HUB_DIRS = sorted(p.as_posix() for p in Path("hub/agents").glob("*/python")) + [
    "hub/skills"
]
LINT_DIRS = [SRC_DIR, TEST_DIR]
FORMAT_DIRS = LINT_DIRS + HUB_DIRS
# Hub packages predate this gate and carry a small, documented legacy style
# backlog. Keep checking them for every other Flake8 error without turning this
# coverage fix into a mass rewrite of published agent tests.
HUB_FLAKE8_IGNORES = "F401,E201,E202,E731"


def _in_dirs(path: str, dirs: list[str]) -> bool:
    """True when the repo-relative *path* is one of *dirs* or inside one."""
    return any(path == d or path.startswith(d.rstrip("/") + "/") for d in dirs)


def _scoped(paths: Optional[list[str]], dirs: list[str]) -> list[str]:
    """What a check runs on: *dirs* for a whole-tree run, else the files of
    *paths* inside *dirs*.

    Each check keeps to its own CI scope, so ``--files`` reports what the full
    run reports for those files: pylint and mypy still only look at src/gaia.
    """
    if paths is None:
        return list(dirs)
    return [p for p in paths if _in_dirs(p, dirs)]


def _skipped(name: str, dirs: list[str]) -> None:
    print(f"[SKIP] {name}: none of the files are in {', '.join(dirs)}")


def repo_relative(path: str) -> str:
    """*path* as a repo-relative POSIX path, for ``--files``.

    Raises ValueError naming the file when it is not a Python file in a
    directory the full run lints.
    """
    file = Path(path)
    if file.suffix != ".py":
        raise ValueError(f"{path}: --files takes Python (.py) files")
    if not file.is_file():
        raise ValueError(f"{path}: no such file")
    try:
        relative = file.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        raise ValueError(
            f"{path}: outside this checkout; run util/lint.py from the repo root"
        ) from None
    if not _in_dirs(relative, FORMAT_DIRS):
        raise ValueError(
            f"{path}: not in a directory the lint run covers "
            f"({', '.join(FORMAT_DIRS)})"
        )
    return relative


#: One finding per line of a tool's output, with the rule to use when the
#: line names none. flake8 and pylint print ``file:line:col: CODE message``,
#: mypy ``file:line: error: message  [code]``; black and isort name only the
#: file.
_DIAGNOSTIC_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"^(?P<file>.+?\.py):(?P<line>\d+):(?P<column>\d+): "
            r"(?P<rule>[A-Z]+\d+):? (?P<message>.+)$"
        ),
        "",
    ),
    (
        re.compile(
            r"^(?P<file>.+?\.py):(?P<line>\d+): error: (?P<message>.+?)"
            r"(?:\s+\[(?P<rule>[\w-]+)\])?$"
        ),
        "mypy",
    ),
    (re.compile(r"^would reformat (?P<file>.+\.py)$"), "black"),
    (re.compile(r"^ERROR: (?P<file>.+?\.py) (?P<message>Imports are .+)$"), "isort"),
]

_DEFAULT_MESSAGES = {
    "black": "not formatted with black; fix with: python util/lint.py --black --fix",
    "isort": "imports not sorted; fix with: python util/lint.py --isort --fix",
}


def parse_diagnostics(output: str) -> list[dict]:
    """The findings in a check's *output*, one dict per finding.

    Each has ``file``, ``line`` and ``column`` (``None`` when the tool names
    only the file), ``rule`` and ``message``.
    """
    root = Path.cwd().resolve()
    found = []
    for raw in output.splitlines():
        text = raw.strip()
        for pattern, default_rule in _DIAGNOSTIC_PATTERNS:
            match = pattern.match(text)
            if not match:
                continue
            groups = match.groupdict()
            rule = groups.get("rule") or default_rule
            file = Path(groups["file"])
            if file.is_absolute() and file.is_relative_to(root):
                # isort names files by absolute path; the others as given.
                file = file.relative_to(root)
            found.append(
                {
                    "file": file.as_posix(),
                    "line": int(groups["line"]) if groups.get("line") else None,
                    "column": int(groups["column"]) if groups.get("column") else None,
                    "rule": rule,
                    "message": groups.get("message") or _DEFAULT_MESSAGES[rule],
                }
            )
            break
    return found


def run_command(cmd: list[str], check: bool = False) -> tuple[int, str]:
    """Run a command and return exit code and combined output.

    Decodes as UTF-8 explicitly: with bare ``text=True`` Windows decodes with
    the locale codec (cp1252), and one undecodable byte — black's summary
    emoji, for instance — kills the reader thread and hands back ``None``
    instead of the output.
    """
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=check,
        )
        output = (result.stdout or "") + (result.stderr or "")
        return result.returncode, output
    except subprocess.CalledProcessError as e:
        return e.returncode, (e.stdout or "") + (e.stderr or "")
    except FileNotFoundError:
        return 1, f"Command not found: {cmd[0]}"


#: Versions the formatters are PINNED to.
#:
#: Unpinned, `uvx <tool>` resolves to whatever is newest on PyPI at the moment
#: CI runs — so the job silently follows upstream and goes red the day a major
#: lands, on files nobody touched, while every contributor's local run stays
#: clean against their older install. isort 9 changed how it collapses a
#: multi-name import and did exactly that.
#:
#: Bumping one of these is a deliberate change: run `python util/lint.py --all
#: --fix` in the same commit so the repo is reformatted for the new version.
#: isort only, for now. black is unpinned because it currently agrees with the
#: repo and pinning it to a version this was not verified against would risk
#: the very breakage above, in the other direction. It carries the same latent
#: risk; pin it the first time it drifts, with the reformat in that commit.
TOOL_VERSIONS = {
    "isort": "8.0.1",
    # Pinned because MYPY_CLEAN_MODULES blocks: a new mypy release must not
    # fail CI on code nobody touched.
    "mypy": "2.3.1",
    # astroid 4.4.0 reports a false E1136 on unchanged code; pylint floats astroid, so pin both.
    "pylint": "4.1.5",
}

#: Extra packages pinned into a tool's uvx environment.
TOOL_EXTRAS = {
    "pylint": ["astroid==4.3.4"],
}


def uvx(tool: str, *args: str) -> list[str]:
    """Build a uvx command for a tool (auto-downloads if not installed)."""
    # Check if uvx is available
    import shutil

    if shutil.which("uvx"):
        spec = tool
        if tool in TOOL_VERSIONS:
            spec = f"{tool}=={TOOL_VERSIONS[tool]}"
        extras = [arg for pin in TOOL_EXTRAS.get(tool, []) for arg in ("--with", pin)]
        return ["uvx", *extras, spec, *args]
    else:
        # Fall back to direct tool execution (assumes tools are installed)
        return [tool, *args]


def check_black(
    fix: bool = False, paths: Optional[list[str]] = None
) -> Optional[CheckResult]:
    """Check code formatting with Black."""
    targets = _scoped(paths, FORMAT_DIRS)
    if not targets:
        _skipped("Black", FORMAT_DIRS)
        return None
    if fix:
        print("\n[1/2] Fixing code formatting with Black...")
    else:
        print("\n[1/12] Checking code formatting with Black...")
    print("-" * 40)

    if fix:
        cmd = uvx("black", *targets, "--config", "pyproject.toml")
        print(f"[CMD] {' '.join(cmd)}")
        exit_code, output = run_command(cmd)

        # Count files that were reformatted
        import re

        reformatted_match = re.search(r"(\d+) files? reformatted", output)
        reformatted_count = int(reformatted_match.group(1)) if reformatted_match else 0

        # Also count individual "reformatted" lines
        if reformatted_count == 0:
            reformatted_count = output.count("reformatted")

        if reformatted_count > 0:
            print(f"\n[FIXED] Reformatted {reformatted_count} file(s):")
            for line in output.split("\n"):
                if "reformatted" in line.lower():
                    print(f"   \033[92m{line}\033[0m")  # Green
            return CheckResult("Code Formatting (Black)", True, False, 0, output)
        else:
            print("[OK] No files needed reformatting.")
            return CheckResult("Code Formatting (Black)", True, False, 0, output)
    else:
        cmd = uvx("black", "--check", "--diff", *targets, "--config", "pyproject.toml")

    print(f"[CMD] {' '.join(cmd)}")
    exit_code, output = run_command(cmd)

    if exit_code != 0:
        # Count files that would be reformatted
        issues = output.count("would reformat") or 1
        print(f"\n[!] Code formatting issues found.")

        # Show which files would be reformatted
        print("\n[FILES] Files that would be reformatted:")
        for line in output.split("\n"):
            if "would reformat" in line:
                print(f"   {line}")

        # Show the diff output (first 100 lines)
        if output:
            print("\n[DIFF] Formatting differences:")
            lines = output.split("\n")[:100]
            for line in lines:
                if line.startswith("---") or line.startswith("+++"):
                    print(f"\033[96m{line}\033[0m")  # Cyan
                elif line.startswith("-"):
                    print(f"\033[91m{line}\033[0m")  # Red
                elif line.startswith("+"):
                    print(f"\033[92m{line}\033[0m")  # Green
                else:
                    print(f"\033[90m{line}\033[0m")  # Dark gray
            if len(output.split("\n")) > 100:
                print("... (output truncated, showing first 100 lines)")

        print("\nFix with: python util/lint.py --fix")
        return CheckResult("Code Formatting (Black)", False, False, issues, output)

    print("[OK] Code formatting looks good!")
    return CheckResult("Code Formatting (Black)", True, False, 0, output)


def check_isort(
    fix: bool = False, paths: Optional[list[str]] = None
) -> Optional[CheckResult]:
    """Check import sorting with isort."""
    targets = _scoped(paths, FORMAT_DIRS)
    if not targets:
        _skipped("isort", FORMAT_DIRS)
        return None
    if fix:
        print("\n[2/2] Fixing import sorting with isort...")
    else:
        print("\n[2/12] Checking import sorting with isort...")
    print("-" * 40)

    if fix:
        cmd = uvx("isort", *targets, "--settings-path", "pyproject.toml")
        print(f"[CMD] {' '.join(cmd)}")
        exit_code, output = run_command(cmd)

        # Count files that were fixed (isort outputs "Fixing <file>")
        fixed_files = [line for line in output.split("\n") if "Fixing " in line]
        fixed_count = len(fixed_files)

        if fixed_count > 0:
            print(f"\n[FIXED] Fixed imports in {fixed_count} file(s):")
            for line in fixed_files:
                print(f"   \033[92m{line}\033[0m")  # Green
            return CheckResult("Import Sorting (isort)", True, False, 0, output)
        else:
            print("[OK] No import sorting needed.")
            return CheckResult("Import Sorting (isort)", True, False, 0, output)
    else:
        # The settings path is explicit, exactly as check_black passes --config.
        # Left implicit, `uvx isort` did not pick up [tool.isort] at all: it
        # asked for a 96-column line that line_length = 88 forbids, and
        # disagreed with black on three files no contributor had touched — so
        # the job was red for everyone while every local run was clean.
        cmd = uvx(
            "isort",
            "--check-only",
            "--diff",
            *targets,
            "--settings-path",
            "pyproject.toml",
        )

    print(f"[CMD] {' '.join(cmd)}")
    exit_code, output = run_command(cmd)

    if exit_code != 0:
        issues = output.count("would reformat") + output.count("ERROR") or 1
        print(f"\n[!] Import sorting issues found.")
        # Show the actual error output
        if output.strip():
            print("\n[OUTPUT]")
            for line in output.strip().split("\n")[:30]:
                print(f"   {line}")
            if len(output.strip().split("\n")) > 30:
                print("   ... (output truncated, showing first 30 lines)")
        print("\nFix with: python util/lint.py --fix")
        return CheckResult("Import Sorting (isort)", False, False, issues, output)

    print("[OK] Import sorting looks good!")
    return CheckResult("Import Sorting (isort)", True, False, 0, output)


def check_pylint(paths: Optional[list[str]] = None) -> Optional[CheckResult]:
    """Run Pylint (errors only)."""
    targets = _scoped(paths, [SRC_DIR])
    if not targets:
        _skipped("Pylint", [SRC_DIR])
        return None
    print("\n[3/12] Running Pylint (errors only)...")
    print("-" * 40)

    cmd = uvx(
        "pylint", *targets, "--rcfile", PYLINT_CONFIG, "--disable", DISABLED_CHECKS
    )

    print(f"[CMD] {' '.join(cmd)}")
    exit_code, output = run_command(cmd)

    if exit_code != 0:
        import re

        # Any enabled message fails the check (pylint's exit code is a bitmask),
        # so count warnings too, not just E/F.
        issues = len(re.findall(r":\d+:\d+: [A-Z]\d+", output)) or 1
        print(f"\n[!] Pylint found critical errors:")
        print(output)
        return CheckResult("Critical Errors (Pylint)", False, False, issues, output)

    print("[OK] No critical Pylint errors!")
    return CheckResult("Critical Errors (Pylint)", True, False, 0, output)


def check_flake8(paths: Optional[list[str]] = None) -> Optional[CheckResult]:
    """Run Flake8."""
    core = _scoped(paths, LINT_DIRS)
    hub = _scoped(paths, HUB_DIRS)
    if not core and not hub:
        _skipped("Flake8", LINT_DIRS + HUB_DIRS)
        return None
    print("\n[4/12] Running Flake8...")
    print("-" * 40)

    cmd = uvx(
        "flake8",
        *core,
        f"--exclude={EXCLUDE_DIRS}",
        "--count",
        "--statistics",
        "--max-line-length=88",
        "--extend-ignore=E203,W503,E501,F541,W291,W293,E402,F841,E722",
    )
    hub_cmd = uvx(
        "flake8",
        *hub,
        f"--exclude={EXCLUDE_DIRS}",
        "--count",
        "--statistics",
        "--max-line-length=88",
        f"--extend-ignore=E203,W503,E501,F541,W291,W293,E402,F841,E722,{HUB_FLAKE8_IGNORES}",
    )

    exit_code, output = 0, ""
    for targets, command in ((core, cmd), (hub, hub_cmd)):
        if not targets:
            continue
        print(f"[CMD] {' '.join(command)}")
        part_exit_code, part_output = run_command(command)
        exit_code = exit_code or part_exit_code
        output += part_output

    if exit_code != 0:
        # Count violation lines
        import re

        issues = len(re.findall(r"\.py:\d+:\d+: [A-Z]\d+", output)) or 1
        print(f"\n[!] Flake8 found style issues:")
        for line in output.strip().split("\n"):
            if line.strip():
                print(f"   {line}")
        return CheckResult("Style Compliance (Flake8)", False, False, issues, output)

    print("[OK] Flake8 checks passed!")
    return CheckResult("Style Compliance (Flake8)", True, False, 0, output)


def check_mypy(paths: Optional[list[str]] = None) -> Optional[CheckResult]:
    """Run MyPy type checking (warning only)."""
    targets = _scoped(paths, [SRC_DIR])
    if not targets:
        _skipped("MyPy", [SRC_DIR])
        return None
    print("\n[5/12] Running MyPy type checking (warning only)...")
    print("-" * 40)

    cmd = uvx("mypy", *targets, "--ignore-missing-imports")
    if paths is not None:
        # Report the named files only, not every module they import.
        cmd.append("--follow-imports=silent")

    print(f"[CMD] {' '.join(cmd)}")
    exit_code, output = run_command(cmd)

    if exit_code != 0:
        # Count error lines
        import re

        issues = len(re.findall(r"\.py:\d+: error:", output)) or 1
        print(f"\n[WARNING] MyPy found type issues (non-blocking):")
        lines = output.strip().split("\n")[:20]
        for line in lines:
            print(line)
        if len(output.strip().split("\n")) > 20:
            print("... (output truncated, showing first 20 lines)")
        return CheckResult("Type Checking (MyPy)", False, True, issues, output)

    print("[OK] Type checking passed!")
    return CheckResult("Type Checking (MyPy)", True, True, 0, output)


#: Modules that are mypy-clean today. The ratchet run BLOCKS on these, so a
#: clean module cannot regress. Add a module here once it reaches zero errors;
#: never remove one to make CI pass — fix the new error instead.
MYPY_CLEAN_MODULES = [
    "src/gaia/__init__.py",
    "src/gaia/config.py",
    "src/gaia/device.py",
    "src/gaia/logger.py",
    "src/gaia/perf_analysis.py",
    "src/gaia/ports.py",
    "src/gaia/tool_cancellation.py",
]


def check_mypy_ratchet(paths: Optional[list[str]] = None) -> Optional[CheckResult]:
    """Run MyPy on the modules in MYPY_CLEAN_MODULES (blocking)."""
    modules = [m for m in MYPY_CLEAN_MODULES if paths is None or m in paths]
    if not modules:
        print("[SKIP] MyPy Ratchet: none of the files are in MYPY_CLEAN_MODULES")
        return None
    print("\n[5b/12] Running MyPy on already-clean modules (blocking)...")
    print("-" * 40)

    # follow-imports=silent: only errors IN the listed modules block, not
    # errors in the not-yet-clean modules they import.
    cmd = uvx(
        "mypy",
        *modules,
        "--ignore-missing-imports",
        "--follow-imports=silent",
    )

    print(f"[CMD] {' '.join(cmd)}")
    exit_code, output = run_command(cmd)

    if exit_code != 0 and output.startswith("Command not found:"):
        print(
            f"\n[BLOCKING] {output.strip()} — mypy is not installed, so the "
            "clean modules could not be checked. Install uv (lint.py then runs "
            f"mypy=={TOOL_VERSIONS['mypy']} through uvx) or run "
            f"`pip install mypy=={TOOL_VERSIONS['mypy']}`."
        )
        return CheckResult("MyPy Ratchet (clean modules)", False, False, 1, output)

    if exit_code != 0:
        import re

        issues = len(re.findall(r"\.py:\d+: error:", output)) or 1
        print("\n[BLOCKING] MyPy found type issues in modules that were clean:")
        print(output.strip())
        print(
            "\nThese modules are listed in MYPY_CLEAN_MODULES (util/lint.py) "
            "because they had zero mypy errors. Fix the new error rather than "
            "removing the module from the list."
        )
        return CheckResult("MyPy Ratchet (clean modules)", False, False, issues, output)

    print("[OK] Clean modules are still mypy-clean!")
    return CheckResult("MyPy Ratchet (clean modules)", True, False, 0, output)


def _import_security_gates():
    """Import util/check_security_gates regardless of how lint.py was invoked."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import check_security_gates  # noqa: E402

    return check_security_gates


def check_bandit() -> CheckResult:
    """Run Bandit security check.

    HIGH-severity findings are BLOCKING: any HIGH finding not allow-listed in
    ``.bandit-baseline.json`` fails the check. MEDIUM/LOW findings are still
    reported (warning-only) so they stay visible without blocking the build.
    """
    print("\n[6/12] Running security check with Bandit (HIGH = blocking)...")
    print("-" * 40)

    from check_security_gates import (
        format_finding,
        load_baseline,
        new_bandit_highs,
        run_bandit,
    )

    # Scan once; drive both the HIGH gate and the MEDIUM/LOW count off one report.
    try:
        report = run_bandit(SRC_DIR, EXCLUDE_DIRS)
    except (RuntimeError, ValueError) as exc:
        print(f"[ERROR] Could not run Bandit: {exc}")
        return CheckResult("Security Check (Bandit)", False, False, 1, str(exc))

    new_highs = new_bandit_highs(
        report.get("results", []), load_baseline(".bandit-baseline.json")
    )
    passed = not new_highs

    # Surface MEDIUM/LOW counts as an informational warning (non-blocking).
    med_low = [
        r
        for r in report.get("results", [])
        if r.get("issue_severity") in ("MEDIUM", "LOW")
    ]
    if med_low:
        print(f"[INFO] {len(med_low)} MEDIUM/LOW finding(s) (non-blocking).")

    if not passed:
        print(f"\n[BLOCKING] Bandit found {len(new_highs)} HIGH-severity issue(s):")
        for finding in new_highs:
            print(f"  - {format_finding(finding)}")
        print(
            "\nFix the finding, or (only if genuinely unavoidable) add an inline "
            "`# nosec <rule>` with a matching justified entry in "
            "`.security-suppressions.json`, then allowlist it in "
            "`.bandit-baseline.json`."
        )
        return CheckResult(
            "Security Check (Bandit)", False, False, len(new_highs), str(new_highs)
        )

    print("[OK] No HIGH-severity security issues found!")
    return CheckResult("Security Check (Bandit)", True, False, 0, "")


def check_security_suppressions() -> CheckResult:
    """Every '# noqa: S<n>' / '# nosec' must be reviewed in .security-suppressions.json."""
    print("\n[7/12] Checking security suppressions are reviewed...")
    print("-" * 40)
    gates = _import_security_gates()
    try:
        ok, msgs = gates.check_suppressions()
    except (FileNotFoundError, ValueError) as exc:
        print(f"[FAIL] {exc}")
        return CheckResult("Security Suppressions", False, False, 1, str(exc))
    for m in msgs:
        print(m)
    return CheckResult(
        "Security Suppressions", ok, False, 0 if ok else 1, "\n".join(msgs)
    )


def check_imports() -> CheckResult:
    """Test comprehensive SDK imports."""
    print("\n[8/12] Testing comprehensive SDK imports...")
    print("-" * 40)

    # Pre-check: verify gaia is installed
    try:
        import gaia  # noqa: F401
    except ImportError:
        print("[!] GAIA package not installed in current Python environment.")
        print(f"    Python: {sys.executable}")
        print()
        print("    To fix, run: uv pip install -e .")
        print("    Or run lint via: uv run python util/lint.py --all")
        return CheckResult("Import Validation", False, False, 1, "GAIA not installed")

    hub_optional = os.environ.get("GAIA_REQUIRE_HUB_AGENTS") != "1"

    # Comprehensive import tests
    tests = [
        # Core CLI
        ("import", "gaia.cli", "CLI module", False),
        # LLM Clients
        ("import", "gaia.llm", "LLM package", False),
        ("from", "gaia.llm", "LLMClient", "LLM client class", False),
        ("from", "gaia.llm", "VLMClient", "Vision LLM client", False),
        ("from", "gaia.llm", "create_client", "LLM factory", False),
        ("from", "gaia.llm", "NotSupportedError", "LLM exception", False),
        # Agent SDK
        ("import", "gaia.chat.sdk", "Agent SDK module", False),
        ("from", "gaia.chat.sdk", "AgentSDK", "Agent SDK class", False),
        ("from", "gaia.chat.sdk", "AgentConfig", "Agent configuration", False),
        ("from", "gaia.chat.sdk", "AgentSession", "Agent session", False),
        ("from", "gaia.chat.sdk", "AgentResponse", "Agent response", False),
        ("from", "gaia.chat.sdk", "quick_chat", "Quick chat function", False),
        # RAG SDK
        ("import", "gaia.rag.sdk", "RAG SDK module", False),
        ("from", "gaia.rag.sdk", "RAGSDK", "RAG SDK class", False),
        ("from", "gaia.rag.sdk", "RAGConfig", "RAG configuration", False),
        ("from", "gaia.rag.sdk", "quick_rag", "Quick RAG function", False),
        # Base Agent System
        ("import", "gaia.agents.base.agent", "Base agent module", False),
        ("from", "gaia.agents.base.agent", "Agent", "Base Agent class", False),
        ("from", "gaia.agents.base", "MCPAgent", "MCP agent mixin", False),
        ("from", "gaia.agents.base", "tool", "Tool decorator", False),
        # Specialized Agents — optional so a framework-only env (no
        # gaia-agent-<id> installed) skips rather than fails. CI installs them
        # and sets GAIA_REQUIRE_HUB_AGENTS=1 so a broken import fails.
        ("from", "gaiapy.agent", "GaiaAgent", "Flagship agent", hub_optional),
        ("from", "gaiapy.chat_agent", "ChatAgent", "Chat agent", hub_optional),
        # Database
        ("from", "gaia.database", "DatabaseAgent", "Database agent", False),
        ("from", "gaia.database", "DatabaseMixin", "Database mixin", False),
        # SD and VLM Mixins
        ("from", "gaia.sd", "SDToolsMixin", "SD tools mixin", False),
        ("from", "gaia.vlm", "VLMToolsMixin", "VLM tools mixin", False),
        # Utilities
        ("from", "gaia.utils", "FileWatcher", "File watcher", False),
        ("from", "gaia.utils", "FileWatcherMixin", "File watcher mixin", False),
    ]

    failed = False
    issues = 0

    for test in tests:
        if test[0] == "import":
            # Simple module import
            module, desc, optional = test[1], test[2], test[3]
            import_str = f"import {module}"
        else:
            # from X import Y
            module, name, desc, optional = test[1], test[2], test[3], test[4]
            import_str = f"from {module} import {name}"

        test_code = f"{import_str}; print('OK')"
        cmd = [sys.executable, "-c", test_code]
        exit_code, output = run_command(cmd)

        if exit_code != 0:
            # Extract error message from output
            error_line = ""
            for line in output.strip().split("\n"):
                if (
                    "Error:" in line
                    or "ImportError:" in line
                    or "ModuleNotFoundError:" in line
                ):
                    error_line = line.strip()
                    break

            if optional:
                print(
                    f"[SKIP] {desc:35} - {import_str} ({error_line if error_line else 'optional dependency'})"
                )
            else:
                print(f"[FAIL] {desc:35} - {import_str}")
                if error_line:
                    print(f"       Error: {error_line}")
                failed = True
                issues += 1
        else:
            print(f"[OK]   {desc:35} - {import_str}")

    if failed:
        return CheckResult("Import Validation", False, False, issues, "")

    print(f"\n[OK] All required imports working!")
    return CheckResult("Import Validation", True, False, 0, "")


def check_agents() -> CheckResult:
    """Check GAIA agent conventions — inheritance, tests, docs, registry wiring."""
    print("\n[9/12] Checking agent conventions...")
    print("-" * 40)

    # Import lazily so the check is self-contained and testable standalone.
    try:
        from check_agent_conventions import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_agent_conventions import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_agent_conventions.py: {exc}")
            return CheckResult("Agent Conventions", False, False, 1, str(exc))

    errors, warnings, output = run_check()

    if errors:
        print(output)
        print(
            f"\n[!] Agent convention check failed ({errors} error(s), {warnings} warning(s))."
        )
        return CheckResult("Agent Conventions", False, False, errors, output)

    if warnings:
        print(output)
        print(f"\n[WARNING] {warnings} soft warning(s) — non-blocking.")
        return CheckResult("Agent Conventions", False, True, warnings, output)

    print("[OK] All agent conventions satisfied!")
    return CheckResult("Agent Conventions", True, False, 0, output)


def check_dependabot() -> CheckResult:
    """Validate .github/dependabot.yml (no soft-disabled entries, npm groups present)."""
    print("\n[10/12] Validating .github/dependabot.yml...")
    print("-" * 40)

    try:
        from check_dependabot import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_dependabot import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_dependabot.py: {exc}")
            return CheckResult("Dependabot Config", False, False, 1, str(exc))

    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "Dependabot Config",
            False,
            False,
            1,
            "See output above; fix .github/dependabot.yml per #1157.",
        )

    return CheckResult("Dependabot Config", True, False, 0, "")


def check_workflow_triggers() -> CheckResult:
    """Reject `on.pull_request.branches:` filters, which silence stacked PRs."""
    print("\n[11/12] Validating workflow pull_request triggers...")
    print("-" * 40)

    try:
        from check_workflow_triggers import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_workflow_triggers import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_workflow_triggers.py: {exc}")
            return CheckResult("Workflow Triggers", False, False, 1, str(exc))

    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "Workflow Triggers",
            False,
            False,
            1,
            "See output above; drop the base-branch filter per #2767.",
        )

    return CheckResult("Workflow Triggers", True, False, 0, "")


def check_workflow_ancestor_skip() -> CheckResult:
    """Fail on job `if:` conditions vulnerable to GitHub Actions' ancestor-skip gotcha."""
    print("\nChecking workflow job conditions for ancestor-skip risk...")
    print("-" * 40)

    try:
        from check_workflow_ancestor_skip import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_workflow_ancestor_skip import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_workflow_ancestor_skip.py: {exc}")
            return CheckResult("Workflow Ancestor-Skip", False, False, 1, str(exc))

    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "Workflow Ancestor-Skip",
            False,
            False,
            1,
            "See output above; each flagged job needs an explicit "
            "!cancelled()/always() guard (#3929, #3922).",
        )

    return CheckResult("Workflow Ancestor-Skip", True, False, 0, "")


def check_test_lanes() -> CheckResult:
    """Reject test files that no CI lane runs and no allowlist entry explains."""
    print("\nChecking every test file is run by a CI lane...")
    print("-" * 40)

    try:
        from check_test_lane_coverage import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_test_lane_coverage import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_test_lane_coverage.py: {exc}")
            return CheckResult("Test Lane Coverage", False, False, 1, str(exc))

    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "Test Lane Coverage",
            False,
            False,
            1,
            "See output above; name the file in a workflow's pytest step, or "
            "add it to util/test_lane_allowlist.yml with a reason (#4205).",
        )

    return CheckResult("Test Lane Coverage", True, False, 0, "")


def check_mocked_contracts() -> CheckResult:
    """Reject new mocked payload pins and integration tests that cannot fail."""
    print("\nChecking tests for mocked-contract patterns...")
    print("-" * 40)

    try:
        from check_mocked_contracts import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_mocked_contracts import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_mocked_contracts.py: {exc}")
            return CheckResult("Mocked Contracts", False, False, 1, str(exc))

    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "Mocked Contracts",
            False,
            False,
            1,
            "See output above; fix the test, or change its count in "
            "util/mocked_contract_allowlist.yml (#3328).",
        )

    return CheckResult("Mocked Contracts", True, False, 0, "")


def check_ci_paths() -> CheckResult:
    """Reject CI lanes whose path filter misses a file they run, import or read."""
    print("\nChecking every CI lane triggers on what it depends on...")
    print("-" * 40)

    try:
        from check_ci_path_coverage import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_ci_path_coverage import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_ci_path_coverage.py: {exc}")
            return CheckResult("CI Path Coverage", False, False, 1, str(exc))

    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "CI Path Coverage",
            False,
            False,
            1,
            "See output above; add the path to the lane's `paths:` filter, or "
            "list it in util/ci_path_allowlist.yml with a reason.",
        )

    return CheckResult("CI Path Coverage", True, False, 0, "")


def check_cpp_helpers() -> CheckResult:
    """Reject C++ copies of text_util.h helpers and setting reads by name."""
    print("\nChecking the C++ code uses the shared helpers and settings table...")
    print("-" * 40)

    try:
        from check_cpp_helpers import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_cpp_helpers import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_cpp_helpers.py: {exc}")
            return CheckResult("C++ Shared Helpers", False, False, 1, str(exc))

    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "C++ Shared Helpers",
            False,
            False,
            1,
            "See output above; use cpp/src/text_util.h and cpp/src/settings.h.",
        )

    return CheckResult("C++ Shared Helpers", True, False, 0, "")


def check_tool_descriptions() -> CheckResult:
    """Hold every flagship tool description to the per-call token budget."""
    print("\nChecking tool description budget...")
    print("-" * 40)

    try:
        from check_tool_descriptions import run_check
    except ImportError:
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_tool_descriptions import run_check
        except ImportError as exc:
            print(f"[!] Could not import check_tool_descriptions.py: {exc}")
            return CheckResult("Tool Descriptions", False, False, 1, str(exc))

    # run_check() imports gaia at call time; without the package that would
    # escape main() and skip every remaining check.
    try:
        exit_code = run_check()
    except ImportError as exc:
        print(f"[!] Could not import GAIA to read the tool schemas: {exc}")
        print(f"    Python: {sys.executable}")
        print()
        print("    To fix, run: uv pip install -e .")
        print("    Or run lint via: uv run python util/lint.py --all")
        return CheckResult("Tool Descriptions", False, False, 1, "GAIA not installed")

    if exit_code != 0:
        return CheckResult(
            "Tool Descriptions",
            False,
            False,
            1,
            "See output above; trim the docstring to the budget in "
            "src/gaia/agents/base/tools.py.",
        )

    return CheckResult("Tool Descriptions", True, False, 0, "")


def check_cpp_doc_tables() -> CheckResult:
    """Check the C++ docs' env-var and header tables match the code."""
    print("\nChecking the C++ docs tables match the code...")
    print("-" * 40)

    util_dir = str(Path(__file__).parent)
    if util_dir not in sys.path:
        sys.path.insert(0, util_dir)
    try:
        from gen_cpp_doc_tables import run_check
    except ImportError as exc:
        print(f"[!] Could not import gen_cpp_doc_tables.py: {exc}")
        return CheckResult("C++ Doc Tables", False, False, 1, str(exc))

    if run_check() != 0:
        return CheckResult(
            "C++ Doc Tables",
            False,
            False,
            1,
            "See output above; run `python util/gen_cpp_doc_tables.py` and commit.",
        )

    return CheckResult("C++ Doc Tables", True, False, 0, "")


def check_doc_versions() -> CheckResult:
    """Check documentation version consistency."""
    print("\n[12/12] Checking documentation version consistency...")
    print("-" * 40)

    # Import and run the check
    try:
        from check_doc_versions import run_check
    except ImportError:
        # Try importing from util/ directory
        util_dir = str(Path(__file__).parent)
        if util_dir not in sys.path:
            sys.path.insert(0, util_dir)
        try:
            from check_doc_versions import run_check
        except ImportError:
            print("[!] Could not import check_doc_versions.py")
            return CheckResult("Doc Version Consistency", False, False, 1, "")

    # Capture the exit code (0 = pass, 1 = fail)
    exit_code = run_check()

    if exit_code != 0:
        return CheckResult(
            "Doc Version Consistency",
            False,
            False,
            1,
            "Version mismatches found in documentation",
        )

    return CheckResult("Doc Version Consistency", True, False, 0, "")


def check_release_versions() -> CheckResult:
    """Fail when a version field drifts from src/gaia/version.py or its agent's."""
    print("\nChecking release version fields...")
    print("-" * 40)

    util_dir = str(Path(__file__).parent)
    if util_dir not in sys.path:
        sys.path.insert(0, util_dir)
    try:
        from release_versions import run_check
    except ImportError as exc:
        print(f"[!] Could not import release_versions.py: {exc}")
        return CheckResult("Release Versions", False, False, 1, str(exc))

    if run_check() != 0:
        return CheckResult(
            "Release Versions",
            False,
            False,
            1,
            "See output above; run: python util/release_versions.py --stamp",
        )

    return CheckResult("Release Versions", True, False, 0, "")


def count_python_files() -> tuple[int, int]:
    """Count Python files and lines of code."""
    total_files = 0
    total_lines = 0

    for dir_name in FORMAT_DIRS:
        dir_path = Path(dir_name)
        if dir_path.exists():
            for py_file in dir_path.rglob("*.py"):
                total_files += 1
                try:
                    total_lines += len(py_file.read_text(encoding="utf-8").splitlines())
                except (OSError, UnicodeDecodeError) as e:
                    print(f"[WARN] line count skips {py_file}: {e}")

    return total_files, total_lines


def print_summary(results: list[CheckResult], paths: Optional[list[str]] = None) -> int:
    """Print summary table and return exit code."""
    print("\n")
    print("=" * 64)
    print("                    LINT SUMMARY REPORT                        ")
    print("=" * 64)

    # Print statistics
    print()
    if paths is not None:
        print("[STATS] Files Checked:")
        for path in paths:
            print(f"   - {path}")
    else:
        total_files, total_lines = count_python_files()
        print("[STATS] Project Statistics:")
        print(f"   - Python Files: {total_files}")
        print(f"   - Lines of Code: {total_lines:,}")
        print(f"   - Directories: {', '.join(FORMAT_DIRS)}")

    # Build results
    pass_count = 0
    fail_count = 0
    warn_count = 0

    print()
    print("[RESULTS] Quality Check Results:")
    print()
    print("+" + "-" * 32 + "+" + "-" * 12 + "+" + "-" * 11 + "+")
    print("| Check                          | Status     | Issues    |")
    print("+" + "-" * 32 + "+" + "-" * 12 + "+" + "-" * 11 + "+")

    for result in results:
        if result.passed:
            status = "[OK] PASS"
            issue_str = "-"
            pass_count += 1
        elif result.is_warning:
            status = "[!] WARN"
            issue_str = f"{result.issues} warns" if result.issues != 1 else "1 warning"
            warn_count += 1
        else:
            status = "[X] FAIL"
            issue_str = f"{result.issues} errors" if result.issues != 1 else "1 error"
            fail_count += 1

        print(f"| {result.name:<30} | {status:<10} | {issue_str:<9} |")

    print("+" + "-" * 32 + "+" + "-" * 12 + "+" + "-" * 11 + "+")

    # Print statistics
    total_checks = len(results)
    print()
    print("[SUMMARY] Statistics:")
    print(f"   - Total Checks Run: {total_checks}")
    print(
        f"   - Passed: {pass_count} ({round(pass_count/total_checks*100, 1) if total_checks else 0}%)"
    )
    print(
        f"   - Failed: {fail_count} ({round(fail_count/total_checks*100, 1) if total_checks else 0}%)"
    )
    print(
        f"   - Warnings: {warn_count} ({round(warn_count/total_checks*100, 1) if total_checks else 0}%)"
    )

    # Print final verdict
    print()
    print("=" * 60)
    if fail_count == 0:
        print("[SUCCESS] ALL QUALITY CHECKS PASSED!")
        if warn_count > 0:
            print(f"[WARNING] {warn_count} warning(s) found (non-blocking)")
        print("=" * 60)
        print()
        print("[OK] Your code meets quality standards!")
        print("[OK] Ready for PR submission")
        return 0
    else:
        print("[FAILED] QUALITY CHECKS FAILED")
        print("=" * 60)
        print()
        print("[ERROR] Issues Found:")
        print(f"   - {fail_count} critical error(s) - must fix before PR")
        if warn_count > 0:
            print(f"   - {warn_count} warning(s) - non-blocking")
        print()
        print("[TIP] Review the error messages above and fix the issues.")
        print("[TIP] Use --fix flag to auto-fix formatting issues:")
        print("   python util/lint.py --black --fix")
        print("   python util/lint.py --isort --fix")
        return 1


def print_fix_summary() -> None:
    """Print simplified summary for fix-only mode."""
    print("\n")
    print("=" * 64)
    print("                    FIX SUMMARY                                ")
    print("=" * 64)
    print()
    print("[OK] Code formatting fixes applied!")
    print()
    print("[TIP] Run 'python util/lint.py' to verify all checks pass.")
    print()


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Run code quality checks for GAIA project"
    )
    parser.add_argument("--black", action="store_true", help="Run Black formatter")
    parser.add_argument("--isort", action="store_true", help="Run isort")
    parser.add_argument("--pylint", action="store_true", help="Run Pylint")
    parser.add_argument("--flake8", action="store_true", help="Run Flake8")
    parser.add_argument("--mypy", action="store_true", help="Run MyPy")
    parser.add_argument("--bandit", action="store_true", help="Run Bandit")
    parser.add_argument(
        "--security",
        action="store_true",
        help="Check security suppressions are reviewed (.security-suppressions.json)",
    )
    parser.add_argument("--imports", action="store_true", help="Test imports")
    parser.add_argument(
        "--agents",
        action="store_true",
        help="Check agent conventions (inheritance, tests, docs)",
    )
    parser.add_argument(
        "--dependabot",
        action="store_true",
        help="Validate .github/dependabot.yml (no soft-disabled entries, npm groups present)",
    )
    parser.add_argument(
        "--workflow-triggers",
        action="store_true",
        help="Reject on.pull_request.branches filters, which silence stacked PRs",
    )
    parser.add_argument(
        "--workflow-ancestor-skip",
        action="store_true",
        help="Fail on job if: conditions vulnerable to GitHub Actions' ancestor-skip gotcha",
    )
    parser.add_argument(
        "--test-lanes",
        action="store_true",
        help="Reject test files that no CI lane runs (see util/test_lane_allowlist.yml)",
    )
    parser.add_argument(
        "--mocked-contracts",
        action="store_true",
        help="Reject mocked payload pins and integration tests that cannot fail",
    )
    parser.add_argument(
        "--ci-paths",
        action="store_true",
        help="Reject CI lanes whose path filter misses a file they depend on",
    )
    parser.add_argument(
        "--cpp-helpers",
        action="store_true",
        help="Check C++ code uses text_util.h helpers and the settings table",
    )
    parser.add_argument(
        "--tool-descriptions",
        action="store_true",
        help="Check flagship tool descriptions against the per-call token budget",
    )
    parser.add_argument(
        "--cpp-doc-tables",
        action="store_true",
        help="Check the C++ docs' env-var and header tables (util/gen_cpp_doc_tables.py)",
    )
    parser.add_argument(
        "--doc-versions",
        action="store_true",
        help="Check doc version consistency",
    )
    parser.add_argument(
        "--release-versions",
        action="store_true",
        help="Check every version field matches its source (util/release_versions.py)",
    )
    parser.add_argument("--all", action="store_true", help="Run all checks")
    parser.add_argument(
        "--fix", action="store_true", help="Auto-fix issues where possible"
    )
    parser.add_argument(
        "--files",
        nargs="+",
        metavar="FILE",
        help=(
            "Check only these Python files with black, isort, pylint, flake8 "
            "and mypy, each within the directories CI runs it on"
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help=(
            "Print one JSON report, with each finding as file, line, column, "
            "rule and message, instead of the text report"
        ),
    )
    args = parser.parse_args()

    paths: Optional[list[str]] = None
    if args.files:
        repo_wide = [
            flag
            for flag, on in (
                ("--bandit", args.bandit),
                ("--security", args.security),
                ("--imports", args.imports),
                ("--agents", args.agents),
                ("--dependabot", args.dependabot),
                ("--workflow-triggers", args.workflow_triggers),
                ("--workflow-ancestor-skip", args.workflow_ancestor_skip),
                ("--test-lanes", args.test_lanes),
                ("--mocked-contracts", args.mocked_contracts),
                ("--ci-paths", args.ci_paths),
                ("--tool-descriptions", args.tool_descriptions),
                ("--doc-versions", args.doc_versions),
                ("--release-versions", args.release_versions),
            )
            if on
        ]
        if repo_wide:
            parser.error(
                f"{', '.join(repo_wide)} checks the whole repo and cannot run "
                "with --files"
            )
        try:
            paths = [repo_relative(f) for f in args.files]
        except ValueError as e:
            parser.error(str(e))

    # Determine if we're in fix-only mode (--fix without specific checks)
    specific_checks = any(
        [
            args.black,
            args.isort,
            args.pylint,
            args.flake8,
            args.mypy,
            args.bandit,
            args.security,
            args.imports,
            args.agents,
            args.dependabot,
            args.workflow_triggers,
            args.workflow_ancestor_skip,
            args.test_lanes,
            args.mocked_contracts,
            args.ci_paths,
            args.cpp_helpers,
            args.tool_descriptions,
            args.cpp_doc_tables,
            args.doc_versions,
            args.release_versions,
            args.all,
        ]
    )
    fix_only = args.fix and not specific_checks

    # If no specific checks are requested and not fix-only, run all
    run_all = args.all or (not specific_checks and not fix_only)

    if args.json and fix_only:
        parser.error("--json reports checks; run --fix without it")

    if args.json:
        # The checks print as they go; keep stdout for the report alone.
        with contextlib.redirect_stdout(io.StringIO()):
            results = run_checks(args, run_all, paths)
        print(json.dumps(json_report(results), indent=2))
        sys.exit(0 if all(r.passed or r.is_warning for r in results) else 1)

    print("=" * 40)
    if fix_only:
        print("Fixing Code Formatting Issues")
    else:
        print("Running Code Quality Checks")
    print("=" * 40)

    if fix_only:
        # Only run Black and isort when --fix is used alone
        check_black(args.fix, paths)
        check_isort(args.fix, paths)
        print_fix_summary()
        sys.exit(0)

    results = run_checks(args, run_all, paths)
    exit_code = print_summary(results, paths)
    sys.exit(exit_code)


def json_report(results: list[CheckResult]) -> dict:
    """The ``--json`` report: every check that ran, with its findings.

    A failed check whose output holds no finding (the tool is missing, or it
    crashed) carries that output, so the failure still says why.
    """
    checks = []
    for r in results:
        check = {
            "name": r.name,
            "passed": r.passed,
            "blocking": not r.is_warning,
            "issues": r.issues,
            "diagnostics": [] if r.passed else parse_diagnostics(r.output),
        }
        if not r.passed and not check["diagnostics"]:
            check["output"] = r.output
        checks.append(check)
    return {
        "passed": all(r.passed or r.is_warning for r in results),
        "checks": checks,
    }


def run_checks(
    args: argparse.Namespace, run_all: bool, paths: Optional[list[str]]
) -> list[CheckResult]:
    """Run the requested checks; with *paths*, only the file-scoped ones."""
    results: list[Optional[CheckResult]] = []

    if args.black or run_all:
        results.append(check_black(args.fix, paths))

    if args.isort or run_all:
        results.append(check_isort(args.fix, paths))

    if args.pylint or run_all:
        results.append(check_pylint(paths))

    if args.flake8 or run_all:
        results.append(check_flake8(paths))

    if args.mypy or run_all:
        results.append(check_mypy(paths))
        results.append(check_mypy_ratchet(paths))

    if paths is not None:
        # The rest check the repo as a whole.
        return [r for r in results if r is not None]

    if args.imports or run_all:
        results.append(check_imports())

    if args.bandit or run_all:
        results.append(check_bandit())

    if args.security or run_all:
        results.append(check_security_suppressions())

    if args.agents or run_all:
        results.append(check_agents())

    if args.dependabot or run_all:
        results.append(check_dependabot())

    if args.workflow_triggers or run_all:
        results.append(check_workflow_triggers())

    if args.workflow_ancestor_skip or run_all:
        results.append(check_workflow_ancestor_skip())

    if args.test_lanes or run_all:
        results.append(check_test_lanes())

    if args.mocked_contracts or run_all:
        results.append(check_mocked_contracts())

    if args.ci_paths or run_all:
        results.append(check_ci_paths())

    if args.cpp_helpers or run_all:
        results.append(check_cpp_helpers())

    if args.tool_descriptions or run_all:
        results.append(check_tool_descriptions())

    if args.cpp_doc_tables or run_all:
        results.append(check_cpp_doc_tables())

    if args.doc_versions or run_all:
        results.append(check_doc_versions())

    if args.release_versions or run_all:
        results.append(check_release_versions())

    return [r for r in results if r is not None]


if __name__ == "__main__":
    main()
