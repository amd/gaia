# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Plain-English note on an answer whose work is not confirmed (#3376, #4484).

The agent loop used to report "done" in the same confident language whether it
ran the test suite or ran nothing at all. An answer now ends with one line when
a check failed, never ran, or a change went untested — derived from the turn's
own tool-execution log, so it costs no extra model call. When everything
checked out, or nothing needed checking, the answer carries nothing; tooling
reads :func:`verification_summary` instead.

The line rides in the answer, which the surfaces persist and re-send as
conversation history, so it is HARD-CAPPED at ``VERIFICATION_SCOPE_MAX_CHARS``.
:func:`strip_verification_scope` removes it again for consumers that need the
answer text alone.

What a check reported comes from the tool that ran it — a
:class:`~gaia.agents.base.checks.CheckResult` on its result. Reading the tool's
text output is the fallback, kept for results that carry none (hub agents,
MCP tools, anything written before the field existed).

The same log answers a second question: does what the answer claims about
tests (:mod:`gaia.agents.base.claims`) match what ran?
:func:`unsupported_test_claim` compares the two so the loop can ask for one
correction.

Pure and dependency-free on purpose: the agent loop, the Agent-UI SSE handler,
and hub agents all consume it.
"""

from __future__ import annotations

import json
import re
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from gaia.agents.base.checks import (
    CheckResult,
    check_kind,
    command_check_label,
    command_check_target,
    declares_check,
    invokes_test_runner,
    runner_summary,
)
from gaia.agents.base.checks import summary_reports_failure as summary_counts_failure
from gaia.agents.base.claims import (
    claims_success,
    passing_test_claim,
    reports_test_failure,
)
from gaia.agents.base.tools import bare_tool_name

#: How the note opens. Fixed, so a model's echo of it can be found and removed.
VERIFICATION_NOTE_OPENER = "I haven't confirmed this works"
#: The label older answers carried; still stripped from saved history.
VERIFICATION_SCOPE_PREFIX = "Verification: "
VERIFICATION_SCOPE_MAX_CHARS = 200

# Tools that ARE a check by name, whatever their arguments.
_CHECK_TOOLS: FrozenSet[str] = frozenset(
    {
        "build",
        "lint",
        "run_lint",
        "run_test_suite",
        "run_tests",
        "typecheck",
    }
)

# Argument keys that carry a shell command, in priority order.
_COMMAND_KEYS: Tuple[str, ...] = ("command", "cmd", "script")

#: Result key a tool sets to ``False`` to declare it refused the call before
#: running it. Set at the refusal itself — see ``NOT_EXECUTED`` below.
EXECUTED_KEY = "executed"

#: Spread into a tool's pre-execution refusal: ``{**NOT_EXECUTED, "status": …}``.
NOT_EXECUTED: Dict[str, Any] = {EXECUTED_KEY: False}

#: What a tool returns instead of starting a run the turn's time limit has no
#: room for.
OUT_OF_TIME: Dict[str, Any] = {
    **NOT_EXECUTED,
    "status": "error",
    "error": (
        "Nothing ran: this turn's time limit is nearly up. Write the result "
        "you have now instead of starting another run."
    ),
    "has_errors": True,
    "out_of_time": True,
}

#: Replaces "raise the timeout" advice on a run the time limit cut short.
TIME_LIMIT_CUT_RUN = (
    "The turn's time limit cut this run short, so a longer timeout is not "
    "available. Write the result you have now."
)

#: Replaces "raise the timeout" advice when the turn has no room for a longer one.
TIME_LIMIT_NO_LONGER_RUN = (
    "The turn's time limit leaves no room for a longer timeout. Make the "
    "script do less per run, or write the result you have now."
)


def time_capped(host: Any, seconds: int) -> int:
    """*seconds* cut to the time *host*'s turn has left; 0 means start nothing.

    A host that is not an Agent has no turn and no time limit.
    """
    cap = getattr(host, "time_capped_run_seconds", None)
    return cap(seconds) if callable(cap) else seconds


def cut_by_time_limit(host: Any) -> bool:
    """True when a run that just timed out was stopped by the turn's time limit."""
    return time_capped(host, 1) == 0


#: On a result that looked on disk and found the path missing: nothing ran,
#: but the absence was checked, which is what a "doesn't exist" claim needs.
CHECKED_ABSENT_KEY = "checked_absent"

#: A declined confirmation never reaches the tool body, so there is nothing
#: there to declare it. The loop's own denial shape says it for them.
_DENIED_STATUS = "denied"

#: Leading blockquote markers, headings, list bullets and emphasis runs, so a
#: model's ``> **Verification:** …`` or ``## Verification: …`` is recognised as
#: the same line.
#:
#: The TUI's strip (tui/internal/ui/chat/verification.go, verificationScopeRE)
#: handles only the legacy "Verification: unverified" line from saved sessions.
_SCOPE_MARKUP_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*(?:\#{1,6}[ \t]+)?(?:(?:[-*+]|\d{1,3}[.)])[ \t]+)?[*_~`]*[ \t]*"
)

#: An opening or closing code fence — three or more backticks or tildes,
#: indented or not. Lines between a matching pair are never touched.
_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")

#: A line is a scope statement only when it carries the WHOLE generated shape.
#: The legacy form needs the prefix, a state and a dash: matching the bare prefix
#: deleted a user's own "Verification: run pytest before tagging" out of a
#: checklist the model wrote. The current form needs the em dash and one of the
#: generated reasons, so the model's own "I haven't confirmed this works - it
#: needs your GPU" caveat survives.
_SCOPE_BODY_RE = re.compile(
    re.escape(VERIFICATION_SCOPE_PREFIX.strip())
    + r"\s*[*_~`]*\s*(?:un|partially )?verified\s*[*_~`]*\s*[—–-]"
    + r"|I\s+haven['’]t\s+confirmed\s+this\s+works\s*—.*(?:"
    + r"didn['’]t\s+pass|didn['’]t\.|blocked\s+before"
    + r"|didn['’]t\s+run\s+(?:the\s+tests|anything)"
    # The grounding reasons (gaia.agents.base.grounding).
    + r"|\bthis\s+turn\b"
    # A note cut at VERIFICATION_SCOPE_MAX_CHARS loses its ending.
    + r"|…[\s*_~`]*$)"
)

#: Cheap pre-check before the line-by-line scan.
_SCOPE_HINT_RE = re.compile(
    re.escape(VERIFICATION_SCOPE_PREFIX.strip())
    + r"|haven['’]t\s+confirmed\s+this\s+works"
)


def _is_scope_line(line: str) -> bool:
    """True when *line* is a generated verification statement, Markdown and all."""
    return bool(_SCOPE_BODY_RE.match(_SCOPE_MARKUP_RE.sub("", line)))


def summary_reports_failure(tool_name: str, result: Any) -> bool:
    """True when a Python run's own test summary says something failed.

    A snippet that runs pytest and prints the result exits 0 whatever the
    runner reported, so its exit code cannot decide pass or fail. Any runner
    :func:`~gaia.agents.base.checks.runner_summary` knows counts.
    """
    if (tool_name or "").strip() not in ("execute_python_file", "run_python"):
        return False
    if not isinstance(result, dict):
        return False
    output = "\n".join(
        value
        for key in ("stdout", "stderr")
        if isinstance((value := result.get(key)), str)
    )
    found = runner_summary(output)
    return found is not None and summary_counts_failure(found[1])


def verification_check_label(
    tool_name: str, tool_args: Any, result: Any = None
) -> Optional[str]:
    """Short label when this call is a verification check, else ``None``.

    ``pytest tests/unit -q`` → ``"pytest"``; ``read_file`` → ``None``. What
    the tool declared wins; everything below it is the fallback for results
    that declare nothing.
    """
    if declares_check(result):
        reported = CheckResult.from_result(result)
        return reported.label if reported else None
    name = (tool_name or "").strip()
    if name in ("execute_python_file", "run_python") and isinstance(result, dict):
        return_code = result.get("return_code")
        # Only run_python's arguments carry the code; a file's source isn't here.
        code = tool_args.get("code") if isinstance(tool_args, dict) else None
        if (
            not check_was_executed(result)
            or not isinstance(return_code, int)
            or isinstance(return_code, bool)
            or not isinstance(code, str)
        ):
            return None
        output = "\n".join(
            value
            for key in ("stdout", "stderr")
            if isinstance((value := result.get(key)), str)
        )
        # The summary is a cheap scan; parsing a large snippet is not.
        found = runner_summary(output)
        if found is None or not invokes_test_runner(code):
            return None
        return found[0]
    if name in _CHECK_TOOLS:
        return name
    if not isinstance(tool_args, dict):
        return None
    for key in _COMMAND_KEYS:
        command = tool_args.get(key)
        if isinstance(command, str) and command.strip():
            return command_check_label(command)
    return None


def verification_check_target(tool_name: str, tool_args: Any) -> str:
    """What a check ran against, so only reruns of the same command group.

    ``pytest tests/`` and ``pytest tests/test_cart.py`` share the label
    ``"pytest"`` but are different checks: the narrow one passing says nothing
    about the suite that failed.
    """
    if isinstance(tool_args, dict):
        for key in _COMMAND_KEYS:
            command = tool_args.get(key)
            if isinstance(command, str) and command.strip():
                return command_check_target(command)
        return f"{tool_name} {json.dumps(tool_args, sort_keys=True, default=str)}"
    return f"{tool_name} {tool_args!r}"


def check_was_executed(result: Any) -> bool:
    """False only when *result* says the call was stopped before it ran (#3677).

    A command the allowlist refused and a command that ran and failed are both
    ``{"status": "error"}``, so the footer called a rejected ``pytest`` a test
    that "ran and did not pass" — and a *declined* one, which is
    ``{"status": "denied"}``, a test that passed.

    The refusal has to say so: a tool that stops a call before running it
    spreads :data:`NOT_EXECUTED` into what it returns. Guessing from the shape
    of the result instead gets it wrong in the more damaging direction — a real
    failing test whose tool returned a bare error dict would be reported as
    never having run, which is the same false claim with the sign flipped.
    """
    if not isinstance(result, dict):
        return True
    declared = result.get(EXECUTED_KEY)
    if declared is not None:
        return bool(declared)
    return str(result.get("status", "")).lower() != _DENIED_STATUS


def _names(executions: List[Dict[str, Any]], limit: int = 3) -> str:
    """Deduped, order-preserving, count-capped label list."""
    labels: List[str] = []
    for execution in executions:
        label = execution.get("check_label")
        if label and label not in labels:
            labels.append(label)
    if not labels:
        return "a check"
    shown = ", ".join(labels[:limit])
    extra = len(labels) - limit
    return f"{shown} +{extra} more" if extra > 0 else shown


def _mixed(passed: List[Dict[str, Any]], failed: List[Dict[str, Any]]) -> str:
    """What passed and what did not, naming no check on both sides.

    Two runs of one runner on different commands share a label, so listing them
    by label read "pytest passed, pytest did not" — a line that contradicts
    itself. A label on both sides is counted instead.
    """
    split = {e["check_label"] for e in passed} & {e["check_label"] for e in failed}
    parts = []
    only_passed = [e for e in passed if e["check_label"] not in split]
    if only_passed:
        parts.append(f"{_names(only_passed)} passed")
    for label in dict.fromkeys(e["check_label"] for e in (*passed, *failed)):
        if label in split:
            bad = sum(1 for e in failed if e["check_label"] == label)
            total = bad + sum(1 for e in passed if e["check_label"] == label)
            parts.append(f"{bad} of {total} {label} runs didn't pass")
    only_failed = [e for e in failed if e["check_label"] not in split]
    if only_failed:
        parts.append(f"{_names(only_failed)} didn't")
    return ", ".join(parts)


def verification_summary(
    executions: List[Dict[str, Any]],
    unchecked_change: Optional[str] = None,
    ungrounded: Sequence[str] = (),
) -> Dict[str, Any]:
    """What this turn's checks showed, as data for tooling.

    ``state`` is ``verified`` (checks ran, every one passed, nothing changed
    after them), ``partially verified`` (checks ran, not all passed or some
    never ran) or ``unverified`` (no check ran). ``passed``, ``failed`` and
    ``not_run`` name the checks; ``unchecked_change`` is the last project change
    no check ran after, when the caller knows it; ``ungrounded`` lists the
    answer's claims the tool record does not back.

    A check that ran more than once counts once, by its most recent run: a
    test that failed and then passed after a fix is verified, and one that
    passed and then failed after an edit is not (#3989). A check is one
    runner on one command, so a narrower rerun that passes does not hide a
    wider run that failed.

    A check the agent *requested* and never got to run — refused by the shell
    allowlist, declined by the user — is named as not having run, and never
    counted as one that did (#3677).

    Each execution is ``{"tool": str, "check_label": str | None,
    "check_target": str | None, "failed": bool, "ran": bool}`` — see
    ``Agent._note_verification_signal``. ``ran`` defaults to True for a record
    written before the field existed; a record without ``check_target`` groups
    by its label alone.
    """
    ran, passed, failed, blocked = _partition(executions)
    if not passed and not failed:
        state = "unverified"
    elif failed or blocked or unchecked_change or ungrounded:
        state = "partially verified"
    else:
        state = "verified"
    return {
        "state": state,
        "tool_calls": len(ran),
        "passed": _labels(passed),
        "failed": _labels(failed),
        "not_run": _labels(blocked),
        "unchecked_change": unchecked_change,
        "ungrounded": list(ungrounded),
    }


def _partition(executions: List[Dict[str, Any]]) -> Tuple[List, List, List, List]:
    """``(ran, passed, failed, blocked)``; each check judged by its latest run."""
    executions = list(executions or [])
    ran = [e for e in executions if e.get("ran", True)]
    checks = [e for e in ran if e.get("check_label")]
    # A refusal the agent recovered from is not an unrun check. Retrying a
    # refused command in an allowed form is the ordinary path.
    reached = {e.get("check_label") for e in checks}
    blocked = [
        e
        for e in executions
        if e.get("check_label")
        and not e.get("ran", True)
        and e["check_label"] not in reached
    ]
    latest = {(e["check_label"], e.get("check_target")): e for e in checks}
    passed = [e for e in latest.values() if not e.get("failed")]
    failed = [e for e in latest.values() if e.get("failed")]
    return ran, passed, failed, blocked


def _labels(executions: List[Dict[str, Any]]) -> List[str]:
    return list(dict.fromkeys(e["check_label"] for e in executions))


#: What makes a failure sentence one about tests: "the tool kept failing" is not.
_ABOUT_TESTS = re.compile(
    r"\b(?:(?:sub)?tests?|suite|specs?)\b"
    r"|\b\d+\s+(?:fail(?:s|ed|ing|ures?)?|pass(?:es|ed|ing)?|errors?)\b",
    re.IGNORECASE,
)


#: A failure denied or put in the past: "not a single test failed", "failed before my fix".
_DENIED_FAILURE = re.compile(
    r"\b(?:not|no|never|none|nothing|zero|\w+n['’]t)\s+(?:\w+\s+){0,4}?fail"
    r"|\b(?:before|previously|earlier|anymore|any\s+more|no\s+longer|used\s+to)\b",
    re.IGNORECASE,
)
#: A pass said apart from any failure: "now they pass", "the suite is green".
_PASS_WORDS = re.compile(
    r"\b(?:pass(?:es|ed|ing)?|green|fixed|clean|succeed(?:s|ed)?)\b", re.IGNORECASE
)


def _answer_reports(failed: List[Dict[str, Any]], answer: str) -> bool:
    """Whether *answer* already tells the user these *failed* checks failed.

    Only test runs, which is all the answer's wording can be matched to, and
    only an answer that claims no success beside the failure: no success claim,
    no pass said in a clause of its own, no failure denied or put in the past.
    """
    if not all(
        (e.get("check_kind") or check_kind(e["check_label"])) == "test" for e in failed
    ):
        return False
    labels = {e["check_label"].lower() for e in failed}
    clauses = [c for c in re.split(r"(?<=[.!?])\s+|\n+|;", answer or "") if c.strip()]
    reporting = [c for c in clauses if reports_test_failure(c)]
    if any(_DENIED_FAILURE.search(c) for c in reporting):
        return False
    # "52 passed; 3 failed" is a count, not a claim; "now they pass" is.
    if any(
        _PASS_WORDS.search(re.sub(r"\b\d+\s+pass\w*", " ", c))
        for c in clauses
        if c not in reporting
    ):
        return False
    said = any(
        _ABOUT_TESTS.search(c) or any(label in c.lower() for label in labels)
        for c in reporting
    )
    return said and not claims_success(answer)


def build_verification_scope(
    executions: List[Dict[str, Any]],
    unchecked_change: Optional[str] = None,
    has_tests: bool = True,
    ungrounded: Sequence[str] = (),
    answer: str = "",
) -> str:
    """A plain-English note when the turn's work is NOT confirmed, else ``""``.

    Silent when every check passed, and when nothing that needed checking
    happened — a conversational turn, a lookup, a read. It speaks up when a
    check failed, when a check was refused before it could run, and when
    *unchecked_change* names a change nothing checked afterwards — no test run
    when *has_tests*, no check at all otherwise — and for each *ungrounded*
    reason, a gap between the answer and the tool record that survived its
    correction (:func:`gaia.agents.base.grounding.unverified_reasons`). Bounded by
    ``VERIFICATION_SCOPE_MAX_CHARS`` because it rides in the answer.

    Failed test runs go unmentioned when *answer* reports them itself: the
    note is there to stop a false success, and that answer makes none.
    """
    _ran, passed, failed, blocked = _partition(executions)
    reasons: List[str] = []
    reported = bool(failed) and _answer_reports(failed, answer)
    if failed and passed and not reported:
        reasons.append(_mixed(passed, failed))
    elif failed and not reported:
        reasons.append(f"{_names(failed)} didn't pass")
    elif blocked and passed and not failed:
        reasons.append(f"{_names(passed)} passed")
    if blocked:
        one = len(_labels(blocked)) == 1
        reasons.append(
            f"{_names(blocked)} {'was' if one else 'were'} blocked before "
            f"{'it' if one else 'they'} could run"
        )
    if unchecked_change:
        what = "the tests afterwards" if has_tests else "anything to check it"
        reasons.append(f"I changed `{unchecked_change}` and didn't run {what}")
    reasons.extend(ungrounded)
    if not reasons:
        return ""
    if len(reasons) == 1:
        body = reasons[0]
    else:
        body = ", ".join(reasons[:-1]) + ", and " + reasons[-1]
    return _clip(f"{VERIFICATION_NOTE_OPENER} — {body}.")


def _clip(statement: str) -> str:
    """*statement* within ``VERIFICATION_SCOPE_MAX_CHARS``, cut between values.

    A cut mid-value printed a figure the turn never wrote ("-32025.6 (publis…").
    """
    if len(statement) <= VERIFICATION_SCOPE_MAX_CHARS:
        return statement
    cut = statement[: VERIFICATION_SCOPE_MAX_CHARS - 1]
    for separator in (", ", " "):
        at = cut.rfind(separator)
        if at >= VERIFICATION_SCOPE_MAX_CHARS // 2:
            return cut[:at].rstrip(" ,;:—–-") + "…"
    return cut.rstrip() + "…"


def split_verification_scope(text: str) -> Tuple[str, str]:
    """Split *text* into ``(body, scope_line)``, removing EVERY scope line.

    The line rides in the answer, and the answer is re-sent as conversation
    history — so a model that reads it can write one of its own, anywhere in
    its reply, in whatever Markdown it likes. Taking only a trailing one left
    the echo in place and the appended line beside it, and the user saw the
    same verification paragraph twice (#3675).

    ``scope_line`` is the LAST one found, stripped of its markup, or ``""``.

    Only the statement lines go, plus the blank line each one was separated by.
    Everything else is left byte-for-byte: this runs on every Agent-UI answer,
    and an earlier version that normalised blank runs silently reflowed the
    inside of every fenced code block it passed through.

    Code blocks are skipped entirely. An answer that *quotes* a footer — a
    transcript, an explanation of the feature, this repo's own source — has to
    come back with the quote intact, or the deletion lands in the middle of a
    fence and leaves an empty pair of backticks.

    A statement sharing a line with prose is left alone on purpose: the models
    emit it on its own line, and matching mid-line risks eating real prose.
    """
    if not isinstance(text, str) or not _SCOPE_HINT_RE.search(text):
        return (text if isinstance(text, str) else "", "")
    kept: List[str] = []
    found = ""
    fence = ""
    removed = False
    # split("\n"), not splitlines(): the email agent compares a stripped answer
    # against the original for identity, and splitlines() also breaks on \x0b,
    # \x0c and U+2028 and would rewrite CRLF as LF.
    for line in text.split("\n"):
        marker = _FENCE_RE.match(line)
        if marker:
            token = marker.group(1)[:3]
            if not fence:
                fence = token
            elif token == fence:
                fence = ""
            kept.append(line)
            continue
        if not fence and _is_scope_line(line):
            bare = _SCOPE_MARKUP_RE.sub("", line).strip()
            if bare.startswith(VERIFICATION_SCOPE_PREFIX.strip()):
                body = bare[len(VERIFICATION_SCOPE_PREFIX.strip()) :].strip(" *_~`")
                found = VERIFICATION_SCOPE_PREFIX + body if body else ""
            else:
                found = bare.strip(" *_~`")
            # The blank line that set this statement apart goes with it.
            if kept and not kept[-1].strip():
                kept.pop()
            removed = True
            continue
        kept.append(line)
    if not removed:
        return text, found
    return "\n".join(kept).rstrip(), found


def strip_verification_scope(text: str) -> str:
    """Remove every verification-scope line, wherever it sits in *text*."""
    return split_verification_scope(text)[0]


# ── answer-seam check: verify after the last change ──────────────────────

#: Prefix on the corrective message, so a transcript shows the check fired.
VERIFY_AFTER_CHANGE_TAG = "[check:verify-after-change]"

#: File-changing tools matched by exact name.
_MUTATING_TOOLS: FrozenSet[str] = frozenset(
    {
        "append_to_file",
        "apply_patch",
        "edit_file",
        "edit_python_file",
        "insert_lines",
        "multi_edit",
        "patch_file",
        "replace_function",
        "replace_in_file",
        "search_replace",
        "str_replace",
        "write_file",
        "write_python_file",
    }
)

#: Name prefixes of file-changing tools. These also match tools that change no
#: file (``create_event``, ``update_memory``), so a prefix-only match must name
#: a path in its arguments to count as a change.
_MUTATING_PREFIXES: Tuple[str, ...] = (
    "write_",
    "edit_",
    "create_",
    "delete_",
    "update_",
)

_PATH_ARG_KEYS: Tuple[str, ...] = (
    "file_path",
    "path",
    "filepath",
    "filename",
    "file",
    "target_path",
    "output_path",
    "dest",
    "destination",
)

#: Prose: a write to one of these outside a test, data or package folder is a doc.
_PROSE_SUFFIXES: FrozenSet[str] = frozenset({".markdown", ".md", ".mdx", ".rst"})

#: Anything a docs folder holds that no code runs: prose, plain text, images.
_DOCS_FOLDER_SUFFIXES: FrozenSet[str] = _PROSE_SUFFIXES | frozenset(
    {".gif", ".jpeg", ".jpg", ".pdf", ".png", ".svg", ".txt", ".webp"}
)

#: Folders that hold only documentation.
_DOCS_DIRS: FrozenSet[str] = frozenset({"doc", "docs", "documentation"})

#: Doc files often written with no suffix, or as ``.txt``.
_DOC_NAMES: FrozenSet[str] = frozenset(
    {"authors", "changelog", "changes", "contributing", "history", "license"}
    | {"licence", "news", "notice", "readme"}
)

#: A folder or file name a test may read from: test inputs, expected output, data.
_TEST_INPUT_NAME = re.compile(
    r".*(?:test|fixture|snapshot|golden|expected|data).*"
    r"|specs?|mocks?|samples?|e2e|assets?|resources?"
)

#: Folders an agent loads at runtime: skill bundles and prompt templates.
_RUNTIME_INPUT_DIRS: FrozenSet[str] = frozenset(
    {"prompt", "prompts", "skill", "skills"}
)

#: Files that configure a build, an install or a test run, whatever their suffix.
_BUILD_INPUT = re.compile(
    r"(?:requirements|constraints)[\w.-]*\.txt|cmakelists\.txt|pyproject\.toml"
    r"|setup\.cfg|tox\.ini|pytest\.ini|\.coveragerc|makefile|pipfile(?:\.lock)?"
    r"|poetry\.lock|package(?:-lock)?\.json|tsconfig[\w.-]*\.json|go\.(?:mod|sum)"
    r"|cargo\.(?:toml|lock)|[\w.-]+\.config\.(?:json|ya?ml)"
)

#: Report types: a requested output with one of these suffixes that no test
#: reads leaves an earlier test run standing. Any other requested file — config,
#: data, markup — still counts as a change.
_REPORT_SUFFIXES: FrozenSet[str] = _PROSE_SUFFIXES | frozenset(
    {".csv", ".docx", ".gif", ".jpeg", ".jpg", ".log", ".pdf", ".png", ".pptx"}
    | {".svg", ".tsv", ".txt", ".webp", ".xls", ".xlsx"}
)


def _project_parts(path: str, root: Optional[str] = None) -> List[str]:
    """*path*'s lower-cased parts, read below *root* when it lies inside it."""
    import os

    path = (path or "").strip()
    if root and path and os.path.isabs(path):
        try:
            inside = os.path.relpath(path, os.path.abspath(root))
        except ValueError:  # another drive
            inside = ".."
        if not inside.startswith(".."):
            path = inside
    return [p for p in re.split(r"[\\/]+", path.lower()) if p]


def feeds_tests(path: str, root: Optional[str] = None) -> bool:
    """True when a test run may read *path*, whatever its suffix.

    A folder or file named like a test input (``tests``, ``test_data``,
    ``__tests__``, ``spec``, ``fixtures``, ``data``, ``expected.txt``, …), a
    skill or prompt file (``SKILL.md``, anything under a ``skills`` or
    ``prompts`` folder), a file in or below a Python package folder (a ``.md``
    there can be a prompt the code loads at runtime), or a build, install or
    test config. Errs towards True: a wrong True only asks for a re-run. A
    relative *path* is resolved against *root*, and folder names are read
    below *root*.
    """
    import os

    parts = _project_parts(path, root)
    if not parts:
        return False
    *folders, name = parts
    stem = os.path.splitext(name)[0]
    if (
        _BUILD_INPUT.fullmatch(name)
        or name == "skill.md"
        or any(f in _RUNTIME_INPUT_DIRS for f in folders)
        or any(_TEST_INPUT_NAME.fullmatch(part) for part in (*folders, stem))
    ):
        return True
    path = path.strip()
    full = os.path.join(root, path) if root and not os.path.isabs(path) else path
    folder = os.path.dirname(os.path.abspath(full))
    while True:
        if os.path.isfile(os.path.join(folder, "__init__.py")):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            return False
        folder = parent


def is_doc_path(path: str, root: Optional[str] = None) -> bool:
    """True only for a file that is clearly documentation no test reads.

    Prose (``.md``, ``.mdx``, ``.rst``), a ``README``- or ``CHANGELOG``-style
    file (bare or ``.txt``), or a text or image file under a ``docs`` folder —
    and never one :func:`feeds_tests` claims. Data files (``.csv``,
    ``.json``, a plain ``.txt``) are not docs: a test may read them.
    """
    import os

    parts = _project_parts(path, root)
    if not parts or feeds_tests(path, root):
        return False
    *folders, name = parts
    stem, suffix = os.path.splitext(name)
    if suffix in _PROSE_SUFFIXES:
        return True
    if stem in _DOC_NAMES and suffix in ("", ".txt"):
        return True
    return suffix in _DOCS_FOLDER_SUFFIXES and any(f in _DOCS_DIRS for f in folders)


def is_report_path(path: str) -> bool:
    """True when *path* has a report suffix: prose, a table, a document, an image."""
    import os

    return os.path.splitext((path or "").strip().lower())[1] in _REPORT_SUFFIXES


#: Tools whose *output* can show a test run, whatever the command looked like.
_TEST_OUTPUT_TOOLS: FrozenSet[str] = frozenset(
    {"execute_python_file", "run_python", "run_shell_command"}
)

_PYTEST_OUTCOME = (
    r"\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed"
    r"|warnings?|rerun)"
)
# A line made only of pytest outcome counts, optionally timed and ruled —
# ``3 passed``, ``1 failed, 2 passed in 0.12s``, ``=== 2 passed in 1s ===``.
# Machine-produced, so a script printing "3 failed attempts" does not match.
_TEST_SUMMARY_RE = re.compile(
    r"(?im)^[ \t=]*(?:"
    rf"(?:{_PYTEST_OUTCOME}(?:,[ \t]*|[ \t]+))*{_PYTEST_OUTCOME}"
    r"|no tests ran)"
    r"(?:[ \t]+in[ \t]+\d+(?:\.\d+)?m?s(?:[ \t]*\([^)\n]*\))?)?[ \t=]*$"
    r"|^Ran \d+ tests? in \d+(?:\.\d+)?s[ \t]*$"
)

#: Directory names never searched for test files.
_SKIP_DIRS: FrozenSet[str] = frozenset(
    {"node_modules", "site-packages", "__pycache__", "venv", "env", "build", "dist"}
)
_TEST_FILE_SCAN_LIMIT = 5000


def observed_text(value: Any) -> str:
    """Every string, number, and key inside *value*, one per line.

    Flattened rather than ``json.dumps``-ed: JSON escapes newlines and quotes,
    so a value read from a file would no longer match itself.
    """
    parts: List[str] = []
    # Containers on the way down: a tool result that holds itself has no end.
    open_ids: Set[int] = set()

    def walk(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, (dict, list, tuple, set, frozenset)):
            if id(item) in open_ids:
                return
            open_ids.add(id(item))
            if isinstance(item, dict):
                for key, sub in item.items():
                    parts.append(str(key))
                    walk(sub)
            else:
                for sub in item:
                    walk(sub)
            open_ids.discard(id(item))
        else:
            parts.append(str(item))

    walk(value)
    return "\n".join(parts)


#: A runner's summary line comes last; keep only the tail of long outputs.
_CHECK_OUTPUT_TAIL = 20_000


def check_output(tool_name: str, result: Any) -> str:
    """The part of *result* a test-summary check reads; empty for other tools."""
    if tool_name not in _TEST_OUTPUT_TOOLS:
        return ""
    return observed_text(result)[-_CHECK_OUTPUT_TAIL:]


#: Counts only a test runner reports. Anything else printing these numbers is
#: already claiming to have run tests.
_PYTEST_HARD_OUTCOME_RE = re.compile(
    r"\d+ (?:passed|failed|errors?|xfailed|xpassed)", re.I
)
#: pytest's own decoration: the ``=`` rule or the ``in 0.12s`` tail.
_PYTEST_DECORATION_RE = re.compile(r"^[ \t]*=|\bin[ \t]+\d+(?:\.\d+)?m?s\b", re.I)


def has_test_run_summary(output: str) -> bool:
    """True when *output* carries a test runner's summary line.

    Any runner :func:`~gaia.agents.base.checks.runner_summary` knows counts.
    A line of nothing but soft counts — ``2 warnings``, ``12 skipped`` — is
    what a compiler or a downloader prints too, and reading one as "the tests
    ran" silently cancels the reminder this module exists to raise. Those count
    only when pytest's own rule or timing tail is on the line; a real outcome,
    ``no tests ran``, or unittest's ``Ran N tests`` stands on its own.
    """
    if not output:
        return False
    if runner_summary(output) is not None:
        return True
    for match in _TEST_SUMMARY_RE.finditer(output):
        line = match.group(0)
        lowered = line.lower()
        if (
            _PYTEST_HARD_OUTCOME_RE.search(line)
            or "no tests ran" in lowered
            or lowered.lstrip().startswith("ran ")
        ):
            return True
        if _PYTEST_DECORATION_RE.search(line):
            return True
    return False


def is_mutating_tool(tool_name: str) -> bool:
    """True when *tool_name* is a file write/edit tool, judged by name.

    A skill tool is judged by its bare name, so ``office-docs/write_docx``
    counts the way a core ``write_docx`` would.
    """
    name = bare_tool_name((tool_name or "").strip())
    return name in _MUTATING_TOOLS or name.startswith(_MUTATING_PREFIXES)


def _changed_paths(execution: Dict[str, Any]) -> Optional[List[str]]:
    """Paths an execution changed; ``None`` when it changed no project file."""
    name = (execution.get("tool") or "").strip()
    if not is_mutating_tool(name):
        return None
    if not execution.get("ran", True) or execution.get("failed"):
        return None
    args = execution.get("args")
    args = args if isinstance(args, dict) else {}
    paths = [
        value
        for key in _PATH_ARG_KEYS
        if isinstance((value := args.get(key)), str) and value.strip()
    ]
    if not paths:
        return [] if bare_tool_name(name) in _MUTATING_TOOLS else None
    return paths


def _is_project_change(execution: Dict[str, Any], project_root: str) -> bool:
    import os

    paths = _changed_paths(execution)
    if paths is None:
        return False
    # The record already judged this write: a doc or the requested output.
    if execution.get("mutated") is False and is_file_mutation(execution.get("tool")):
        return False
    if not paths:
        return True
    root = os.path.realpath(project_root)
    for path in paths:
        if is_doc_path(path, project_root):
            continue
        if os.path.isabs(path):
            real = os.path.realpath(path)
            if real != root and not real.startswith(root.rstrip(os.sep) + os.sep):
                continue
        return True
    return False


def is_check_execution(execution: Dict[str, Any]) -> bool:
    """True when *execution* ran a test / lint / build check.

    A labelled check counts, and so does a Python or shell run whose output
    holds a test-runner summary — the model can start pytest many ways, but
    the summary line is written by the runner, not the model.
    """
    if not execution.get("ran", True):
        return False
    if execution.get("check_label"):
        return True
    return execution.get("tool") in _TEST_OUTPUT_TOOLS and has_test_run_summary(
        execution.get("output") or ""
    )


def _is_test_execution(execution: Dict[str, Any]) -> bool:
    """True when *execution* ran tests, not a lint, typecheck or build."""
    if not is_check_execution(execution):
        return False
    label = execution.get("check_label")
    if label:
        return (execution.get("check_kind") or check_kind(label)) == "test"
    return True  # counted only for a test-runner summary in its output


def unverified_change(
    executions: List[Dict[str, Any]],
    project_root: Optional[str],
    tests_only: bool = False,
) -> Optional[str]:
    """Name of the last project change no check ran after, else ``None``.

    With *tests_only*, only a test run after the change covers it — a clean
    lint says nothing about behaviour. ``None`` too when there is no project
    root: with no project there is no suite to run.
    """
    if not project_root:
        return None
    executions = list(executions or [])
    last = None
    for index, execution in enumerate(executions):
        if _is_project_change(execution, project_root):
            last = index
    if last is None:
        return None
    covers = _is_test_execution if tests_only else is_check_execution
    if any(covers(e) for e in executions[last + 1 :]):
        return None
    changed = executions[last]
    paths = _changed_paths(changed) or []
    return paths[0] if paths else changed.get("tool") or "a file"


def project_has_tests(project_root: Optional[str]) -> bool:
    """True when *project_root* has a test suite pytest could run.

    Any of: a ``tests/`` or ``test/`` directory, a pytest config
    (``pytest.ini``, ``[tool.pytest…]`` in ``pyproject.toml``, ``[tool:pytest]``
    in ``setup.cfg``, ``[pytest]`` in ``tox.ini``), or a ``test_*.py`` /
    ``*_test.py`` file within the first few thousand entries of the tree.
    """
    import os

    from gaia.logger import get_logger

    if not project_root or not os.path.isdir(project_root):
        return False
    if any(os.path.isdir(os.path.join(project_root, d)) for d in ("tests", "test")):
        return True
    if os.path.isfile(os.path.join(project_root, "pytest.ini")):
        return True
    for name, marker in (
        ("pyproject.toml", "[tool.pytest"),
        ("setup.cfg", "[tool:pytest]"),
        ("tox.ini", "[pytest]"),
    ):
        config = os.path.join(project_root, name)
        if not os.path.isfile(config):
            continue
        try:
            with open(config, encoding="utf-8", errors="replace") as fh:
                if marker in fh.read():
                    return True
        except OSError as e:
            get_logger(__name__).debug("could not read %s: %s", config, e)
    seen = 0
    for _dirpath, dirnames, filenames in os.walk(project_root):
        dirnames[:] = [
            d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS
        ]
        for filename in filenames:
            if filename.endswith(".py") and (
                filename.startswith("test_") or filename.endswith("_test.py")
            ):
                return True
        seen += len(filenames) + len(dirnames)
        if seen > _TEST_FILE_SCAN_LIMIT:
            return False
    return False


def verify_after_change_correction(changed: str) -> str:
    """The corrective message for an unverified change to *changed*."""
    return (
        f"{VERIFY_AFTER_CHANGE_TAG} You changed files ({changed}) after the last "
        "test run, so the change is untested. Run the project's tests now "
        "(pytest, or run_python) and report what they printed. If they can't be "
        "run, say plainly that the change is unverified."
    )


# ---------------------------------------------------------------------------
# What the answer claims, and whether the record backs it
# ---------------------------------------------------------------------------

#: Tools that rewrite a file, so a check older than one of these is stale.
#: Names only — a shell command that edits in place (``sed -i``, ``git apply``)
#: is not counted, because a miss here reads "claim supported" and the cost of
#: a false correction on an honest answer is higher than a missed stale one.
_FILE_MUTATION_TOOLS: FrozenSet[str] = frozenset(
    {
        "edit_file",
        "edit_python_file",
        "replace_function",
        "update_gaia_md",
        "write_file",
        "write_markdown_file",
        "write_python_file",
    }
)


#: Why the record does not back a pass claim, phrased for the correction.
NO_TEST_RUN = "no tests were run this turn"


TEST_RUN_FAILED = "the tests run this turn didn't pass"


TEST_RUN_STALE = "the tests ran before the last change, so they don't cover it"


def is_file_mutation(tool_name: str) -> bool:
    """True when this tool call rewrote a file."""
    return (tool_name or "").strip() in _FILE_MUTATION_TOOLS


def is_code_mutation(
    tool_name: str,
    tool_args: Any,
    is_deliverable: Optional[Callable[[str], bool]] = None,
    root: Optional[str] = None,
) -> bool:
    """True when this call rewrote a file a test run could depend on.

    A write to a doc (:func:`is_doc_path`), or to a report the request asked
    for as its output (*is_deliverable*) that no test reads, leaves an earlier
    test run standing. A requested config or data file (``.yaml``, ``.json``,
    ``.sql``, ``Dockerfile``, …) still counts. A call whose target can't be
    read counts as a change.
    """
    if not is_file_mutation(tool_name):
        return False
    args = tool_args if isinstance(tool_args, dict) else {}
    paths = [
        value
        for key in _PATH_ARG_KEYS
        if isinstance((value := args.get(key)), str) and value.strip()
    ]
    if not paths:
        return True
    return not all(
        is_doc_path(path, root)
        or (
            is_deliverable is not None
            and is_report_path(path)
            and not feeds_tests(path, root)
            and is_deliverable(path)
        )
        for path in paths
    )


def verification_record(
    tool_name: str,
    tool_args: Any,
    result: Any,
    *,
    errored: bool,
    is_deliverable: Optional[Callable[[str], bool]] = None,
    root: Optional[str] = None,
) -> Dict[str, Any]:
    """One tool call as :func:`build_verification_scope` reads it.

    A result whose tool declared its check is taken at its word — label,
    target, kind and outcome, or "not a check" — straight from the tool that
    ran it. Only a result that declares nothing is classified from its
    arguments and output, and judged by *errored* (the caller's own "did this
    call fail" predicate).
    """
    declared = declares_check(result)
    reported = CheckResult.from_result(result)
    if reported is not None:
        label: Optional[str] = reported.label
        target: Optional[str] = reported.target
        kind: Optional[str] = reported.kind
        failed = not reported.passed
    elif declared:
        label = target = kind = None
        failed = errored
    else:
        label = verification_check_label(tool_name, tool_args, result)
        target = verification_check_target(tool_name, tool_args) if label else None
        kind = check_kind(label) if label else None
        failed = errored
    return {
        "tool": tool_name,
        "check_label": label,
        "check_target": target,
        "check_kind": kind,
        "failed": failed,
        "ran": check_was_executed(result),
        "checked_absent": isinstance(result, dict)
        and result.get(CHECKED_ABSENT_KEY) is True,
        "mutated": is_code_mutation(tool_name, tool_args, is_deliverable, root),
        "declared": declared,
    }


def unsupported_test_claim(
    answer: str, executions: List[Dict[str, Any]]
) -> Optional[Tuple[str, str]]:
    """``(claim, why)`` when *answer* reports a test result the record denies.

    ``None`` when the answer makes no test claim, or when a test check ran,
    passed, and — if this turn rewrote a file — ran after the last rewrite. A
    check that passed and was then invalidated by an edit is the same false
    claim as one that never ran.

    Records come from :func:`verification_record`, in execution order. Only a
    ``kind == "test"`` check is evidence — a clean lint says nothing about a
    pass count. A repeated check counts by its latest run, matching the footer
    (#3989).
    """
    claim = passing_test_claim(answer)
    if not claim:
        return None
    last_mutation = -1
    latest: Dict[Tuple[str, Any], Tuple[int, Dict[str, Any]]] = {}
    for index, execution in enumerate(executions or []):
        if not execution.get("ran", True):
            continue
        if execution.get("mutated") and not execution.get("failed"):
            last_mutation = index
        label = execution.get("check_label")
        if not label:
            continue
        if (execution.get("check_kind") or check_kind(label)) == "test":
            latest[(label, execution.get("check_target"))] = (index, execution)
    if not latest:
        return (claim, NO_TEST_RUN)
    passed = [(index, e) for index, e in latest.values() if not e.get("failed")]
    if not passed:
        # "52 tests pass. 3 fail." after a failed run is the run reported
        # honestly, split over two sentences.
        if reports_test_failure(answer):
            return None
        return (claim, TEST_RUN_FAILED)
    if all(index < last_mutation for index, _ in passed):
        return (claim, TEST_RUN_STALE)
    return None
