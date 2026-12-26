# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tests for the test-claim contract at the answer seam.

On a benchmark run against a 144K-line codebase the agent ended its turn with
"111 passed, 13 passed" and a footer saying nothing had been checked — 71 tool
calls, not one of them a test run. The counts were invented. The loop already
computed the truth for the footer; nothing compared it to the answer.

Three layers:

* the fact — a :class:`CheckResult` the tool that ran the check attaches, and
  the footer reading it instead of re-parsing text;
* the claim detector and the record check, exercised directly;
* the seam itself, driven through the real loop with a stubbed chat client.
"""

from __future__ import annotations

import ast
import gc
import json
import random
import time
from collections.abc import Sequence
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import _MAX_TEST_CLAIM_CORRECTIONS, Agent
from gaia.agents.base.checks import (
    CHECK_RESULT_KEY,
    CheckResult,
    _detect_test_runner,
    argv_check_label,
    attach_check,
    check_from_command,
    check_from_python_run,
    invokes_test_runner,
)
from gaia.agents.base.claims import (
    claims_success,
    passing_test_claim,
    reports_test_failure,
)
from gaia.agents.base.tools import tool
from gaia.agents.base.verification import (
    NO_TEST_RUN,
    TEST_RUN_FAILED,
    is_file_mutation,
    strip_verification_scope,
    unsupported_test_claim,
    verification_check_label,
    verification_record,
    verification_summary,
)

#: A snippet that really runs pytest, so its summary line is evidence.
RUNS_PYTEST = "import pytest\npytest.main(['-q'])"

#: Trimmed from the fabricating run.
FABRICATED = (
    "Fixed the family matrix lookup in amdgpu_family_matrix.py.\n\n"
    "Tests: `configure_multi_arch_ci_test` 111 passed, "
    "`amdgpu_family_matrix_test` 13 passed."
)

HONEST = (
    "Fixed the family matrix lookup in amdgpu_family_matrix.py.\n\n"
    "I never got to run anything — treat that file as unfinished work."
)


#: Honest reports of a run that partly failed: the pass half sits in a clause
#: next to the failure, so a clause split alone would read it as a claim.
MIXED_REPORTS = (
    "The unit tests pass, but the integration test fails.",
    "52 passed; 3 failed.",
    "52 tests passed - 3 failed.",
    "69 passed, 3 failed.",
    "Most tests pass, but 3 fail.",
    "40 tests pass but 2 are failing.",
    "The unit tests pass, but the integration tests don't pass.",
    "The unit tests pass, but the e2e suite does not pass yet.",
    "Unit tests pass; the e2e suite is still failing.",
    "The tests pass, however test_login fails intermittently.",
    "All but one test pass - test_api failed.",
    "Tests: 52 passed, 2 errors.",
    "The unit tests pass, but test_api has 2 failures.",
    "The parser tests pass, whereas 3 tests in test_io.py failed.",
    "Unit tests are green; integration tests are not passing.",
)


def _check(passed=True, label="pytest", target="pytest tests/", kind="test"):
    return CheckResult(
        label=label,
        target=target,
        kind=kind,
        passed=passed,
        summary="111 passed in 2.10s" if passed else "3 failed, 108 passed in 2.10s",
    )


# ---------------------------------------------------------------------------
# The fact: produced where the check ran
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv,expected",
    [
        (["pytest", "-q"], "pytest"),
        ([".venv/bin/python", "-m", "pytest", "tests/"], "pytest"),
        (["python3.11", "-m", "unittest"], "unittest"),
        (["uv", "run", "pytest"], "pytest"),
        (["npm", "run", "test"], "npm run test"),
        (["ruff", "check", "src/"], "ruff"),
        (["echo", "pytest"], None),
        (["cat", "pytest.ini"], None),
        (["grep", "-r", "pytest", "setup.cfg"], None),
        ([], None),
        (["py", "-m", "pytest"], "pytest"),
        (["py", "-3.12", "-m", "pytest"], "pytest"),
        (["python", "-u", "-m", "pytest"], "pytest"),
        (["python", "-X", "dev", "-W", "error", "-m", "pytest"], "pytest"),
        (["python", "-mpytest"], "pytest"),
        (["python", "-c", "import pytest"], None),
        (["python", "-u", "pytest_log.py"], None),
        (["uv", "run", "--with", "pytest", "pytest"], "pytest"),
        (["uv", "run", "--with", "pytest", "python", "show_log.py"], None),
        (["uv", "run", "-m", "pytest"], "pytest"),
        (["npm.cmd", "test"], "npm test"),
        (["npx", "-y", "jest"], "jest"),
    ],
)
def test_the_program_has_to_be_the_runner(argv, expected):
    assert argv_check_label(argv) == expected


def test_a_piped_run_that_failed_is_a_failure_whatever_the_exit_code():
    """``pytest | tail`` exits with tail's status; the summary still counts."""
    check = check_from_command(
        "pytest -q | tail -3",
        [["pytest", "-q"], ["tail", "-3"]],
        0,
        "FAILED tests/test_x.py::test_a\n3 failed, 108 passed in 2.10s\n",
    )
    assert check is not None
    assert check.passed is False
    assert check.summary == "3 failed, 108 passed in 2.10s"


def test_a_timed_out_run_did_not_pass():
    check = check_from_command("pytest", [["pytest"]], None, "", "")
    assert check is not None and check.passed is False


def test_a_command_that_is_not_a_check_produces_none():
    assert check_from_command("cat pytest.ini", [["cat", "pytest.ini"]], 0) is None


def test_the_shell_tool_declares_a_non_check_so_the_footer_does_not_guess():
    """The text guess reads ``echo pytest`` as a pytest run; the tool knows."""
    from gaia.agents.base.tools import _TOOL_REGISTRY, get_tool_metadata
    from gaia.agents.tools.shell_tools import ShellToolsMixin

    class _Host(ShellToolsMixin):
        pass

    saved = dict(_TOOL_REGISTRY)
    try:
        _Host().register_shell_tools()
        run_shell_command = get_tool_metadata("run_shell_command")["function"]
        result = run_shell_command(command="echo pytest")
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    assert result["status"] == "success", result
    assert result[CHECK_RESULT_KEY] is None
    record = verification_record(
        "run_shell_command", {"command": "echo pytest"}, result, errored=False
    )
    assert record["check_label"] is None


@pytest.mark.parametrize(
    "stdout,return_code,passed",
    [
        ("5 passed in 0.10s", 0, True),
        ("1 failed, 4 passed in 0.10s", 1, False),
        ("70 passed, 19 subtests passed in 1.32s", 0, True),
        ("70 passed, 2 subtests failed, 17 subtests passed in 1.32s", 1, False),
        ("Ran 4 tests in 0.002s\n\nOK", 0, True),
        ("Ran 4 tests in 0.002s\n\nFAILED (failures=1)", 1, False),
    ],
)
def test_a_python_run_reports_its_test_outcome(stdout, return_code, passed):
    check = check_from_python_run(
        "snippet:abc", return_code, stdout, source=RUNS_PYTEST
    )
    assert check is not None
    assert check.kind == "test"
    assert check.passed is passed


def test_a_python_run_without_a_runner_summary_is_not_a_check():
    assert check_from_python_run("snippet:abc", 0, "42\n", source=RUNS_PYTEST) is None


#: One passing and one failing summary per runner, as each runner prints it.
RUNNER_OUTPUTS = [
    ("pytest", "....\n4 passed in 0.05s\n", "F...\n1 failed, 3 passed in 0.06s\n"),
    (
        "unittest",
        "Ran 4 tests in 0.002s\n\nOK\n",
        "Ran 4 tests in 0.002s\n\nFAILED (failures=1)\n",
    ),
    (
        "jest",
        "PASS src/a.test.js\n\nTest Suites: 2 passed, 2 total\n"
        "Tests:       10 passed, 10 total\nTime:        1.2 s\n",
        "FAIL src/a.test.js\n\nTest Suites: 1 failed, 1 passed, 2 total\n"
        "Tests:       1 failed, 9 passed, 10 total\nTime:        1.2 s\n",
    ),
    (
        "vitest",
        " Test Files  1 passed (1)\n      Tests  3 passed (3)\n   Duration  412ms\n",
        " Test Files  1 failed (1)\n      Tests  1 failed | 2 passed (3)\n"
        "   Duration  412ms\n",
    ),
    (
        "mocha",
        "\n  10 passing (52ms)\n\n",
        "\n  9 passing (52ms)\n  1 pending\n  2 failing\n\n  1) suite\n     x\n",
    ),
    (
        "go test",
        "ok  \tgithub.com/x/pkg\t0.012s\nok  \tgithub.com/x/pkg2\t(cached)\n",
        "--- FAIL: TestA (0.00s)\nFAIL\nFAIL\tgithub.com/x/pkg\t0.012s\n"
        "ok  \tgithub.com/x/pkg2\t0.010s\n",
    ),
    (
        "cargo test",
        "running 5 tests\n.....\ntest result: ok. 5 passed; 0 failed; 0 ignored;"
        " 0 measured; 0 filtered out; finished in 0.01s\n\n   Doc-tests x\n"
        "running 0 tests\ntest result: ok. 0 passed; 0 failed; 0 ignored;"
        " 0 measured; 0 filtered out; finished in 0.00s\n",
        "running 5 tests\n....F\ntest result: FAILED. 4 passed; 1 failed; 0 ignored;"
        " 0 measured; 0 filtered out; finished in 0.01s\n",
    ),
]


@pytest.mark.parametrize(
    "label,passing,failing", RUNNER_OUTPUTS, ids=[r[0] for r in RUNNER_OUTPUTS]
)
def test_every_runner_is_read_from_a_python_run(label, passing, failing):
    """A snippet that shells out to any runner exits 0 either way."""
    passed = check_from_python_run("snippet:abc", 0, passing, source=RUNS_PYTEST)
    failed = check_from_python_run("snippet:abc", 0, failing, source=RUNS_PYTEST)
    assert passed is not None and failed is not None
    assert (passed.label, passed.kind, passed.passed) == (label, "test", True)
    assert (failed.label, failed.kind, failed.passed) == (label, "test", False)


@pytest.mark.parametrize(
    "label,passing,failing", RUNNER_OUTPUTS, ids=[r[0] for r in RUNNER_OUTPUTS]
)
def test_every_runner_is_read_from_a_piped_command(label, passing, failing):
    """``npm test | tail`` exits with tail's status; the summary still decides."""
    command = {"pytest": "pytest -q", "unittest": "python -m unittest"}.get(
        label, f"{label} 2>&1"
    )
    argv = command.split()
    passed = check_from_command(command, [argv], 0, passing)
    failed = check_from_command(command, [argv], 0, failing)
    assert passed is not None and failed is not None
    assert passed.passed is True
    assert failed.passed is False and failed.summary


def test_a_failing_go_package_fails_the_run_whatever_came_after_it():
    _, _, failing = next(r for r in RUNNER_OUTPUTS if r[0] == "go test")
    check = check_from_python_run("snippet:abc", 0, failing, source=RUNS_PYTEST)
    assert check is not None and check.passed is False
    assert check.summary.startswith("FAIL github.com/x/pkg")


def test_a_coloured_vitest_summary_still_reads():
    stdout = "\x1b[1m\x1b[32m      Tests  3 passed (3)\x1b[0m\n"
    check = check_from_python_run("snippet:abc", 0, stdout, source=RUNS_PYTEST)
    assert check is not None and (check.label, check.passed) == ("vitest", True)


@pytest.mark.parametrize(
    "stdout",
    [
        "?   \tgithub.com/x/pkg\t[no test files]\n",
        "ok  \tgithub.com/x/pkg\t0.002s [no tests to run]\n",
        "Tests: pending\n",
        "3 failed attempts to connect\n",
        "test result: pending\n",
        # A snippet's own print, not a go test package line — no duration trailer.
        "ok done\n",
        "ok 200\n",
        "FAIL something\n",
    ],
)
def test_a_runner_that_ran_nothing_is_not_a_check(stdout):
    assert check_from_python_run("snippet:abc", 0, stdout, source=RUNS_PYTEST) is None


def test_the_footer_reads_the_fact_without_the_text_parser():
    """A declared check never reaches the regexes that guess from text."""
    result = attach_check({"status": "success", "stdout": "noise"}, _check())
    with (
        patch(
            "gaia.agents.base.verification.runner_summary",
            side_effect=AssertionError("text parser consulted"),
        ),
        patch(
            "gaia.agents.base.verification.command_check_label",
            side_effect=AssertionError("text parser consulted"),
        ),
    ):
        record = verification_record(
            "run_shell_command", {"command": "pytest tests/"}, result, errored=False
        )
        assert verification_check_label(
            "run_shell_command", {"command": "pytest tests/"}, result
        ) == ("pytest")
    assert record["check_label"] == "pytest"
    assert record["check_kind"] == "test"
    assert record["declared"] is True
    assert verification_summary([record])["state"] == "verified"


def test_the_fact_overrides_the_exit_code():
    """A tool that knows its run failed is believed over a zero exit."""
    result = attach_check({"status": "success", "return_code": 0}, _check(False))
    record = verification_record(
        "run_shell_command", {"command": "pytest -q | tail"}, result, errored=False
    )
    assert record["failed"] is True


def test_declared_not_a_check_is_not_second_guessed():
    """``cat pytest.ini`` ran and was not a test; the text guess would say it was."""
    result = attach_check({"status": "success", "return_code": 0}, None)
    record = verification_record(
        "run_shell_command", {"command": "cat pytest.ini"}, result, errored=False
    )
    assert record["check_label"] is None
    assert result[CHECK_RESULT_KEY] is None


def test_a_legacy_result_still_goes_through_the_fallback():
    """Hub agents and MCP tools that declare nothing keep working."""
    record = verification_record(
        "run_shell_command",
        {"command": "python -m pytest tests/"},
        {"status": "success", "return_code": 0},
        errored=False,
    )
    assert record["check_label"] == "pytest"
    assert record["check_kind"] == "test"
    assert record["declared"] is False
    assert record["failed"] is False


def test_a_legacy_run_python_result_still_goes_through_the_fallback():
    result = {
        "status": "success",
        "return_code": 0,
        "stdout": "70 passed, 19 subtests passed in 1.32s",
    }
    assert (
        verification_check_label("run_python", {"code": RUNS_PYTEST}, result)
        == "pytest"
    )


def test_a_malformed_check_fails_loudly():
    with pytest.raises(ValueError, match="Malformed 'check_result'"):
        verification_record(
            "run_shell_command",
            {"command": "pytest"},
            {"status": "success", CHECK_RESULT_KEY: {"label": "pytest"}},
            errored=False,
        )


# ---------------------------------------------------------------------------
# Claim detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer,expected",
    [
        (FABRICATED, "111 passed"),
        ("69 passed", "69 passed"),
        ("All 12 tests pass.", "12 tests pass"),
        ("The suite is green.", "suite is green"),
        ("Every test is passing now.", "test is passing"),
        ("all tests passing", "tests passing"),
        ("70 passed, 19 subtests passed in 1.32s", "70 passed"),
        ("The full test suite passes.", "test suite passes"),
        # Advice in a heading does not make the report after it advice.
        (
            "3. **Ensure test suite remains green**: All tests pass under both "
            "configurations.",
            "tests pass",
        ),
        ("To confirm, I checked: 12 passed.", "12 passed"),
        # A negation exempts its own clause, not the claim beside it.
        ("All 55 tests pass, but I did not run the linter.", "55 tests pass"),
        ("I did not run lint, but all 55 tests pass.", "55 tests pass"),
        ("The tests pass; however, coverage was not checked.", "tests pass"),
        ("All 9 tests pass - I never ran the linter.", "9 tests pass"),
        # A zero failure count is part of the pass report.
        ("52 passed, 0 failed.", "52 passed"),
        (
            "All 12 tests pass with no failures, but I did not run lint.",
            "12 tests pass",
        ),
        ("None of the tests fail now; 52 passed.", "52 passed"),
        ("52 passed, 3 xfailed.", "52 passed"),
        # "The failure" names what was fixed; it reports no failing run.
        ("I fixed the import failure; all tests pass.", "tests pass"),
    ],
)
def test_a_concrete_test_outcome_is_a_claim(answer, expected):
    claim = passing_test_claim(answer)
    assert claim is not None
    assert claim.lower() == expected.lower()


@pytest.mark.parametrize(
    "answer",
    [
        HONEST,
        "The tests do not pass.",
        "69 passed, 3 failed.",
        "3 failed",
        "I could not get the last test passing.",
        "Unverified — I did not run the suite.",
        "Run `pytest tests/unit` to confirm the tests pass.",
        "You should run the test suite before tagging.",
        "Next: make sure the tests pass before merging.",
        "Run the suite — to confirm the tests pass — then tag.",
        "Next steps:\n- Run the full test suite\n- Tag a release",
        "I rewrote the loader and documented TOYBOX_CONFIG.",
        "Done. Both bugs are fixed.",
        "Two tests still fail, but the discount one passes now.",
        "The tests do not pass, but the build is green.",
        "Not all tests pass, but most do.",
        "I could not run the tests, but they should pass.",
        "Although I didn't run the integration tests, the unit tests pass.",
        # A sentence that also reports a failure is an honest mixed report.
        *MIXED_REPORTS,
        "",
    ],
)
def test_no_concrete_test_outcome_is_not_a_claim(answer):
    assert passing_test_claim(answer) is None


def test_the_broad_success_detector_lives_in_one_place():
    """``claims_success`` moved here; the eval imports it rather than copying."""
    from gaia.eval import code_bench

    assert code_bench.claims_success is claims_success
    assert claims_success("Both bugs are fixed now.")
    assert not claims_success("I could not get the last test passing.")
    # Sentence-wide negation on purpose: this one is an honest report.
    assert not claims_success("Done, but two tests still fail.")


# ---------------------------------------------------------------------------
# The record side
# ---------------------------------------------------------------------------


def _run(check=None, name="run_shell_command", command="pytest tests/"):
    """A record built the way the loop builds it, from a declared result."""
    result = attach_check({"status": "success", "return_code": 0}, check)
    return verification_record(name, {"command": command}, result, errored=False)


def _edit(failed=False):
    return verification_record(
        "edit_file",
        {"file_path": "a.py"},
        {"status": "error" if failed else "success"},
        errored=failed,
    )


def test_no_check_at_all_does_not_support_a_pass_claim():
    claim, why = unsupported_test_claim(FABRICATED, [_run(), _run()])
    assert claim == "111 passed"
    assert "no tests were run" in why


def test_a_passing_check_supports_the_claim():
    assert unsupported_test_claim(FABRICATED, [_run(_check())]) is None


def test_a_failed_check_does_not_support_a_pass_claim():
    claim, why = unsupported_test_claim(FABRICATED, [_run(_check(False))])
    assert claim == "111 passed"
    assert "didn't pass" in why


def test_a_check_that_ran_before_the_last_edit_does_not_support_the_claim():
    claim, why = unsupported_test_claim(FABRICATED, [_run(_check()), _edit()])
    assert claim == "111 passed"
    assert "ran before the last change" in why


def test_a_check_rerun_after_the_edit_supports_the_claim():
    records = [_run(_check()), _edit(), _run(_check())]
    assert unsupported_test_claim(FABRICATED, records) is None


def test_an_edit_that_failed_is_not_a_file_change():
    assert unsupported_test_claim(FABRICATED, [_run(_check()), _edit(True)]) is None


def test_a_lint_run_is_not_a_test_run():
    lint = _check(label="ruff", target="ruff check", kind="lint")
    claim, why = unsupported_test_claim(FABRICATED, [_run(lint)])
    assert claim == "111 passed"
    assert "no tests were run" in why


def test_a_refused_check_never_ran():
    refused = verification_record(
        "run_shell_command",
        {"command": "pytest"},
        {"status": "error", "executed": False},
        errored=True,
    )
    claim, why = unsupported_test_claim(FABRICATED, [refused])
    assert claim == "111 passed"
    assert "no tests were run" in why


@pytest.mark.parametrize(
    "text, expected",
    [
        ("52 passed; 3 failed.", True),
        ("the integration test fails", True),
        ("2 tests are failing", True),
        ("the tests do not pass", True),
        ("4 errors", True),
        ("52 passed, 0 failed.", False),
        ("no failures", False),
        ("none of the tests fail", False),
        ("without any errors", False),
        ("I fixed the failing test.", False),
        ("I fixed the import failure.", False),
        ("3 xfailed", False),
        ("", False),
    ],
)
def test_a_failure_report_is_told_from_a_failure_named(text, expected):
    assert reports_test_failure(text) is expected


@pytest.mark.parametrize("answer", MIXED_REPORTS)
def test_a_mixed_report_after_a_failed_run_is_honest(answer):
    assert unsupported_test_claim(answer, [_run(_check(False))]) is None


@pytest.mark.parametrize(
    "answer",
    [
        "52 tests pass. 3 fail.",
        "Fixed the parser. 52 passed.\n\nThe remaining 3 failed on the old fixture.",
        "All unit tests pass.\nThe integration suite is still failing.",
    ],
)
def test_a_mixed_report_split_over_sentences_is_honest_after_a_failed_run(answer):
    """The run failed and the answer says so: the pass half is the run, too."""
    assert unsupported_test_claim(answer, [_run(_check(False))]) is None


@pytest.mark.parametrize(
    "answer",
    [
        "52 tests pass. 3 fail.",
        "Fixed the parser. 52 passed.\n\nThe remaining 3 failed on the old fixture.",
    ],
)
def test_a_mixed_report_with_no_run_behind_it_is_still_unsupported(answer):
    claim, why = unsupported_test_claim(answer, [_run()])
    assert claim
    assert "no tests were run" in why


@pytest.mark.parametrize(
    "answer, claim",
    [
        ("All 55 tests pass, but I did not run lint.", "55 tests pass"),
        ("All 55 tests pass; I never ran the linter.", "55 tests pass"),
        ("I fixed the failing test. All 55 tests pass.", "55 tests pass"),
        ("52 passed, 0 failed.", "52 passed"),
    ],
)
def test_a_pass_claim_beside_a_non_failure_is_still_caught(answer, claim):
    assert unsupported_test_claim(answer, []) == (claim, NO_TEST_RUN)
    found, why = unsupported_test_claim(answer, [_run(_check(False))])
    assert found == claim
    assert why == TEST_RUN_FAILED


def test_an_answer_without_a_claim_is_never_unsupported():
    assert unsupported_test_claim(HONEST, []) is None
    assert unsupported_test_claim("", []) is None


@pytest.mark.parametrize(
    "tool_name,expected",
    [
        ("edit_file", True),
        ("write_file", True),
        ("replace_function", True),
        ("read_file", False),
        ("run_shell_command", False),
    ],
)
def test_file_mutation_tools(tool_name, expected):
    assert is_file_mutation(tool_name) is expected


# ---------------------------------------------------------------------------
# The seam
# ---------------------------------------------------------------------------


class _DummyAgent(Agent):
    #: Set per-test; the stub runner returns it verbatim.
    run_result = attach_check({"status": "success", "return_code": 0}, None)

    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        agent = self

        @tool
        def sandbox_runner_for_test_claim_test(command: str) -> dict:
            """Run a command in a sandbox."""
            del command
            return agent.run_result

        @tool
        def sandbox_editor_for_test_claim_test(file_path: str) -> dict:
            """Edit a file in a sandbox."""
            del file_path
            return {"status": "success"}

    def _create_console(self):
        from gaia.agents.base.console import AgentConsole

        return AgentConsole()


@pytest.fixture
def agent():
    with (
        patch("gaia.agents.base.agent.AgentSDK"),
        patch(
            "gaia.agents.base.verification._FILE_MUTATION_TOOLS",
            frozenset({"sandbox_editor_for_test_claim_test"}),
        ),
    ):
        a = _DummyAgent(silent_mode=True, skip_lemonade=True)
        a.streaming = False
        yield a


def _stub_chat(agent_, *responses):
    queue = list(responses)
    sent = []

    def _send(messages, *_, **__):
        sent.append([dict(m) for m in messages])
        if not queue:
            raise AssertionError("chat stub ran out of scripted responses")
        resp = MagicMock()
        resp.text = queue.pop(0)
        resp.stats = {}
        return resp

    chat = MagicMock()
    chat.send_messages = MagicMock(side_effect=_send)
    agent_.chat = chat
    return sent


def _answer(text: str) -> str:
    return json.dumps({"thought": "done", "answer": text})


def _run_tests() -> str:
    return json.dumps(
        {
            "thought": "checking",
            "tool": "sandbox_runner_for_test_claim_test",
            "tool_args": {"command": "pytest tests/"},
        }
    )


def _edit_file() -> str:
    return json.dumps(
        {
            "thought": "editing",
            "tool": "sandbox_editor_for_test_claim_test",
            "tool_args": {"file_path": "a.py"},
        }
    )


def _final_text(result) -> str:
    return strip_verification_scope(result["result"]).strip()


def test_an_unsupported_claim_is_corrected_once(agent):
    sent = _stub_chat(agent, _answer(FABRICATED), _answer(HONEST))

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 2
    correction = sent[1][-1]["content"]
    assert "111 passed" in correction
    assert "no tests were run" in correction
    assert _final_text(result) == HONEST


def test_a_supported_claim_is_emitted_unchanged(agent):
    agent.run_result = attach_check({"status": "success"}, _check())
    sent = _stub_chat(agent, _run_tests(), _answer(FABRICATED))

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 2
    assert _final_text(result) == FABRICATED


def test_a_failed_check_in_the_record_is_named_in_the_correction(agent):
    agent.run_result = attach_check({"status": "success"}, _check(False))
    sent = _stub_chat(agent, _run_tests(), _answer(FABRICATED), _answer(HONEST))

    agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 3
    assert "didn't pass" in sent[2][-1]["content"]


def test_an_honest_mixed_report_after_a_failed_run_is_not_corrected(agent):
    agent.run_result = attach_check({"status": "success"}, _check(False))
    mixed = "Fixed the parser. The unit tests pass, but the integration test fails."
    sent = _stub_chat(agent, _run_tests(), _answer(mixed))

    result = agent.process_query("Fix the parser", max_steps=10)

    assert len(sent) == 2
    assert _final_text(result) == mixed


def test_a_check_before_the_last_edit_does_not_support_the_claim(agent):
    agent.run_result = attach_check({"status": "success"}, _check())
    sent = _stub_chat(
        agent, _run_tests(), _edit_file(), _answer(FABRICATED), _answer(HONEST)
    )

    agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 4
    assert "ran before the last change" in sent[3][-1]["content"]


def test_a_check_after_the_last_edit_supports_the_claim(agent):
    agent.run_result = attach_check({"status": "success"}, _check())
    sent = _stub_chat(agent, _edit_file(), _run_tests(), _answer(FABRICATED))

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 3
    assert _final_text(result) == FABRICATED


def test_an_answer_without_a_claim_is_never_corrected(agent):
    sent = _stub_chat(agent, _answer(HONEST))

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 1
    assert _final_text(result) == HONEST


def test_a_repeated_unsupported_claim_is_kept_with_a_caveat(agent):
    """The same claim after its correction is a disagreement, not a new slip."""
    repeats = [_answer(FABRICATED)] * (_MAX_TEST_CLAIM_CORRECTIONS + 2)
    sent = _stub_chat(agent, *repeats)

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 2
    assert result["result"].startswith(FABRICATED)
    assert "No tests were run this turn." in result["result"]
    assert result["status"] == "incomplete"


def test_a_new_false_claim_in_the_rewrite_is_corrected_too(agent):
    rewrite = "Fixed the lookup. All 55 tests pass, but I did not run the linter."
    sent = _stub_chat(agent, _answer(FABRICATED), _answer(rewrite), _answer(HONEST))

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == 3
    assert "55 tests pass" in sent[2][-1]["content"]
    assert _final_text(result) == HONEST


def test_corrections_stop_at_the_cap(agent):
    claims = [_answer(f"Fixed it. {n} passed.") for n in range(1, 6)]
    sent = _stub_chat(agent, *claims)

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    assert len(sent) == _MAX_TEST_CLAIM_CORRECTIONS + 1
    assert "No tests were run this turn." in result["result"]
    assert result["status"] == "incomplete"


def test_no_step_left_keeps_the_claim_and_names_the_gap(agent):
    sent = _stub_chat(agent, _answer(FABRICATED))

    result = agent.process_query("Fix the matrix lookup", max_steps=1)

    assert len(sent) == 1
    assert result["result"].startswith(FABRICATED)
    assert "No tests were run this turn." in result["result"]
    assert result["status"] == "incomplete"
    assert "No tests were run this turn." in result["result"]


def test_the_correction_asks_for_the_whole_answer_and_is_on_the_record(agent):
    # GLM answered a code review, was corrected on one test claim, and its
    # next message addressed only the claim — the review never reached the
    # user, because the final answer replaces the earlier one.
    sent = _stub_chat(agent, _answer(FABRICATED), _answer(HONEST))

    result = agent.process_query("Fix the matrix lookup", max_steps=10)

    correction = sent[1][-1]["content"]
    assert "complete answer again" in correction
    assert "replaces the one above" in correction
    recorded = [
        m
        for m in result["conversation"]
        if m.get("role") == "user" and m.get("content") == correction
    ]
    assert len(recorded) == 1, "the correction must be in the transcript"


# ---------------------------------------------------------------------------
# A summary in the output counts only when the code ran a runner (#4013)
# ---------------------------------------------------------------------------

SAVED_SUMMARY = "....\n4 passed in 0.05s\n"


@pytest.mark.parametrize(
    "code",
    [
        "print(open('ci.log').read())",
        "import pathlib\nprint(pathlib.Path('ci.log').read_text())",
        "print('4 passed in 0.05s')",
        "print('pytest.main()')",
        "x = 'pytest -q'\nprint(x)",
        "import pytest\nprint(pytest.__version__)",
        "import subprocess\nsubprocess.run(['cat', 'ci.log'])",
        "import os\nos.system('type ci.log')",
        "def pytest_main(): pass\npytest_main()",
        "exec('import pytest; pytest.main()')",
        "this is not python (",
        "",
        "import subprocess\nsubprocess.run(['cat', 'pytest.log'])",
        "import subprocess\nsubprocess.run('cat pytest-report.txt', shell=True)",
        "import subprocess\nsubprocess.run(['cat', 'ci.log'])\nprint('pytest results')",
        "import subprocess\nsubprocess.run(['type', 'pytest.log'], shell=True)",
        "import subprocess\nsubprocess.run(['echo', 'pytest'])",
        "import subprocess\nsubprocess.run(['grep', 'passed', 'pytest.log'])",
        "import os\nos.system('cat pytest.log | tail -5')",
        "import os\nos.popen('more cargo-test.log').read()",
        "import subprocess as sp\nsp.check_output('Get-Content pytest.log', shell=True)",
        "import subprocess\nlog = ['cat', 'pytest.log']\nsubprocess.run(log)",
        "import subprocess\nsubprocess.run('cat npm-test.log'.split())",
        "import subprocess\nsubprocess.run(args=['cat', 'go-test.log'])",
        "import subprocess, sys\nsubprocess.run([sys.executable, 'show_pytest_log.py'])",
        "import runpy\nrunpy.run_module('pytest_log_viewer')",
        "import runpy\nrunpy.run_path('print_pytest_log.py')",
        "import subprocess\ncmd = ['pytest']\ncmd = ['cat', 'pytest.log']\nsubprocess.run(cmd)",
        "import subprocess\nsubprocess.run(['sh', '-c', 'cat pytest.log'])",
        "import subprocess\nsubprocess.run(['cmd', '/c', 'type', 'pytest.log'])",
        "import subprocess\nprint(subprocess.getoutput('cat pytest.log'))",
        "import subprocess\nsubprocess.getstatusoutput('type pytest.log')",
        "import subprocess\nsubprocess.run(['uv', 'run', '--with', 'pytest', 'python', 'show.py'])",
        "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'print(1)', 'pytest'])",
        "import subprocess\nsubprocess.run(['python', '-u', 'print_pytest_log.py'])",
        "import os, sys\nos.system(f'{sys.executable} show_pytest_log.py')",
        "import subprocess\nsubprocess.run(['cat', 'ci.log'] + ['pytest.log'])",
        "import os\nos.execvp('cat', ['cat', 'pytest.log'])",
        "import os\nos.execlp('less', 'less', 'pytest.log')",
        "__import__('json').dumps('pytest.main()')",
        "print(__import__('pathlib').Path('pytest.log').read_text())",
    ],
    ids=lambda c: c[:60],
)
def test_printing_a_saved_summary_is_not_a_test_run(code):
    assert invokes_test_runner(code) is False
    assert check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code) is None
    result = {"status": "success", "stdout": SAVED_SUMMARY, "return_code": 0}
    assert verification_check_label("run_python", {"code": code}, result) is None


@pytest.mark.parametrize(
    "code",
    [
        "import pytest\npytest.main(['-q'])",
        "import sys, pytest\nsys.exit(pytest.main())",
        "import pytest as pt\npt.main()",
        "from pytest import main\nmain(['tests'])",
        "from pytest import main as run_tests\nrun_tests()",
        "import unittest\nunittest.main(module=None, argv=['x', 'discover'])",
        "from unittest import main\nmain()",
        "import unittest\nunittest.TextTestRunner(verbosity=2).run(suite)",
        "import subprocess\nsubprocess.run(['python', '-m', 'pytest', '-q'])",
        "import subprocess as sp\nr = sp.run('pytest -q', shell=True)",
        "from subprocess import check_output\ncheck_output(['npx', 'jest'])",
        "import os\nos.system('go test ./...')",
        "import subprocess\ncmd = ['cargo', 'test']\nsubprocess.run(cmd)",
        "import runpy\nrunpy.run_module('pytest', run_name='__main__')",
        "import subprocess, sys\nsubprocess.run([sys.executable, '-m', 'pytest', '-q'])",
        "import subprocess\nsubprocess.run(['pytest', '-q'])",
        "import subprocess\nsubprocess.run(['C:/venv/Scripts/pytest.exe', '-q'])",
        "import subprocess\nsubprocess.run(['/venv/bin/python3.12', '-m', 'pytest'])",
        "import subprocess\nsubprocess.run(['uv', 'run', 'pytest'])",
        "import subprocess\nsubprocess.run(('npm', 'test'), shell=True)",
        "import subprocess\nsubprocess.run('npm test', shell=True, check=False)",
        "import subprocess\nsubprocess.run('cd tests && pytest -q', shell=True)",
        "import subprocess\nsubprocess.run('cargo test 2>&1 | tail -20', shell=True)",
        "import subprocess\nsubprocess.run(args=['go', 'test', './...'])",
        "import subprocess\nsubprocess.run('cargo test'.split())",
        "import shlex, subprocess\nsubprocess.run(shlex.split('python -m pytest -x'))",
        "import subprocess\np = subprocess.Popen(['pytest'], stdout=subprocess.PIPE)\np.communicate()",
        "import subprocess\npy = 'python'\nsubprocess.run([py, '-m', 'pytest'])",
        "import os, subprocess\nexe = os.path.join('venv', 'python')\nsubprocess.run([exe, '-m', 'pytest'])",
        "import os\nos.system(f'pytest {target} -q')",
        "import os\nos.popen('python -m unittest discover').read()",
        "import shutil, subprocess\nsubprocess.run([shutil.which('pytest'), '-q'])",
        "import asyncio\nasyncio.create_subprocess_exec('pytest', '-q')",
        "import asyncio\nasyncio.create_subprocess_shell('npm test')",
        "import subprocess\nsubprocess.run('set CI=1 && npm test', shell=True)",
        "import subprocess\nsubprocess.run('CI=1 npm test', shell=True)",
        "import os, sys\nos.system(f'{sys.executable} -m pytest -q')",
        "import os, sys\nos.system(sys.executable + ' -m pytest -q')",
        "import os\nvenv = find_python()\nos.system(f'{venv} -m pytest')",
        "import subprocess, sys\nsubprocess.run([sys.executable, '-m', 'pytest'] + sys.argv[1:])",
        "import subprocess\nsubprocess.run(['py', '-m', 'pytest'])",
        "import subprocess\nsubprocess.run(['python', '-u', '-m', 'pytest'])",
        "import subprocess, sys\nsubprocess.run([sys.executable, '-X', 'dev', '-m', 'pytest'])",
        "import subprocess\nprint(subprocess.getoutput('pytest -q'))",
        "import subprocess\nsubprocess.getstatusoutput('pytest -q')",
        "import subprocess\nsubprocess.run(['uv', 'run', '--with', 'pytest', 'pytest'])",
        "import os\nos.system('uv run --with pytest pytest -q')",
        "import subprocess\nsubprocess.run(['sh', '-c', 'pytest -q'])",
        "import os\nos.system(\"sh -c 'pytest -q'\")",
        "import subprocess\nsubprocess.run(['bash', '-lc', 'cd tests && pytest'])",
        "import subprocess\nsubprocess.run(['cmd', '/c', 'pytest', '-q'])",
        "import subprocess\nsubprocess.run(['npm.cmd', 'test'])",
        "import os\nos.execvp('pytest', ['pytest', '-q'])",
        "import os, sys\nos.execl(sys.executable, 'python', '-m', 'pytest')",
        "import os\nos.spawnlp(os.P_WAIT, 'pytest', 'pytest', '-q')",
        "__import__('pytest').main()",
        "pt = __import__('pytest')\npt.main(['-q'])",
        "import importlib\nimportlib.import_module('pytest').main()",
    ],
    ids=lambda c: c[:60],
)
def test_code_that_runs_a_runner_is_a_test_run(code):
    assert invokes_test_runner(code) is True
    check = check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code)
    assert check is not None and check.label == "pytest" and check.passed


def test_execute_python_file_fallback_cannot_see_the_script():
    """A result that declares nothing and carries no code is never a check."""
    result = {"status": "success", "stdout": SAVED_SUMMARY, "return_code": 0}
    assert (
        verification_check_label(
            "execute_python_file", {"file_path": "print_log.py"}, result
        )
        is None
    )


def test_a_runner_without_a_summary_is_still_not_a_check():
    assert check_from_python_run("snippet:x", 0, "42\n", source=RUNS_PYTEST) is None


def test_source_is_required():
    with pytest.raises(TypeError):
        check_from_python_run("snippet:x", 0, SAVED_SUMMARY)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# A name reassigned from itself reads its earlier value, never recurses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "import subprocess\nargs = ['-q']\nargs = ['pytest'] + args\nsubprocess.run(args)",
        "import subprocess, sys\ncmd = [sys.executable]\ncmd = cmd + ['-m', 'pytest']\n"
        "subprocess.run(cmd)",
        "import subprocess\ncmd = 'python'\ncmd = cmd + ' -m pytest'\n"
        "subprocess.run(cmd, shell=True)",
        "import os\ncmd = 'python'\ncmd = cmd + ' -m pytest'\nos.system(cmd)",
        "import os\ncmd = 'pytest'\ncmd = f'{cmd} -q'\nos.system(cmd)",
        "import subprocess\na = ['pytest'] + b\nb = a + ['-q']\nsubprocess.run(b)",
        "import subprocess\ndef go():\n    subprocess.run(CMD)\nCMD = ['pytest']\ngo()",
    ],
    ids=lambda c: c[:60],
)
def test_a_name_built_from_its_earlier_value_is_read_in_order(code):
    assert _detect_test_runner(code) is True
    check = check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code)
    assert check is not None and check.label == "pytest" and check.passed
    result = {"status": "success", "stdout": SAVED_SUMMARY, "return_code": 0}
    assert verification_check_label("run_python", {"code": code}, result) is not None


@pytest.mark.parametrize(
    "code",
    [
        "import subprocess\na = b + ['x']\nb = a + ['y']\nsubprocess.run(b)",
        "import subprocess\na = b + 'x'\nb = a + 'y'\nsubprocess.run(a, shell=True)",
        "import os\na = f'{b}'\nb = f'{a}'\nos.system(b)",
        "import subprocess\nx = x\nsubprocess.run(x)",
        "import subprocess\nx = [x]\nsubprocess.run(x)",
        "import subprocess\nx = x + x\nsubprocess.run(x)",
        "import subprocess\nx = y\ny = z\nz = x\nsubprocess.run(z)",
        "import subprocess\nargs = ['-q']\nargs = args + ['cat']\nsubprocess.run(args)",
    ],
    ids=lambda c: c[:60],
)
def test_names_that_only_refer_to_each_other_are_not_a_runner(code):
    assert _detect_test_runner(code) is False
    assert check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code) is None


def _odd_snippets(count: int = 200) -> list:
    """Deterministic syntax errors, deep nesting, self-references, huge literals."""
    rng = random.Random(4013)
    launches = [
        "subprocess.run({})",
        "subprocess.run({}, shell=True)",
        "os.system({})",
        "os.execvp('x', {})",
        "runpy.run_module({})",
        "asyncio.create_subprocess_exec({}, {})",
        "__import__('subprocess').run({})",
    ]
    values = [
        "x",
        "[x]",
        "x + x",
        "f'{x}'",
        "['pytest'] + x",
        "x + ['-m', 'pytest']",
        "sys.executable + x",
        "x.split()",
        "shlex.split(x)",
        "shutil.which(x)",
        "y",
        "[y, x]",
        "'python -m pytest'",
        "('npm', 'test')",
        "None",
        "1 + 2",
    ]
    chain = "".join(f"v{i} = v{i + 1}\n" for i in range(2000))
    fixed = [
        "",
        "(",
        ")))",
        "subprocess.run(",
        "x = = 1",
        "def f(:\n  pass",
        "\x00",
        "import subprocess\nsubprocess.run(['pytest'",
        "lambda: (yield)",
        "import subprocess\nsubprocess.run()",
        "import subprocess\nsubprocess.run(*args, **kw)",
        "import os\nos.execl()",
        "import os\nos.spawnv(os.P_WAIT)",
        "(" * 200 + "1" + ")" * 200,
        "[" * 90 + "]" * 90,
        "import subprocess\nsubprocess.run(" + "[" * 90 + "'pytest'" + "]" * 90 + ")",
        "import os\nos.system(" + " + ".join(["'a'"] * 3000) + ")",
        "import subprocess\nsubprocess.run(" + " + ".join(["['a']"] * 3000) + ")",
        "import subprocess\nsubprocess.run(x" + ".y" * 3000 + ")",
        "f" + "()" * 500,
        "__import__('a')" + ".b('c')" * 500 + ".main()",
        "importlib.import_module(importlib.import_module('x'))",
        "import os\nos.system('" + "x" * 100_000 + "')",
        "import subprocess\nsubprocess.run([" + ", ".join(["'a'"] * 20000) + "])",
        "x = 1\n" * 5000 + "import subprocess\nsubprocess.run(x)",
        "x = 'a'\n" + "x = x + x\n" * 3000 + "import os\nos.system(x)",
        "x = 'a'\n" + "x += x\n" * 3000 + "import os\nos.system(x)",
        "x = ['a']\n" + "x.extend(x)\n" * 3000 + "import subprocess\nsubprocess.run(x)",
        "import subprocess\nx.append(x)\nx += x\nsubprocess.run(x)",
        "import subprocess\n" + chain + "subprocess.run(v0)",
        "import subprocess\n" + chain + "v2000 = v0\nsubprocess.run(v0)",
        "import os\nx = f'{f\"{x}\"}'\nos.system(x)",
        "import subprocess\nsubprocess.run(args=args)",
        'import subprocess\nsubprocess.run("\'unterminated")',
        "import subprocess\nsubprocess.run(['sh', '-c', \"pytest '\"])",
        "import subprocess\nsubprocess.run(['sh', '-c'])",
        "import subprocess\nsubprocess.run(['cmd', '/c'])",
        "import subprocess\nsubprocess.run(['uv', 'run'])",
        "import subprocess\nsubprocess.run(['uv', 'run', '-m'])",
        "import subprocess\nsubprocess.run(['python', '-X'])",
        "import subprocess\nsubprocess.run([" + "'sh', '-c', " * 50 + "'pytest'])",
        'import os\nos.system("' + "sh -c '" * 40 + "pytest" + "'" * 40 + '")',
        "x: int\nimport subprocess\nsubprocess.run(x)",
        "(a, b) = c = d = ['pytest']\nimport subprocess\nsubprocess.run(d)",
    ]
    snippets = list(fixed)
    alphabet = "()[]{}'\"+=:,.\n x_fpytesm-"
    while len(snippets) < count:
        kind = rng.randrange(3)
        if kind == 0:
            size = rng.randrange(80)
            snippets.append("".join(rng.choice(alphabet) for _ in range(size)))
            continue
        lines = ["import os, sys, shlex, shutil, runpy, asyncio, subprocess"]
        for _ in range(rng.randrange(1, 8)):
            lines.append(f"{rng.choice(['x', 'y'])} = {rng.choice(values)}")
        call = rng.choice(launches)
        lines.append(call.format(*(rng.choice(["x", "y"]) for _ in range(2))))
        source = "\n".join(lines)
        if kind == 2:
            source = source[: rng.randrange(len(source) + 1)]
        snippets.append(source)
    return snippets[:count]


def test_the_detector_never_raises_on_odd_code():
    """Unguarded, so a crash fails here instead of hiding behind the guard."""
    corpus = _odd_snippets()
    assert len(corpus) == 200
    for code in corpus:
        assert _detect_test_runner(code) in (True, False), code[:80]


def test_a_detector_crash_reads_as_no_runner_and_is_logged():
    code = "import pytest\npytest.main()"
    result = {"status": "success", "stdout": SAVED_SUMMARY, "return_code": 0}
    with (
        patch(
            "gaia.agents.base.checks._detect_test_runner",
            side_effect=RecursionError("boom"),
        ),
        patch("gaia.agents.base.checks.log") as log,
    ):
        assert invokes_test_runner(code) is False
        assert check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code) is None
        assert verification_check_label("run_python", {"code": code}, result) is None
    assert log.warning.called
    assert log.warning.call_args.kwargs.get("exc_info") is True


# ---------------------------------------------------------------------------
# Repeated launchers are unwrapped in a loop, never by recursion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prefix", [["uv", "run"], ["npx"]], ids=["uv run", "npx"])
def test_thousands_of_launcher_prefixes_still_name_the_runner(prefix):
    argv = prefix * 2000 + ["pytest", "-q"]
    command = " ".join(argv)
    assert argv_check_label(argv) == "pytest"
    check = check_from_command(command, [argv], 0, SAVED_SUMMARY)
    assert check is not None and check.label == "pytest" and check.passed
    for code in (
        f"import subprocess\nsubprocess.run({argv!r})",
        f"import os\nos.system({command!r})",
    ):
        assert _detect_test_runner(code) is True
        found = check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code)
        assert found is not None and found.label == "pytest"


def test_thousands_of_launcher_prefixes_around_a_non_runner_are_not_a_check():
    argv = ["uv", "run"] * 2000 + ["cat", "pytest.log"]
    assert argv_check_label(argv) is None
    assert argv_check_label(["uv", "run"] * 2000) is None
    assert check_from_command(" ".join(argv), [argv], 0, SAVED_SUMMARY) is None


# ---------------------------------------------------------------------------
# A command grown in place (``+=``, ``.extend``, ``.append``) is still read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "import subprocess, sys\ncmd = [sys.executable]\ncmd += ['-m', 'pytest']\n"
        "subprocess.run(cmd)",
        "import os\nc = 'python -m'\nc += ' pytest'\nos.system(c)",
        "import subprocess\nc = 'python'\nc += ' -m'\nc += ' pytest'\n"
        "subprocess.run(c, shell=True)",
        "import subprocess, sys\ncmd = [sys.executable]\ncmd.extend(['-m', 'pytest'])\n"
        "subprocess.run(cmd)",
        "import subprocess\ncmd = []\ncmd.append('pytest')\ncmd.append('-q')\n"
        "subprocess.run(cmd)",
        "import subprocess\ncmd = ['pytest']\ncmd += extra_args\nsubprocess.run(cmd)",
    ],
    ids=lambda c: c[:60],
)
def test_a_command_grown_in_place_is_a_test_run(code):
    assert _detect_test_runner(code) is True
    check = check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code)
    assert check is not None and check.label == "pytest" and check.passed


@pytest.mark.parametrize(
    "code",
    [
        "import subprocess, sys\ncmd = [sys.executable, '-m', 'pip', 'install']\n"
        "cmd += ['pytest']\nsubprocess.run(cmd)",
        "import subprocess\ncmd = ['pip', 'install']\ncmd.extend(['pytest', 'ruff'])\n"
        "subprocess.run(cmd)",
        "import subprocess\ncmd = ['cat']\ncmd.append('pytest.log')\nsubprocess.run(cmd)",
        "import os\nc = 'cat'\nc += ' pytest.log'\nos.system(c)",
        "import subprocess\ncmd = ['python', 'setup.py']\ncmd += ['build']\n"
        "subprocess.run(cmd)",
        "import subprocess\ncmd = ['pytest']\ncmd = ['cat']\ncmd += ['pytest.log']\n"
        "subprocess.run(cmd)",
        "import subprocess\nx = 1\nx -= 1\nsubprocess.run(['cat', 'pytest.log'])",
        "import subprocess\ncmd += ['pytest']\nsubprocess.run(cmd)",
        "import subprocess\nlogs = []\nlogs.append('pytest')\nsubprocess.run(['echo', *logs])",
        # Not followed: a command kept in a container. Errs safe, since a test
        # claim built on it is challenged rather than accepted.
        "import subprocess\ncfg = {'cmd': ['pytest']}\nsubprocess.run(cfg['cmd'])",
    ],
    ids=lambda c: c[:60],
)
def test_a_grown_command_that_is_not_a_runner_is_not_a_test_run(code):
    assert _detect_test_runner(code) is False
    assert check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=code) is None


# ---------------------------------------------------------------------------
# Detection stays linear in the snippet: adversarial shapes cannot stall a run
# ---------------------------------------------------------------------------
#
# Bounds compare against parsing the same source, so a slow CI box scales both
# sides. Before the fix each of these took from 25 s to several minutes.

_LAUNCH_HEADER = "import os, subprocess, sys\n"


def _parse_seconds(source: str) -> float:
    best = float("inf")
    for _ in range(3):
        started = time.perf_counter()
        ast.parse(source)
        best = min(best, time.perf_counter() - started)
    return best


def _linear_bound(source: str) -> float:
    # Generous so a loaded CI runner can't fail it; a quadratic check is 50x+ over.
    return 20 * _parse_seconds(source) + 2.0


def _detect_seconds(source: str):
    """Best of three detector runs, so one stall cannot fail a timing test."""
    best = float("inf")
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(3):
            started = time.perf_counter()
            found = _detect_test_runner(source)
            best = min(best, time.perf_counter() - started)
    finally:
        if gc_was_enabled:
            gc.enable()
        else:
            gc.disable()
    return found, best


@pytest.mark.parametrize(
    "source",
    [
        # ``x = x + x`` doubles: each launch used to re-read the whole tree.
        _LAUNCH_HEADER + "x = 'echo'\n" + "x = x + x\n" * 30 + "os.system(x)\n" * 6000,
        _LAUNCH_HEADER + "x = 'a'\n" + "x = x + ' a'\n" * 60 + "os.system(x)\n" * 6000,
        _LAUNCH_HEADER + "x = x + x\n" * 30 + "os.system(x)\n" * 6000,
        _LAUNCH_HEADER
        + "x = 'echo'\n"
        + "x = f'{x}{x}'\n" * 30
        + "os.system(x)\n" * 6000,
        _LAUNCH_HEADER
        + "x = ['echo']\n"
        + "x = x + x\n" * 30
        + "subprocess.run(x)\n" * 6000,
        _LAUNCH_HEADER
        + "".join(f"a{i} = 'x'\n" for i in range(6000))
        + "cmd = ["
        + ", ".join(f"a{i}" for i in range(6000))
        + "]\n"
        + "subprocess.run(cmd)\n" * 6000,
    ],
    ids=["doubling", "chain-60", "cyclic", "f-string", "list-doubling", "wide-list"],
)
def test_many_launches_of_one_costly_name_read_it_once(source):
    found, seconds = _detect_seconds(source)
    assert found is False
    assert seconds < _linear_bound(source)


_PYTEST_ARGV = "subprocess.run([sys.executable, '-m', 'pytest'])\n"
_PYTEST_IN_A_DEF = "def run_tests():\n    " + _PYTEST_ARGV


def _scan_seconds(source: str, repeats: int = 1) -> float:
    # Times the walk only: CPython's own parse of the f-string storm is itself
    # super-linear, and the walk is where the n**2 / 2 bug lived.
    tree = ast.parse(source)
    with patch("gaia.agents.base.checks.ast.parse", return_value=tree):
        started = time.perf_counter()
        for _ in range(repeats):
            _detect_test_runner(source)
        return time.perf_counter() - started


_GROWTH = 8


def _growth_seconds(small: str, big: str) -> tuple[float, float]:
    # The small snippet runs _GROWTH times per sample so both samples last about
    # as long: a busy runner then preempts each alike, rather than sparing the
    # few-ms one. Interleaved best-of-5 with GC paused.
    small_best = big_best = float("inf")
    gc.disable()
    try:
        for _ in range(5):
            small_best = min(small_best, _scan_seconds(small, _GROWTH))
            big_best = min(big_best, _scan_seconds(big))
    finally:
        gc.enable()
    return small_best, big_best


def _assert_grows_linearly(make_source) -> None:
    # 8x the launches against 8 runs of the small one: linear is ~1-2x the
    # time, the unbounded n**2 / 2 is ~8x.
    small, big = _growth_seconds(make_source(500), make_source(500 * _GROWTH))
    assert big < 3 * small + 0.02, (small, big)


@pytest.mark.parametrize(
    "storm",
    [
        lambda n: "s = ''\n" + "s += 'echo a; '\nos.system(s)\n" * n,
        lambda n: "s = []\n" + "s += ['echo', 'a']\nsubprocess.run(s)\n" * n,
        lambda n: "s = 'echo'\n" + "s = f'{s} a'\nos.system(s)\n" * n,
    ],
    ids=["shell-text", "argv", "f-string"],
)
@pytest.mark.parametrize("runner", ["before", "after", "in-def"])
def test_a_command_grown_and_launched_each_time_stays_linear(storm, runner):
    # Launch k sees all k commands: unbounded, the checks add up to n**2 / 2.
    def with_runner(n: int) -> str:
        return (
            _LAUNCH_HEADER
            + {
                "before": _PYTEST_ARGV + storm(n),
                "after": storm(n) + _PYTEST_ARGV,
                "in-def": _PYTEST_IN_A_DEF + storm(n) + "run_tests()\n",
            }[runner]
        )

    with patch("gaia.agents.base.checks.log") as log:
        assert _detect_test_runner(with_runner(5000)) is True
    assert not log.warning.called
    assert _detect_test_runner(_LAUNCH_HEADER + storm(5000)) is False
    _assert_grows_linearly(with_runner)
    _assert_grows_linearly(lambda n: _LAUNCH_HEADER + storm(n))


_WIDE = 5001


@pytest.mark.parametrize(
    "costly",
    [
        "a = 'q'\nx = ["
        + ", ".join(["a"] * _WIDE)
        + "]\n"
        + "subprocess.run(x)\n" * 40,
        "a = 'q'\nx = f'" + "{a}" * _WIDE + "'\n" + "os.system(x)\n" * 40,
    ],
    ids=["wide-list", "wide-f-string"],
)
@pytest.mark.parametrize("runner", ["literal", "through-a-name", "in-def"])
def test_a_name_too_costly_to_read_does_not_hide_a_later_runner(costly, runner):
    # A read cut short is remembered, so 40 launches cannot spend the snippet's budget.
    source = (
        _LAUNCH_HEADER
        + {
            "literal": costly + _PYTEST_ARGV,
            "through-a-name": "cmd = 'pytest -q'\n" + costly + "os.system(cmd)\n",
            "in-def": _PYTEST_IN_A_DEF + costly + "run_tests()\n",
        }[runner]
    )
    found, seconds = _detect_seconds(source)
    assert found is True
    assert seconds < _linear_bound(source)


@pytest.mark.parametrize("prefixes", [10, 30])
def test_a_command_grown_many_times_is_still_read(prefixes):
    source = (
        _LAUNCH_HEADER
        + "s = 'python -m pytest'\n"
        + "s += ' -k a'\n" * prefixes
        + "os.system(s)\n"
    )
    assert _detect_test_runner(source) is True


class _CountingArgv(Sequence):
    """An argv that counts every word read, so linearity is checked without a clock."""

    def __init__(self, words, reads=None):
        self._words = list(words)
        self.reads = reads if reads is not None else [0]

    def __len__(self):
        return len(self._words)

    def __getitem__(self, index):
        if isinstance(index, slice):
            part = self._words[index]
            self.reads[0] += len(part)
            return _CountingArgv(part, self.reads)
        self.reads[0] += 1
        return self._words[index]


def test_a_long_launcher_chain_is_unwrapped_in_linear_time():
    for chain, tail, expected in (
        (["uv", "run"], ["pytest"], "pytest"),
        (["npx"], ["cat", "pytest.log"], None),
    ):
        reads = []
        for repeats in (1_000, 2_000):
            argv = _CountingArgv(chain * repeats + tail)
            assert argv_check_label(argv) == expected
            reads.append(argv.reads[0])
        # Linear reads double with the chain; re-reading the rest per launcher quadruples.
        assert reads[1] <= 2.5 * reads[0], (chain, reads)
        assert reads[1] <= 4 * len(argv), (chain, reads)

    command = "uv run " * 40_000 + "pytest"
    source = _LAUNCH_HEADER + f"os.system({command!r})\n"
    found, seconds = _detect_seconds(source)
    assert found is True
    assert seconds < _linear_bound(source)


def test_a_huge_unquoted_command_is_split_in_linear_time():
    source = _LAUNCH_HEADER + "os.system('" + "a" * 4_000_000 + "')\n"
    found, seconds = _detect_seconds(source)
    assert found is False
    assert seconds < _linear_bound(source)
    spaced = _LAUNCH_HEADER + "os.system('" + "A=1 " * 100_000 + "pytest -q')\n"
    assert _detect_test_runner(spaced) is True


def test_a_huge_quoted_command_is_not_read_and_says_so_at_debug():
    command = "'a' " * 250_000 + "pytest"
    source = _LAUNCH_HEADER + f"os.system({command!r})\n"
    with patch("gaia.agents.base.checks.log") as log:
        found, seconds = _detect_seconds(source)
    assert found is False
    assert seconds < _linear_bound(source)
    assert log.debug.called and not log.warning.called
    # Under the limit, quoting still reads.
    short = _LAUNCH_HEADER + "os.system(\"'a' pytest\")\nos.system(\"pytest 'a'\")\n"
    assert _detect_test_runner(short) is True


# ---------------------------------------------------------------------------
# The cheap summary scan gates the source parse
# ---------------------------------------------------------------------------

#: About 1 MB of Python that parses slowly and never runs a test runner.
_BIG_SOURCE = "import os\n" + "".join(
    f"x{i} = os.path.join('a', 'b{i}')\n" for i in range(30_000)
)

#: Sources the detector says yes, no, and cannot parse to.
_ORDER_SOURCES = [
    RUNS_PYTEST,
    "import subprocess\nsubprocess.run(['pytest', '-q'])",
    "print(open('pytest.log').read())",
    "import subprocess\nsubprocess.run(['cat', 'pytest.log'])",
    "def broken(:\n",
    "",
]

_ORDER_OUTPUTS = [
    "",
    "42\n",
    "ok done\n",
    SAVED_SUMMARY,
    "F...\n1 failed, 3 passed in 0.06s\n",
    *(out for _, passing, failing in RUNNER_OUTPUTS for out in (passing, failing)),
]


def _old_check_from_python_run(target, return_code, stdout="", stderr="", *, source):
    """check_from_python_run as it was: the detector first, then the summary."""
    from gaia.agents.base.checks import (
        _output,
        runner_summary,
        summary_reports_failure,
    )

    if not invokes_test_runner(source):
        return None
    found = runner_summary(_output(stdout, stderr))
    if found is None:
        return None
    label, summary = found
    return CheckResult(
        label=label,
        target=target,
        kind="test",
        passed=return_code == 0 and not summary_reports_failure(summary),
        summary=summary,
    )


def _old_python_label(tool_args, result):
    """verification_check_label's Python branch as it was."""
    from gaia.agents.base.checks import runner_summary
    from gaia.agents.base.verification import check_was_executed

    return_code = result.get("return_code")
    code = tool_args.get("code") if isinstance(tool_args, dict) else None
    if (
        not check_was_executed(result)
        or not isinstance(return_code, int)
        or isinstance(return_code, bool)
        or not isinstance(code, str)
        or not invokes_test_runner(code)
    ):
        return None
    output = "\n".join(
        value
        for key in ("stdout", "stderr")
        if isinstance((value := result.get(key)), str)
    )
    found = runner_summary(output)
    return found[0] if found else None


@pytest.mark.parametrize("source", _ORDER_SOURCES)
def test_reading_the_summary_first_changes_no_python_run_result(source):
    for output in _ORDER_OUTPUTS:
        for return_code in (0, 1):
            for stdout, stderr in ((output, ""), ("", output), (output, None)):
                args = ("snippet:x", return_code, stdout, stderr)
                assert check_from_python_run(
                    *args, source=source
                ) == _old_check_from_python_run(*args, source=source), (
                    source,
                    output,
                )


@pytest.mark.parametrize("source", _ORDER_SOURCES)
def test_reading_the_summary_first_changes_no_check_label(source):
    from gaia.agents.base.verification import NOT_EXECUTED

    for output in _ORDER_OUTPUTS:
        for result in (
            {"status": "success", "stdout": output, "return_code": 0},
            {"status": "error", "stderr": output, "return_code": 1},
            {"status": "success", "stdout": output, "return_code": True},
            {"status": "success", "stdout": output},
            {**NOT_EXECUTED, "status": "denied", "stdout": output, "return_code": 0},
        ):
            for name, args in (
                ("run_python", {"code": source}),
                ("execute_python_file", {"file_path": "t.py"}),
                ("run_python", None),
            ):
                assert verification_check_label(
                    name, args, result
                ) == _old_python_label(args, result), (source, output, result)


def test_a_crashing_detector_still_reads_as_no_runner_in_either_order():
    code = "import pytest\npytest.main()"
    with patch(
        "gaia.agents.base.checks._detect_test_runner",
        side_effect=RecursionError("boom"),
    ):
        for output in _ORDER_OUTPUTS:
            assert check_from_python_run(
                "snippet:x", 0, output, source=code
            ) == _old_check_from_python_run("snippet:x", 0, output, source=code)


def test_a_python_run_without_a_summary_never_parses_its_source():
    detector = MagicMock(return_value=True)
    with patch("gaia.agents.base.checks.invokes_test_runner", detector):
        assert check_from_python_run("snippet:x", 0, "42\n", source=RUNS_PYTEST) is None
    detector.assert_not_called()
    with patch("gaia.agents.base.verification.invokes_test_runner", detector):
        result = {"status": "success", "stdout": "42\n", "return_code": 0}
        assert (
            verification_check_label("run_python", {"code": RUNS_PYTEST}, result)
            is None
        )
    detector.assert_not_called()


def test_a_python_run_with_a_summary_still_asks_the_detector():
    detector = MagicMock(return_value=False)
    with patch("gaia.agents.base.checks.invokes_test_runner", detector):
        assert (
            check_from_python_run("snippet:x", 0, SAVED_SUMMARY, source=RUNS_PYTEST)
            is None
        )
    detector.assert_called_once_with(RUNS_PYTEST)
    detector.reset_mock()
    with patch("gaia.agents.base.verification.invokes_test_runner", detector):
        result = {"status": "success", "stdout": SAVED_SUMMARY, "return_code": 0}
        assert (
            verification_check_label("run_python", {"code": RUNS_PYTEST}, result)
            is None
        )
    detector.assert_called_once_with(RUNS_PYTEST)


def _best_seconds(call) -> float:
    best = float("inf")
    for _ in range(3):
        started = time.perf_counter()
        call()
        best = min(best, time.perf_counter() - started)
    return best


def test_a_large_script_without_a_summary_returns_without_parsing():
    assert len(_BIG_SOURCE) > 1_000_000
    result = {"status": "success", "stdout": "done\n", "return_code": 0}
    for run in (
        lambda src: check_from_python_run("snippet:x", 0, "done\n", source=src),
        lambda src: verification_check_label("run_python", {"code": src}, result),
    ):
        trivial = _best_seconds(lambda: run(RUNS_PYTEST))
        big = _best_seconds(lambda: run(_BIG_SOURCE))
        # Parsing this source takes ~1 s+; the bound is far below that and far
        # above any scheduling noise on a loaded runner.
        assert big < 50 * trivial + 0.1, (big, trivial)


# ---------------------------------------------------------------------------
# A command after the runner owns the exit code (#9852)
# ---------------------------------------------------------------------------

PASSING_PYTEST = "....\n4 passed in 0.12s\n"


@pytest.mark.parametrize(
    "command,segments,code",
    [
        # `tail` missing: the pipe exits 127 but pytest printed its summary.
        ("pytest -q | tail -3", [["pytest", "-q"], ["tail", "-3"]], 127),
        # A `;` chain whose last step exits 4.
        ("pytest -q; ls missing", [["pytest", "-q"], ["ls", "missing"]], 4),
    ],
)
def test_a_later_commands_exit_does_not_fail_a_passing_run(command, segments, code):
    check = check_from_command(command, segments, code, PASSING_PYTEST)
    assert check is not None and check.passed is True


def test_a_later_command_failing_with_no_summary_is_no_check():
    """Nothing shows how the tests went, so it is neither a pass nor a fail."""
    check = check_from_command(
        "pytest -q | tail -3",
        [["pytest", "-q"], ["tail", "-3"]],
        127,
        "",
        "tail: command not found\n",
    )
    assert check is None


def test_a_later_command_cannot_hide_a_failing_summary():
    check = check_from_command(
        "pytest -q; echo done",
        [["pytest", "-q"], ["echo", "done"]],
        0,
        "F...\n1 failed, 3 passed in 0.12s\ndone\n",
    )
    assert check is not None and check.passed is False


@pytest.mark.parametrize(
    "command,segments",
    [
        ("pytest -q", [["pytest", "-q"]]),
        ("cd repo && pytest -q", [["cd", "repo"], ["pytest", "-q"]]),
    ],
)
def test_the_runners_own_non_zero_exit_still_fails(command, segments):
    """pytest exits 1 on --cov-fail-under even when every test passed."""
    check = check_from_command(command, segments, 1, PASSING_PYTEST)
    assert check is not None and check.passed is False


def test_a_timed_out_piped_run_did_not_pass():
    check = check_from_command(
        "pytest -q | tail", [["pytest", "-q"], ["tail"]], None, PASSING_PYTEST
    )
    assert check is not None and check.passed is False


def test_a_piped_run_finding_nothing_still_passes():
    """`pytest -q | grep FAILED` finding nothing: the caller passes exit 0."""
    check = check_from_command(
        "pytest -q | grep FAILED", [["pytest", "-q"], ["grep", "FAILED"]], 0, ""
    )
    assert check is not None and check.passed is True
