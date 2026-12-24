# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""eval/ux_gates.json and the checks that measure it name the same metrics."""

import json
import re
from pathlib import Path

import pytest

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


def test_a_prompt_that_got_smaller_lowers_its_limit():
    for row in TABLE["baselines"]:
        if row["metric"] == "prompt_chars":
            limit = ux_gates.gate("prompt_chars").limit(row["case"])
            assert limit <= row["value"] * 1.03, row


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
