# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for ``gaia.eval.runner``.

Tests cover:
  - validate_scenario (schema validation)
  - recompute_turn_score (weighted scoring)
  - _validate_turn_scores (dimension completeness)
  - _aggregate_performance (per-turn → scenario rollup)
  - _compute_effective_timeout (per-scenario timeout scaling)
  - find_scenarios (filtering by id/category/tags, with mocked YAML)
  - build_scenario_prompt (prompt assembly)
  - compare_scorecards (regression detection)
  - AgentEvalRunner.__init__ (configuration)

All file/network/subprocess calls are mocked — no real LLM or Agent UI needed.
"""

import copy
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from gaia.eval import runner
from gaia.eval.runner import (
    _SCORE_WEIGHTS,
    ScorecardMismatchError,
    _aggregate_performance,
    _compute_effective_timeout,
    _validate_turn_scores,
    compare_scorecards,
    recompute_turn_score,
    summarize_attempts,
    validate_scenario,
)

# ---------------------------------------------------------------------------
# validate_scenario
# ---------------------------------------------------------------------------


class TestValidateScenario:
    def _valid_scenario(self, **overrides):
        base = {
            "id": "test_scenario",
            "category": "general",
            "persona": "casual_user",
            "setup": {"index_documents": []},
            "turns": [
                {
                    "turn": 1,
                    "objective": "Ask about X",
                    "ground_truth": {"answer": "Y"},
                }
            ],
        }
        base.update(overrides)
        return base

    def test_valid_scenario_passes(self, tmp_path):
        data = self._valid_scenario()
        validate_scenario(tmp_path / "test.yaml", data)  # should not raise

    def test_missing_required_field(self, tmp_path):
        data = self._valid_scenario()
        del data["id"]
        with pytest.raises(ValueError, match="missing top-level field 'id'"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_missing_setup_index_documents(self, tmp_path):
        data = self._valid_scenario(setup={})
        with pytest.raises(ValueError, match="setup.index_documents is missing"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_empty_turns(self, tmp_path):
        data = self._valid_scenario(turns=[])
        with pytest.raises(ValueError, match="turns list is empty"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_duplicate_turn_numbers(self, tmp_path):
        data = self._valid_scenario(
            turns=[
                {
                    "turn": 1,
                    "objective": "X",
                    "ground_truth": {"answer": "A"},
                },
                {
                    "turn": 1,
                    "objective": "Y",
                    "ground_truth": {"answer": "B"},
                },
            ]
        )
        with pytest.raises(ValueError, match="duplicate turn number"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_non_sequential_turns(self, tmp_path):
        data = self._valid_scenario(
            turns=[
                {
                    "turn": 1,
                    "objective": "X",
                    "ground_truth": {"answer": "A"},
                },
                {
                    "turn": 3,
                    "objective": "Y",
                    "ground_truth": {"answer": "B"},
                },
            ]
        )
        with pytest.raises(ValueError, match="sequential"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_turn_without_objective(self, tmp_path):
        data = self._valid_scenario(
            turns=[{"turn": 1, "ground_truth": {"answer": "A"}}]
        )
        with pytest.raises(ValueError, match="missing 'objective'"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_turn_without_ground_truth_or_criteria(self, tmp_path):
        data = self._valid_scenario(turns=[{"turn": 1, "objective": "X"}])
        with pytest.raises(ValueError, match="ground_truth.*success_criteria"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_success_criteria_as_string_is_valid(self, tmp_path):
        data = self._valid_scenario(
            turns=[
                {"turn": 1, "objective": "X", "success_criteria": "Agent says hello"}
            ]
        )
        validate_scenario(tmp_path / "test.yaml", data)  # should not raise

    def test_success_criteria_as_dict_rejected(self, tmp_path):
        data = self._valid_scenario(
            turns=[
                {
                    "turn": 1,
                    "objective": "X",
                    "success_criteria": {"key": "val"},
                }
            ]
        )
        with pytest.raises(ValueError, match="success_criteria must be a string"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_persona_non_string_rejected(self, tmp_path):
        data = self._valid_scenario(persona=42)
        with pytest.raises(ValueError, match="persona must be a string"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_persona_empty_string_rejected(self, tmp_path):
        data = self._valid_scenario(persona="  ")
        with pytest.raises(ValueError, match="persona must be a non-empty string"):
            validate_scenario(tmp_path / "test.yaml", data)

    def test_custom_persona_accepted(self, tmp_path):
        data = self._valid_scenario(persona="my_custom_persona")
        validate_scenario(tmp_path / "test.yaml", data)  # should not raise

    def test_missing_path_in_index_documents(self, tmp_path):
        data = self._valid_scenario(setup={"index_documents": [{"title": "doc1"}]})
        with pytest.raises(ValueError, match="missing 'path' field"):
            validate_scenario(tmp_path / "test.yaml", data)


# ---------------------------------------------------------------------------
# recompute_turn_score
# ---------------------------------------------------------------------------


class TestRecomputeTurnScore:
    def _full_scores(self, **overrides):
        scores = {k: 8.0 for k in _SCORE_WEIGHTS}
        scores.update(overrides)
        return scores

    def test_uniform_scores(self):
        scores = {k: 8.0 for k in _SCORE_WEIGHTS}
        assert recompute_turn_score(scores) == pytest.approx(8.0)

    def test_missing_dimension_returns_minus_one(self):
        scores = {k: 8.0 for k in _SCORE_WEIGHTS}
        del scores["correctness"]
        assert recompute_turn_score(scores) == -1.0

    def test_non_numeric_dimension_returns_minus_one(self):
        scores = {k: 8.0 for k in _SCORE_WEIGHTS}
        scores["correctness"] = "high"
        assert recompute_turn_score(scores) == -1.0

    def test_clamps_to_range(self):
        scores = self._full_scores(correctness=15.0, personality=-5.0)
        result = recompute_turn_score(scores)
        # correctness clamped to 10, personality to 0
        expected = (
            10.0 * _SCORE_WEIGHTS["correctness"]
            + 0.0 * _SCORE_WEIGHTS["personality"]
            + sum(
                8.0 * w
                for k, w in _SCORE_WEIGHTS.items()
                if k not in ("correctness", "personality")
            )
        )
        assert result == pytest.approx(expected)

    def test_weighted_correctly(self):
        scores = {k: 0.0 for k in _SCORE_WEIGHTS}
        scores["correctness"] = 10.0
        result = recompute_turn_score(scores)
        assert result == pytest.approx(10.0 * _SCORE_WEIGHTS["correctness"])


# ---------------------------------------------------------------------------
# _validate_turn_scores
# ---------------------------------------------------------------------------


class TestValidateTurnScores:
    def test_no_warnings_when_all_complete(self):
        result = {
            "turns": [
                {
                    "turn": 1,
                    "scores": {k: 8.0 for k in _SCORE_WEIGHTS},
                    "overall_score": 8.0,
                }
            ]
        }
        assert _validate_turn_scores(result) == []

    def test_warns_on_missing_dimensions(self):
        result = {
            "turns": [
                {
                    "turn": 1,
                    "scores": {"correctness": 8.0},  # missing other dimensions
                    "overall_score": 8.0,
                }
            ]
        }
        warnings = _validate_turn_scores(result)
        assert len(warnings) == 1
        assert "Turn 1" in warnings[0]

    def test_no_warning_when_no_overall_score(self):
        result = {"turns": [{"turn": 1, "scores": {}, "overall_score": None}]}
        assert _validate_turn_scores(result) == []


# ---------------------------------------------------------------------------
# _aggregate_performance
# ---------------------------------------------------------------------------


class TestAggregatePerformance:
    def test_aggregates_from_turns(self):
        result = {
            "turns": [
                {
                    "performance": {
                        "tokens_per_second": 40.0,
                        "time_to_first_token": 1.0,
                        "input_tokens": 100,
                        "output_tokens": 200,
                        "flags": ["slow"],
                    }
                },
                {
                    "performance": {
                        "tokens_per_second": 60.0,
                        "time_to_first_token": 0.5,
                        "input_tokens": 150,
                        "output_tokens": 250,
                        "flags": ["ok"],
                    }
                },
            ]
        }
        _aggregate_performance(result, "test-scenario")
        ps = result["performance_summary"]
        assert ps["avg_tokens_per_second"] == pytest.approx(50.0, abs=0.1)
        assert ps["avg_time_to_first_token"] == pytest.approx(0.75, abs=0.001)
        assert ps["total_input_tokens"] == 250
        assert ps["total_output_tokens"] == 450
        assert "slow" in ps["flags"]
        assert "ok" in ps["flags"]

    def test_none_when_no_perf_data(self):
        result = {"turns": [{"performance": None}]}
        _aggregate_performance(result, "s")
        assert result["performance_summary"] is None

    def test_handles_missing_performance_key(self):
        result = {"turns": [{"turn": 1}]}
        _aggregate_performance(result, "s")
        assert result["performance_summary"] is None

    def test_skips_invalid_values(self):
        result = {
            "turns": [
                {
                    "performance": {
                        "tokens_per_second": -1,  # invalid
                        "time_to_first_token": 0,  # invalid
                        "input_tokens": "not_a_number",
                        "output_tokens": 100,
                    }
                }
            ]
        }
        _aggregate_performance(result, "s")
        ps = result["performance_summary"]
        assert ps["avg_tokens_per_second"] is None
        assert ps["avg_time_to_first_token"] is None
        assert ps["total_output_tokens"] == 100


# ---------------------------------------------------------------------------
# _compute_effective_timeout
# ---------------------------------------------------------------------------


class TestComputeEffectiveTimeout:
    def test_base_timeout_when_no_turns_or_docs(self):
        result = _compute_effective_timeout(
            900, {"turns": [], "setup": {"index_documents": []}}
        )
        assert result >= 240  # at least startup overhead

    def test_scales_with_turns_and_docs(self):
        scenario = {
            "turns": [{"turn": 1}, {"turn": 2}],
            "setup": {"index_documents": [{"path": "a.pdf"}, {"path": "b.pdf"}]},
        }
        expected = 240 + 2 * 90 + 2 * 200  # startup + docs + turns = 820
        result = _compute_effective_timeout(100, scenario)
        assert result == expected

    def test_capped_at_max(self):
        scenario = {
            "turns": [{"turn": i} for i in range(100)],
            "setup": {"index_documents": [{"path": f"{i}.pdf"} for i in range(100)]},
        }
        result = _compute_effective_timeout(900, scenario)
        assert result <= 7200


# ---------------------------------------------------------------------------
# find_scenarios (with mocked filesystem)
# ---------------------------------------------------------------------------


class TestFindScenarios:
    def _write_scenario(self, d, sid, category="general", tags=None):
        data = {
            "id": sid,
            "category": category,
            "persona": "casual_user",
            "setup": {"index_documents": []},
            "turns": [{"turn": 1, "objective": "X", "ground_truth": {"answer": "A"}}],
        }
        if tags:
            data["tags"] = tags
        path = d / f"{sid}.yaml"
        path.write_text(yaml.dump(data), encoding="utf-8")
        return path

    def test_finds_by_category(self, tmp_path, monkeypatch):
        monkeypatch.setattr("gaia.eval.runner.SCENARIOS_DIR", tmp_path)
        monkeypatch.setattr(
            "gaia.eval.runner.USER_SCENARIOS_DIR", tmp_path / "no-exist"
        )
        self._write_scenario(tmp_path, "s1", category="rag")
        self._write_scenario(tmp_path, "s2", category="tool")

        from gaia.eval.runner import find_scenarios

        results = find_scenarios(category="rag")
        assert len(results) == 1
        assert results[0][1]["id"] == "s1"

    def test_finds_by_id(self, tmp_path, monkeypatch):
        monkeypatch.setattr("gaia.eval.runner.SCENARIOS_DIR", tmp_path)
        monkeypatch.setattr(
            "gaia.eval.runner.USER_SCENARIOS_DIR", tmp_path / "no-exist"
        )
        self._write_scenario(tmp_path, "alpha")
        self._write_scenario(tmp_path, "beta")

        from gaia.eval.runner import find_scenarios

        results = find_scenarios(scenario_id="beta")
        assert len(results) == 1
        assert results[0][1]["id"] == "beta"

    def test_filters_by_tags(self, tmp_path, monkeypatch):
        monkeypatch.setattr("gaia.eval.runner.SCENARIOS_DIR", tmp_path)
        monkeypatch.setattr(
            "gaia.eval.runner.USER_SCENARIOS_DIR", tmp_path / "no-exist"
        )
        self._write_scenario(tmp_path, "s1", tags=["v1", "regression"])
        self._write_scenario(tmp_path, "s2", tags=["v2"])

        from gaia.eval.runner import find_scenarios

        results = find_scenarios(tags=["regression"])
        assert len(results) == 1
        assert results[0][1]["id"] == "s1"

    def test_extra_dirs_override(self, tmp_path, monkeypatch):
        builtin = tmp_path / "builtin"
        builtin.mkdir()
        extra = tmp_path / "extra"
        extra.mkdir()
        monkeypatch.setattr("gaia.eval.runner.SCENARIOS_DIR", builtin)
        monkeypatch.setattr(
            "gaia.eval.runner.USER_SCENARIOS_DIR", tmp_path / "no-exist"
        )
        self._write_scenario(builtin, "overlap", category="old")
        self._write_scenario(extra, "overlap", category="new")

        from gaia.eval.runner import find_scenarios

        results = find_scenarios(extra_dirs=[str(extra)])
        assert len(results) == 1
        assert results[0][1]["category"] == "new"


# ---------------------------------------------------------------------------
# build_scenario_prompt
# ---------------------------------------------------------------------------


class TestBuildScenarioPrompt:
    def test_includes_scenario_yaml(self, monkeypatch):
        # Mock the prompt-file loaders
        monkeypatch.setattr("gaia.eval.runner._load_simulator_content", lambda: "SIM")
        monkeypatch.setattr("gaia.eval.runner._load_judge_turn_content", lambda: "TURN")
        monkeypatch.setattr(
            "gaia.eval.runner._load_judge_scenario_content", lambda: "SCENARIO"
        )
        from gaia.eval.runner import build_scenario_prompt

        scenario = {"id": "test_s", "category": "rag", "turns": []}
        prompt = build_scenario_prompt(
            scenario, {"documents": []}, "http://localhost:4200"
        )
        assert "test_s" in prompt
        assert "SIM" in prompt
        assert "TURN" in prompt
        assert "SCENARIO" in prompt
        assert "http://localhost:4200" in prompt

    def test_agent_type_injected(self, monkeypatch):
        monkeypatch.setattr("gaia.eval.runner._load_simulator_content", lambda: "")
        monkeypatch.setattr("gaia.eval.runner._load_judge_turn_content", lambda: "")
        monkeypatch.setattr("gaia.eval.runner._load_judge_scenario_content", lambda: "")
        from gaia.eval.runner import build_scenario_prompt

        prompt = build_scenario_prompt(
            {"id": "s", "turns": []},
            {},
            "http://localhost:4200",
            agent_type="gaia-lite",
        )
        assert 'agent_type="gaia-lite"' in prompt

    def _mock_prompt_files(self, monkeypatch):
        monkeypatch.setattr("gaia.eval.runner._load_simulator_content", lambda: "SIM")
        monkeypatch.setattr("gaia.eval.runner._load_judge_turn_content", lambda: "TURN")
        monkeypatch.setattr(
            "gaia.eval.runner._load_judge_scenario_content", lambda: "SCENARIO"
        )

    def _pin_today(self, monkeypatch, today, followups=()):
        """Replace ``date.today`` and count samples. Later calls advance."""
        queued = (today, *followups)
        calls = {"n": 0}

        class _PinnedDate(date):
            @classmethod
            def today(cls):
                calls["n"] += 1
                index = min(calls["n"] - 1, len(queued) - 1)
                return queued[index]

        monkeypatch.setattr(runner, "date", _PinnedDate)
        return calls

    def _build(self, scenario):
        return runner.build_scenario_prompt(
            scenario, {"documents": []}, "http://localhost:4200"
        )

    @staticmethod
    def _scenario_yaml_block(prompt):
        marker = "## SCENARIO\n```yaml\n"
        start = prompt.index(marker) + len(marker)
        end = prompt.index("\n```", start)
        return prompt[start:end]

    def _load_reminder_scenario(self):
        path = runner.SCENARIOS_DIR / "memory" / "memory_reminder_management.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        validate_scenario(path, data)
        return data

    def test_reminder_deadline_resolves_from_eval_date(self, monkeypatch):
        self._mock_prompt_files(monkeypatch)
        self._pin_today(monkeypatch, date(2026, 10, 21))
        scenario = self._load_reminder_scenario()
        source = yaml.dump(scenario, default_flow_style=False)
        assert "{{eval_today}}" in source
        assert "{{eval_today_plus_14_days}}" in source
        assert "April" not in source

        block = self._scenario_yaml_block(self._build(scenario))
        parsed = yaml.safe_load(block)
        assert "{{" not in block
        assert "April" not in block
        assert "2026-04" not in block
        dates = {
            date.fromisoformat(match)
            for match in re.findall(r"\d{4}-\d{2}-\d{2}", block)
        }
        assert dates == {date(2026, 10, 21), date(2026, 11, 4)}

        for turn in parsed["turns"]:
            text = " ".join(
                [
                    turn["objective"],
                    turn["user_message"],
                    turn["ground_truth"]["expected_answer"],
                    turn["success_criteria"],
                ]
            )
            assert "2026-10-21" in text
            assert "2026-11-04" in text

        turn3 = parsed["turns"][2]
        assert turn3["turn"] == 3
        assert "14 calendar days" in turn3["ground_truth"]["expected_answer"]
        assert "14 calendar days" in turn3["success_criteria"]

    @pytest.mark.parametrize("today", [date(2026, 12, 25), date(2028, 2, 20)])
    def test_reminder_deadline_is_fourteen_calendar_days(self, monkeypatch, today):
        self._mock_prompt_files(monkeypatch)
        self._pin_today(monkeypatch, today)
        block = self._scenario_yaml_block(self._build(self._load_reminder_scenario()))
        parsed = yaml.safe_load(block)
        dates = {
            date.fromisoformat(match)
            for match in re.findall(r"\d{4}-\d{2}-\d{2}", block)
        }
        assert dates == {today, today + timedelta(days=14)}
        assert max(dates) - min(dates) == timedelta(days=14)
        assert parsed["turns"][2]["turn"] == 3
        assert "14 calendar days" in parsed["turns"][2]["success_criteria"]
        assert "{{" not in block

    def test_each_prompt_samples_today_once_without_mutating_scenario(
        self, monkeypatch
    ):
        self._mock_prompt_files(monkeypatch)
        scenario = self._load_reminder_scenario()
        snapshot = copy.deepcopy(scenario)

        # Second sample would be the next calendar day, as if midnight passed
        # between two date.today() calls inside one prompt build.
        first = self._pin_today(
            monkeypatch, date(2026, 10, 21), followups=(date(2026, 10, 22),)
        )
        first_block = self._scenario_yaml_block(self._build(scenario))
        assert first["n"] == 1
        assert "2026-10-21" in first_block
        assert "2026-11-04" in first_block
        assert "2026-10-22" not in first_block
        assert scenario == snapshot

        second = self._pin_today(monkeypatch, date(2026, 5, 1))
        second_block = self._scenario_yaml_block(self._build(scenario))
        second_dates = {
            date.fromisoformat(match)
            for match in re.findall(r"\d{4}-\d{2}-\d{2}", second_block)
        }
        assert second["n"] == 1
        assert second_dates == {date(2026, 5, 1), date(2026, 5, 15)}
        assert "2026-11-04" not in second_block
        assert scenario == snapshot
        assert "{{eval_today}}" in yaml.dump(scenario, default_flow_style=False)

    def test_unrelated_scenario_braces_and_historical_dates_unchanged(
        self, monkeypatch
    ):
        self._mock_prompt_files(monkeypatch)
        self._pin_today(monkeypatch, date(2099, 1, 1))
        scenario = {
            "id": "historical_braces",
            "category": "rag",
            "turns": [
                {
                    "turn": 1,
                    "objective": "Read the April 1, 2024 report",
                    "user_message": (
                        'Payload {"year": 2024} and template {name} '
                        "plus {{not_eval}} from 2024-04-01"
                    ),
                    "ground_truth": {"expected_answer": "Filed April 1, 2024"},
                    "success_criteria": "Keep {braces} and the 2024-04-01 date",
                }
            ],
        }
        expected = yaml.dump(scenario, default_flow_style=False)
        block = self._scenario_yaml_block(self._build(scenario))
        assert block == expected
        assert "2099-01-01" not in block
        assert "April 1, 2024" in block
        assert "{{not_eval}}" in block
        assert '{"year": 2024}' in block


# ---------------------------------------------------------------------------
# compare_scorecards
# ---------------------------------------------------------------------------


class TestCompareScorecards:
    def _write_scorecard(self, path, scenarios, summary_overrides=None):
        summary = {
            "total_scenarios": len(scenarios),
            "passed": sum(1 for s in scenarios if s["status"] == "PASS"),
            "failed": sum(1 for s in scenarios if s["status"] == "FAIL"),
            "pass_rate": 0.0,
            "judged_pass_rate": 0.0,
            "avg_score": 0.0,
        }
        total = summary["total_scenarios"]
        if total:
            summary["pass_rate"] = summary["passed"] / total
        if summary_overrides:
            summary.update(summary_overrides)
        data = {"summary": summary, "scenarios": scenarios}
        Path(path).write_text(json.dumps(data), encoding="utf-8")

    def test_detects_regression(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [{"scenario_id": "s1", "status": "PASS", "overall_score": 8.0}],
        )
        self._write_scorecard(
            curr,
            [{"scenario_id": "s1", "status": "FAIL", "overall_score": 3.0}],
        )
        result = compare_scorecards(base, curr)
        assert len(result["regressed"]) == 1
        assert result["regressed"][0]["scenario_id"] == "s1"

    def test_detects_improvement(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [{"scenario_id": "s1", "status": "FAIL", "overall_score": 3.0}],
        )
        self._write_scorecard(
            curr,
            [{"scenario_id": "s1", "status": "PASS", "overall_score": 8.0}],
        )
        result = compare_scorecards(base, curr)
        assert len(result["improved"]) == 1

    def test_detects_score_regression(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [{"scenario_id": "s1", "status": "PASS", "overall_score": 9.0}],
        )
        self._write_scorecard(
            curr,
            [{"scenario_id": "s1", "status": "PASS", "overall_score": 6.5}],
        )
        result = compare_scorecards(base, curr)
        assert len(result["score_regressed"]) == 1

    def test_only_in_baseline_and_current(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [{"scenario_id": "old", "status": "PASS", "overall_score": 8.0}],
        )
        self._write_scorecard(
            curr,
            [{"scenario_id": "new", "status": "PASS", "overall_score": 8.0}],
        )
        result = compare_scorecards(base, curr)
        assert "old" in result["only_in_baseline"]
        assert "new" in result["only_in_current"]

    def test_corpus_changed(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [{"scenario_id": "s1", "status": "PASS", "overall_score": 8.0}],
        )
        self._write_scorecard(
            curr,
            [
                {
                    "scenario_id": "s1",
                    "status": "SKIPPED_NO_DOCUMENT",
                    "overall_score": None,
                }
            ],
        )
        result = compare_scorecards(base, curr)
        assert len(result["corpus_changed"]) == 1

    def test_missing_baseline_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            compare_scorecards(tmp_path / "nope.json", tmp_path / "also-nope.json")

    def test_time_regression(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [
                {
                    "scenario_id": "s1",
                    "status": "PASS",
                    "overall_score": 8.0,
                    "elapsed_s": 30.0,
                }
            ],
        )
        self._write_scorecard(
            curr,
            [
                {
                    "scenario_id": "s1",
                    "status": "PASS",
                    "overall_score": 8.0,
                    "elapsed_s": 120.0,
                }
            ],
        )
        result = compare_scorecards(base, curr)
        assert len(result["time_regressed"]) == 1
        # Slower but still passing at the same score — status verdict unchanged.
        assert [e["scenario_id"] for e in result["unchanged"]] == ["s1"]
        assert result["regressed"] == []

    def _scenario(self, sid, status, score, elapsed):
        return {
            "scenario_id": sid,
            "status": status,
            "overall_score": score,
            "elapsed_s": elapsed,
        }

    def test_slower_pass_to_fail_counts_as_regression(self, tmp_path, capsys):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [
                self._scenario("smart_discovery", "PASS", 9.45, 179.1),
                self._scenario("fixed", "FAIL", 3.0, 10.0),
            ],
        )
        self._write_scorecard(
            curr,
            [
                self._scenario("smart_discovery", "FAIL", 2.72, 452.0),
                self._scenario("fixed", "PASS", 9.0, 10.0),
            ],
        )
        result = compare_scorecards(base, curr)
        assert [e["scenario_id"] for e in result["regressed"]] == ["smart_discovery"]
        assert [e["scenario_id"] for e in result["time_regressed"]] == [
            "smart_discovery"
        ]
        assert [e["scenario_id"] for e in result["improved"]] == ["fixed"]
        out = capsys.readouterr().out
        assert "0 regressions" not in out
        assert "[WARN] 1 regression(s) detected!" in out

    def test_slower_fail_to_pass_counts_as_improvement(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(base, [self._scenario("s1", "FAIL", 3.0, 10.0)])
        self._write_scorecard(curr, [self._scenario("s1", "PASS", 9.0, 50.0)])
        result = compare_scorecards(base, curr)
        assert len(result["improved"]) == 1
        assert len(result["time_regressed"]) == 1

    def test_slower_score_drop_counts_as_score_regression(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(base, [self._scenario("s1", "PASS", 9.0, 10.0)])
        self._write_scorecard(curr, [self._scenario("s1", "PASS", 6.0, 50.0)])
        result = compare_scorecards(base, curr)
        assert len(result["score_regressed"]) == 1
        assert len(result["time_regressed"]) == 1

    def test_exactly_double_time_is_not_a_time_regression(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(base, [self._scenario("s1", "PASS", 9.0, 10.0)])
        self._write_scorecard(curr, [self._scenario("s1", "FAIL", 2.0, 20.0)])
        result = compare_scorecards(base, curr)
        assert result["time_regressed"] == []
        assert len(result["regressed"]) == 1

    def test_skipped_or_unmeasured_never_time_regressed(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._write_scorecard(
            base,
            [
                self._scenario("skip", "PASS", 9.0, 10.0),
                self._scenario("err", "PASS", 9.0, 10.0),
            ],
        )
        self._write_scorecard(
            curr,
            [
                self._scenario("skip", "SKIPPED_NO_DOCUMENT", None, 500.0),
                self._scenario("err", "INFRA_ERROR", None, 500.0),
            ],
        )
        result = compare_scorecards(base, curr)
        assert result["time_regressed"] == []
        assert result["regressed"] == []
        assert len(result["corpus_changed"]) == 1
        assert len(result["unmeasured"]) == 1

    def _runs(self, path, statuses, elapsed=None):
        """One scenario run once per status, folded the way --iterations folds it."""
        attempts = [
            {
                "scenario_id": "s1",
                "status": status,
                "overall_score": 9.0 if status == "PASS" else 2.0,
                "elapsed_s": seconds,
            }
            for status, seconds in zip(statuses, elapsed or [0] * len(statuses))
        ]
        self._write_scorecard(path, [summarize_attempts(attempts)])

    @pytest.mark.parametrize(
        "before, after, bucket",
        [
            (["PASS"] * 3, ["PASS", "PASS", "FAIL"], "flaky"),
            (["PASS"] * 3, ["FAIL"] * 3, "regressed"),
            (["PASS", "PASS", "FAIL"], ["FAIL"], "flaky"),
            (["PASS", "PASS", "FAIL"], ["PASS"], "flaky"),
            (["PASS"], ["FAIL"], "regressed"),
            (["PASS"] * 10, ["PASS"] + ["FAIL"] * 9, "regressed"),
            (["PASS"] * 10, ["PASS"] * 7 + ["FAIL"] * 3, "flaky"),
            (["PASS", "PASS", "FAIL"], ["FAIL"] * 3, "flaky"),
            (["PASS", "PASS", "FAIL"], ["FAIL"] * 30, "regressed"),
            (["PASS"], ["PASS"] + ["FAIL"] * 9, "flaky"),
        ],
    )
    def test_repeated_runs(self, tmp_path, before, after, bucket):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._runs(base, before)
        self._runs(curr, after)
        result = compare_scorecards(base, curr)
        buckets = ("improved", "regressed", "score_regressed", "flaky", "unchanged")
        assert [name for name in buckets if result[name]] == [bucket]

    def test_repeated_runs_compare_by_their_mean_score(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        scored = {"scenario_id": "s1", "status": "PASS"}
        attempts = [{**scored, "overall_score": s} for s in (10.0, 10.0, 7.0)]
        self._write_scorecard(base, [summarize_attempts(attempts)])
        self._write_scorecard(curr, [{**scored, "overall_score": 6.0}])
        assert compare_scorecards(base, curr)["score_regressed"]

    def test_slow_flaky_run_is_not_a_time_regression(self, tmp_path):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._runs(base, ["PASS"] * 3, elapsed=[60, 60, 60])
        self._runs(curr, ["PASS", "PASS", "FAIL"], elapsed=[60, 60, 130])
        result = compare_scorecards(base, curr)
        assert result["flaky"]
        assert result["time_regressed"] == []

    def test_flaky_report_shows_pass_counts(self, tmp_path, capsys):
        base = tmp_path / "base.json"
        curr = tmp_path / "curr.json"
        self._runs(base, ["PASS"] * 3)
        self._runs(curr, ["PASS", "PASS", "FAIL"])
        compare_scorecards(base, curr)
        out = capsys.readouterr().out
        assert "FLAKY (1 scenario(s))" in out
        assert "3/3 passed → 2/3 passed" in out
        assert "No status changes" not in out


# ---------------------------------------------------------------------------
# AgentEvalRunner.__init__
# ---------------------------------------------------------------------------


class TestAgentEvalRunnerInit:
    def test_defaults(self):
        from gaia.eval.runner import DEFAULT_MODEL, AgentEvalRunner

        runner = AgentEvalRunner()
        assert runner.backend_url == "http://localhost:4200"
        # Assert against the constant, not a literal: this used to hardcode the
        # judge model id and broke on every model bump. What matters here is that
        # the runner picks up the module default, not which model that happens
        # to be. The judge id itself is asserted once, in test_config.py.
        assert runner.model == DEFAULT_MODEL
        assert runner.budget == "2.00"
        assert runner.timeout == 900

    def test_custom_args(self, tmp_path):
        from gaia.eval.runner import AgentEvalRunner

        runner = AgentEvalRunner(
            backend_url="http://custom:5000",
            model="claude-opus-4",
            budget_per_scenario="5.00",
            timeout_per_scenario=1200,
            results_dir=str(tmp_path),
            tags=["regression"],
            agent_type="gaia-lite",
        )
        assert runner.backend_url == "http://custom:5000"
        assert runner.model == "claude-opus-4"
        assert runner.budget == "5.00"
        assert runner.timeout == 1200
        assert runner.results_dir == tmp_path
        assert runner.tags == ["regression"]
        assert runner.agent_type == "gaia-lite"


# ---------------------------------------------------------------------------
# compare_scorecards — judge-mismatch guard
# ---------------------------------------------------------------------------


class TestJudgeMismatchRefused:
    """A score is the judge's opinion, so a diff across two judges is not a diff.

    The eval model also drives every scenario, so this used to be a warning
    printed above a full diff that still read as a regression report. It is
    now a refusal (ScorecardMismatchError, exit 3 from the CLI).
    """

    def _write(self, path, judge, score, status="PASS"):
        data = {
            "summary": {
                "total_scenarios": 1,
                "passed": 1 if status == "PASS" else 0,
                "failed": 0 if status == "PASS" else 1,
                "pass_rate": 1.0 if status == "PASS" else 0.0,
                "judged_pass_rate": 1.0 if status == "PASS" else 0.0,
                "avg_score": score,
            },
            "scenarios": [
                {"scenario_id": "s1", "status": status, "overall_score": score}
            ],
        }
        if judge is not None:
            data["config"] = {"model": judge}
        Path(path).write_text(json.dumps(data), encoding="utf-8")

    def test_refuses_when_judges_differ(self, tmp_path):
        self._write(tmp_path / "base.json", "claude-sonnet-4-6", 8.0)
        self._write(tmp_path / "curr.json", "claude-opus-5", 3.0, status="FAIL")

        with pytest.raises(ScorecardMismatchError) as err:
            compare_scorecards(tmp_path / "base.json", tmp_path / "curr.json")
        assert "claude-sonnet-4-6" in str(err.value)
        assert "claude-opus-5" in str(err.value)

    def test_compares_when_judges_match(self, tmp_path):
        self._write(tmp_path / "base.json", "claude-opus-5", 8.0)
        self._write(tmp_path / "curr.json", "claude-opus-5", 3.0, status="FAIL")

        result = compare_scorecards(tmp_path / "base.json", tmp_path / "curr.json")

        assert len(result["regressed"]) == 1

    def test_compares_when_the_baseline_records_no_judge(self, tmp_path):
        """Older scorecards predate the config block; there is nothing to hold to."""
        self._write(tmp_path / "base.json", None, 8.0)
        self._write(tmp_path / "curr.json", "claude-opus-5", 6.0)

        compare_scorecards(tmp_path / "base.json", tmp_path / "curr.json")

    def test_refuses_a_current_run_that_records_no_judge(self, tmp_path):
        self._write(tmp_path / "base.json", "claude-opus-5", 8.0)
        self._write(tmp_path / "curr.json", None, 6.0)

        with pytest.raises(ScorecardMismatchError, match="does not record"):
            compare_scorecards(tmp_path / "base.json", tmp_path / "curr.json")


# ---------------------------------------------------------------------------
# MCP config resolution (#3981)
# ---------------------------------------------------------------------------


BACKEND = "http://127.0.0.1:4301"


class TestResolveMcpConfig:
    """The tracked config is a template; the interpreter is resolved per run."""

    def test_the_agent_ui_server_drives_the_requested_backend(self, tmp_path):
        resolved = runner.resolve_mcp_config(tmp_path, BACKEND)

        args = json.loads(resolved.read_text(encoding="utf-8"))["mcpServers"][
            "gaia-agent-ui"
        ]["args"]
        assert args[-2:] == ["--backend", BACKEND]

    def test_the_agent_ui_server_reads_the_runs_api_token(self, tmp_path):
        from gaia.ui.api_token import token_path

        resolved = runner.resolve_mcp_config(tmp_path, BACKEND)

        env = json.loads(resolved.read_text(encoding="utf-8"))["mcpServers"][
            "gaia-agent-ui"
        ]["env"]
        assert env["GAIA_UI_TOKEN_FILE"] == str(token_path())
        assert env["GAIA_MEMORY_ADMIN"] == "1"

    def test_a_template_without_the_agent_ui_server_is_refused(
        self, tmp_path, monkeypatch
    ):
        template = tmp_path / "mcp-config.json"
        template.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        with pytest.raises(ValueError, match="gaia-agent-ui"):
            runner.resolve_mcp_config(tmp_path / "run", BACKEND)

    def test_resolved_config_names_the_running_interpreter(self, tmp_path):
        resolved = runner.resolve_mcp_config(tmp_path, BACKEND)

        config = json.loads(resolved.read_text(encoding="utf-8"))
        assert config["mcpServers"]["gaia-agent-ui"]["command"] == sys.executable

    def test_resolved_copy_lands_in_the_run_dir(self, tmp_path):
        resolved = runner.resolve_mcp_config(tmp_path, BACKEND)

        assert resolved.parent == tmp_path
        assert resolved != runner.MCP_CONFIG

    def test_template_on_disk_is_left_untouched(self, tmp_path):
        before = runner.MCP_CONFIG.read_bytes()

        runner.resolve_mcp_config(tmp_path, BACKEND)

        assert runner.MCP_CONFIG.read_bytes() == before
        assert json.loads(before)["mcpServers"]["gaia-agent-ui"]["command"] == "python"

    def test_relative_run_dir_yields_an_absolute_path(self, tmp_path, monkeypatch):
        # claude -p runs from REPO_ROOT, so a relative path would miss the file.
        monkeypatch.chdir(tmp_path)

        resolved = runner.resolve_mcp_config(Path("run"), BACKEND)

        assert resolved.is_absolute()
        assert resolved == tmp_path.resolve() / "run" / "mcp-config.resolved.json"
        assert resolved.is_file()

    def test_non_python_commands_are_preserved(self, tmp_path, monkeypatch):
        template = tmp_path / "mcp-config.json"
        template.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "gaia-agent-ui": {"command": "python", "args": []},
                        "node-server": {"command": "npx"},
                    }
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        resolved = runner.resolve_mcp_config(tmp_path / "run", BACKEND)

        config = json.loads(resolved.read_text(encoding="utf-8"))
        assert config["mcpServers"]["node-server"]["command"] == "npx"

    def test_rewritten_interpreter_is_logged(self, tmp_path, caplog):
        with caplog.at_level("DEBUG", logger=runner.logger.name):
            runner.resolve_mcp_config(tmp_path, BACKEND)

        # Match the raw args: %r doubles Windows backslashes in the message.
        assert any(
            "gaia-agent-ui" in r.args and sys.executable in r.args
            for r in caplog.records
            if isinstance(r.args, tuple)
        )

    @pytest.mark.parametrize(
        "command", ["python", "python3", "python3.12", "/usr/bin/python3"]
    )
    def test_generic_interpreter_names_are_resolved(self, command):
        assert runner._resolve_mcp_command(command) == sys.executable

    @pytest.mark.parametrize("command", ["npx", "node", "uv", "gaia-mcp"])
    def test_other_commands_are_not_resolved(self, command):
        assert runner._resolve_mcp_command(command) == command


class TestMcpServerCommandPreflight:
    """A missing MCP command must fail at startup, not mid-run."""

    def test_passes_with_the_real_template(self):
        assert runner._check_mcp_server_commands() == []

    def test_errors_actionably_when_the_command_is_missing(self, tmp_path, monkeypatch):
        template = tmp_path / "mcp-config.json"
        template.write_text(
            json.dumps(
                {"mcpServers": {"node-server": {"command": "definitely-not-installed"}}}
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        errors = runner._check_mcp_server_commands()

        assert len(errors) == 1
        message = errors[0]
        assert "node-server" in message
        assert "definitely-not-installed" in message
        assert str(template) in message
        assert "INFRA_ERROR" in message

    def test_errors_when_a_server_has_no_command(self, tmp_path, monkeypatch):
        template = tmp_path / "mcp-config.json"
        template.write_text(
            json.dumps({"mcpServers": {"broken": {}}}), encoding="utf-8"
        )
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        errors = runner._check_mcp_server_commands()

        assert len(errors) == 1
        assert "broken" in errors[0]
        assert "no 'command'" in errors[0]

    def test_errors_on_a_malformed_template(self, tmp_path, monkeypatch):
        template = tmp_path / "mcp-config.json"
        template.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        errors = runner._check_mcp_server_commands()

        assert len(errors) == 1
        assert "not valid JSON" in errors[0]

    def test_preflight_surfaces_the_command_check(self, tmp_path, monkeypatch):
        template = tmp_path / "mcp-config.json"
        template.write_text(
            json.dumps({"mcpServers": {"ghost": {"command": "no-such-binary-xyz"}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        errors = runner.preflight_check("http://127.0.0.1:1")

        assert any("no-such-binary-xyz" in e for e in errors)


_CRASH_AT_IMPORT = """
import sys
sys.stderr.write("Traceback (most recent call last):\\n")
sys.stderr.write("ModuleNotFoundError: No module named 'mcp'\\n")
sys.exit(1)
"""

_ANSWERS_INITIALIZE = """
import json, sys
request = json.loads(sys.stdin.readline())
reply = {"jsonrpc": "2.0", "id": request["id"],
         "result": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "serverInfo": {"name": "fake", "version": "0"}}}
sys.stdout.write(json.dumps(reply) + "\\n")
sys.stdout.flush()
sys.stdin.read()
"""

_ANSWERS_WITH_ERROR = """
import json, sys
request = json.loads(sys.stdin.readline())
reply = {"jsonrpc": "2.0", "id": request["id"],
         "error": {"code": -32602, "message": "bad params"}}
sys.stdout.write(json.dumps(reply) + "\\n")
sys.stdout.flush()
sys.stdin.read()
"""

_HANGS = """
import sys, time
sys.stdin.readline()
time.sleep(60)
"""


class TestMcpServerHandshakePreflight:
    """A server whose command resolves can still die before speaking MCP."""

    @staticmethod
    def _server(tmp_path, source, env=None):
        script = tmp_path / "fake_launcher.py"
        script.write_text(source, encoding="utf-8")
        return {"command": sys.executable, "args": [str(script)], "env": env or {}}

    def test_server_crashing_at_import_names_the_missing_extra(self, tmp_path):
        error = runner._probe_mcp_server(
            "gaia-agent-ui", self._server(tmp_path, _CRASH_AT_IMPORT)
        )

        assert error is not None
        assert "gaia-agent-ui" in error
        assert "exited (code 1) before answering initialize" in error
        assert "amd-gaia[mcp]" in error
        assert "No module named 'mcp'" in error  # the server's own stderr

    def test_server_that_answers_initialize_passes(self, tmp_path):
        server = self._server(tmp_path, _ANSWERS_INITIALIZE)

        assert runner._probe_mcp_server("fake", server) is None

    def test_initialize_error_response_fails(self, tmp_path):
        error = runner._probe_mcp_server(
            "fake", self._server(tmp_path, _ANSWERS_WITH_ERROR)
        )

        assert error is not None
        assert "without a result" in error
        assert "bad params" in error

    def test_silent_server_times_out(self, tmp_path):
        error = runner._probe_mcp_server(
            "fake", self._server(tmp_path, _HANGS), timeout=1
        )

        assert error is not None
        assert "no initialize response within 1s" in error

    def test_server_env_is_passed_through(self, tmp_path):
        source = _ANSWERS_INITIALIZE.replace(
            "request = ",
            "assert __import__('os').environ['PROBE_MARK'] == 'x'\n" "request = ",
        )
        server = self._server(tmp_path, source, env={"PROBE_MARK": "x"})

        assert runner._probe_mcp_server("fake", server) is None

    def test_preflight_runs_the_handshake_after_the_command_check(
        self, tmp_path, monkeypatch
    ):
        server = self._server(tmp_path, _CRASH_AT_IMPORT)
        template = tmp_path / "mcp-config.json"
        template.write_text(
            json.dumps({"mcpServers": {"gaia-agent-ui": server}}), encoding="utf-8"
        )
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        errors = runner.preflight_check("http://127.0.0.1:1")

        assert any("amd-gaia[mcp]" in e for e in errors)

    def test_preflight_skips_the_handshake_when_the_command_is_missing(
        self, tmp_path, monkeypatch
    ):
        template = tmp_path / "mcp-config.json"
        template.write_text(
            json.dumps({"mcpServers": {"ghost": {"command": "no-such-binary-xyz"}}}),
            encoding="utf-8",
        )
        monkeypatch.setattr(runner, "MCP_CONFIG", template)

        def _must_not_probe():
            raise AssertionError("an unresolvable command must not be started")

        monkeypatch.setattr(runner, "_check_mcp_server_handshakes", _must_not_probe)

        errors = runner.preflight_check("http://127.0.0.1:1")

        assert any("no-such-binary-xyz" in e for e in errors)


class TestInfraErrorEarlyStop:
    """A broken harness must stop the run, not score every scenario 0."""

    @staticmethod
    def _scenarios(tmp_path, count):
        return [
            (
                tmp_path / f"s{i}.yaml",
                {
                    "id": f"s{i}",
                    "category": "rag_quality",
                    "setup": {"index_documents": []},
                    "turns": [{"turn": 1, "objective": "x", "success_criteria": "y"}],
                },
            )
            for i in range(count)
        ]

    def _run(self, tmp_path, monkeypatch, results):
        scenarios = self._scenarios(tmp_path, len(results))
        monkeypatch.setattr(runner, "find_scenarios", lambda **_kw: scenarios)
        monkeypatch.setattr(runner, "preflight_check", lambda *_a, **_kw: [])
        queue = list(results)
        calls = []

        def _fake_run(_path, scenario_data, *_a, **_kw):
            calls.append(scenario_data["id"])
            return {
                "scenario_id": scenario_data["id"],
                "category": scenario_data["category"],
                "overall_score": None,
                "turns": [],
                **queue.pop(0),
            }

        monkeypatch.setattr(runner, "run_scenario_subprocess", _fake_run)
        return runner.AgentEvalRunner(results_dir=str(tmp_path)), calls

    def test_stops_after_consecutive_infra_errors_with_one_cause(
        self, tmp_path, monkeypatch, capsys
    ):
        # Worded differently each time, as the driver writes it.
        closed = [
            {
                "status": "INFRA_ERROR",
                "root_cause": "MCP error -32000: CONNECTION_CLOSED",
            },
            {
                "status": "INFRA_ERROR",
                "root_cause": "system_status failed: Connection closed",
            },
            {"status": "INFRA_ERROR", "root_cause": "The MCP server exited; no tools."},
        ]
        eval_runner, calls = self._run(
            tmp_path, monkeypatch, closed + [{"status": "PASS"}] * 3
        )

        with pytest.raises(SystemExit) as exc:
            eval_runner.run(category="rag_quality")

        assert exc.value.code == 1
        assert calls == ["s0", "s1", "s2"]
        stderr = capsys.readouterr().err
        assert "3 consecutive INFRA_ERROR" in stderr
        assert "MCP server is unavailable" in stderr
        assert "3 scenario(s) were not run" in stderr

    def test_differing_causes_do_not_stop_the_run(self, tmp_path, monkeypatch):
        results = [
            {"status": "INFRA_ERROR", "root_cause": "CONNECTION_CLOSED"},
            {
                "status": "INFRA_ERROR",
                "error": "requested agent_type 'gaia' but ran 'chat'",
            },
            {"status": "INFRA_ERROR", "root_cause": "CONNECTION_CLOSED"},
            {"status": "FAIL", "overall_score": 2.0},
            {"status": "INFRA_ERROR", "root_cause": "CONNECTION_CLOSED"},
            {"status": "INFRA_ERROR", "root_cause": "CONNECTION_CLOSED"},
        ]
        eval_runner, calls = self._run(tmp_path, monkeypatch, results)

        scorecard = eval_runner.run(category="rag_quality")

        assert len(calls) == 6
        assert len(scorecard["scenarios"]) == 6

    def test_unrecognised_cause_must_repeat_to_count_as_the_same(self):
        def sig(sid, error):
            return runner._infra_error_signature(
                {"scenario_id": sid, "status": "INFRA_ERROR", "error": error}
            )

        assert sig("a", "a: disk full after 12s") == sig("b", "b: disk full after 3s")
        assert sig("a", "disk full") != sig("a", "quota exceeded")
        assert runner._infra_error_signature({"status": "FAIL"}) is None


# ---------------------------------------------------------------------------
# requires_asr / requires_vlm — skip visibly when the model is absent
# ---------------------------------------------------------------------------


class TestModelRequirements:
    @pytest.fixture(autouse=True)
    def _ffmpeg_present(self, monkeypatch):
        import gaia.audio.media

        monkeypatch.setattr(gaia.audio.media, "find_ffmpeg", lambda: "ffmpeg")

    def test_untagged_scenario_needs_nothing(self):
        assert runner._required_models({"tags": ["t1_basic"]}) == []
        assert runner._missing_requirements({}, set()) == []

    def test_present_models_are_not_missing(self):
        from gaia.audio.lemonade_asr import DEFAULT_ASR_MODEL
        from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

        scenario = {"tags": ["requires_asr", "requires_vlm"]}
        downloaded = {DEFAULT_ASR_MODEL, DEFAULT_MODEL_NAME}
        assert runner._missing_requirements(scenario, downloaded) == []

    def test_absent_model_is_named_with_its_tag(self):
        from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

        missing = runner._missing_requirements({"tags": ["requires_vlm"]}, set())
        assert len(missing) == 1
        assert DEFAULT_MODEL_NAME in missing[0]
        assert "requires_vlm" in missing[0]

    def test_a_chat_model_that_reads_images_needs_no_gemma(self):
        """On an 8 GB PC the 2B reads images itself; Gemma is never downloaded."""
        from gaia.llm.lemonade_client import TINY_DEFAULT_MODEL_NAME

        missing = runner._missing_requirements(
            {"tags": ["requires_vlm"]},
            {TINY_DEFAULT_MODEL_NAME},
            TINY_DEFAULT_MODEL_NAME,
        )
        assert missing == []

    def test_asr_without_ffmpeg_is_missing(self, monkeypatch):
        import gaia.audio.media
        from gaia.audio.lemonade_asr import DEFAULT_ASR_MODEL

        monkeypatch.setattr(gaia.audio.media, "find_ffmpeg", lambda: None)
        missing = runner._missing_requirements(
            {"tags": ["requires_asr"]}, {DEFAULT_ASR_MODEL}
        )
        assert missing == ["ffmpeg is not on PATH (tag requires_asr)"]

    def test_image_and_music_tags_name_their_models(self):
        missing = runner._missing_requirements(
            {"tags": ["requires_sd", "requires_music"]}, set()
        )
        assert missing == [
            f"{runner.SD_MODEL} is not downloaded on the Lemonade server (tag requires_sd)",
            f"{runner.MUSIC_MODEL} is not downloaded on the Lemonade server "
            "(tag requires_music)",
        ]
        assert (
            runner._missing_requirements(
                {"tags": ["requires_sd"]}, {runner.SD_MODEL, runner.MUSIC_MODEL}
            )
            == []
        )

    @pytest.mark.parametrize(
        "model,tag,skipped",
        [
            ("Gemma-4-E4B-it-GGUF", "requires_full_tier", True),
            ("Gemma-4-E4B-it-GGUF", "requires_compact_tier", False),
            ("Qwen4-35B-A3B-GGUF", "requires_full_tier", False),
            ("Qwen4-35B-A3B-GGUF", "requires_compact_tier", True),
        ],
    )
    def test_tier_tags_follow_the_pinned_agent_model(
        self, monkeypatch, model, tag, skipped
    ):
        from gaia.agents.base.model_features import TIER_ENV

        monkeypatch.delenv(TIER_ENV, raising=False)
        reasons = runner._tier_mismatch({"tags": [tag]}, model)
        assert bool(reasons) is skipped
        if skipped:
            assert tag in reasons[0]

    def test_tier_tags_follow_the_default_model_when_none_is_pinned(self, monkeypatch):
        import gaia.llm.lemonade_client as lc
        from gaia.agents.base.model_features import TIER_ENV

        monkeypatch.delenv(TIER_ENV, raising=False)
        monkeypatch.setattr(
            lc, "resolve_default_chat_model", lambda: "Gemma-4-E4B-it-GGUF"
        )
        assert runner._tier_mismatch({"tags": ["requires_compact_tier"]}, None) == []
        assert runner._tier_mismatch({"tags": ["requires_full_tier"]}, None)

    def test_untagged_scenario_ignores_the_tier(self):
        assert (
            runner._tier_mismatch({"tags": ["t1_basic"]}, "Gemma-4-E4B-it-GGUF") == []
        )

    def test_unreachable_lemonade_fails_loudly(self, monkeypatch):
        from gaia.llm.lemonade_client import LemonadeClient

        def _boom(self, show_all=False):
            raise ConnectionError("refused")

        monkeypatch.setattr(LemonadeClient, "list_models", _boom)
        with pytest.raises(RuntimeError, match="refused"):
            runner._downloaded_lemonade_models()

    def test_run_records_skip_instead_of_running(self, tmp_path, monkeypatch):
        from gaia.eval.runner import AgentEvalRunner

        scenario = {
            "id": "needs_vlm",
            "category": "gaia_media",
            "tags": ["requires_vlm"],
            "setup": {"index_documents": []},
            "turns": [{"turn": 1, "objective": "x", "success_criteria": "y"}],
        }
        monkeypatch.setattr(
            runner,
            "find_scenarios",
            lambda **_kw: [(tmp_path / "needs_vlm.yaml", scenario)],
        )
        monkeypatch.setattr(runner, "preflight_check", lambda *_a, **_kw: [])
        monkeypatch.setattr(runner, "_downloaded_lemonade_models", lambda: set())

        def _must_not_run(*_a, **_kw):
            raise AssertionError("a scenario missing its model must not run")

        monkeypatch.setattr(runner, "run_scenario_subprocess", _must_not_run)

        scorecard = AgentEvalRunner(results_dir=str(tmp_path)).run(
            category="gaia_media"
        )

        (result,) = scorecard["scenarios"]
        assert result["status"] == "SKIPPED_NO_MODEL"
        assert "requires_vlm" in result["skip_reason"]
        assert scorecard["summary"]["skipped"] == 1
        assert scorecard["summary"]["errored"] == 0
        assert "warnings" not in scorecard
