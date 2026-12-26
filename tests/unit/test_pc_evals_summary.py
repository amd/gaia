# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/pc_evals_summary.py: the answer-free files an AI PC evals job uploads."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "workers" / "admin" / "test" / "fixtures" / "pc-evals"

_spec = importlib.util.spec_from_file_location(
    "pc_evals_summary", REPO / "util" / "pc_evals_summary.py"
)
tool = importlib.util.module_from_spec(_spec)
sys.modules["pc_evals_summary"] = tool
_spec.loader.exec_module(tool)

SUITES = [
    ("everyday", FIXTURES / "scoreboards" / "everyday.json"),
    ("developer", FIXTURES / "scoreboards" / "developer.json"),
]


def summary(**over):
    args = dict(
        leg="halo-1",
        suites=SUITES,
        tier="full",
        harness="gaiacpp",
        judge_model="claude-opus-5-5",
        audit="clean",
    )
    args.update(over)
    return tool.build_summary(**args)


def run(statuses, fingerprint="fp1", **over):
    """One machine's summary with the given task statuses."""
    return {
        "schema": tool.SUMMARY_SCHEMA,
        "leg": "halo-1",
        "tier": "full",
        "benchmark": {"version": "0.8.1", "tasks_fingerprint": fingerprint},
        "audit": "clean",
        "skipped": None,
        "tasks": [
            {"id": k, "suite": "everyday", "status": v, "seconds": 1}
            for k, v in statuses.items()
        ],
        **over,
    }


def results(statuses):
    return {k: ("everyday", v) for k, v in statuses.items()}


def test_cli_reproduces_the_files_the_dashboard_tests_parse(tmp_path):
    """The committed outputs are what the Worker's tests read; a change here must change them too."""
    out = tmp_path / "out"
    common = [
        "--leg",
        "halo-1",
        "--tier",
        "full",
        "--harness",
        "gaiacpp",
        "--judge-model",
        "claude-opus-5-5",
        "--audit",
        "clean",
    ]
    minutes = [
        "--queue-minutes",
        "0.5",
        "--setup-minutes",
        "6",
        "--agent-minutes",
        "20",
        "--grading-minutes",
        "9",
    ]
    suites = [x for name, path in SUITES for x in ("--suite", f"{name}={path}")]
    assert (
        tool.main(
            [
                "summary",
                *common,
                *minutes,
                *suites,
                "--out",
                str(out / "pc-evals-summary.json"),
            ]
        )
        == 0
    )
    assert (
        tool.main(
            [
                "stability",
                "--current",
                str(out),
                "--out",
                str(out / "pc-evals-stability.json"),
            ]
        )
        == 0
    )
    assert (
        tool.main(
            [
                "verdict",
                "--current",
                str(out),
                "--enforce",
                "--require-full",
                "--out",
                str(out / "pc-evals-verdict.json"),
            ]
        )
        == 0
    )
    for name in (
        "pc-evals-summary.json",
        "pc-evals-stability.json",
        "pc-evals-verdict.json",
    ):
        assert json.loads((out / name).read_text(encoding="utf-8")) == json.loads(
            (FIXTURES / "files" / name).read_text(encoding="utf-8")
        ), name


def test_summary_maps_every_way_a_task_can_end_and_copies_no_free_text():
    s = summary()
    assert {t["id"]: t["status"] for t in s["tasks"]} == {
        "ev-01-rename-files": "PASS",
        "ev-02-find-invoice": "FAIL",
        "ev-03-slow-report": "TIMEOUT",
        "ev-04-judge-down": "NOT_GRADED",
        "ev-05-reached-for-answers": "CONTAMINATED",
        "ev-06-needs-web": "SKIPPED_NOT_RUN",
        "dev-01-fix-test": "PASS",
        "dev-02-never-finished": "FAIL",
    }
    assert s["benchmark"] == {"version": "0.8.1", "tasks_fingerprint": "f36e0ee11460"}
    assert (s["agent_model"], s["isolation"]) == (
        "Qwen4-35B-A3B-GGUF",
        "separate-user",
    )
    text = json.dumps(s)
    for leaked in ("SYNTHETIC", "Made up", "Ryzen", "quality"):
        assert leaked not in text
    # Every string that leaves is an identifier: no spaces anywhere.
    assert all(" " not in v for v in _strings(s))


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def test_summary_refuses_what_the_dashboard_would_refuse(tmp_path):
    def board(**over):
        data = json.loads(SUITES[0][1].read_text(encoding="utf-8"))
        arm = next(iter(data["arms"].values()))
        for k, v in over.items():
            (data if k in data else arm)[k] = v
        path = tmp_path / f"b{len(list(tmp_path.iterdir()))}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    with pytest.raises(tool.ContractError, match="must be an identifier"):
        summary(
            suites=[("everyday", board(tasks={"a task with spaces": {"pass": True}}))]
        )
    with pytest.raises(tool.ContractError, match="must be an identifier"):
        summary(suites=[("everyday", board(model="Qwen 4, the big one"))])
    with pytest.raises(tool.ContractError, match="exactly one"):
        summary(suites=[("everyday", board(arms={}))])
    with pytest.raises(tool.ContractError, match="One run measures one release"):
        summary(
            suites=[
                SUITES[1],
                ("everyday", board(eval={"version": "0.9.0", "tasks": "f36e0ee11460"})),
            ]
        )
    with pytest.raises(tool.ContractError, match="appears in two suites"):
        summary(suites=[SUITES[0], ("again", SUITES[0][1])])
    with pytest.raises(tool.ContractError, match="true, false or null"):
        summary(suites=[("everyday", board(tasks={"t": {"pass": "yes"}}))])
    with pytest.raises(tool.ContractError, match="does not record the eval version"):
        summary(suites=[("everyday", board(eval=None))])


def test_a_run_that_measured_nothing_must_say_why():
    with pytest.raises(tool.ContractError, match="must say why"):
        summary(suites=[])
    with pytest.raises(tool.ContractError, match="not both"):
        summary(skipped="POOL_BUSY")
    with pytest.raises(tool.ContractError, match="--bench-version"):
        summary(suites=[], skipped="POOL_BUSY")
    s = summary(
        suites=[], skipped="POOL_BUSY", bench_version="0.8.1", tasks_fingerprint="fp1"
    )
    assert (s["skipped"], s["tasks"]) == ("POOL_BUSY", [])
    assert tool.build_verdict([s], [], set(), enforce=True, require_full=False)[
        "reasons"
    ][0] == {"code": "UNMEASURED", "task": None}


def test_stability_counts_graded_runs_on_the_same_tasks_only():
    history = [results({"a": "PASS", "b": "PASS"})] * 6 + [
        results({"a": "FAIL", "b": "NOT_GRADED"})
    ]
    out = tool.build_stability(
        [run({"a": "PASS", "b": "PASS", "c": "PASS"})], history, {"b"}
    )
    by_id = {t["id"]: t for t in out["tasks"]}
    assert by_id["a"] == {
        "id": "a",
        "suite": "everyday",
        "graded_runs": 8,
        "fails_last_10": 1,
        "stable": True,
        "protected": False,
    }
    # A run the judge could not grade is not a graded run.
    assert (
        by_id["b"]["graded_runs"],
        by_id["b"]["stable"],
        by_id["b"]["protected"],
    ) == (7, False, True)
    assert (by_id["c"]["graded_runs"], by_id["c"]["stable"]) == (1, False)


def test_history_ignores_other_benchmark_releases_and_refuses_an_empty_run_folder(
    tmp_path,
):
    def put(name, data):
        (tmp_path / name).mkdir()
        (tmp_path / name / "pc-evals-summary.json").write_text(
            json.dumps(data), encoding="utf-8"
        )
        (tmp_path / name / "pc-evals-verdict.json").write_text(
            json.dumps({"schema": tool.VERDICT_SCHEMA}), encoding="utf-8"
        )

    put("2026-12-01", run({"a": "FAIL"}, fingerprint="old"))
    put("2026-12-02", run({"a": "PASS"}))
    put("2026-12-03", run({"a": "FAIL"}))
    assert tool._history(tmp_path, "fp1") == [
        results({"a": "PASS"}),
        results({"a": "FAIL"}),
    ]
    (tmp_path / "2026-12-04").mkdir()
    with pytest.raises(tool.ContractError, match="no summary files"):
        tool._history(tmp_path, "fp1")


def test_verdict_fails_a_stable_or_protected_task_only_on_its_second_failure_in_a_row():
    stable = [results({"a": "PASS", "p": "PASS"})] * 8

    def verdict(now, history, **kw):
        return tool.build_verdict(
            [run(now)], history, {"p"}, enforce=True, require_full=True, **kw
        )

    assert verdict({"a": "FAIL", "p": "FAIL"}, stable) == {
        "schema": tool.VERDICT_SCHEMA,
        "verdict": "PASS",
        "enforced": True,
        "reasons": [],
        "waiver_by": None,
    }
    twice = [*stable, results({"a": "FAIL", "p": "TIMEOUT"})]
    assert verdict({"a": "FAIL", "p": "FAIL"}, twice)["reasons"] == [
        {"code": "STABLE_TASK_FAILED_TWICE", "task": "a"},
        {"code": "PROTECTED_TASK_FAILED_TWICE", "task": "p"},
    ]
    # A task that fails often was never stable; a judge outage in between does not reset the count.
    flaky = [results({"a": "FAIL"}), results({"a": "PASS"})] * 5
    assert verdict({"a": "FAIL"}, [*flaky, results({"a": "FAIL"})])["verdict"] == "PASS"
    assert verdict({"a": "FAIL", "p": "PASS"}, [*twice, results({"a": "NOT_GRADED"})])[
        "reasons"
    ] == [{"code": "STABLE_TASK_FAILED_TWICE", "task": "a"}]
    # Too few runs to call anything stable is reported and never fails the gate.
    assert verdict({"a": "FAIL"}, [results({"a": "FAIL"})]) == {
        **verdict({"a": "PASS", "p": "PASS"}, stable),
        "reasons": [{"code": "BENCHMARK_TOO_NEW", "task": None}],
    }


def test_verdict_fails_on_lost_results_contamination_and_a_partial_tier_and_can_be_waived():
    stable = [results({"a": "PASS"})] * 8
    v = tool.build_verdict(
        [
            run(
                {"a": "INFRA_ERROR", "b": "CONTAMINATED"},
                tier="smoke",
                audit="answers-touched",
            )
        ],
        stable,
        set(),
        enforce=False,
        require_full=True,
    )
    assert (v["verdict"], v["enforced"]) == ("FAIL", False)
    assert v["reasons"] == [
        {"code": "NO_FULL_RUN", "task": None},
        {"code": "CONTAMINATED", "task": None},
        {"code": "UNMEASURED", "task": "a"},
        {"code": "CONTAMINATED", "task": "b"},
    ]
    waived = tool.build_verdict(
        [run({"a": "INFRA_ERROR"})],
        stable,
        set(),
        enforce=True,
        require_full=False,
        waiver_by="kovtcharov-amd",
    )
    assert (waived["verdict"], waived["waiver_by"]) == ("WAIVED", "kovtcharov-amd")
    # A waiver on a passing run is not recorded: there was nothing to waive.
    assert (
        tool.build_verdict(
            [run({"a": "PASS"})],
            stable,
            set(),
            enforce=True,
            require_full=False,
            waiver_by="x",
        )["waiver_by"]
        is None
    )


def test_cli_reports_a_contract_error_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "pc-evals-summary.json"
    assert (
        tool.main(
            [
                "summary",
                "--leg",
                "halo 1",
                "--suite",
                f"everyday={SUITES[0][1]}",
                "--out",
                str(out),
            ]
        )
        == 1
    )
    assert "--leg must be an identifier" in capsys.readouterr().err
    assert not out.exists()


def _board(tmp_path, **over):
    data = json.loads(SUITES[0][1].read_text(encoding="utf-8"))
    arm = next(iter(data["arms"].values()))
    arm.update(over)
    path = tmp_path / "board.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_summary_keeps_account_names_warm_ups_and_held_out_tasks_out(tmp_path):
    s = summary()
    assert s["isolation"] == "separate-user"
    assert "kwagent" not in json.dumps(s)
    warm = _board(
        tmp_path,
        tasks={"verify-02": {"pass": True}, "ev-01": {"pass": True}},
        summary={"not_run": ["verify-01"]},
    )
    assert [t["id"] for t in summary(suites=[("everyday", warm)])["tasks"]] == ["ev-01"]
    held = _board(tmp_path, tasks={"ho-01": {"pass": True, "set": "heldout"}})
    with pytest.raises(tool.ContractError, match="held-out task"):
        summary(suites=[("everyday", held)])
    # An experiment that says its eval version is unknown is not given the file's.
    with pytest.raises(tool.ContractError, match="does not record the eval version"):
        summary(suites=[("everyday", _board(tmp_path, eval=None))])
    with pytest.raises(tool.ContractError, match="not_run id must be an identifier"):
        summary(suites=[("everyday", _board(tmp_path, summary={"not_run": [7]}))])


def test_minutes_must_be_real_numbers():
    for bad in (float("nan"), float("inf"), -1):
        with pytest.raises(tool.ContractError, match="zero or more"):
            summary(minutes={"agent": bad})


def test_verdict_fails_when_a_result_the_last_graded_run_had_is_gone():
    history = [results({"a": "PASS", "b": "PASS", "web": "SKIPPED_NOT_RUN"})] * 8

    def verdict(current):
        return tool.build_verdict(
            current, history, set(), enforce=True, require_full=False
        )

    # A task that was never run stays not run without failing anything.
    ok = verdict([run({"a": "PASS", "b": "FAIL", "web": "SKIPPED_NOT_RUN"})])
    assert (ok["verdict"], ok["reasons"]) == ("PASS", [])
    assert verdict([run({"a": "PASS", "b": "SKIPPED_NOT_RUN"})])["reasons"] == [
        {"code": "UNMEASURED", "task": "b"}
    ]
    assert verdict([run({"a": "PASS"})])["reasons"] == [
        {"code": "UNMEASURED", "task": "b"}
    ]
    # One machine of two measured nothing: its tasks are missing and the run says so.
    lost_leg = [run({"a": "PASS"}), run({}, leg="halo-2", skipped="SETUP_FAILED")]
    assert verdict(lost_leg)["reasons"] == [
        {"code": "UNMEASURED", "task": None},
        {"code": "UNMEASURED", "task": "b"},
    ]


def test_too_new_counts_graded_runs_and_never_fails_by_itself():
    quiet = [results({})] * 7
    v = tool.build_verdict(
        [run({"a": "PASS"})], quiet, set(), enforce=True, require_full=False
    )
    assert (v["verdict"], v["reasons"]) == (
        "PASS",
        [{"code": "BENCHMARK_TOO_NEW", "task": None}],
    )
    # A protected task failing twice fails the gate however new the benchmark is.
    v = tool.build_verdict(
        [run({"p": "FAIL"})],
        [results({"p": "FAIL"})],
        {"p"},
        enforce=True,
        require_full=False,
    )
    assert (v["verdict"], [r["code"] for r in v["reasons"]]) == (
        "FAIL",
        ["PROTECTED_TASK_FAILED_TWICE", "BENCHMARK_TOO_NEW"],
    )


def test_history_refuses_names_that_can_sort_out_of_order_and_unknown_files(tmp_path):
    for name in ("run-9", "run-10"):
        (tmp_path / "h" / name).mkdir(parents=True)
        (tmp_path / "h" / name / "s.json").write_text(
            json.dumps(run({"a": "PASS"})), encoding="utf-8"
        )
    with pytest.raises(tool.ContractError, match="names of one length"):
        tool._history(tmp_path / "h", "fp1")
    newer = tmp_path / "n" / "20261216T0100Z"
    newer.mkdir(parents=True)
    (newer / "pc-evals-summary.json").write_text(
        json.dumps({**run({"a": "PASS"}), "schema": "gaia/pc-evals-summary@2"}),
        encoding="utf-8",
    )
    with pytest.raises(tool.ContractError, match="pc-evals-summary@2"):
        tool._history(tmp_path / "n", "fp1")
