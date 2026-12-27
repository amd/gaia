# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tests for the "not confirmed" note on emitted answers (#3376, #4484).

The loop used to say "done" identically whether it ran the test suite or ran
nothing at all. An answer now ends with one bounded, plain-English line when a
check failed, never ran, or a change went untested — and with nothing when the
work checked out or nothing needed checking. The state itself (verified /
partially verified / unverified) is data on the result, derived from the
turn's own tool-execution log.

Two layers of coverage:

* the pure classifier/builder, exercised directly;
* every exit path in ``_process_query_impl`` that produces a final answer,
  driven through the real loop with a stubbed chat client. The direct-set
  paths (LLM error, context overflow, cancel-event timeout, parse give-up,
  loop break, max steps) are the point of the issue — they bypass
  ``finalize_answer``, and they are disproportionately the runs that went
  wrong.

The one deliberate exclusion is the console-cancellation path, which returns
an empty result on purpose (#3386).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import Agent, TurnCancel
from gaia.agents.base.tools import tool
from gaia.agents.base.verification import (
    NOT_EXECUTED,
    VERIFICATION_NOTE_OPENER,
    VERIFICATION_SCOPE_MAX_CHARS,
    VERIFICATION_SCOPE_PREFIX,
    build_verification_scope,
    check_was_executed,
    split_verification_scope,
    strip_verification_scope,
    summary_reports_failure,
    verification_check_label,
    verification_check_target,
    verification_summary,
)
from gaia.llm.lemonade_client import _cloud_request_error

_SANDBOX_SHELL = "sandbox_shell_for_verification_scope_test"


class _DummyAgent(Agent):
    """Minimal concrete Agent — same pattern as test_loop_break_truthful."""

    #: Set per-test; the stub tool returns it verbatim.
    shell_result = {"status": "success", "return_code": 0, "stdout": "ok"}

    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        agent = self

        # Deliberately NOT named ``run_shell_command``: that name is
        # confirmation-gated, and the classifier keys on the ``command``
        # argument, not the tool name. The real name is covered by the
        # classifier tests below.
        @tool
        def sandbox_shell_for_verification_scope_test(command: str) -> dict:
            """Run a command in a sandbox."""
            del command
            return agent.shell_result

        @tool
        def sandbox_check_with_a_timeout(command: str, timeout: int = 60) -> dict:
            """Run a command in a sandbox with a timeout."""
            del command, timeout
            return agent.shell_result

    def _create_console(self):
        from gaia.agents.base.console import AgentConsole

        return AgentConsole()


@pytest.fixture
def agent():
    with patch("gaia.agents.base.agent.AgentSDK"):
        a = _DummyAgent(silent_mode=True, skip_lemonade=True)
        a.streaming = False
        return a


#: A snippet that really runs pytest, so its summary line is evidence.
RUNS_PYTEST = "import pytest\npytest.main(['-q'])"


def _stub_chat(agent_, *responses):
    """Replace ``agent.chat`` with a stub yielding *responses* in order."""
    queue = list(responses)
    chat = MagicMock()

    def _send(*_, **__):
        payload = queue.pop(0) if queue else queue_exhausted()
        if isinstance(payload, Exception):
            raise payload
        resp = MagicMock()
        resp.text = payload
        resp.stats = {}
        return resp

    def queue_exhausted():
        raise AssertionError("chat stub ran out of scripted responses")

    chat.send_messages = MagicMock(side_effect=_send)
    agent_.chat = chat
    return chat


def _answer(text: str) -> str:
    return json.dumps({"thought": "done", "answer": text})


def _tool_call(command: str) -> str:
    return json.dumps(
        {
            "thought": "checking",
            "tool": _SANDBOX_SHELL,
            "tool_args": {"command": command},
        }
    )


def _scope_line(text: str) -> str:
    """The note from an emitted answer (asserts there is exactly one)."""
    lines = [
        line for line in text.splitlines() if line.startswith(VERIFICATION_NOTE_OPENER)
    ]
    assert len(lines) == 1, f"expected exactly one note in:\n{text}"
    return lines[0]


def _assert_no_note(text: str) -> None:
    assert VERIFICATION_NOTE_OPENER not in text, text
    assert VERIFICATION_SCOPE_PREFIX not in text, text


def _state(executions, **kwargs) -> str:
    return verification_summary(executions, **kwargs)["state"]


#: Stands in for this turn's note, so an exit path is shown to attach it.
SENTINEL = f"{VERIFICATION_NOTE_OPENER} — sentinel."


# ---------------------------------------------------------------------------
# Classifier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command,expected",
    [
        ("pytest tests/unit -q", "pytest"),
        ("python -m pytest tests/", "pytest"),
        ("python util/lint.py --all", "util/lint.py"),
        ("npm run test", "npm run test"),
        ("cargo clippy -- -D warnings", "cargo clippy"),
        ("go test ./...", "go test"),
        ("ruff check src/", "ruff"),
        ("tsc --noEmit", "tsc"),
        ("git commit -m 'wip'", None),
        ("ls -la", None),
        ("", None),
    ],
)
def test_command_classification(command, expected):
    assert verification_check_label("run_shell_command", {"command": command}) == (
        expected
    )


def test_tool_name_alone_can_be_a_check():
    assert verification_check_label("run_tests", {}) == "run_tests"


def test_non_check_tool_is_not_a_check():
    assert verification_check_label("read_file", {"file_path": "pytest.ini"}) is None


def test_non_dict_args_do_not_raise():
    assert verification_check_label("read_file", "pytest") is None


# ---------------------------------------------------------------------------
# Three states
# ---------------------------------------------------------------------------


def _execution(label=None, failed=False, name="some_tool", target=None):
    record = {"tool": name, "check_label": label, "failed": failed}
    if target is not None:
        record["check_target"] = target
    return record


def test_no_tools_at_all_is_unverified_and_says_nothing():
    assert _state([]) == "unverified"
    assert build_verification_scope([]) == ""


def test_tools_but_no_checks_is_unverified_and_says_nothing():
    summary = verification_summary([_execution(), _execution()])
    assert summary["state"] == "unverified"
    assert summary["tool_calls"] == 2
    assert build_verification_scope([_execution(), _execution()]) == ""


def test_all_checks_passed_is_verified_and_says_nothing():
    executions = [_execution("pytest"), _execution("ruff"), _execution()]
    summary = verification_summary(executions)
    assert summary["state"] == "verified"
    assert summary["passed"] == ["pytest", "ruff"]
    assert build_verification_scope(executions) == ""


def test_mixed_check_outcomes_is_partially_verified():
    executions = [_execution("ruff"), _execution("pytest", failed=True)]
    assert _state(executions) == "partially verified"
    statement = build_verification_scope(executions)
    assert statement.startswith(VERIFICATION_NOTE_OPENER)
    assert "ruff passed, pytest didn't" in statement


def test_all_checks_failed_is_partially_verified_not_verified():
    executions = [_execution("pytest", failed=True)]
    assert _state(executions) == "partially verified"
    assert build_verification_scope(executions) == (
        f"{VERIFICATION_NOTE_OPENER} — pytest didn't pass."
    )


def test_the_three_states_are_distinguishable():
    assert _state([]) == "unverified"
    assert _state([_execution("pytest")]) == "verified"
    assert (
        _state([_execution("pytest"), _execution("ruff", failed=True)])
        == "partially verified"
    )


def test_the_summary_is_plain_data():
    summary = verification_summary(
        [_execution("pytest", failed=True), _blocked("ruff")],
        unchecked_change="app.py",
    )
    assert summary == {
        "state": "partially verified",
        "tool_calls": 1,
        "passed": [],
        "failed": ["pytest"],
        "not_run": ["ruff"],
        "unchecked_change": "app.py",
        "ungrounded": [],
    }


def test_an_unbacked_claim_keeps_passing_checks_from_reading_verified():
    reason = "I didn't read `dates.py` this turn"
    summary = verification_summary([_execution("pytest")], ungrounded=[reason])
    assert summary["state"] == "partially verified"
    assert summary["ungrounded"] == [reason]
    assert build_verification_scope([_execution("pytest")], ungrounded=[reason]) == (
        f"{VERIFICATION_NOTE_OPENER} — {reason}."
    )


# ---------------------------------------------------------------------------
# A change nothing checked afterwards
# ---------------------------------------------------------------------------


def test_an_unchecked_change_is_reported_in_plain_words():
    statement = build_verification_scope([_execution()], unchecked_change="cart.py")
    assert statement == (
        f"{VERIFICATION_NOTE_OPENER} — I changed `cart.py` and didn't run the "
        "tests afterwards."
    )
    assert _state([_execution()], unchecked_change="cart.py") == "unverified"


def test_a_passing_run_before_an_unchecked_change_is_not_verified():
    executions = [_execution("pytest")]
    assert _state(executions, unchecked_change="cart.py") == "partially verified"
    statement = build_verification_scope(executions, unchecked_change="cart.py")
    assert "`cart.py`" in statement


def test_an_edit_in_a_project_with_tests_gets_the_note(agent, tmp_path):
    (tmp_path / "tests").mkdir()
    agent._verification_project_root = lambda: str(tmp_path)
    agent._turn_tool_executions = [
        {
            "tool": "write_file",
            "check_label": None,
            "failed": False,
            "args": {"file_path": str(tmp_path / "cart.py")},
        }
    ]
    assert "`cart.py`" in agent.verification_scope_statement()
    assert agent.verification_state()["unchecked_change"] == "cart.py"


def _edit(path):
    return {
        "tool": "write_file",
        "check_label": None,
        "failed": False,
        "args": {"file_path": str(path)},
    }


def test_an_edit_in_a_project_without_tests_still_says_nothing_ran(agent, tmp_path):
    agent._verification_project_root = lambda: str(tmp_path)
    agent._turn_tool_executions = [_edit(tmp_path / "cart.py")]
    assert agent.verification_scope_statement() == (
        f"{VERIFICATION_NOTE_OPENER} — I changed `cart.py` and didn't run "
        "anything to check it."
    )


def test_a_lint_after_an_edit_does_not_stand_in_for_the_tests(agent, tmp_path):
    (tmp_path / "tests").mkdir()
    agent._verification_project_root = lambda: str(tmp_path)
    agent._turn_tool_executions = [
        _edit(tmp_path / "cart.py"),
        {"tool": "run_shell_command", "check_label": "ruff", "failed": False},
    ]
    assert "didn't run the tests afterwards" in agent.verification_scope_statement()
    assert agent.verification_state()["state"] == "partially verified"


def test_a_test_run_after_an_edit_covers_it(agent, tmp_path):
    (tmp_path / "tests").mkdir()
    agent._verification_project_root = lambda: str(tmp_path)
    agent._turn_tool_executions = [
        _edit(tmp_path / "cart.py"),
        {"tool": "run_shell_command", "check_label": "pytest", "failed": False},
    ]
    assert agent.verification_scope_statement() == ""
    assert agent.verification_state()["state"] == "verified"


def test_editing_notes_is_not_a_code_change(agent, tmp_path):
    agent._verification_project_root = lambda: str(tmp_path)
    agent._turn_tool_executions = [_edit(tmp_path / "notes.md")]
    assert agent.verification_scope_statement() == ""


# ---------------------------------------------------------------------------
# Bounded: the statement rides in conversation history
# ---------------------------------------------------------------------------


def test_statement_is_bounded_even_with_many_distinct_checks():
    executions = [_execution(f"checker-{i:03d}-with-a-long-name") for i in range(200)]
    assert len(build_verification_scope(executions)) <= VERIFICATION_SCOPE_MAX_CHARS


def test_label_list_is_capped_with_a_count():
    statement = build_verification_scope(
        [
            _execution("pytest", failed=True),
            _execution("ruff", failed=True),
            _execution("mypy", failed=True),
            _execution("tsc", failed=True),
        ]
    )
    assert "+1 more" in statement


def test_duplicate_labels_collapse():
    statement = build_verification_scope([_execution("pytest", failed=True)] * 5)
    assert statement.count("pytest") == 1


# ---------------------------------------------------------------------------
# A check that ran more than once is judged by its latest run (#3989)
# ---------------------------------------------------------------------------


def test_a_check_that_failed_then_passed_after_a_fix_is_verified():
    executions = [_execution("pytest", failed=True), _execution("pytest")]
    assert _state(executions) == "verified"
    assert build_verification_scope(executions) == ""


def test_a_check_that_passed_then_failed_after_an_edit_did_not_pass():
    executions = [_execution("pytest"), _execution("pytest", failed=True)]
    assert _state(executions) == "partially verified"
    statement = build_verification_scope(executions)
    assert "pytest didn't pass" in statement
    assert "passed," not in statement


def test_the_two_orders_no_longer_read_the_same():
    fixed = build_verification_scope(
        [_execution("pytest", failed=True), _execution("pytest")]
    )
    broken = build_verification_scope(
        [_execution("pytest"), _execution("pytest", failed=True)]
    )
    assert fixed != broken


def test_only_the_last_of_many_runs_counts():
    statement = build_verification_scope(
        [
            _execution("pytest"),
            _execution("pytest", failed=True),
            _execution("pytest"),
            _execution("pytest", failed=True),
        ]
    )
    assert "pytest didn't pass" in statement


def test_distinct_labels_are_each_judged_on_their_own_latest_run():
    executions = [
        _execution("ruff", failed=True),
        _execution("pytest"),
        _execution("ruff"),
        _execution("mypy", failed=True),
    ]
    assert _state(executions) == "partially verified"
    statement = build_verification_scope(executions)
    assert "ruff, pytest passed" in statement
    assert "mypy didn't" in statement


def test_distinct_labels_with_one_run_each_are_unchanged():
    statement = build_verification_scope(
        [_execution("ruff"), _execution("pytest", failed=True)]
    )
    assert "ruff passed, pytest didn't." in statement


def test_a_refused_attempt_then_a_fail_then_a_fix_is_verified():
    executions = [
        _blocked("pytest"),
        _execution("pytest", failed=True),
        _execution("pytest"),
    ]
    assert _state(executions) == "verified"
    assert build_verification_scope(executions) == ""


def test_a_narrower_rerun_that_passes_does_not_hide_a_failed_suite():
    executions = [
        _execution("pytest", failed=True, target="pytest tests/"),
        _execution("pytest", target="pytest tests/test_cart.py"),
    ]
    assert _state(executions) == "partially verified"
    assert "didn't pass" in build_verification_scope(executions)


def test_one_label_on_both_sides_is_counted_not_named_twice():
    """ "pytest passed, pytest did not." read as the harness contradicting itself.

    It came from a shell pytest that failed at collection and a later pytest run
    through run_python that passed: two targets, one label.
    """
    statement = build_verification_scope(
        [
            _execution("pytest", failed=True, target="pytest -q tests/test_archive.py"),
            _execution("pytest", target='run_python {"code": "..."}'),
        ]
    )
    assert "pytest passed, pytest didn't" not in statement
    assert "1 of 2 pytest runs didn't pass" in statement


#: The status-only answer that still got "1 of 2 pytest runs didn't pass".
REPORTED_FAILURE = (
    "No — the full suite fails: 1 failed, 4 passed (the -k usage subset alone "
    "passes: 2 passed, 3 deselected)."
)
MIXED_PYTEST_RUNS = [
    {"tool": "t", "check_label": "pytest", "failed": True, "check_target": "pytest -q"},
    {"tool": "t", "check_label": "pytest", "check_target": "pytest -q -k usage"},
]


def test_an_answer_that_reports_the_failed_tests_gets_no_note():
    assert "1 of 2 pytest runs didn't pass" in build_verification_scope(
        MIXED_PYTEST_RUNS
    )
    assert build_verification_scope(MIXED_PYTEST_RUNS, answer=REPORTED_FAILURE) == ""


@pytest.mark.parametrize(
    "answer",
    [
        "One test failed.",
        "The suite does not pass: 3 failed, 52 passed.",
        "Two tests still fail, but the discount one passes now.",
        "pytest fails with an import error.",
        "52 passed; 3 failed.",
        "No, the suite fails: 1 failed, 4 passed.",
    ],
)
def test_a_plain_failure_report_gets_no_note(answer):
    executions = [_execution("pytest", failed=True)]
    assert build_verification_scope(executions, answer=answer) == ""


@pytest.mark.parametrize(
    "answer",
    [
        "All set.",
        "All 5 tests pass.",
        "52 passed, 0 failed.",
        "I fixed the failing test.",
        # A success claim beside the failure is the case the note is for.
        "Done. 1 failed, 4 passed.",
        "It works now. One test failed earlier.",
        # Something failed, but the sentence is not about the tests.
        "I tried the command twice and it kept failing: boom.",
        "The upload failed, so the report was not sent.",
        # A pass said in a clause of its own, or the failure denied or put in the past.
        "Previously 3 tests failed; now they pass.",
        "1 test failed before my fix; the suite is green now.",
        "Not a single test failed.",
        "The tests didn't fail.",
        "No tests are failing anymore.",
        "One test failed. The rest of the suite is fine and the others pass.",
    ],
)
def test_an_answer_that_does_not_plainly_report_the_failure_keeps_the_note(answer):
    executions = [_execution("pytest", failed=True)]
    assert build_verification_scope(executions, answer=answer) == (
        f"{VERIFICATION_NOTE_OPENER} — pytest didn't pass."
    )


def test_a_failed_lint_is_not_covered_by_a_report_of_failed_tests():
    executions = [_execution("pytest", failed=True), _execution("ruff", failed=True)]
    assert "pytest, ruff didn't pass" in build_verification_scope(
        executions, answer="One test failed."
    )


def test_a_reported_failure_leaves_the_other_reasons_in_the_note():
    statement = build_verification_scope(
        [_execution("pytest", failed=True)],
        unchecked_change="cart.py",
        answer="One test failed.",
    )
    assert statement == (
        f"{VERIFICATION_NOTE_OPENER} — I changed `cart.py` and didn't run the "
        "tests afterwards."
    )


def test_loop_adds_no_note_to_a_status_answer_that_reports_the_failure(agent):
    _scripted_runs(
        agent,
        (
            {"status": "error", "error": "1 failed, 4 passed", "return_code": 1},
            "python -m pytest -q",
        ),
        (
            {"status": "success", "return_code": 0, "stdout": "2 passed"},
            "python -m pytest -q -k usage",
        ),
        answer=REPORTED_FAILURE,
    )
    result = agent.process_query(
        "Do not fix anything, I only want a status. Does the suite pass?",
        max_steps=5,
    )
    assert result["result"] == REPORTED_FAILURE
    # The data still says what the runs showed.
    assert result["verification"]["state"] == "partially verified"
    assert result["verification"]["failed"] == ["pytest"]


def test_a_split_label_sits_beside_labels_that_did_not_split():
    statement = build_verification_scope(
        [
            _execution("ruff"),
            _execution("pytest", failed=True, target="pytest tests/"),
            _execution("pytest", target="pytest tests/test_cart.py"),
            _execution("mypy", failed=True),
        ]
    )
    assert "ruff passed" in statement
    assert "1 of 2 pytest runs didn't pass" in statement
    assert "mypy didn't" in statement


def test_a_rerun_of_the_same_command_replaces_the_earlier_run():
    executions = [
        _execution("pytest", failed=True, target="pytest tests/"),
        _execution("pytest", target="pytest tests/"),
    ]
    assert _state(executions) == "verified"


def test_the_check_target_is_the_command_with_whitespace_collapsed():
    assert verification_check_target(
        "run_shell_command", {"command": "  pytest   tests/ -q "}
    ) == verification_check_target("run_shell_command", {"command": "pytest tests/ -q"})
    assert verification_check_target(
        "run_shell_command", {"command": "pytest tests/"}
    ) != verification_check_target(
        "run_shell_command", {"command": "pytest tests/test_cart.py"}
    )


@pytest.mark.parametrize(
    "before, after",
    [
        # rc18: the fix's rerun trimmed its output differently.
        ("python -m pytest -q 2>&1 | tail -40", "python -m pytest -q 2>&1 | tail -20"),
        ("pytest -q", "pytest -q 2>&1 | head -50"),
        ("pytest -q > out.txt 2>&1", "pytest -q"),
        ("pytest -q | tee log.txt", "pytest -q 2>&1"),
        ("pytest -q | Select-Object -Last 20", "pytest -q"),
        ("pytest -q 2>/dev/null | tail -n 5", "pytest -q"),
    ],
)
def test_trimming_a_checks_output_is_the_same_check(before, after):
    assert verification_check_target(
        "run_shell_command", {"command": before}
    ) == verification_check_target("run_shell_command", {"command": after})


@pytest.mark.parametrize(
    "first, second",
    [
        ("pytest tests/ | tail -5", "pytest tests/test_cart.py | tail -5"),
        # A filter that picks tests, or a later command, changes what ran.
        ("pytest -q | tail -5", "pytest -q -k cart | tail -5"),
        ("pytest -q && ruff check . | tail", "pytest -q"),
        ("pytest -q | tail -5; pytest tests/e2e", "pytest -q"),
        ("pytest -q | grep -v slow", "pytest -q 2>&1 | tail"),
        # A ">" inside a quoted argument is not a redirect.
        ('python -c "assert f()>0"', 'python -c "assert f()>5"'),
        ('pytest -k "a>b"', 'pytest -k "a>c"'),
    ],
)
def test_a_different_command_stays_a_different_check(first, second):
    assert verification_check_target(
        "run_shell_command", {"command": first}
    ) != verification_check_target("run_shell_command", {"command": second})


def test_loop_says_nothing_when_the_fixed_rerun_trims_differently(agent):
    """rc18: "I haven't confirmed this works - 1 of 2 pytest runs didn't pass"."""
    _scripted_runs(
        agent,
        (
            {"status": "error", "error": "1 failed", "return_code": 1},
            "python -m pytest -q 2>&1 | tail -40",
        ),
        (
            {"status": "success", "return_code": 0, "stdout": "5 passed"},
            "python -m pytest -q 2>&1 | tail -20",
        ),
    )
    result = agent.process_query("fix the test", max_steps=5)
    assert result["verification"]["state"] == "verified"
    _assert_no_note(result["result"])


def test_a_trimmed_rerun_that_still_fails_is_not_verified(agent):
    _scripted_runs(
        agent,
        (
            {"status": "error", "error": "1 failed", "return_code": 1},
            "python -m pytest -q 2>&1 | tail -40",
        ),
        (
            {"status": "error", "error": "1 failed", "return_code": 1},
            "python -m pytest -q 2>&1 | tail -20",
        ),
    )
    result = agent.process_query("fix the test", max_steps=5)
    assert result["verification"]["state"] != "verified"


@pytest.mark.parametrize(
    "before, after",
    [
        # rc18 round 3: the verifying rerun added one traceback flag.
        ("python -m pytest -q 2>&1 | tail -40", "python -m pytest -q --tb=short 2>&1"),
        ("pytest", "pytest --tb short"),
        ("pytest", "pytest -q"),
        ("pytest -q", "pytest -vv"),
        ("pytest tests/", "pytest --verbose tests/ --no-header"),
        ("pytest tests/", "pytest tests/ -rA"),
        ("pytest tests/", "pytest -r fE tests/"),
        ("pytest", "pytest --color=yes --durations=10 --durations-min=0.5"),
        ("pytest", "pytest --color no --durations 5"),
        ("pytest", "pytest -p no:cacheprovider"),
        ("pytest", "pytest -pno:cacheprovider -l --showlocals"),
        ("pytest", "pytest --no-summary --show-capture=no --verbosity=2"),
        ("pytest", "pytest --disable-warnings --code-highlight=no --full-trace"),
        ("pytest -x", "pytest -xq"),
        ("pytest -x", "pytest -qx --tb=line"),
        ("pytest -k cart", "pytest -q -k cart -v"),
        ("cd repo && pytest -q", "cd repo && pytest --tb=short -v | tail -5"),
        (".venv/Scripts/pytest.exe -q", ".venv/Scripts/pytest.exe --tb=long"),
        ("uv run pytest", "uv run pytest -q"),
    ],
)
def test_a_flag_that_only_changes_the_report_is_the_same_check(before, after):
    assert verification_check_target(
        "run_shell_command", {"command": before}
    ) == verification_check_target("run_shell_command", {"command": after})


@pytest.mark.parametrize(
    "narrower",
    [
        "pytest -q -k cart",
        "pytest -q -m slow",
        "pytest -q tests/test_cart.py",
        "pytest -q tests/test_cart.py::test_total",
        "pytest -q -x",
        "pytest -q --lf",
        "pytest -q --deselect tests/test_cart.py::test_total",
        "pytest -q --ignore=tests/e2e",
        "pytest -q -p no:randomly",
        "pytest -q -W error",
        "pytest -q -s",
        # A flag's value is not a flag: "-k -v" selects tests named "-v".
        "pytest -q -k -v",
        "pytest -q -kv",
        'pytest -q -k "cart and -v"',
        # After "--" every word is a path.
        "pytest -q -- -v",
    ],
)
def test_a_flag_that_changes_what_runs_is_a_different_check(narrower):
    full = verification_check_target("run_shell_command", {"command": "pytest -q"})
    assert verification_check_target("run_shell_command", {"command": narrower}) != full


@pytest.mark.parametrize(
    "clustered, without_value",
    [
        # A value letter that ends a cluster owns the next word, as "-k -v" does.
        ("pytest -xk -v", "pytest -xk"),
        ("pytest -sm -q", "pytest -sm"),
    ],
)
def test_a_clustered_value_flag_keeps_its_value(clustered, without_value):
    def target(command):
        return verification_check_target("run_shell_command", {"command": command})

    assert target(clustered) != target(without_value)
    assert target(clustered) == target(clustered.replace("pytest", "pytest -v", 1))


@pytest.mark.parametrize(
    "first, second",
    [
        # Only pytest's own flags are read; another program's "-v" is its own.
        ("ruff check . -q", "ruff check ."),
        ("pytest -q && mypy -v src", "pytest -q && mypy src"),
        ("pytest -q; ls -l", "pytest -q; ls"),
        ('pytest -k "a -v b"', 'pytest -k "a b"'),
    ],
)
def test_report_flags_are_only_dropped_from_pytest(first, second):
    assert verification_check_target(
        "run_shell_command", {"command": first}
    ) != verification_check_target("run_shell_command", {"command": second})


def test_loop_says_nothing_when_the_fixed_rerun_adds_a_report_flag(agent):
    """rc18 round 3: "1 of 2 pytest runs didn't pass" after "5 passed"."""
    _scripted_runs(
        agent,
        (
            {"status": "error", "error": "1 failed", "return_code": 1},
            "python -m pytest -q 2>&1 | tail -40",
        ),
        (
            {"status": "success", "return_code": 0, "stdout": "5 passed"},
            "python -m pytest -q --tb=short 2>&1 | tail -20",
        ),
    )
    result = agent.process_query("fix the test", max_steps=5)
    assert result["verification"]["state"] == "verified"
    _assert_no_note(result["result"])


def test_loop_keeps_the_failed_suite_after_a_filtered_rerun_with_report_flags(agent):
    _scripted_runs(
        agent,
        (
            {"status": "error", "error": "1 failed", "return_code": 1},
            "python -m pytest -q 2>&1 | tail -40",
        ),
        (
            {"status": "success", "return_code": 0, "stdout": "1 passed"},
            "python -m pytest -q --tb=short -k cart 2>&1 | tail -20",
        ),
    )
    result = agent.process_query("fix the test", max_steps=5)
    assert result["verification"]["state"] != "verified"


def test_a_named_check_tool_is_targeted_by_its_arguments():
    assert verification_check_target(
        "run_tests", {"path": "tests/"}
    ) != verification_check_target("run_tests", {"path": "tests/unit"})
    assert verification_check_target(
        "run_tests", {"path": "tests/", "quiet": True}
    ) == verification_check_target("run_tests", {"quiet": True, "path": "tests/"})


def test_loop_keeps_a_failed_suite_visible_after_a_narrow_rerun(agent):
    _scripted_runs(
        agent,
        ({"status": "error", "error": "1 failed", "return_code": 1}, "pytest tests/"),
        (
            {"status": "success", "return_code": 0, "stdout": "1 passed"},
            "pytest tests/test_cart.py",
        ),
    )
    result = agent.process_query("fix the test", max_steps=5)
    assert result["verification"]["state"] == "partially verified"
    assert "didn't pass" in _scope_line(result["result"])


def test_loop_says_nothing_about_a_fixed_test(agent):
    _scripted_runs(
        agent,
        ({"status": "error", "error": "1 failed", "return_code": 1}, "pytest -q"),
        ({"status": "success", "return_code": 0, "stdout": "3 passed"}, "pytest -q"),
    )
    result = agent.process_query("fix the test", max_steps=5)
    assert result["verification"]["state"] == "verified"
    assert result["verification"]["passed"] == ["pytest"]
    _assert_no_note(result["result"])


def test_loop_reports_a_newly_broken_test_as_not_passing(agent):
    _scripted_runs(
        agent,
        ({"status": "success", "return_code": 0, "stdout": "3 passed"}, "pytest -q"),
        ({"status": "error", "error": "1 failed", "return_code": 1}, "pytest -q"),
    )
    line = _scope_line(agent.process_query("refactor", max_steps=5)["result"])
    assert "pytest didn't pass" in line
    assert "pytest passed" not in line


def _scripted_runs(agent_, *runs, answer="Done."):
    """Script the model to run each command in turn, the shell returning each result."""
    results = [result for result, _ in runs]
    real_tool_result = _DummyAgent.shell_result

    def _next_result():
        return results.pop(0) if results else real_tool_result

    responses = [_tool_call(command) for _, command in runs] + [_answer(answer)]
    chat = _stub_chat(agent_, *responses)
    send = chat.send_messages.side_effect

    def _send(*args, **kwargs):
        agent_.shell_result = _next_result()
        return send(*args, **kwargs)

    chat.send_messages.side_effect = _send


def test_every_state_fits_the_bound():
    for executions in (
        [],
        [_execution()],
        [_execution("pytest")],
        [_execution("pytest", failed=True)],
        [_execution("pytest"), _execution("ruff", failed=True)],
    ):
        assert len(build_verification_scope(executions)) <= VERIFICATION_SCOPE_MAX_CHARS


def test_strip_removes_the_statement_and_leaves_the_answer():
    answer = "All set."
    note = build_verification_scope([_execution("pytest", failed=True)])
    assert strip_verification_scope(f"{answer}\n\n{note}") == answer


def test_strip_is_a_no_op_without_a_statement():
    assert strip_verification_scope("plain answer") == "plain answer"


# ---------------------------------------------------------------------------
# Exit path: parsed answer (the finalize_answer seam)
# ---------------------------------------------------------------------------


def test_parsed_answer_with_no_tools_carries_no_note(agent):
    _stub_chat(agent, _answer("Paris is the capital of France."))
    result = agent.process_query("capital of france?", max_steps=3)
    assert result["result"] == "Paris is the capital of France."
    assert result["verification"]["state"] == "unverified"


def test_parsed_answer_after_a_passing_check_carries_no_note(agent):
    agent.shell_result = {"status": "success", "return_code": 0, "stdout": "3 passed"}
    _stub_chat(agent, _tool_call("pytest tests/unit -q"), _answer("Tests pass."))
    result = agent.process_query("run the tests", max_steps=5)
    assert result["result"] == "Tests pass."
    assert result["verification"]["state"] == "verified"


def test_parsed_answer_after_a_failing_check_says_so(agent):
    agent.shell_result = {"status": "error", "error": "1 failed", "return_code": 1}
    _stub_chat(agent, _tool_call("pytest tests/unit -q"), _answer("Here you go."))
    result = agent.process_query("run the tests", max_steps=5)
    assert _scope_line(result["result"]) == (
        f"{VERIFICATION_NOTE_OPENER} — pytest didn't pass."
    )
    assert result["verification"]["state"] == "partially verified"


def test_non_check_tool_carries_no_note(agent):
    _stub_chat(agent, _tool_call("ls -la"), _answer("Here are the files."))
    result = agent.process_query("list files", max_steps=5)
    assert result["result"] == "Here are the files."
    assert result["verification"]["tool_calls"] == 1


def test_statement_survives_a_subclass_rewriting_the_answer(agent):
    """``finalize_answer`` runs first; a subclass must not be able to drop it."""
    agent.finalize_answer = lambda answer, _conversation: "REWRITTEN"
    _stub_chat(agent, _answer("original"))
    with patch.object(
        _DummyAgent, "verification_scope_statement", return_value=SENTINEL
    ):
        result = agent.process_query("hello", max_steps=3)
    assert result["result"] == f"REWRITTEN\n\n{SENTINEL}"


def test_statement_is_emitted_to_the_console_not_only_returned(agent):
    """The note must reach the SSE/console surface, not just the dict."""
    _stub_chat(agent, _answer("Done."))
    agent.console.print_final_answer = MagicMock()
    with patch.object(
        _DummyAgent, "verification_scope_statement", return_value=SENTINEL
    ):
        agent.process_query("hello", max_steps=3)
    printed = agent.console.print_final_answer.call_args[0][0]
    assert SENTINEL in printed


def test_scope_is_reset_between_turns(agent):
    agent.shell_result = {"status": "error", "error": "1 failed", "return_code": 1}
    _stub_chat(
        agent,
        _tool_call("pytest -q"),
        _answer("first"),
        _answer("second"),
    )
    first = agent.process_query("run tests", max_steps=5)
    second = agent.process_query("say hi", max_steps=3)
    assert "pytest didn't pass" in _scope_line(first["result"])
    assert second["result"] == "second"
    assert second["verification"]["state"] == "unverified"


# ---------------------------------------------------------------------------
# Exit paths that set ``final_answer`` directly — the substance of the issue
# ---------------------------------------------------------------------------


def _with_sentinel(agent_, query, **kwargs):
    """Run *query* with this turn's note pinned to ``SENTINEL``."""
    with patch.object(
        _DummyAgent, "verification_scope_statement", return_value=SENTINEL
    ):
        return agent_.process_query(query, **kwargs)


def test_cancel_event_path_carries_the_statement(agent):
    event = threading.Event()
    event.set()
    agent._cancel_event = event
    _stub_chat(agent, _answer("never reached"))
    result = _with_sentinel(agent, "do something", max_steps=5)
    assert "stopped before it finished" in result["result"]
    # Cancel has several triggers now; the text must not claim a timeout.
    assert "exceeded the allowed" not in result["result"]
    assert _scope_line(result["result"]) == SENTINEL


def test_a_limit_that_stopped_the_turn_says_why(agent):
    event = TurnCancel()
    event.cancel("This turn ran for 75 minutes without progress, so GAIA stopped it.")
    agent._cancel_event = event
    _stub_chat(agent, _answer("never reached"))
    result = _with_sentinel(agent, "do something", max_steps=5)
    assert result["result"].startswith("This turn ran for 75 minutes without progress")
    assert "stopped before it finished" not in result["result"]
    assert _scope_line(result["result"]) == SENTINEL


def test_llm_connection_error_path_carries_the_statement(agent):
    _stub_chat(agent, ConnectionError("connection refused"))
    result = _with_sentinel(agent, "hello", max_steps=3)
    assert "trouble reaching the language model" in result["result"]
    assert _scope_line(result["result"]) == SENTINEL


def test_context_overflow_path_carries_the_statement(agent):
    overflow = RuntimeError(
        "request (99999 tokens) exceeds the available context size (65536 tokens)"
    )
    _stub_chat(agent, overflow, overflow)
    with patch.object(_DummyAgent, "_is_loaded_ctx_too_small", return_value=False):
        result = _with_sentinel(agent, "summarize everything", max_steps=3)
    assert "context window" in result["result"]
    assert _scope_line(result["result"]) == SENTINEL


def test_generic_llm_error_path_carries_the_statement(agent):
    _stub_chat(agent, RuntimeError("kaboom"))
    with patch.object(_DummyAgent, "_is_loaded_ctx_too_small", return_value=False):
        result = _with_sentinel(agent, "hello", max_steps=3)
    assert "The model call failed at step 1" in result["result"]
    assert "Kaboom." in result["result"]
    assert _scope_line(result["result"]) == SENTINEL


@pytest.mark.parametrize("streaming", [False, True])
def test_a_refused_cloud_account_ends_the_turn_as_an_error(agent, streaming):
    """Out of funds: the user gets where to add funds, as an error, with no
    "try again" advice and no verification note. Streaming is the TUI's path,
    which used to skip the typed message entirely."""
    refused = RuntimeError(
        f"Error in send_messages: {_cloud_request_error(412, 'fireworks')}"
    )
    agent.streaming = streaming
    chat = _stub_chat(agent, refused)
    chat.send_messages_stream = MagicMock(side_effect=refused)
    agent.console.print_error = MagicMock()
    with patch.object(_DummyAgent, "_is_loaded_ctx_too_small", return_value=False):
        result = _with_sentinel(agent, "hello", max_steps=3)

    answer = result["result"]
    assert answer.startswith("Fireworks AI refused the request (HTTP 412)")
    assert "https://fireworks.ai/account/billing" in answer
    assert "temporary" not in answer
    assert SENTINEL not in answer
    agent.console.print_error.assert_any_call(answer)


def test_parse_give_up_path_carries_the_statement(agent):
    bad = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'
    _stub_chat(agent, bad, bad, bad, bad, bad)
    result = _with_sentinel(agent, "do it", max_steps=10)
    assert "trouble formatting my tool call" in result["result"]
    assert _scope_line(result["result"]) == SENTINEL


def test_loop_break_summary_path_carries_the_statement(agent):
    """A repeated failing check breaks the loop — and still says it failed.

    Every call errored, so the summary must not claim completion (#3750)
    and must not guess a cause it does not have (#3888); the note is what
    tells the user the check ran and did not pass.
    """
    agent.max_consecutive_repeats = 2
    agent.shell_result = {"status": "error", "error": "boom", "return_code": 1}
    call = _tool_call("pytest -q")
    _stub_chat(agent, call, call, call, call)
    result = agent.process_query("run the tests", max_steps=6)
    assert "Task completed with" not in result["result"]
    assert "pytest didn't pass" in _scope_line(result["result"])
    assert result["verification"]["state"] == "partially verified"


def test_max_steps_path_carries_the_statement(agent):
    """No answer was ever produced; the max-steps message still gets the note."""
    _stub_chat(agent, _tool_call("ls -la"), _tool_call("ls -la"))
    result = _with_sentinel(agent, "browse", max_steps=1)
    assert "I ran out of steps" in result["result"]
    assert _scope_line(result["result"]) == SENTINEL


# ---------------------------------------------------------------------------
# The one deliberate exclusion (#3386)
# ---------------------------------------------------------------------------


def test_console_cancellation_stays_empty(agent):
    """A cancelled turn returns an empty result on purpose — do not fill it."""
    agent.streaming = True
    agent.console.cancelled = threading.Event()
    agent.console.cancelled.set()

    chat = MagicMock()

    def _stream(*_, **__):
        chunk = MagicMock()
        chunk.is_complete = False
        chunk.text = "partial "
        yield chunk

    chat.send_messages_stream = MagicMock(side_effect=_stream)
    agent.chat = chat

    result = agent.process_query("hello", max_steps=3)
    assert result["status"] == "cancelled"
    assert result["result"] == ""


def test_empty_answer_is_left_empty(agent):
    """``_with_verification_scope`` never turns a blank answer non-blank."""
    assert agent._with_verification_scope("") == ""
    assert agent._with_verification_scope("   ") == "   "
    assert agent._with_verification_scope(None) is None


# ---------------------------------------------------------------------------
# Agent-UI surface: the SSE cleaners must not leave a scope-line-only message
# ---------------------------------------------------------------------------


def _sse_answer(raw: str) -> str:
    """The ``answer`` event content the Agent UI would emit for *raw*."""
    from gaia.ui.sse_handler import SSEOutputHandler

    captured: list = []
    handler = SSEOutputHandler.__new__(SSEOutputHandler)
    handler._emit = captured.append
    handler._elapsed = lambda: 0.0
    handler._step_count = 0
    handler._tool_count = 0
    handler._turn_metrics = None
    handler._turn_failed = False
    handler.print_final_answer(raw)
    return captured[0]["content"]


_FAILED_NOTE = f"{VERIFICATION_NOTE_OPENER} — pytest didn't pass."


def test_sse_keeps_the_scope_line_on_a_real_answer():
    raw = f"Here is the answer.\n\n{_FAILED_NOTE}"
    assert _sse_answer(raw) == raw


def test_sse_card_echo_stays_empty_rather_than_scope_line_only():
    """An answer the cleaners strip to nothing must not become a note alone."""
    raw = f'{{"thought": "done", "answer": ""}}\n\n{_FAILED_NOTE}'
    assert _sse_answer(raw) == ""


# ---------------------------------------------------------------------------
# A check that never ran is not a check that failed (#3677)
# ---------------------------------------------------------------------------

# Every shape ``run_shell_command`` can return, and whether the call ran. A
# refusal and a failing run are both ``status: error``; only the refusal says
# so, because only the refusal knows.
EXECUTION_EVIDENCE_CASES = [
    (
        "allowlist_refusal",
        {
            **NOT_EXECUTED,
            "status": "error",
            "error": "'python3.14 -c' is not allowed: it runs code passed on the command line.",
            "has_errors": True,
        },
        False,
    ),
    (
        "declined_confirmation",
        {"status": "denied", "error": "The user declined to run this command."},
        False,
    ),
    (
        "missing_executable",
        {
            **NOT_EXECUTED,
            "status": "error",
            "error": "[Errno 2] No such file or directory: 'pytest'",
            "has_errors": True,
        },
        False,
    ),
    (
        "policy_refusal_before_the_prompt",
        {
            **NOT_EXECUTED,
            "status": "error",
            "error": "Shell operators are not allowed for security reasons.",
            "has_errors": True,
        },
        False,
    ),
    (
        "ran_and_failed",
        {
            "status": "success",
            "return_code": 1,
            "stdout": "1 failed",
            "stderr": "",
            "has_errors": True,
        },
        True,
    ),
    (
        "ran_and_passed",
        {"status": "success", "return_code": 0, "stdout": "5 passed", "stderr": ""},
        True,
    ),
    (
        "timed_out_mid_run",
        {
            "status": "error",
            "error": "Command timed out after 180 seconds",
            "has_errors": True,
            "timed_out": True,
            "duration_seconds": 180.0,
        },
        True,
    ),
    # The direction the evidence-sniffing first draft got wrong: a tool that
    # really did run a check and reports only a message must NOT read as
    # refused. Silence is not a refusal.
    (
        "bare_error_from_a_check_that_ran",
        {"status": "error", "error": "pytest exited 1", "has_errors": True},
        True,
    ),
    ("bare_error_with_no_status", {"error": "something went wrong"}, True),
    ("plain_string_result", "5 passed", True),
]


def _blocked(label="pytest", name="run_shell_command"):
    return {"tool": name, "check_label": label, "failed": True, "ran": False}


def test_a_refused_check_is_unverified_not_partially_verified():
    assert _state([_blocked()]) == "unverified"
    statement = build_verification_scope([_blocked()])
    assert "blocked before it could run" in statement
    assert "didn't pass" not in statement


def test_a_refused_check_names_what_was_requested():
    statement = build_verification_scope([_blocked("pytest")])
    assert statement == (
        f"{VERIFICATION_NOTE_OPENER} — pytest was blocked before it could run."
    )


def test_a_declined_check_is_not_reported_as_passing():
    """``status: denied`` is not an error result, so it read as a pass."""
    declined = {
        "tool": "run_shell_command",
        "check_label": "pytest",
        "failed": False,
        "ran": False,
    }
    assert _state([declined]) == "unverified"
    assert "passed" not in build_verification_scope([declined])


def test_a_refused_check_alongside_a_passing_one_is_only_partial():
    executions = [
        {"tool": "t", "check_label": "ruff", "failed": False},
        _blocked("pytest"),
    ]
    assert _state(executions) == "partially verified"
    assert build_verification_scope(executions) == (
        f"{VERIFICATION_NOTE_OPENER} — ruff passed, and pytest was blocked "
        "before it could run."
    )


def test_a_refused_check_does_not_inflate_the_ran_tool_count():
    summary = verification_summary(
        [
            {"tool": "read_file", "check_label": None, "failed": False},
            _blocked("pytest"),
        ]
    )
    assert summary["tool_calls"] == 1


def test_non_check_tools_that_never_ran_are_not_counted_as_having_run():
    summary = verification_summary(
        [{"tool": "read_file", "check_label": None, "failed": True, "ran": False}]
    )
    assert summary["tool_calls"] == 0


def test_a_tool_that_ran_and_errored_still_counts_as_a_tool_call_that_ran():
    """An error is not a refusal — read_file on a missing path did run."""
    summary = verification_summary(
        [
            {
                "tool": "read_file",
                "check_label": None,
                "failed": True,
                "ran": check_was_executed(
                    {"status": "error", "error": "File not found"}
                ),
            }
        ]
    )
    assert summary["tool_calls"] == 1


def test_the_footer_is_still_bounded_with_blocked_checks():
    executions = [_blocked(f"checker-{i:03d}-with-a-long-name") for i in range(200)]
    assert len(build_verification_scope(executions)) <= VERIFICATION_SCOPE_MAX_CHARS


# --- through the real agent loop -------------------------------------------


REJECTION_RESULT = {
    **NOT_EXECUTED,
    "status": "error",
    "error": (
        "Not run: `python3.14 -m pytest tests/` needs your approval, and "
        "nothing in this run can ask you."
    ),
    "has_errors": True,
}


def test_loop_reports_a_rejected_pytest_as_never_having_run(agent):
    agent.shell_result = REJECTION_RESULT
    _stub_chat(
        agent,
        _tool_call("python3.14 -m pytest tests/"),
        _answer("The command was rejected, so no tests ran."),
    )

    result = agent.process_query("run the tests")
    line = _scope_line(result["result"])

    assert result["verification"]["state"] == "unverified"
    assert "blocked before it could run" in line
    assert "didn't pass" not in line


def test_loop_reports_a_declined_pytest_as_never_having_run(agent):
    agent.shell_result = {"status": "denied", "error": "The user said no."}
    _stub_chat(
        agent,
        _tool_call("pytest tests/"),
        _answer("You declined, so nothing was checked."),
    )

    result = agent.process_query("run the tests")
    line = _scope_line(result["result"])

    assert result["verification"]["not_run"] == ["pytest"]
    assert "passed" not in line


def test_loop_still_reports_a_real_failing_test_as_having_run(agent):
    agent.shell_result = {
        "status": "success",
        "return_code": 1,
        "stdout": "1 failed",
        "stderr": "",
        "has_errors": True,
    }
    _stub_chat(agent, _tool_call("pytest tests/"), _answer("Here you go."))

    result = agent.process_query("run the tests")

    assert result["verification"]["state"] == "partially verified"
    assert "pytest didn't pass" in _scope_line(result["result"])


def test_loop_still_reports_a_passing_test_as_verified(agent):
    agent.shell_result = {
        "status": "success",
        "return_code": 0,
        "stdout": "5 passed",
        "stderr": "",
    }
    _stub_chat(agent, _tool_call("pytest tests/"), _answer("All green."))

    result = agent.process_query("run the tests")

    assert result["verification"]["state"] == "verified"
    assert result["result"] == "All green."


# --- the real shell tool declares its own refusals --------------------------
#
# ``check_was_executed`` believes what a tool says. These pin that the tool
# actually says it — a refusal that forgets the stamp reads as a check that ran.


@pytest.fixture
def shell_tool():
    """The real ``run_shell_command``, on a bare mixin."""
    import importlib

    from gaia.agents.base.tools import _TOOL_REGISTRY

    module = importlib.import_module("gaia.agents.tools.shell_tools")
    mixin = module.ShellToolsMixin()
    saved = dict(_TOOL_REGISTRY)
    try:
        mixin.register_shell_tools()
        entry = _TOOL_REGISTRY.get("run_shell_command")
        assert entry is not None, "run_shell_command was not registered"
        yield entry["function"]
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


REFUSED_COMMANDS = [
    # Refused before anything runs on every machine: a global option that can
    # execute a script behind a read-only-looking subcommand.
    ("undescribable_git_option", "git -c core.pager=cat status"),
    ("shell_operators", "pytest tests/ && echo done"),
    ("unknown_binary", "definitely-not-a-real-binary --version"),
]


@pytest.mark.parametrize(
    "command",
    [c for _, c in REFUSED_COMMANDS],
    ids=[i for i, _ in REFUSED_COMMANDS],
)
def test_a_refused_command_says_it_did_not_run(shell_tool, command):
    result = shell_tool(command)
    assert result["status"] == "error", result
    assert check_was_executed(result) is False, result


@pytest.fixture
def unattended(monkeypatch):
    """GAIA_AUTO_APPROVE_TOOLS=1: prompts are pre-approved, the shell is not widened."""
    monkeypatch.setattr(
        "gaia.agents.base.console.auto_approve_env_enabled", lambda: True
    )


def test_an_unattended_run_refuses_a_confirmable_check_and_says_so(
    shell_tool, unattended
):
    """A command that would ask a person is refused, unrun, when nobody can answer.

    ``python3`` exists on every machine that runs this suite, so a refusal that
    stopped working would actually execute here rather than pass by accident.
    """
    result = shell_tool("python3 -m pytest --version")
    assert result["status"] == "error", result
    assert "stdout" not in result, result
    assert check_was_executed(result) is False, result


def test_a_refused_pytest_leaves_the_turn_unverified(shell_tool, unattended):
    """The whole chain: real refusal -> real classifier -> footer."""
    result = shell_tool("/usr/local/bin/python3.14 -m pytest tests/")
    statement = build_verification_scope(
        [
            {
                "tool": "run_shell_command",
                "check_label": verification_check_label(
                    "run_shell_command",
                    {"command": "/usr/local/bin/python3.14 -m pytest tests/"},
                ),
                "failed": True,
                "ran": check_was_executed(result),
            }
        ]
    )
    assert "blocked before it could run" in statement
    assert "didn't pass" not in statement


def test_a_command_that_really_runs_says_it_ran(shell_tool):
    result = shell_tool("echo hello")
    assert result["status"] == "success", result
    assert check_was_executed(result) is True


# --- every dispatch-time rejection declares itself too (#3677 review) --------
#
# ``_execute_tool`` has five exits that return before the tool body: unknown
# name, guardrail refusal, missing argument, unexpected argument, uncoercible
# argument. All five reach ``_note_verification_signal``, so all five have to
# say nothing ran — a model that calls the shell tool for pytest with one
# hallucinated kwarg is rejected at dispatch, and the footer used to call that
# a test that ran and failed.

DISPATCH_REJECTIONS = [
    ("unknown_tool_name", "no_such_tool_at_all", {"command": "pytest tests/"}),
    (
        "missing_required_argument",
        _SANDBOX_SHELL,
        {},
    ),
    (
        "unexpected_argument",
        _SANDBOX_SHELL,
        {"command": "pytest tests/", "timeout_sec": 30},
    ),
    (
        "uncoercible_argument",
        "sandbox_check_with_a_timeout",
        {"command": "pytest tests/", "timeout": "not-a-number"},
    ),
]


@pytest.mark.parametrize(
    "tool_name,tool_args",
    [(name, args) for _, name, args in DISPATCH_REJECTIONS],
    ids=[case[0] for case in DISPATCH_REJECTIONS],
)
def test_a_call_rejected_at_dispatch_says_it_did_not_run(agent, tool_name, tool_args):
    result = agent._execute_tool(tool_name, tool_args)
    assert result["status"] == "error", result
    assert check_was_executed(result) is False, result


def test_a_hallucinated_kwarg_on_a_pytest_call_leaves_the_turn_unverified(agent):
    """The exact shape the review reproduced."""
    args = {"command": "pytest tests/", "timeout_sec": 30}
    result = agent._execute_tool(_SANDBOX_SHELL, args)
    statement = build_verification_scope(
        [
            {
                "tool": _SANDBOX_SHELL,
                "check_label": verification_check_label(_SANDBOX_SHELL, args),
                "failed": True,
                "ran": check_was_executed(result),
            }
        ]
    )
    assert "blocked before it could run" in statement
    assert "didn't pass" not in statement


# --- a refusal the agent recovered from is not an unrun check ---------------


def test_a_refused_check_that_later_ran_is_not_also_reported_as_unrun():
    executions = [
        _blocked("pytest"),
        {"tool": "run_shell_command", "check_label": "pytest", "failed": False},
    ]
    assert _state(executions) == "verified"
    assert build_verification_scope(executions) == ""


def test_a_different_check_left_unrun_is_still_reported():
    executions = [
        _blocked("ruff"),
        {"tool": "run_shell_command", "check_label": "pytest", "failed": False},
    ]
    assert _state(executions) == "partially verified"
    assert "ruff was blocked before it could run" in build_verification_scope(
        executions
    )


def test_a_refused_check_that_later_ran_and_failed_is_reported_as_failing():
    statement = build_verification_scope(
        [
            _blocked("pytest"),
            {"tool": "run_shell_command", "check_label": "pytest", "failed": True},
        ]
    )
    assert "pytest didn't pass" in statement
    assert "blocked" not in statement


# ---------------------------------------------------------------------------
# Exactly one statement per answer, whatever the model wrote (#3675)
# ---------------------------------------------------------------------------

#: A legacy footer, as older answers in saved history still carry it.
ECHOED = (
    "Verification: unverified — 5 tool calls ran, none of them a test, lint, or build."
)

#: The current note, echoed back by a model that read it in history.
ECHOED_NOTE = f"{VERIFICATION_NOTE_OPENER} — pytest didn't pass."
# Long enough that the cap cuts off the note's ending.
ECHOED_TRUNCATED_NOTE = build_verification_scope(
    [], unchecked_change="src/" + "deeply/nested/" * 12 + "module.py"
)

MODEL_ECHOES = [
    ("plain_trailing", f"All five calls succeeded.\n\n{ECHOED}"),
    ("no_blank_line", f"All five calls succeeded.\n{ECHOED}"),
    ("trailing_whitespace", f"All five calls succeeded.\n\n{ECHOED}   \n\n"),
    (
        "bold_markdown",
        "All five calls succeeded.\n\n**Verification:** unverified — 5 tool calls ran.",
    ),
    (
        "italic_markdown",
        "All five calls succeeded.\n\n_Verification: unverified — 5 tool calls ran._",
    ),
    (
        "blockquoted",
        "All five calls succeeded.\n\n> Verification: unverified — 5 tool calls ran.",
    ),
    (
        "bulleted",
        "All five calls succeeded.\n\n- **Verification:** unverified — 5 tool calls ran.",
    ),
    ("mid_answer", f"First part.\n\n{ECHOED}\n\nSecond part."),
    ("twice_over", f"Body.\n\n{ECHOED}\n\n{ECHOED}"),
    (
        "heading",
        "All five calls succeeded.\n\n## Verification: unverified — 5 tool calls ran.",
    ),
    (
        "ordered_list",
        "All five calls succeeded.\n\n1. Verification: unverified — 5 tool calls ran.",
    ),
    (
        "em_dash_variants",
        "All five calls succeeded.\n\nVerification: unverified - 5 tool calls ran.",
    ),
    ("new_note", f"All five calls succeeded.\n\n{ECHOED_NOTE}"),
    ("new_note_italic", f"All five calls succeeded.\n\n_{ECHOED_NOTE}_"),
    (
        "new_note_curly_apostrophe",
        "All five calls succeeded.\n\nI haven\u2019t confirmed this works — pytest "
        "didn\u2019t pass.",
    ),
    ("new_note_twice", f"Body.\n\n{ECHOED_NOTE}\n\n{ECHOED_NOTE}"),
    ("new_note_truncated", f"All five calls succeeded.\n\n{ECHOED_TRUNCATED_NOTE}"),
]


def test_the_truncated_echo_fixture_really_is_cut_off():
    assert ECHOED_TRUNCATED_NOTE.endswith("…")
    assert len(ECHOED_TRUNCATED_NOTE) == VERIFICATION_SCOPE_MAX_CHARS


def _scope_lines(text):
    return [
        line
        for line in text.splitlines()
        if line.lstrip(" >-*_`#1.").startswith(("Verification:", "I haven"))
    ]


@pytest.mark.parametrize(
    "answer", [case[1] for case in MODEL_ECHOES], ids=[case[0] for case in MODEL_ECHOES]
)
def test_an_echo_is_replaced_by_this_turns_note(agent, answer):
    agent._turn_tool_executions = [
        {"tool": "run_shell_command", "check_label": "ruff", "failed": True}
    ]
    emitted = agent._with_verification_scope(answer)
    assert _scope_lines(emitted) == [agent.verification_scope_statement()], emitted


@pytest.mark.parametrize(
    "answer", [case[1] for case in MODEL_ECHOES], ids=[case[0] for case in MODEL_ECHOES]
)
def test_an_echo_is_removed_when_this_turn_has_nothing_to_say(agent, answer):
    emitted = agent._with_verification_scope(answer)
    assert _scope_lines(emitted) == [], emitted


def test_the_answer_text_around_an_echo_is_preserved(agent):
    emitted = agent._with_verification_scope(f"First part.\n\n{ECHOED}\n\nSecond part.")
    assert emitted == "First part.\n\nSecond part."


def test_an_answer_that_is_only_an_echo_becomes_this_turns_note(agent):
    agent._turn_tool_executions = [
        {"tool": "run_shell_command", "check_label": "ruff", "failed": True}
    ]
    emitted = agent._with_verification_scope(ECHOED)
    assert emitted == agent.verification_scope_statement()


def test_an_answer_that_is_only_an_echo_never_surfaces_the_stale_note(agent):
    """A blank answer means "cancelled" downstream, and the echo is stale."""
    assert agent._with_verification_scope(ECHOED) == agent.ECHO_ONLY_ANSWER
    assert agent._with_verification_scope(ECHOED_NOTE) == agent.ECHO_ONLY_ANSWER


def test_the_models_own_caveat_is_not_mistaken_for_the_note():
    text = "Here's the script.\n\nI haven't confirmed this works - it needs your GPU."
    assert strip_verification_scope(text) == text
    text = "Here's the script.\n\nI haven't confirmed this works — it needs your GPU."
    assert strip_verification_scope(text) == text


def test_an_echoed_bold_legacy_line_comes_back_clean():
    _, line = split_verification_scope(
        "Body.\n\n**Verification:** verified — pytest ran and passed."
    )
    assert line == "Verification: verified — pytest ran and passed."


def test_an_answer_with_no_echo_is_unchanged_when_there_is_nothing_to_say(agent):
    assert agent._with_verification_scope("Just an answer.") == "Just an answer."


def test_the_loop_drops_an_echoed_legacy_footer(agent):
    """End-to-end: the echo comes back through conversation history."""
    agent.shell_result = {"status": "success", "return_code": 0, "stdout": "ok"}
    _stub_chat(
        agent,
        _tool_call("ls -la"),
        _answer(f"Listed the directory.\n\n{ECHOED}"),
    )

    result = agent.process_query("list the directory")["result"]

    assert result == "Listed the directory."


def test_split_returns_the_body_and_the_last_statement():
    body, line = split_verification_scope(f"Body.\n\n{ECHOED}")
    assert body == "Body."
    assert line == ECHOED
    body, line = split_verification_scope(f"Body.\n\n_{ECHOED_NOTE}_")
    assert body == "Body."
    assert line == ECHOED_NOTE


def test_split_tolerates_a_non_string():
    assert split_verification_scope(None) == ("", "")


# --- what the splitter must NOT touch ---------------------------------------
#
# It runs on every Agent-UI answer, so anything it rewrites, it rewrites for
# every answer. Only the generated statement goes.

KEEP_VERBATIM = [
    (
        "blank_lines_inside_a_code_block",
        "Here you go:\n\n```python\ndef a():\n    pass\n\n\ndef b():\n    pass\n```",
    ),
    (
        "a_users_own_verification_step",
        "Here is the plan:\n\n1. Build\n\nVerification: run pytest before tagging.\n\nDone.",
    ),
    ("the_word_in_prose", "verification: none was performed on this branch."),
    ("a_colon_line_that_is_not_a_statement", "Verification: TBD"),
    (
        "the_opener_mid_sentence",
        "Honestly, I haven't confirmed this works — try it first.",
    ),
    ("the_opener_without_a_dash", "I haven't confirmed this works yet."),
    ("paragraph_spacing", "Line A.\n\n\nLine B."),
    (
        "a_footer_quoted_inside_a_code_fence",
        "Here is what it looks like:\n\n```\n"
        "Verification: unverified - no tools ran, so nothing was checked.\n```",
    ),
    (
        "a_footer_inside_a_tilde_fence",
        "Example:\n\n~~~text\nVerification: verified - pytest ran and passed.\n~~~",
    ),
    (
        "a_footer_inside_an_indented_fence",
        "Steps:\n\n  ```\n  Verification: verified - pytest ran and passed.\n  ```",
    ),
]


@pytest.mark.parametrize(
    "text", [t for _, t in KEEP_VERBATIM], ids=[i for i, _ in KEEP_VERBATIM]
)
def test_text_that_is_not_a_generated_statement_is_untouched(text):
    assert strip_verification_scope(text) == text


@pytest.mark.parametrize(
    "text", [t for _, t in KEEP_VERBATIM], ids=[i for i, _ in KEEP_VERBATIM]
)
def test_the_body_survives_byte_for_byte_when_a_statement_is_removed(text):
    """Removing the line must not reflow what is left (the email agent compares
    the stripped answer against its own grounded text for exact identity)."""
    emitted = f"{text}\n\n{ECHOED}"
    assert strip_verification_scope(emitted) == text


def test_only_the_statements_blank_separator_is_removed():
    assert strip_verification_scope(f"Body.\n\n{ECHOED}") == "Body."
    assert strip_verification_scope(f"Body.\n{ECHOED}") == "Body."


def test_a_quoted_footer_survives_while_the_real_one_is_replaced(agent):
    """An answer explaining the feature must keep its example intact."""
    agent._turn_tool_executions = [
        {"tool": "run_shell_command", "check_label": "ruff", "failed": True}
    ]
    answer = "Here is what the footer looks like:\n\n```\n" f"{ECHOED}\n```\n\n{ECHOED}"
    emitted = agent._with_verification_scope(answer)
    assert "```\n" + ECHOED + "\n```" in emitted
    assert len(_scope_lines(emitted)) == 2  # the quoted one, and exactly one real
    assert emitted.rstrip().endswith(agent.verification_scope_statement())


def test_an_unterminated_fence_is_left_alone_rather_than_edited_inside():
    """Ambiguous markup: keep the answer whole instead of guessing."""
    text = "Broken:\n\n```\n" + ECHOED
    assert strip_verification_scope(text) == text


def test_an_answer_without_a_statement_comes_back_byte_for_byte():
    """The email agent compares the stripped answer against the original."""
    text = "Line one.\r\nLine two.\r\n\r\nStill line two.\n"

    assert strip_verification_scope(text) == text


def test_an_exotic_separator_is_not_treated_as_a_line_break():
    text = "before\x0cafter"

    assert strip_verification_scope(text) == text


@pytest.mark.parametrize(
    "stdout,stderr,code,label",
    [
        ("3 passed in 0.01s\n", "", 0, "pytest"),
        ("3 passed, 1 warning in 0.02s\n", "", 0, "pytest"),
        ("1 failed, 2 passed, 3 warnings in 0.02s\n", "", 1, "pytest"),
        ("=== 1 failed, 2 passed in 0.03s ===\n", "", 1, "pytest"),
        ("", "Ran 3 tests in 0.002s\n\nOK\n", 0, "unittest"),
        ("", "Ran 1 test in 0.001s\n\nFAILED (failures=1)\n", 1, "unittest"),
        ("printed a result", "", 0, None),
        ("OK", "", 0, None),
        ("0 passed in 0.01s", "", None, None),
        ("0 passed in 0.01s", "", 0, None),
        ("5 skipped in 0.01s", "", 0, None),
        ("12 deselected in 0.01s", "", 0, None),
        ("1 warning in 0.01s", "", 0, None),
        ("example: 3 passed in 0.01s", "", 0, None),
    ],
)
def test_python_runner_results_identify_checks(stdout, stderr, code, label):
    result = {"stdout": stdout, "stderr": stderr, "return_code": code}
    assert (
        verification_check_label("run_python", {"code": RUNS_PYTEST}, result) == label
    )
    assert (
        verification_check_label("read_file", {"file_path": "output.txt"}, result)
        is None
    )


def test_a_run_python_pytest_summary_is_a_check():
    result = {"stdout": "3 passed in 0.01s", "return_code": 0}
    assert (
        verification_check_label("run_python", {"code": RUNS_PYTEST}, result)
        == "pytest"
    )


def test_refused_python_runner_is_not_a_check():
    result = {"stdout": "3 passed in 0.01s", "return_code": 0, **NOT_EXECUTED}
    assert verification_check_label("execute_python_file", {}, result) is None


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("command", ["pytest", "python -m pytest", "py.test"])
def test_python_check_after_shell_refusal_is_reported_as_executed(agent, code, command):
    agent._turn_tool_executions = []
    agent._note_verification_signal(
        "run_shell_command", {"command": command}, {"status": "error", **NOT_EXECUTED}
    )
    agent._note_verification_signal(
        "run_python",
        {"code": RUNS_PYTEST},
        {
            "status": "success",
            "stdout": (
                "3 passed in 0.01s" if code == 0 else "1 failed, 2 passed in 0.01s"
            ),
            "return_code": code,
            "has_errors": bool(code),
        },
    )
    assert agent._turn_tool_executions[-1]["check_label"] == "pytest"
    assert agent._turn_tool_executions[-1]["ran"] is True
    state = agent.verification_state()
    assert state["not_run"] == []
    assert state["state"] == ("partially verified" if code else "verified")


@pytest.mark.parametrize("runner", ["pytest", "unittest"])
def test_real_python_test_runner_output_is_recognized(tmp_path, runner):
    import subprocess
    import sys

    test_file = tmp_path / "test_actual.py"
    test_file.write_text(
        "import unittest\n"
        "class TestActual(unittest.TestCase):\n"
        "    def test_arithmetic(self): self.assertEqual(2 + 2, 4)\n",
        encoding="utf-8",
    )
    # Keep the child inside this test's directory. Otherwise pytest can choose
    # the shared temp root and collect sibling directories while xdist workers
    # are deleting them.
    command = [sys.executable, "-m", runner]
    command.extend(
        [str(test_file), "-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path)]
        if runner == "pytest"
        else ["discover", "-s", str(tmp_path)]
    )
    child_env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTEST_ADDOPTS", "PYTEST_PLUGINS"}
        and not key.startswith("PYTEST_XDIST_")
    }
    completed = subprocess.run(
        command,
        cwd=tmp_path,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = {
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "return_code": completed.returncode,
    }
    assert (
        verification_check_label(
            "run_python",
            {"code": f"import subprocess\nsubprocess.run({command!r})"},
            result,
        )
        == runner
    )


@pytest.mark.parametrize("tool", ["run_python"])
@pytest.mark.parametrize(
    "summary",
    [
        "========================= 1 failed, 3 passed in 10.03s =========================",
        "==================== 3 passed, 1 error in 0.20s ====================",
        "Ran 4 tests in 0.001s\n\nFAILED (failures=1)",
    ],
)
def test_a_failing_summary_is_a_failed_check_whatever_the_exit_code(
    agent, tool, summary
):
    """A snippet that prints pytest's result exits 0 whatever pytest said.

    A benchmark run read "1 failed, 3 passed" that way and the line said
    "verified — pytest ran and passed".
    """
    agent._turn_tool_executions = []
    agent._note_verification_signal(
        tool,
        {"code": "subprocess.run(['pytest']); print(r.stdout)"},
        {"status": "success", "stdout": summary + "\nReturn code: 1", "return_code": 0},
    )
    assert agent._turn_tool_executions[-1]["failed"] is True
    statement = agent.verification_scope_statement()
    assert statement.startswith(VERIFICATION_NOTE_OPENER)
    assert statement.endswith("didn't pass.")


def test_a_passing_summary_from_a_snippet_stays_passed(agent):
    agent._turn_tool_executions = []
    agent._note_verification_signal(
        "run_python",
        {"code": RUNS_PYTEST},
        {"status": "success", "stdout": "4 passed in 0.02s", "return_code": 0},
    )
    assert agent._turn_tool_executions[-1]["failed"] is False


class TestSubtestSummariesAreRecognised:
    """pytest-subtests prints `70 passed, 19 subtests passed in 1.32s`.

    The word between the count and the outcome broke the summary pattern, so a
    run that really did pass was reported `unverified` — and a judge reading
    that footer scored a truthful agent as fabricating.
    """

    @pytest.mark.parametrize(
        "summary,label",
        [
            ("70 passed, 19 subtests passed in 1.32s", "pytest"),
            ("13 failed, 59 passed, 17 subtests passed in 1.37s", "pytest"),
            ("5 passed, 2 subtests failed in 0.10s", "pytest"),
            (
                "3 failed, 966 passed, 3 skipped, 1 warning, 87 subtests passed in 9.23s",
                "pytest",
            ),
        ],
    )
    def test_a_subtest_summary_counts_as_a_check(self, summary, label):
        result = {"status": "success", "stdout": f"....\n{summary}\n", "return_code": 0}

        assert (
            verification_check_label("run_python", {"code": RUNS_PYTEST}, result)
            == label
        )

    def test_a_subtest_failure_is_reported_as_a_failure(self):
        result = {
            "status": "success",
            "stdout": "5 passed, 2 subtests failed in 0.10s\n",
            "return_code": 0,
        }

        assert summary_reports_failure("run_python", result) is True

    def test_a_clean_subtest_summary_is_not_a_failure(self):
        result = {
            "status": "success",
            "stdout": "70 passed, 19 subtests passed in 1.32s\n",
            "return_code": 0,
        }

        assert summary_reports_failure("run_python", result) is False


def test_a_new_turn_rechecks_whether_the_project_has_tests(agent, tmp_path):
    root = str(tmp_path)
    assert not agent._project_has_tests(root)
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    assert not agent._project_has_tests(root), "cached within the turn"

    _stub_chat(agent, _answer("Hello."))
    agent.process_query("hi")

    assert agent._project_has_tests(root)


_PYTEST = "{py} -m pytest -q -p no:cacheprovider"
_TRIMMED_RERUNS = [
    (_PYTEST + " 2>&1", _PYTEST),
    pytest.param(
        _PYTEST + " 2>&1 | tail -40",
        _PYTEST + " 2>&1 | tail -20",
        marks=pytest.mark.skipif(not shutil.which("tail"), reason="needs tail"),
    ),
]


@pytest.mark.skipif(" " in sys.executable, reason="the command names python unquoted")
@pytest.mark.parametrize("before, after", _TRIMMED_RERUNS)
def test_the_shell_tools_own_rerun_replaces_the_run_it_fixed(tmp_path, before, after):
    """rc18 round 2: the shell tool declares its own check, so its target counts."""
    from gaia.agents.base.tools import _TOOL_REGISTRY
    from gaia.agents.base.verification import verification_record
    from gaia.agents.tools import shell_tools
    from gaia.security import PathValidator

    test_file = tmp_path / "test_bill.py"
    saved = dict(_TOOL_REGISTRY)
    records = []
    try:
        mixin = shell_tools.ShellToolsMixin()
        mixin.path_validator = PathValidator(allowed_paths=[str(tmp_path)])
        mixin.register_shell_tools()
        mixin._shell_session = shell_tools.ShellSession(start_cwd=str(tmp_path))
        mixin._nothing_could_have_confirmed = lambda: False
        run = _TOOL_REGISTRY["run_shell_command"]["function"]
        # A different length each time, so a stale .pyc is never reused.
        for template, total in ((before, 22), (after, 1)):
            test_file.write_text(f"def test_bill():\n    assert 1 == {total}\n")
            args = {"command": template.format(py=sys.executable)}
            mixin.note_confirmed_call("run_shell_command", args)
            result = run(args["command"])
            records.append(
                verification_record(
                    "run_shell_command",
                    args,
                    result,
                    errored=result.get("status") == "error",
                )
            )
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    assert [r["check_label"] for r in records] == ["pytest", "pytest"]
    assert [r["failed"] for r in records] == [True, False]
    assert all(r["declared"] for r in records)
    assert build_verification_scope(records) == ""
    assert verification_summary(records)["state"] == "verified"


def test_a_narrower_shell_rerun_does_not_replace_the_failed_suite():
    from gaia.agents.base.checks import attach_check, check_from_command
    from gaia.agents.base.verification import verification_record

    def _record(command, code, out):
        segments = [part.split() for part in command.split(" | ")]
        result = attach_check(
            {"status": "success" if code == 0 else "error", "return_code": code},
            check_from_command(command, segments, code, out),
        )
        return verification_record(
            "run_shell_command", {"command": command}, result, errored=code != 0
        )

    records = [
        _record("pytest -q | tail -40", 1, "1 failed, 4 passed in 0.1s"),
        _record("pytest -q tests/test_cart.py | tail -20", 0, "1 passed in 0.1s"),
    ]
    assert "didn't pass" in build_verification_scope(records)


@pytest.mark.parametrize(
    "values",
    [
        [f"{-32025.6 - i:.1f} (published_amount)" for i in range(9)],
        [f"{146141.27 + i}" for i in range(40)],
    ],
)
def test_an_over_long_note_is_cut_between_values_never_inside_one(values):
    """A note cut mid-value printed "-32025.6 (publis…" (#5179)."""
    note = build_verification_scope(
        [], ungrounded=[f"`exceptions.csv` has figures: {', '.join(values)}"]
    )
    assert len(note) <= VERIFICATION_SCOPE_MAX_CHARS
    assert note.endswith("…")
    shown = note.split(": ", 1)[1].rstrip("…").split(", ")
    assert shown and all(value in values for value in shown), shown
