# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/memory_eval_gate.py: the memory benchmark's regression threshold."""

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "util"))

import memory_eval_gate as gate  # noqa: E402


def _card(**statuses):
    return {"scenarios": [{"scenario_id": k, "status": v} for k, v in statuses.items()]}


def test_a_drop_within_the_margin_passes():
    base = _card(**{f"s{i}": "PASS" for i in range(10)})
    now = _card(**{f"s{i}": ("FAIL" if i == 0 else "PASS") for i in range(10)})
    verdict = gate.judge("gaia_memory", base, now, 0.1)
    assert verdict.ok and verdict.regressed == ["s0"]


def test_a_drop_past_the_margin_fails_and_names_the_flips():
    base = _card(a="PASS", b="PASS", c="PASS", d="FAIL")
    now = _card(a="FAIL", b="FAIL", c="PASS", d="PASS")
    verdict = gate.judge("gaia_memory", base, now, 0.1)
    assert not verdict.ok
    assert verdict.regressed == ["a", "b"] and verdict.improved == ["d"]
    assert "50% pass now vs 75%" in verdict.message


def test_only_scenarios_both_scored_count():
    # The nightly tier runs a subset: the baseline's other scenarios are not counted.
    base = _card(a="PASS", b="PASS", other="FAIL")
    now = _card(a="PASS", b="PASS")
    assert gate.judge("gaia_memory", base, now, 0.0).ok


def test_an_error_or_timeout_is_not_a_pass():
    base = _card(a="PASS", b="PASS")
    now = _card(a="PASS", b="TIMEOUT")
    assert not gate.judge("gaia_memory", base, now, 0.1).ok


def test_nothing_in_common_fails():
    assert not gate.judge("gaia_memory", _card(a="PASS"), _card(b="PASS"), 0.5).ok


def _write(path: Path, card: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(card), encoding="utf-8")


def test_no_baseline_fails_and_says_how_to_capture_one(tmp_path):
    _write(tmp_path / "out" / "gaia_memory" / "scorecard.json", _card(a="PASS"))
    (tmp_path / "base").mkdir()
    verdicts = gate.run(tmp_path / "base", tmp_path / "out", ["gaia_memory"], 0.1)
    assert not verdicts[0].ok
    assert "memory-full" in verdicts[0].message


def test_no_scorecard_fails(tmp_path):
    _write(tmp_path / "base" / "scorecard_gaia_memory.json", _card(a="PASS"))
    verdicts = gate.run(tmp_path / "base", tmp_path / "out", ["gaia_memory"], 0.1)
    assert not verdicts[0].ok and "no scorecard" in verdicts[0].message


def test_main_reads_the_margin_and_exits_by_the_verdict(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    _write(tmp_path / "base" / "scorecard_gaia_memory.json", _card(a="PASS", b="PASS"))
    _write(
        tmp_path / "out" / "gaia_memory" / "scorecard.json", _card(a="PASS", b="FAIL")
    )
    tiers = tmp_path / "tiers.json"
    argv = [
        "--baseline-dir",
        str(tmp_path / "base"),
        "--results-dir",
        str(tmp_path / "out"),
        "--category",
        "gaia_memory",
        "--tiers-file",
        str(tiers),
    ]
    tiers.write_text(json.dumps({"memory": {"max_pass_rate_drop": 0.5}}), "utf-8")
    assert gate.main(argv) == 0
    tiers.write_text(json.dumps({"memory": {"max_pass_rate_drop": 0.1}}), "utf-8")
    assert gate.main(argv) == 1
    tiers.write_text(json.dumps({"memory": {}}), "utf-8")
    with pytest.raises(SystemExit, match="max_pass_rate_drop"):
        gate.main(argv)


def test_the_committed_margin_is_read_from_the_tier_file():
    assert 0 < gate.max_drop_from(gate.TIERS_FILE) < 1
