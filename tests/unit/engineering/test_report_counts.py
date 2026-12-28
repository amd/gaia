# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Report counts must be nonnegative integers consistent with the collected cases."""

import json

import pytest

from gaia.engineering import checks, visual

MARKER = "invalid-example"
SELECTED = "src/screen.test.tsx"


def vitest_report(tmp_path, **counts):
    return dict(
        numPassedTests=counts.get("passed", 1),
        numFailedTests=counts.get("failed", 0),
        numTotalTests=counts.get("total", 1),
        testResults=[
            dict(
                name=str(tmp_path / SELECTED),
                assertionResults=[dict(status="passed", failureMessages=[])],
            )
        ],
    )


def run_vitest(tmp_path, monkeypatch, data, status="passed"):
    def run(*args, **kwargs):
        (tmp_path / "vitest.json").write_text(json.dumps(data), encoding="utf-8")
        return status, ""

    monkeypatch.setattr(visual, "run", run)
    return visual._vitest(tmp_path, [SELECTED], {"TMP": str(tmp_path)})


@pytest.mark.parametrize(
    "counts",
    [
        dict(failed=False),
        dict(failed=0.0),
        dict(failed=True),
        dict(failed=MARKER),
        dict(failed=None),
        dict(failed=1),
        dict(total=True),
        dict(total=1.0),
        dict(passed=True),
        dict(passed=1.0),
        dict(passed=2, total=2),
        dict(passed=-1),
    ],
)
def test_vitest_counts_must_match_assertion_results(tmp_path, monkeypatch, counts):
    data = vitest_report(tmp_path, **counts)
    check = run_vitest(tmp_path, monkeypatch, data)
    assert check == checks.Check("vitest", "failed")
    assert MARKER not in str(check)


@pytest.mark.parametrize("status", ["failed", "pending", "skipped", "todo"])
def test_vitest_pass_requires_a_passed_case(tmp_path, monkeypatch, status):
    data = vitest_report(tmp_path)
    data["testResults"][0]["assertionResults"][0]["status"] = status
    assert run_vitest(tmp_path, monkeypatch, data).status == "failed"


@pytest.mark.parametrize(
    "summary",
    [
        dict(success=False),
        dict(success=1),
        dict(numTodoTests=1),
        dict(numPendingTests=1),
    ],
)
def test_vitest_rejects_inconsistent_summary(tmp_path, monkeypatch, summary):
    data = vitest_report(tmp_path)
    data.update(summary)
    assert run_vitest(tmp_path, monkeypatch, data).status == "failed"


def test_vitest_distinguishes_a_failure_from_a_malformed_report(tmp_path, monkeypatch):
    data = vitest_report(tmp_path)
    assert run_vitest(tmp_path, monkeypatch, data) == checks.Check(
        "vitest", "passed", 1
    )
    data.update(numFailedTests=1, numTotalTests=2)
    data["testResults"][0]["assertionResults"].append(
        dict(status="failed", failureMessages=["AssertionError: expected visible"])
    )
    assert run_vitest(tmp_path, monkeypatch, data).status == "failed"
    assert run_vitest(tmp_path, monkeypatch, data, "failed") == checks.Check(
        "vitest", "assertion", 1, 1
    )
    failure = data["testResults"][0]["assertionResults"][-1]
    failure["failureMessages"] = [None]
    assert run_vitest(tmp_path, monkeypatch, data, "failed").status == "failed"
    failure["failureMessages"] = ["AssertionError: expected visible"]
    data.update(numFailedTests=True)
    assert run_vitest(tmp_path, monkeypatch, data, "failed").status == "failed"


def test_vitest_refuses_inconsistent_individual_results(tmp_path, monkeypatch):
    report = vitest_report(tmp_path)
    group = report["testResults"][0]
    group["status"] = "failed"
    assert run_vitest(tmp_path, monkeypatch, report).status == "failed"
    group["status"] = "passed"
    group["assertionResults"][0]["failureMessages"] = [MARKER]
    assert run_vitest(tmp_path, monkeypatch, report) == checks.Check("vitest", "failed")
    group["assertionResults"] = [MARKER]
    assert run_vitest(tmp_path, monkeypatch, report).status == "failed"


def run_gtest(tmp_path, monkeypatch, report, status="passed", *, required=None):
    name = "cpp/tests/test_example.cpp"
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("TEST(Repair, Case) {}\n", encoding="utf-8")
    monkeypatch.setattr(
        checks, "build_native", lambda *a: ("passed", tmp_path / "tests_mock")
    )

    def run(*args, **kwargs):
        (tmp_path / "native.json").write_text(json.dumps(report), encoding="utf-8")
        return status, ""

    monkeypatch.setattr(checks, "run", run)
    return checks.native_tests(
        tmp_path, [name], {"TMP": str(tmp_path)}, required=required
    )


def gtest_report(**counts):
    result = dict(name="Case", status="RUN", result="COMPLETED")
    return dict(
        tests=counts.get("tests", 1),
        failures=counts.get("failures", 0),
        disabled=counts.get("disabled", 0),
        errors=counts.get("errors", 0),
        testsuites=[dict(name="Repair", testsuite=[result])],
    )


@pytest.mark.parametrize(
    "counts",
    [
        dict(failures=False),
        dict(failures=0.0),
        dict(failures=MARKER),
        dict(failures=1),
        dict(tests=True),
        dict(tests=0),
        dict(tests=2),
        dict(disabled=1),
        dict(disabled=0.0),
        dict(tests=1.0),
        dict(disabled=False),
        dict(errors=False),
        dict(errors=1),
        dict(tests=-1),
        dict(failures=None),
    ],
)
def test_gtest_counts_must_match_completed_cases(tmp_path, monkeypatch, counts):
    check = run_gtest(tmp_path, monkeypatch, gtest_report(**counts))
    assert check == checks.Check("gtest", "failed")
    assert MARKER not in str(check)


@pytest.mark.parametrize(
    "failures",
    [
        True,
        False,
        0,
        1,
        None,
        "",
        MARKER,
        {},
        {"failure": MARKER},
        [None],
        [MARKER],
        [{}],
        [{"failure": ""}],
        [{"failure": "   "}],
        [{"failure": 1}],
        [{"failure": "expected equality"}, False],
    ],
)
def test_malformed_failures_fail_candidate_and_baseline(
    tmp_path, monkeypatch, failures
):
    report = gtest_report()
    report["testsuites"][0]["testsuite"][0]["failures"] = failures
    required = {("Repair", "Case")}
    for count, status in ((0, "passed"), (1, "failed")):
        report["failures"] = count
        result = run_gtest(tmp_path, monkeypatch, report, status, required=required)
        assert result == checks.Check("gtest", "failed")
        assert MARKER not in str(result)


def test_native_suite_counts_must_agree_with_the_cases(tmp_path, monkeypatch):
    report = gtest_report()
    suite = report["testsuites"][0]
    suite.update(failures=0, tests=1, disabled=0, errors=0)
    suite["testsuite"][0]["failures"] = []
    assert run_gtest(tmp_path, monkeypatch, report).status == "passed"
    for field in ("tests", "failures", "disabled", "errors"):
        previous = suite[field]
        suite[field] = 2
        assert run_gtest(tmp_path, monkeypatch, report).status == "failed"
        suite[field] = previous
    suite["testsuite"] = [None]
    assert run_gtest(tmp_path, monkeypatch, report).status == "failed"


def test_native_failures_cannot_pass_when_the_runner_exits_successfully(
    tmp_path, monkeypatch
):
    report = gtest_report()
    assert run_gtest(tmp_path, monkeypatch, report) == checks.Check(
        "gtest", "passed", 1
    )
    cases = report["testsuites"][0]["testsuite"]
    cases.append(dict(name="Other", status="RUN", result="SKIPPED"))
    assert run_gtest(tmp_path, monkeypatch, report).status == "failed"
    cases.pop()
    report["testsuites"][0]["testsuite"][0]["failures"] = [
        dict(failure="Expected equality of these values", type="")
    ]
    report["failures"] = 1
    assert run_gtest(tmp_path, monkeypatch, report).status == "failed"
    assert run_gtest(
        tmp_path, monkeypatch, report, "failed", required={("Repair", "Case")}
    ) == checks.Check("gtest", "assertion", 0, 1)
