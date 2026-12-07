# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What a test, lint, or build run actually reported, as a fact on its result.

The tool that runs a check knows, at the moment it returns, whether it was a
check and whether it passed: it has the argv, the exit code, and the runner's
full output. It used to throw that away into a text blob, and every consumer —
the verification footer, the answer seam — re-derived it with its own guess.

Now a tool that runs commands sets :data:`CHECK_RESULT_KEY` on every result it
returns for a call that actually ran: a :class:`CheckResult` when the call was
a check, ``None`` when it was not. Consumers read that. Only a result without
the key — a tool that predates it, a hub agent, an MCP server — is still
classified from its text, by the fallback in ``verification.py``.

Pure and dependency-free: tools, the agent loop, and hub agents all import it.
"""

from __future__ import annotations

import ast
import bisect
import hashlib
import re
import shlex
from dataclasses import asdict, dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from gaia.logger import get_logger

log = get_logger(__name__)

#: Result key a command-running tool sets on every call that ran:
#: ``CheckResult.to_dict()`` for a check, ``None`` for anything else.
CHECK_RESULT_KEY = "check_result"

#: What a check is evidence for. Only ``"test"`` backs a claim about tests.
CHECK_KINDS: FrozenSet[str] = frozenset({"test", "lint", "typecheck", "build"})

_TEXT_FIELDS = ("label", "target", "kind", "summary")


@dataclass(frozen=True)
class CheckResult:
    """One check run, as reported by the tool that ran it."""

    #: Runner name: ``"pytest"``, ``"unittest"``, ``"npm run test"``, ``"ruff"``.
    label: str
    #: What it ran against, so a narrow rerun is not mistaken for the suite.
    target: str
    #: One of :data:`CHECK_KINDS`.
    kind: str
    passed: bool
    #: The runner's own summary line, verbatim; empty when it printed none.
    summary: str

    def __post_init__(self) -> None:
        if self.kind not in CHECK_KINDS:
            raise ValueError(
                f"CheckResult kind must be one of {sorted(CHECK_KINDS)}, "
                f"got {self.kind!r} (label {self.label!r})"
            )

    def to_dict(self) -> Dict[str, Any]:
        """JSON-safe form, for the tool's result dict."""
        return asdict(self)

    @classmethod
    def from_result(cls, result: Any) -> Optional["CheckResult"]:
        """The check a tool result reports, or ``None`` when it reports none.

        ``None`` covers both a result that declared "not a check" and one that
        says nothing — :func:`declares_check` tells them apart. A result that
        carries the key but not a valid check is a producer bug, and raises:
        reading past it would put a made-up fact in the record.
        """
        if not declares_check(result) or result[CHECK_RESULT_KEY] is None:
            return None
        payload = result[CHECK_RESULT_KEY]
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("passed"), bool)
            or not all(isinstance(payload.get(f), str) for f in _TEXT_FIELDS)
        ):
            raise ValueError(
                f"Malformed {CHECK_RESULT_KEY!r} on a tool result: {payload!r}. "
                "Build it with CheckResult(...).to_dict() from "
                "gaia.agents.base.checks."
            )
        return cls(passed=payload["passed"], **{f: payload[f] for f in _TEXT_FIELDS})


def declares_check(result: Any) -> bool:
    """True when the tool itself said whether this call was a check."""
    return isinstance(result, dict) and CHECK_RESULT_KEY in result


def attach_check(
    result: Dict[str, Any], check: Optional[CheckResult]
) -> Dict[str, Any]:
    """*result* with its check declared — ``None`` means "ran, not a check"."""
    return {**result, CHECK_RESULT_KEY: check.to_dict() if check else None}


# ---------------------------------------------------------------------------
# Recognising a check runner
# ---------------------------------------------------------------------------

_CHECK_COMMAND_RE = re.compile(
    r"\b("
    r"pytest|py\.test|tox|nox"
    r"|python\s+-m\s+(?:pytest|unittest)"
    r"|npm\s+(?:run\s+)?(?:test|lint|build|typecheck)"
    r"|yarn\s+(?:test|lint|build)"
    r"|pnpm\s+(?:run\s+)?(?:test|lint|build)"
    r"|go\s+(?:test|vet|build)"
    r"|cargo\s+(?:test|clippy|check|build)"
    r"|dotnet\s+(?:test|build)"
    r"|mvn\s+(?:test|verify)"
    r"|make\s+(?:test|check|lint|build)"
    r"|ctest|jest|vitest|mocha"
    r"|ruff|flake8|pylint|mypy|pyright|eslint|tsc|shellcheck"
    r"|util[/\\]lint\.py"
    r")\b",
    re.IGNORECASE,
)

#: ``<tool> run`` launchers that run their first non-option word as the program.
_RUN_LAUNCHERS = frozenset({"uv", "poetry", "pipenv", "hatch", "pdm"})
#: Launchers that run their first non-option word as the program.
_BARE_LAUNCHERS = frozenset({"npx"})
#: Launcher options whose value is the next word (``uv run --with pytest x``).
_LAUNCHER_VALUE_FLAGS = frozenset(
    {
        "--with",
        "--with-editable",
        "--with-requirements",
        "--python",
        "-p",
        "--project",
        "--directory",
        "--env-file",
        "--extra",
        "--group",
        "--only-group",
        "--no-group",
        "--package",
        "--index",
        "--index-url",
        "--extra-index-url",
        "--default-index",
        "-i",
        "--find-links",
        "-f",
        "--config-file",
        "--cache-dir",
    }
)
#: Python long options whose value is the next word.
_PYTHON_LONG_VALUE_FLAGS = frozenset({"--check-hash-based-pycs"})
#: The ``py`` launcher's version selector: ``-3``, ``-3.12``, ``-3.12-32``.
_PY_VERSION_FLAG_RE = re.compile(r"-\d+(?:\.\d+)?(?:-\d+)?|-V:\S+")

_LABEL_ALIASES = {
    "python -m pytest": "pytest",
    "py.test": "pytest",
    "python -m unittest": "unittest",
}

# Kind by label word. A label naming none of these counts as a test: calling a
# lint a test only lets a claim through, calling a test a lint accuses an
# honest answer.
_KIND_WORDS: Tuple[Tuple[str, FrozenSet[str]], ...] = (
    (
        "lint",
        frozenset(
            {"lint", "lint.py", "vet", "clippy", "ruff", "flake8", "pylint"}
            | {"eslint", "shellcheck"}
        ),
    ),
    ("typecheck", frozenset({"typecheck", "mypy", "pyright", "tsc"})),
    ("build", frozenset({"build"})),
)

#: A pytest summary line: ``== 3 failed, 10 passed in 1.2s ==``, with or
#: without the rule, including pytest-subtests' ``19 subtests passed``.
_PYTEST_SUMMARY_RE = re.compile(
    r"(?m)^=*[ \t]*(?:\d+ (?:subtests? )?"
    r"(?:passed|failed|error|errors|skipped|deselected|xfailed|xpassed|warning|warnings)"
    r"(?:, )?)+ in \d+(?:\.\d+)?s(?: \(.*\))?[ \t]*=*[ \t]*$"
)
#: At least one test ran — a summary of only skips and warnings is not a run.
_PYTEST_RAN_RE = re.compile(
    r"\b[1-9]\d* (?:subtests? )?(?:passed|failed|error|errors|xfailed|xpassed)\b"
)
_UNITTEST_SUMMARY_RE = re.compile(
    r"(?m)^Ran [1-9]\d* tests? in \d+(?:\.\d+)?s\s*\n\s*"
    r"(?:OK(?: \(.*\))?|FAILED \(.*\))[ \t]*$"
)
#: jest: ``Tests:       1 failed, 9 passed, 10 total``.
_JEST_SUMMARY_RE = re.compile(
    r"(?m)^[ \t]*Tests:[ \t]+(?:\d+ (?:failed|passed|skipped|todo|total)(?:, )?)+[ \t]*$"
)
#: vitest: ``Tests  1 failed | 9 passed (10)``.
_VITEST_SUMMARY_RE = re.compile(
    r"(?m)^[ \t]*Tests[ \t]+(?:\d+ (?:failed|passed|skipped|todo)(?: \| )?)+"
    r" \(\d+\)[ \t]*$"
)
#: mocha: ``10 passing (52ms)``, then ``1 pending`` and ``2 failing`` lines.
_MOCHA_SUMMARY_RE = re.compile(
    r"(?m)^[ \t]*\d+ passing \(\d+(?:\.\d+)?m?s\)[ \t]*$"
    r"(?:\n[ \t]*\d+ pending[ \t]*$)?(?:\n[ \t]*[1-9]\d* failing[ \t]*$)?"
)
#: go test: one ``ok`` / ``FAIL`` line per package. The duration, ``(cached)``
#: or ``[...]`` trailer is required — without it ``print("ok done")`` reads as a
#: passing run.
_GO_SUMMARY_RE = re.compile(
    r"(?m)^(?:ok|FAIL)[ \t]+\S+"
    r"(?:[ \t]+(?:\(cached\)|\d+(?:\.\d+)?s)(?:[ \t]+\[[^\]\n]*\])?"
    r"|[ \t]+\[[^\]\n]*\])"
    r"(?:[ \t]+coverage:[^\n]*)?[ \t]*$"
)
_GO_RAN_RE = re.compile(r"^(?:ok|FAIL)\b(?![^\n]*\[no tests to run\])")
#: cargo test: one ``test result:`` line per target (unit, integration, doc).
_CARGO_SUMMARY_RE = re.compile(
    r"(?m)^test result: (?:ok|FAILED)\. \d+ passed; \d+ failed; \d+ ignored;"
    r" \d+ measured; \d+ filtered out(?:; finished in \d+(?:\.\d+)?s)?[ \t]*$"
)
_COUNTED_RUN_RE = re.compile(r"\b[1-9]\d* (?:passed|failed|passing|failing)\b")
#: A summary that counts a failure, in any runner's words.
_REPORTED_FAILURE_RE = re.compile(
    r"\b[1-9]\d* (?:subtests? )?(?:failed|error|errors|failing)\b"
    r"|\bFAILED \(|^FAIL\b|\btest result: FAILED\b"
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


@dataclass(frozen=True)
class _Runner:
    label: str
    summary: "re.Pattern[str]"
    ran: "re.Pattern[str]"
    #: The runner reports per package or target, so one failure fails the run.
    per_target: bool = False


_RUNNERS: Tuple[_Runner, ...] = (
    _Runner("pytest", _PYTEST_SUMMARY_RE, _PYTEST_RAN_RE),
    _Runner("unittest", _UNITTEST_SUMMARY_RE, re.compile(r"^Ran [1-9]")),
    _Runner("jest", _JEST_SUMMARY_RE, _COUNTED_RUN_RE),
    _Runner("vitest", _VITEST_SUMMARY_RE, _COUNTED_RUN_RE),
    _Runner("mocha", _MOCHA_SUMMARY_RE, _COUNTED_RUN_RE),
    _Runner("go test", _GO_SUMMARY_RE, _GO_RAN_RE, per_target=True),
    _Runner("cargo test", _CARGO_SUMMARY_RE, _COUNTED_RUN_RE, per_target=True),
)


def _label(match: "re.Match[str]") -> str:
    label = " ".join(match.group(0).split()).lower()
    return _LABEL_ALIASES.get(label, label)


def check_kind(label: str) -> str:
    """The :data:`CHECK_KINDS` entry for a check *label*."""
    words = set(re.split(r"[^a-z0-9.]+", (label or "").lower()))
    for kind, markers in _KIND_WORDS:
        if words & markers:
            return kind
    return "test"


def command_check_label(command: str) -> Optional[str]:
    """Runner label for a runner named ANYWHERE in *command*, else ``None``.

    The text-only guess, for results whose tool declared nothing: it also
    matches ``cat pytest.ini``. A producer that has the argv uses
    :func:`argv_check_label` instead.
    """
    match = _CHECK_COMMAND_RE.search(command or "")
    return _label(match) if match else None


def _program_name(word: str) -> str:
    """*word*'s lowercased basename, no Windows suffix; ``python`` for any Python."""
    program = re.split(r"[/\\]", word)[-1].lower()
    program = re.sub(r"\.(?:exe|cmd|bat)$", "", program)
    if program == "py" or re.fullmatch(r"python[\d.]*w?", program):
        return "python"
    return program


def _python_module_argv(options: Sequence[str]) -> Optional[List[str]]:
    """``[module, *args]`` when interpreter *options* end in ``-m module``, else None.

    Skips interpreter flags (``-u``, ``-X dev``, ``-W error``, the ``py``
    launcher's ``-3.12``). ``-c`` runs a code string and a bare word a script,
    so neither is a module.
    """
    i = 0
    while i < len(options):
        word = options[i]
        if not word.startswith("-") or word == "-":
            return None
        if word.startswith("--"):
            i += 2 if word in _PYTHON_LONG_VALUE_FLAGS else 1
            continue
        if _PY_VERSION_FLAG_RE.fullmatch(word):
            i += 1
            continue
        takes_next = False
        for j, letter in enumerate(word[1:]):
            if letter == "m":
                module = word[j + 2 :]
                rest = list(options[i + 1 :])
                if module:
                    return [module, *rest]
                return rest or None
            if letter == "c":
                return None
            if letter in "XW":
                takes_next = j == len(word) - 2
                break
        i += 2 if takes_next else 1
    return None


def _after_launcher(
    words: Sequence[str], start: int, program: str
) -> Optional[Tuple[int, bool]]:
    """Where the argv a launcher at *start* runs begins, or None if not a launcher.

    ``(index, True)`` when ``uv run -m`` makes ``words[index:]`` a Python
    module and its arguments. An index, not a copy, keeps a long chain linear.
    """
    if (
        start + 1 < len(words)
        and program in _RUN_LAUNCHERS
        and words[start + 1] == "run"
    ):
        i = start + 2
    elif program in _BARE_LAUNCHERS:
        i = start + 1
    else:
        return None
    while i < len(words) and words[i].startswith("-"):
        word = words[i]
        if word == "--":
            return i + 1, False
        if program == "uv" and word in ("-m", "--module"):
            return i + 1, True
        i += 2 if word in _LAUNCHER_VALUE_FLAGS else 1
    return i, False


def argv_check_label(argv: Sequence[str]) -> Optional[str]:
    """Runner label when *argv* launches a check runner, else ``None``.

    The program has to BE the runner: ``pytest -q``, ``.venv/bin/python -u -m
    pytest``, ``py -m pytest``, ``uv run --with pytest pytest``, ``npm.cmd
    test``. ``echo pytest`` and ``cat pytest.ini`` are not.
    """
    if not argv:
        return None
    start = 0
    program = _program_name(argv[start])
    # A loop, not recursion: ``uv run`` repeated 2000 times must not overflow.
    while (launched := _after_launcher(argv, start, program)) is not None:
        start, is_module = launched
        if is_module:
            words = ["python", "-m", *argv[start:]]
            break
        if start >= len(argv):
            return None
        program = _program_name(argv[start])
    else:
        words = [program, *argv[start + 1 :]]
    if words[0] == "python":
        module = _python_module_argv(words[1:])
        if module is not None:
            words = ["python", "-m", *module]
    match = _CHECK_COMMAND_RE.match(" ".join(words))
    return _label(match) if match else None


def runner_summary(output: str) -> Optional[Tuple[str, str]]:
    """``(label, summary_line)`` for the last test-runner summary in *output*.

    Knows pytest, unittest, jest, vitest, mocha, ``go test`` and ``cargo test``
    by the summary each writes itself. The summary printed last wins — a
    snippet may run the suite more than once — except for runners that report
    per package or target, where any failing line decides the run.
    """
    text = _ANSI_RE.sub("", output or "")
    found: Optional[Tuple[str, str]] = None
    found_at = -1
    for runner in _RUNNERS:
        matches = [
            m for m in runner.summary.finditer(text) if runner.ran.search(m.group(0))
        ]
        if not matches or matches[-1].end() <= found_at:
            continue
        decisive = matches[-1]
        if runner.per_target:
            failed = [m for m in matches if _REPORTED_FAILURE_RE.search(m.group(0))]
            decisive = failed[-1] if failed else decisive
        found_at = matches[-1].end()
        found = (runner.label, " ".join(decisive.group(0).split()).strip(" ="))
    return found


def summary_reports_failure(summary: str) -> bool:
    """True when a runner's summary line counts a failure or an error."""
    return bool(_REPORTED_FAILURE_RE.search(_ANSI_RE.sub("", summary or "")))


def _output(stdout: Any, stderr: Any) -> str:
    return "\n".join(s for s in (stdout, stderr) if isinstance(s, str))


# Trailing pieces that change how much output is shown or where it goes, never
# what ran: "| tail -40", "| head", "| tee log", "| Select-Object -Last 20",
# "2>&1", "> out.txt". A filter that drops lines by content (grep) is not one.
_OUTPUT_TRIM_RE = re.compile(
    r"(?:\s*\|\s*(?:tail|head|tee|more|less|out-string|out-host"
    r"|select-object\s+-(?:first|last))(?:\s+[^|;&<>]*)?"
    r"|\s+\d?>>?\s*(?:&\d|[^\s|;&<>]+))\s*$",
    re.IGNORECASE,
)


#: A word of shell text, quoted spans kept whole.
_SHELL_WORD_RE = re.compile(r"(?:\"[^\"]*\"|'[^']*'|\S)+")
_SHELL_OPERATOR_RE = re.compile(r"[|&;]+")
# pytest options that change how results are reported, never which tests run
# or whether they pass.
_PYTEST_REPORT_FLAGS: FrozenSet[str] = frozenset(
    {
        "--quiet",
        "--verbose",
        "--no-header",
        "--no-summary",
        "--showlocals",
        "--no-showlocals",
        "--full-trace",
        "--disable-warnings",
        "--disable-pytest-warnings",
    }
)
_PYTEST_REPORT_VALUE_FLAGS: FrozenSet[str] = frozenset(
    {
        "--tb",
        "--color",
        "--durations",
        "--durations-min",
        "--verbosity",
        "--show-capture",
        "--code-highlight",
    }
)
#: Short pytest flags that only change the report (``-q``, ``-v``, ``-l``).
_PYTEST_REPORT_LETTERS = "qvl"
#: Short pytest flags with no value that may share a cluster (``-xq``).
_PYTEST_BARE_LETTERS = "xs"
#: Options whose next word is a value, never a flag (``-k -v``).
_PYTEST_VALUE_FLAGS: FrozenSet[str] = frozenset(
    {"-k", "-m", "-o", "-c", "-n", "-W", "--deselect", "--ignore", "--rootdir"}
)


def _is_pytest_word(word: str) -> bool:
    return _program_name(word.strip("\"'")) in ("pytest", "py.test")


def _without_pytest_report_flags(command: str) -> str:
    """*command* minus the flags that only change how pytest reports results.

    Read between the word ``pytest`` and the next shell operator, so another
    program's ``-v`` stays. Flags that pick tests (``-k``, ``-m``, a path,
    ``-x``, ``--lf``) stay too: a narrower rerun is a different check.
    """
    words = _SHELL_WORD_RE.findall(command)
    if not any(_is_pytest_word(word) for word in words):
        return command
    kept: List[str] = []
    in_pytest = False
    i = 0
    while i < len(words):
        word = words[i]
        i += 1
        if not in_pytest:
            in_pytest = _is_pytest_word(word)
            kept.append(word)
            continue
        if _SHELL_OPERATOR_RE.fullmatch(word) or word.endswith(";") or word == "--":
            in_pytest = False
            kept.append(word)
            continue
        if word in _PYTEST_VALUE_FLAGS:
            kept.extend(words[i - 1 : i + 1])
            i += 1
            continue
        if word in ("-p", "-pno:cacheprovider"):
            if word == "-p" and i < len(words) and words[i] != "no:cacheprovider":
                kept.extend(words[i - 1 : i + 1])
            i += word == "-p"
            continue
        if word in _PYTEST_REPORT_FLAGS:
            continue
        name, has_value, _ = word.partition("=")
        if name in _PYTEST_REPORT_VALUE_FLAGS:
            i += not has_value
            continue
        if re.fullmatch(r"-[A-Za-z]+", word):
            letters = ""
            takes_next = False
            for j, letter in enumerate(word[1:], start=1):
                if letter in _PYTEST_REPORT_LETTERS:
                    continue
                if letter == "r":
                    i += j == len(word) - 1
                    break
                if letter not in _PYTEST_BARE_LETTERS:
                    letters += word[j:]
                    # "-xk -v": a value letter that ends the cluster owns the next word.
                    takes_next = j == len(word) - 1 and f"-{letter}" in (
                        _PYTEST_VALUE_FLAGS | {"-p"}
                    )
                    break
                letters += letter
            if letters:
                kept.append("-" + letters)
            if takes_next and i < len(words):
                kept.append(words[i])
                i += 1
            continue
        kept.append(word)
    return " ".join(kept)


def command_check_target(command: str) -> str:
    """What a shell check ran: *command* without output trimming or report flags."""
    command = " ".join(command.split())
    while True:
        trimmed = _OUTPUT_TRIM_RE.sub("", command)
        if trimmed == command or not trimmed:
            return _without_pytest_report_flags(command)
        command = trimmed


def check_from_command(
    command: str,
    segments: Sequence[Sequence[str]],
    return_code: Optional[int],
    stdout: Any = "",
    stderr: Any = "",
) -> Optional[CheckResult]:
    """The check a shell command ran, judged by its exit code AND its summary.

    *segments* are the argv of each pipeline stage; the first stage that
    launches a runner names the check. Both signals decide ``passed``, because
    ``pytest | tail`` exits with tail's status — a summary that counts a
    failure is a failure whatever the pipeline returned. ``return_code`` is
    ``None`` when the run never finished (timed out).

    When a later stage or step follows the runner, *return_code* is that
    command's, not the runner's: there the summary alone decides, and a
    non-zero exit with no summary (``pytest | tail`` with no ``tail``) shows
    nothing about the tests, so it is no check at all.
    """
    found_at = next(
        (
            (i, matched)
            for i, seg in enumerate(segments)
            if (matched := argv_check_label(seg))
        ),
        None,
    )
    if found_at is None:
        return None
    index, label = found_at
    found = runner_summary(_output(stdout, stderr))
    summary = found[1] if found else ""
    runner_exit = index == len(segments) - 1
    if return_code is None:
        exited_ok = False
    elif runner_exit or not found:
        if not runner_exit and return_code != 0:
            return None
        exited_ok = return_code == 0
    else:
        exited_ok = True
    return CheckResult(
        label=label,
        target=command_check_target(command),
        kind=check_kind(label),
        passed=exited_ok and not summary_reports_failure(summary),
        summary=summary,
    )


#: In-process runner entry points, by the dotted name they are imported under.
_RUNNER_CALLS: FrozenSet[str] = frozenset(
    {
        "pytest.main",
        "unittest.main",
        "unittest.TestProgram",
        "unittest.TextTestRunner",
        "unittest.runner.TextTestRunner",
        "unittest.main.TestProgram",
    }
)

#: Calls that start a program: how they name it, and the position of the
#: argument that does. ``argv`` is an argv list or a command string, ``shell`` a
#: command string, ``module`` a module run as ``python -m``, ``path`` a script,
#: ``varargs`` the argv itself. ``execv`` is the program then an argv list whose
#: first word is only its name; ``execl`` the same with the argv spread out.
_LAUNCH_CALLS: Dict[str, Tuple[str, int]] = {
    "subprocess.run": ("argv", 0),
    "subprocess.call": ("argv", 0),
    "subprocess.check_call": ("argv", 0),
    "subprocess.check_output": ("argv", 0),
    "subprocess.Popen": ("argv", 0),
    "subprocess.getoutput": ("shell", 0),
    "subprocess.getstatusoutput": ("shell", 0),
    "os.system": ("shell", 0),
    "os.popen": ("shell", 0),
    "asyncio.create_subprocess_shell": ("shell", 0),
    "asyncio.create_subprocess_exec": ("varargs", 0),
    "runpy.run_module": ("module", 0),
    "runpy.run_path": ("path", 0),
    **{f"os.exec{s}": ("execv", 0) for s in ("v", "ve", "vp", "vpe")},
    **{f"os.exec{s}": ("execl", 0) for s in ("l", "le", "lp", "lpe")},
    **{f"os.spawn{s}": ("execv", 1) for s in ("v", "ve", "vp", "vpe")},
    **{f"os.spawn{s}": ("execl", 1) for s in ("l", "le", "lp", "lpe")},
    "os.posix_spawn": ("execv", 0),
    "os.posix_spawnp": ("execv", 0),
}
#: Calls that return the module named by their first argument.
_IMPORT_CALLS = frozenset({"__import__", "importlib.import_module"})
#: Shells that run the word after ``-c`` as a command line.
_POSIX_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
#: How deep a shell may wrap another before the reader stops looking.
_MAX_SHELL_DEPTH = 4

#: A word that stands for the Python interpreter when it starts an argv.
_PYTHON_EXPRESSIONS = frozenset({"sys.executable"})
#: Shell text between these runs as a separate command.
_SHELL_COMMAND_BREAK_RE = re.compile(r"&&|\|\||[;|&\n]")
#: ``NAME=value`` in front of a shell command sets its environment.
_LEADING_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
#: A word whose value the code does not fix.
_UNKNOWN = "\0"
#: How deeply nested an expression the reader follows before leaving it open.
_MAX_EXPRESSION_DEPTH = 64
#: How many sub-expressions the reader reads for one launch call.
_MAX_READ_STEPS = 5000
#: How many it reads for a whole snippet; a remembered binding costs one.
_MAX_SCRIPT_READ_STEPS = 200_000
#: Longest quoted text tokenized (``shlex`` is slow); Windows caps a command at 32,767.
_MAX_QUOTED_COMMAND_CHARS = 32_768
#: Longest string or argv the reader builds by joining parts (``x = x + x``).
_MAX_BUILT_SIZE = 1_000_000
#: Characters (and argv words) a snippet may build and check through names, as
#: this floor plus a multiple of its own length, so detection stays linear.
_MIN_SCRIPT_CHECKED_SIZE = 65_536
_SCRIPT_CHECKED_SIZE_PER_CHAR = 1
#: Characters that make shell text need ``shlex`` rather than a whitespace split.
_SHELL_QUOTING_RE = re.compile(r"[\"'\\]")
#: What ``shlex`` splits unquoted text on.
_SHELL_WHITESPACE_RE = re.compile(r"[ \t\r\n]+")
#: How many ``__import__(...).x(...)`` calls deep a dotted name is followed.
_MAX_IMPORT_CHAIN = 8


def _dotted(node: ast.AST, aliases: Dict[str, str], depth: int = 0) -> Optional[str]:
    """``a.b.c`` for a Name/Attribute chain, with its import alias resolved."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Call):
        if depth >= _MAX_IMPORT_CHAIN:
            return None
        module = _imported_module(node, aliases, depth + 1)
        if module is None:
            return None
        parts.append(module)
        return ".".join(reversed(parts))
    if not isinstance(node, ast.Name):
        return None
    parts.append(aliases.get(node.id, node.id))
    return ".".join(reversed(parts))


def _imported_module(
    call: ast.Call, aliases: Dict[str, str], depth: int = 0
) -> Optional[str]:
    """The module ``__import__('x')`` / ``importlib.import_module('x')`` returns."""
    if _dotted(call.func, aliases, depth) not in _IMPORT_CALLS or not call.args:
        return None
    arg = call.args[0]
    if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
        return None
    if isinstance(call.func, ast.Name) and call.func.id == "__import__":
        return arg.value.split(".")[0]
    return arg.value


#: List methods that grow a list in place, read as ``x = x + ...``.
_GROW_METHODS = frozenset({"extend", "append"})


def _grown(node: ast.AST, name: str, added: ast.AST) -> ast.BinOp:
    """``name + added``, at *node*'s start so ``name`` reads the prior binding."""
    at = {"lineno": node.lineno, "col_offset": node.col_offset}
    at_end = {"end_lineno": node.lineno, "end_col_offset": node.col_offset}
    left = ast.Name(id=name, ctx=ast.Load(), **at, **at_end)
    return ast.BinOp(left=left, op=ast.Add(), right=added, **at, **at_end)


def _assignment(node: ast.AST) -> Optional[Tuple[ast.AST, str, ast.AST]]:
    """``(statement, name, value)`` when *node* binds one plain name, else None."""
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if node.value is not None and len(targets) == 1:
            if isinstance(targets[0], ast.Name):
                return node, targets[0].id, node.value
        return None
    if isinstance(node, ast.AugAssign):
        if isinstance(node.op, ast.Add) and isinstance(node.target, ast.Name):
            return node, node.target.id, _grown(node, node.target.id, node.value)
        return None
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        call = node.value
        func = call.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr in _GROW_METHODS
            and isinstance(func.value, ast.Name)
            and len(call.args) == 1
            and not call.keywords
        ):
            added = call.args[0]
            if func.attr == "append":
                added = ast.List(
                    elts=[added],
                    ctx=ast.Load(),
                    lineno=added.lineno,
                    col_offset=added.col_offset,
                    end_lineno=added.end_lineno,
                    end_col_offset=added.end_col_offset,
                )
            return node, func.value.id, _grown(node, func.value.id, added)
    return None


class _LaunchReader:
    """What a launch call in one parsed snippet would run.

    A name reads as its latest assignment that finished before the use, so
    ``args = ['pytest'] + args`` reads the right-hand ``args`` from the line
    above. ``x += y``, ``x.extend(y)`` and ``x.append(y)`` read as
    ``x = x + y`` (``[y]`` for append). A use with none before it (a function
    body reading a global set later) reads the name's last assignment, unless
    that one is already being read: a cycle stays unresolved instead of
    recursing.
    """

    def __init__(
        self,
        statements: Sequence[ast.stmt],
        aliases: Dict[str, str],
        source_size: int = 0,
    ):
        self.aliases = aliases
        self.values: List[ast.AST] = []
        #: name -> [(end position, index into values)], in source order.
        self.assigned: Dict[str, List[Tuple[Tuple[int, int], int]]] = {}
        self._reading: set = set()
        self.steps = 0
        self._script_steps = 0
        #: Reads cut short by a step budget: remembered only as too costly.
        self._cuts = 0
        #: (kind, binding index) -> fewest steps spent before a read of it was cut.
        self._too_costly: Dict[Tuple[str, int], int] = {}
        self._checked_size = 0
        self._spent = False
        self._max_checked_size = (
            _MIN_SCRIPT_CHECKED_SIZE + _SCRIPT_CHECKED_SIZE_PER_CHAR * source_size
        )
        #: Reads cut short by the depth limit: remembered for that depth on.
        self._depth_cuts = 0
        #: (kind, binding index) -> (value, shallowest depth it holds from).
        self._memo: Dict[Tuple[str, int], Tuple[Any, int]] = {}
        #: Verdicts per launch target: shell text, and argv by identity (the
        #: list is kept so its id stays unique), so a reused binding is judged once.
        self.checked_text: Dict[str, bool] = {}
        self.checked_argv: Dict[int, Tuple[List[str], bool]] = {}
        bindings = [b for n in statements if (b := _assignment(n)) is not None]
        for node, name, value in sorted(
            bindings, key=lambda b: (b[0].lineno, b[0].col_offset)
        ):
            end = (node.end_lineno or node.lineno, node.end_col_offset or 0)
            self.assigned.setdefault(name, []).append((end, len(self.values)))
            self.values.append(value)

    def _binding(self, node: ast.AST) -> Optional[int]:
        """Index of the assignment a Name *node* reads, or None."""
        if not isinstance(node, ast.Name):
            return None
        entries = self.assigned.get(node.id)
        if not entries:
            return None
        use = (node.lineno, node.col_offset)
        # Statements never overlap, so *entries* is sorted by end too.
        before = bisect.bisect_right(entries, (use, len(self.values)))
        index = entries[before - 1][1] if before else entries[-1][1]
        return None if index in self._reading else index

    def _exhausted(self, depth: int) -> bool:
        """True once a read is too deep or too costly (``x = x + x`` doubles)."""
        self.steps += 1
        self._script_steps += 1
        if depth > _MAX_EXPRESSION_DEPTH:
            self._depth_cuts += 1
            return True
        if self.steps > _MAX_READ_STEPS or self._script_steps > _MAX_SCRIPT_READ_STEPS:
            self._cuts += 1
            return True
        return False

    def afford(self, size: int) -> bool:
        """Charge *size* to the snippet's build-and-check budget; False once it is spent."""
        if self._checked_size + size > self._max_checked_size:
            # Bounded input guard, not a fallback: no real snippet builds this much.
            if not self._spent:
                self._spent = True
                log.debug("Launch text past %d chars not read", self._max_checked_size)
            return False
        self._checked_size += size
        return True

    def _follow(self, index: int, kind: str, read, depth: int, cut: Any):
        """*read* of binding *index*; each binding is read once per snippet.

        A read the per-launch step budget cut short is remembered as too
        costly, returning *cut*, for later reads that start no earlier.
        """
        key = (kind, index)
        known = self._memo.get(key)
        if known is not None and depth >= known[1]:
            return known[0]
        start = self.steps
        if start >= self._too_costly.get(key, start + 1):
            self._cuts += 1
            return cut
        cuts, depth_cuts = self._cuts, self._depth_cuts
        self._reading.add(index)
        try:
            value = read(self.values[index], depth + 1)
        finally:
            self._reading.discard(index)
        if self._cuts == cuts:
            self._memo[key] = (value, depth if self._depth_cuts != depth_cuts else 0)
        elif self._script_steps <= _MAX_SCRIPT_READ_STEPS:
            self._too_costly[key] = min(start, self._too_costly.get(key, start))
        return value

    def text(self, node: ast.AST, depth: int = 0) -> Optional[str]:
        """The string *node* evaluates to; ``_UNKNOWN`` marks parts left open."""
        return self._string(node, depth)[0]

    def word(self, node: ast.AST, depth: int = 0) -> str:
        """One argv word or string part; ``python`` for ``sys.executable``."""
        return self._string(node, depth)[1]

    def _string(self, node: ast.AST, depth: int) -> Tuple[Optional[str], str]:
        """``(text, word)`` for *node*, reading it once for both."""
        # A literal is a leaf, so it costs no read step: a long argv still reads.
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value, node.value
        if _is_python_expression(node, self.aliases):
            return None, "python"
        if self._exhausted(depth):
            return None, _UNKNOWN
        index = self._binding(node)
        if index is not None:
            return self._follow(index, "string", self._string, depth, (None, _UNKNOWN))
        if (
            isinstance(node, ast.Name)
            and _dotted(node, self.aliases) in _PYTHON_EXPRESSIONS
        ):
            return None, "python"
        text = self._composed(node, depth)
        return text, _UNKNOWN if text is None else text

    def _composed(self, node: ast.AST, depth: int) -> Optional[str]:
        """The text of an f-string, a string sum or ``shutil.which(...)``.

        None past :data:`_MAX_BUILT_SIZE`, so ``x = x + x`` stays small.
        """
        if isinstance(node, ast.JoinedStr):
            parts, size = [], 0
            for v in node.values:
                part = (
                    v.value
                    if isinstance(v, ast.Constant)
                    else self._string(v.value, depth + 1)[1]
                )
                size += len(part)
                if size > _MAX_BUILT_SIZE:
                    return None
                parts.append(part)
            return "".join(parts) if self.afford(size) else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            # ``sys.executable + ' -m pytest'``; a list sum is argv(), not text.
            left, left_word = self._string(node.left, depth + 1)
            right, right_word = self._string(node.right, depth + 1)
            if left is None and right is None:
                return None
            size = len(left_word) + len(right_word)
            if size > _MAX_BUILT_SIZE or not self.afford(size):
                return None
            return left_word + right_word
        if isinstance(node, ast.Call):
            name = _dotted(node.func, self.aliases)
            if name == "shutil.which" and node.args:
                return self._string(node.args[0], depth + 1)[0]
        return None

    def argv(self, node: ast.AST, depth: int = 0) -> Optional[List[str]]:
        """*node* as an argv list, or None when it is not one."""
        literal = _literal_argv(node, self.aliases)
        if literal is not None:
            return literal
        if self._exhausted(depth):
            return None
        index = self._binding(node)
        if index is not None:
            return self._follow(index, "argv", self.argv, depth, None)
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.word(item, depth + 1) for item in node.elts]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            # ``[sys.executable, '-m', 'pytest'] + sys.argv[1:]``: the head decides.
            head = self.argv(node.left, depth + 1)
            if head is None or len(head) >= _MAX_BUILT_SIZE:
                return head
            tail = self.argv(node.right, depth + 1)
            tail = tail if tail is not None else [_UNKNOWN]
            if not self.afford(len(head) + len(tail)):
                return None
            return (head + tail)[:_MAX_BUILT_SIZE]
        if not isinstance(node, ast.Call):
            return None
        if _dotted(node.func, self.aliases) == "shlex.split" and node.args:
            text = self.text(node.args[0], depth + 1)
            return None if text is None else _split_words(text)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "split"
            and not node.args
        ):
            text = self.text(node.func.value, depth + 1)
            return None if text is None else text.split()
        return None


def _is_python_expression(node: ast.AST, aliases: Dict[str, str]) -> bool:
    """True for ``sys.executable`` written out, which no assignment rebinds."""
    return (
        isinstance(node, ast.Attribute)
        and _dotted(node, aliases) in _PYTHON_EXPRESSIONS
    )


def _literal_argv(node: ast.AST, aliases: Dict[str, str]) -> Optional[List[str]]:
    """A list or tuple of string literals and ``sys.executable``, else None."""
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    words = []
    for item in node.elts:
        if isinstance(item, ast.Constant) and isinstance(item.value, str):
            words.append(item.value)
        elif _is_python_expression(item, aliases):
            words.append("python")
        else:
            return None
    return words


def _split_words(text: str) -> List[str]:
    if not _SHELL_QUOTING_RE.search(text):
        # Nothing quoted: the same words shlex gives, in linear time.
        return [word for word in _SHELL_WHITESPACE_RE.split(text) if word]
    if len(text) > _MAX_QUOTED_COMMAND_CHARS:
        # Bounded input guard, not a fallback: no real command line is this long.
        log.debug("Quoted command of %d chars not read for a test runner", len(text))
        return []
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _shell_command_in(words: Sequence[str]) -> Optional[str]:
    """The command line a shell *words* runs (``sh -c '...'``, ``cmd /c ...``)."""
    program = _program_name(words[0])
    if program in _POSIX_SHELLS:
        skip_next = False
        for i, word in enumerate(words[1:], 1):
            if skip_next:
                skip_next = False
                continue
            if word in ("-o", "+o"):
                skip_next = True
                continue
            if not word.startswith(("-", "+")) or word.startswith("--"):
                return None
            if word.startswith("-") and "c" in word[1:]:
                return words[i + 1] if i + 1 < len(words) else None
        return None
    switches = {
        "cmd": ("/c", "/k"),
        "powershell": ("-c", "-command", "/c", "/command"),
        "pwsh": ("-c", "-command", "/c", "/command"),
    }.get(program)
    if switches is None:
        return None
    for i, word in enumerate(words[1:], 1):
        if word.lower() in switches:
            return " ".join(words[i + 1 :]) or None
    return None


def _argv_runs_check(argv: Sequence[str], depth: int = 0) -> bool:
    """True when *argv* starts a check runner, directly or through a shell.

    An unknown program followed by interpreter flags and ``-m`` is an
    interpreter path the code computed, such as ``os.path.join(venv, 'python')``.
    """
    words = list(argv)
    if not words:
        return False
    if words[0] == _UNKNOWN and _python_module_argv(words[1:]) is not None:
        words[0] = "python"
    if argv_check_label(words) is not None:
        return True
    command = _shell_command_in(words)
    return (
        command is not None
        and depth < _MAX_SHELL_DEPTH
        and _shell_runs_check(command, depth + 1)
    )


def _shell_runs_check(text: str, depth: int = 0) -> bool:
    """True when one command in shell *text* is a check runner."""
    if len(text) > _MAX_QUOTED_COMMAND_CHARS and _SHELL_QUOTING_RE.search(text):
        # Bounded input guard, not a fallback: no real command line is this long.
        log.debug("Quoted shell text of %d chars not read for a test runner", len(text))
        return False
    for command in _SHELL_COMMAND_BREAK_RE.split(text):
        words = _split_words(command)
        start = 0
        while start < len(words) and _LEADING_ENV_RE.match(words[start]):
            start += 1
        if start < len(words) and _argv_runs_check(words[start:], depth):
            return True
    return False


def _launch_runs_check(
    call: ast.Call, how: str, position: int, reader: _LaunchReader
) -> bool:
    """True when *call*, a launch of kind *how*, starts a check runner.

    What a launch reads through names is charged to :meth:`_LaunchReader.afford`,
    so many launches of long built text stay linear; literals are always checked.
    """
    args = call.args[position:]
    if how in ("varargs", "execv", "execl"):
        if not args:
            return False
        if how == "varargs":
            words = [reader.word(a) for a in args]
        elif how == "execl":
            words = [reader.word(args[0]), *(reader.word(a) for a in args[2:])]
        else:
            argv = reader.argv(args[1]) if len(args) > 1 else None
            words = [reader.word(args[0]), *(argv[1:] if argv else [])]
        literal = all(_is_literal(a, reader.aliases) for a in args)
        return _affordable(reader, words, literal) and _argv_runs_check(words)
    target = args[0] if args else None
    if target is None:
        target = next((k.value for k in call.keywords if k.arg == "args"), None)
    if target is None:
        return False
    literal = _is_literal(target, reader.aliases)
    if how in ("module", "path"):
        text = reader.text(target)
        if text is None or not _affordable(reader, [text], literal):
            return False
        return _argv_runs_check(["python", "-m", text] if how == "module" else [text])
    if how == "argv":
        argv = reader.argv(target)
        if argv is not None:
            known = reader.checked_argv.get(id(argv))
            if known is None:
                verdict = _affordable(reader, argv, literal) and _argv_runs_check(argv)
                known = reader.checked_argv[id(argv)] = (argv, verdict)
            return known[1]
    text = reader.text(target)
    if text is None:
        return False
    if text not in reader.checked_text:
        if not _affordable(reader, [text], literal):
            return False
        reader.checked_text[text] = _shell_runs_check(text)
    return reader.checked_text[text]


def _is_literal(node: ast.AST, aliases: Dict[str, str]) -> bool:
    """True for a string literal or a list of them: its size is the source's own."""
    if isinstance(node, ast.Constant):
        return True
    return (
        _is_python_expression(node, aliases) or _literal_argv(node, aliases) is not None
    )


def _affordable(reader: _LaunchReader, words: Sequence[str], literal: bool) -> bool:
    """True when *words* may be checked; a literal always may."""
    return literal or reader.afford(len(words) + sum(len(w) for w in words))


def invokes_test_runner(source: str) -> bool:
    """True when Python *source* runs a test runner, not just prints its output.

    A runner's summary line in the output is only evidence when the code
    could have produced it: it calls ``pytest.main`` / ``unittest.main`` /
    a ``TextTestRunner`` (also through ``__import__``), or launches a process
    (``subprocess``, ``os.system``, ``os.exec*``, ``runpy``) whose program is
    itself the runner (:func:`argv_check_label`), directly or through
    ``sh -c`` / ``cmd /c``. ``subprocess.run(['cat', 'pytest.log'])`` launches
    ``cat``, so it is not. Printing a saved log does neither. Unparseable
    source never ran, so it is not a runner.

    Not detected, so a claim built on them is challenged: a command kept in a
    container (``cfg['cmd']``) or changed through another name.

    Never raises: the run it inspects already happened, so a detector bug
    reads as "no runner" (logged as a warning) instead of failing the tool.
    """
    try:
        return _detect_test_runner(source)
    except Exception:
        log.warning(
            "invokes_test_runner: detector failed; run not counted as a test run",
            exc_info=True,
        )
        return False


def _nodes(tree: ast.AST) -> List[ast.AST]:
    """Every node under *tree*, in :func:`ast.walk` order, about twice as fast."""
    nodes = [tree]
    for node in nodes:
        for field in node._fields:
            value = getattr(node, field, None)
            if isinstance(value, ast.AST):
                nodes.append(value)
            elif isinstance(value, list):
                nodes.extend(item for item in value if isinstance(item, ast.AST))
    return nodes


def _detect_test_runner(source: str) -> bool:
    """:func:`invokes_test_runner` without its guard, so tests see a crash."""
    try:
        tree = ast.parse(source or "")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        # Too deeply nested for the parser: it could not have run either.
        return False
    # One walk, split once: a large snippet makes every pass over it cost.
    nodes = _nodes(tree)
    statements = [n for n in nodes if isinstance(n, ast.stmt)]
    calls = [n for n in nodes if isinstance(n, ast.Call)]
    aliases: Dict[str, str] = {}
    for node in statements:
        if isinstance(node, ast.Import):
            for name in node.names:
                aliases[name.asname or name.name.split(".")[0]] = (
                    name.name if name.asname else name.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            for name in node.names:
                aliases[name.asname or name.name] = f"{node.module}.{name.name}"
    for node in statements:
        # ``pt = __import__('pytest')`` binds a module like an import does.
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call)
        ):
            module = _imported_module(node.value, aliases)
            if module is not None:
                aliases[node.targets[0].id] = module
    reader = _LaunchReader(statements, aliases, len(source or ""))
    for node in calls:
        name = _dotted(node.func, aliases)
        if name in _RUNNER_CALLS:
            return True
        launch = _LAUNCH_CALLS.get(name or "")
        reader.steps = 0
        if launch is not None and _launch_runs_check(node, *launch, reader):
            return True
    return False


def check_from_python_run(
    target: str,
    return_code: int,
    stdout: Any = "",
    stderr: Any = "",
    *,
    source: str,
) -> Optional[CheckResult]:
    """The test run a Python file or snippet performed, read from its output.

    Python can run anything, so it is a check only when *source* — the code
    that ran — invokes a runner (:func:`invokes_test_runner`) and the output
    carries that runner's own summary line. *target* identifies what ran —
    the file and its arguments, or :func:`snippet_target` — so reruns of the
    same code group together.
    """
    # The summary is a cheap scan; parsing a large source is not.
    found = runner_summary(_output(stdout, stderr))
    if found is None or not invokes_test_runner(source):
        return None
    label, summary = found
    return CheckResult(
        label=label,
        target=target,
        kind="test",
        passed=return_code == 0 and not summary_reports_failure(summary),
        summary=summary,
    )


def snippet_target(code: str) -> str:
    """A short stable target for an inline snippet, without echoing its source."""
    normalized = " ".join((code or "").split()).encode("utf-8")
    return f"snippet:{hashlib.sha256(normalized).hexdigest()[:12]}"
