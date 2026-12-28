# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""eval/ux_gates.json and the checks that measure it name the same metrics."""

import json
import math
import re
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

from gaia.harness_modes import MODES
from util import ux_gates

REPO = Path(__file__).resolve().parents[2]
TABLE = ux_gates.load()
METRICS = {row["id"]: row for row in TABLE["metrics"]}
#: How a check names its metric: gate("id"), case("id", ...), uxGate('id', ...), step("id", ...),
#: and r["id"] == "id" in the C++ test. A time is also known by its unit.
NAMED = re.compile(
    r"""(?:\bgate\(|\bcase\(\s*|\buxGate\(|\bstep\(|r\["id"\] == )["'](\w+)["']"""
)


TIMED = re.compile(r"""["'](\w+_m?s)["']""")


def _measured(file: str) -> set:
    text = (REPO / file).read_text(encoding="utf-8")
    return {*NAMED.findall(text), *TIMED.findall(text)}


def test_every_metric_is_measured_where_the_table_says():
    for metric, row in METRICS.items():
        for file in [
            TABLE["checks"][row["check"]]["file"],
            *row.get("also_checked_in", []),
        ]:
            assert metric in _measured(file), f"{file} doesn't measure {metric}"


@pytest.mark.parametrize("check", TABLE["checks"])
def test_every_measured_metric_has_a_row(check):
    measured = _measured(TABLE["checks"][check]["file"])
    own = {metric for metric, row in METRICS.items() if row["check"] == check}
    assert measured == own


@pytest.mark.parametrize("check", TABLE["checks"])
def test_every_check_runs_in_the_workflows_it_names(check):
    row = TABLE["checks"][check]
    command = {
        "tests/integration/test_ux_gates.py": "tests/integration/test_ux_gates.py",
        "src/gaia/apps/webui/visual/perf.bench.ts": "npm run perf:gate",
        "util/compare_app_speed.py": "util/compare_app_speed.py",
    }[row["file"]]
    for workflow in row["workflows"]:
        text = (REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        steps = "\n".join(x for x in text.splitlines() if not re.match(r"\s*- '", x))
        assert command in steps, f"{workflow} doesn't run {command}"


def test_every_row_says_what_a_person_feels_and_why():
    assert len(METRICS) == len(TABLE["metrics"]), "a metric is listed twice"
    for metric, row in METRICS.items():
        for field in ("feels", "why", "unit"):
            assert row[field].strip(), f"{metric} has no {field}"
        assert row.get("limits") or row.get("against_release"), f"{metric} has no limit"


def test_what_is_not_gated_yet_says_why_and_how_to_turn_it_on():
    for gap in TABLE.get("not_gated_yet", []):
        for field in ("what", "feels", "why_not", "turn_on"):
            assert gap[field].strip(), f"{gap} has no {field}"


#: Counted on every pull request, so every size has a measured number.
COUNTED = (
    "prompt_chars",
    "reread_tokens",
    "requests_before_answer",
    "requests_after_answer",
)


@pytest.mark.parametrize("metric", COUNTED)
def test_every_size_has_a_baseline(metric):
    sizes = {b["size"] for b in TABLE["baselines"] if b["metric"] == metric}
    assert sizes == set(MODES)


def test_a_baseline_says_where_it_came_from_and_meets_its_limit():
    for row in TABLE["baselines"]:
        for field in ("model", "size", "hardware", "build", "date", "runs"):
            assert row[field], f"{row} has no {field}"
        gate = ux_gates.gate(row["metric"])
        if gate.known_issue(row["case"]) is None:
            assert row["value"] <= gate.limit(row["case"]), row


def test_every_app_prompt_has_one_baseline_per_model_and_size():
    limits = METRICS["prompt_chars"]["limits"]
    cases = {name for name in limits if not name.startswith("cpp-test/")}
    models = {name.split("/")[0] for name in cases}
    assert cases == {f"{model}/{size}" for model in models for size in MODES}
    rows = [row for row in TABLE["baselines"] if row["metric"] == "prompt_chars"]
    assert sorted(row["case"] for row in rows) == sorted(cases)
    for row in rows:
        assert row["case"] == f"{row['model']}/{row['size']}"


def test_a_prompt_that_got_smaller_lowers_its_limit():
    for row in TABLE["baselines"]:
        if row["metric"] == "prompt_chars":
            limit = ux_gates.gate("prompt_chars").limit(row["case"])
            assert limit <= math.ceil(row["value"] * 1.02 / 100) * 100, row


def test_the_first_matching_limit_wins():
    row = {"id": "m", "limits": {"ui/loom/*": 1, "*": 9}}
    assert ux_gates.Gate(row, "").limit("ui/loom/full") == 1
    assert ux_gates.Gate(row, "").limit("ui/llamacpp/full") == 9


def test_a_case_with_no_limit_is_an_error():
    with pytest.raises(KeyError, match="no limit"):
        ux_gates.Gate({"id": "m", "limits": {"a/*": 1}}, "").limit("b/full")


def test_a_failure_says_everything_needed_to_act(monkeypatch, tmp_path):
    out = tmp_path / "measured.jsonl"
    monkeypatch.setenv(ux_gates.OUT_ENV, str(out))
    gate = ux_gates.gate("reread_tokens")
    gate.check("ui/llamacpp/full/message-2", 62)
    with pytest.raises(ux_gates.UxGateFailure) as failed:
        gate.check("ui/llamacpp/full/message-2", 13_203)
    said = str(failed.value)
    for part in ("reread_tokens", "13203 tokens", "300 tokens", gate.rerun):
        assert part in said
    assert METRICS["reread_tokens"]["feels"] in said
    lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [x["value"] for x in lines] == [62, 13_203]
    assert "| 2 | 6632.5 | 62 to 13203 | 300 |" in ux_gates.measured_markdown(lines)


@pytest.mark.parametrize(
    "workflow, paths",
    [
        ("test_unit.yml", ["eval/ux_gates.json"]),
        (
            "test_distributed_seams.yml",
            [
                "eval/ux_gates.json",
                "src/gaia/ui/side_call.py",
                "src/gaia/ui/turn_queue.py",
                "src/gaia/ui/run_manager.py",
                "src/gaia/ui/warmup.py",
            ],
        ),
    ],
)
def test_files_that_set_the_limits_or_control_the_wait_trigger_ci(workflow, paths):
    source = REPO / ".github" / "workflows" / workflow
    triggers = yaml.load(source.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)[
        "on"
    ]
    for event in ("pull_request", "push"):
        patterns = triggers[event]["paths"]
        for path in paths:
            assert any(fnmatchcase(path, p) for p in patterns), (workflow, event, path)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1])
def test_a_missing_or_negative_timer_is_not_a_fast_measurement(bad):
    with pytest.raises(ux_gates.UxGateFailure, match="Invalid measurement"):
        ux_gates.gate("first_word_ms").check("ui/llamacpp/full", bad)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1])
def test_the_release_gate_checks_both_measurements(bad):
    for value, release in [(bad, 1), (1, bad), (bad, None)]:
        with pytest.raises(ux_gates.UxGateFailure, match="Invalid measurement"):
            ux_gates.gate("app_start_s").check_release("m/full", value, release)


def test_release_table_includes_the_same_slack_the_gate_allows():
    row = next(
        line
        for line in ux_gates.table_markdown(TABLE).splitlines()
        if "app_start_s" in line
    )
    assert "25%" in row and "plus 2 s" in row
    ux_gates.gate("app_start_s").check_release("m/full", 14.5, 10)
    with pytest.raises(ux_gates.UxGateFailure):
        ux_gates.gate("app_start_s").check_release("m/full", 14.501, 10)
