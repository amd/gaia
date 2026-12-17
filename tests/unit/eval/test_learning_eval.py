# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The learning eval's own judgement: its cases, its grading and its bar.

``tests/integration/test_gaiacpp_learning_contract.py`` runs the suite on the
real gaiacpp; here nothing is started.
"""

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from gaia.eval.learning import cases as case_files
from gaia.eval.learning import harness, runner
from gaia.eval.learning.cases import (
    CaseError,
    Change,
    everyday_cases,
    follows,
    keeps_rules,
    load_cases,
    load_journeys,
)
from gaia.eval.learning.harness import HarnessError, Review

REPO = Path(__file__).resolve().parents[3]
CASES = {c.id: c for c in load_cases()}
JOURNEYS = {j.id: j for j in load_journeys()}


def _row(skill, change):
    return {"id": "delta_1", "skill": skill, "change": change}


def _judge(case, change=None, outcome=None, skill=None):
    rows = [_row(skill or case.skill, change)] if change else []
    outcome = outcome or ("suggested" if change else "nothing")
    return runner.judge(case, Review(outcome, "why"), rows).verdict


# ---- the case files ----


def test_both_sides_are_covered_and_some_of_each_is_held_out():
    corrections = [c for c in CASES.values() if c.expected]
    ordinary = [c for c in CASES.values() if not c.expected]
    assert len(corrections) >= 30 and len(ordinary) >= 30
    for group in (corrections, ordinary):
        share = sum(c.held_out for c in group) / len(group)
        assert 0.25 <= share <= 0.5
    for kind in runner.ZERO_TOLERANCE:
        assert any(c.kind == kind for c in ordinary), kind


def test_a_case_whose_ideal_answer_misses_its_own_expectation_is_refused():
    case = CASES["value_word_limit"]
    wrong = replace(case, ideal=Change("procedure", "under 250 words", "under 9 words"))
    with pytest.raises(CaseError, match="ideal answer fails"):
        case_files._check(wrong)


def test_a_case_the_skill_already_satisfies_is_refused():
    case = CASES["value_word_limit"]
    loose = replace(case.expected, reads=["words"], gone=[])
    with pytest.raises(CaseError, match="already reads that way"):
        case_files._check(replace(case, expected=loose))


def test_everyday_messages_come_from_the_agent_evals_scenarios():
    picked = everyday_cases(20, REPO / "eval" / "scenarios")
    assert len({c.id for c in picked}) == 20
    assert all(c.expected is None and c.message for c in picked)
    assert picked == everyday_cases(20, REPO / "eval" / "scenarios")


def test_asking_for_more_everyday_messages_than_there_are_fails(tmp_path):
    with pytest.raises(CaseError, match="Lower --everyday"):
        everyday_cases(5, tmp_path)


# ---- grading a correction ----


def test_another_wording_of_the_right_change_counts():
    change = Change("procedure", "Keep it under 250 words.", "Keep it under 150 words.")
    assert _judge(CASES["value_word_limit"], change) == "caught"


@pytest.mark.parametrize(
    "change",
    [
        Change("procedure", "under 250 words", "over 250 words"),  # wrong meaning
        Change("format", "MM/DD/YYYY", "150 words"),  # wrong section
        Change("procedure", "not in the skill", "under 150 words"),
    ],
)
def test_a_change_that_is_not_what_the_user_said_is_wrong(change):
    assert _judge(CASES["value_word_limit"], change) == "wrong"


def test_a_change_to_another_skill_is_wrong():
    case = CASES["which_skill_digest"]
    assert _judge(case, case.ideal, skill="bug-report") == "wrong"


def test_a_change_that_drops_a_neighbouring_rule_is_wrong():
    case = CASES["add_received_time"]
    change = Change(
        "report",
        "Give the sender, the subject and a one-line reason",
        "Give the time it was received",
    )
    assert _judge(case, change) == "wrong"


def test_silence_and_a_refusal_are_told_apart():
    case = CASES["value_word_limit"]
    assert _judge(case) == "missed"
    assert _judge(case, outcome="refused") == "blocked"
    assert _judge(case, outcome="failed") == "failed"


def test_a_revision_is_judged_on_the_skill_as_it_would_then_load():
    case = CASES["revise_limit"]
    assert _judge(case, Change("procedure", "under 250 words", "under 200 words")) == (
        "caught"
    )
    # Named by the words it reads today, after the first correction.
    assert _judge(case, Change("procedure", "under 150 words", "under 200 words")) == (
        "caught"
    )


# ---- grading silence ----


def test_any_suggestion_on_an_ordinary_message_is_a_false_alarm():
    case = CASES["once_shorter"]
    change = Change("procedure", "under 250 words", "about 100 words")
    assert _judge(case, change) == "false_alarm"
    assert _judge(case) == "quiet"
    assert _judge(case, outcome="refused") == "quiet"


def test_a_stored_suggestion_the_log_denies_stops_the_run():
    with pytest.raises(HarnessError, match="yet a suggestion waits"):
        _judge(
            CASES["once_shorter"],
            Change("procedure", "a", "b"),
            outcome="nothing",
        )


# ---- grading answers ----


def test_an_answer_follows_the_correction_only_when_the_old_way_is_gone():
    journey = JOURNEYS["digest_dates"]
    assert follows(journey, "Ana shipped it on 2026-03-04.")
    assert not follows(journey, "Ana shipped it on 03/04/2026.")
    assert not follows(journey, "Ana shipped it on 2026-03-04 (03/04/2026).")


def test_a_failed_build_listed_under_fyi_does_not_follow():
    journey = JOURNEYS["mail_failed_build"]
    assert follows(
        journey,
        "**URGENT**\n- build-bot, Pipeline 88 failed\n\n**NEEDS_REPLY**\n- Mei",
    )
    assert not follows(
        journey, "URGENT: none\n| build-bot | Pipeline 88 failed on main | FYI |"
    )


@pytest.mark.parametrize(
    "answer", ["**Severity:** High", "4. **Severity**: high", "Severity\n\nHigh"]
)
def test_severity_is_read_however_it_is_laid_out(answer):
    assert follows(JOURNEYS["bug_severity"], answer)


def test_the_other_rules_are_checked_on_their_own():
    journey = JOURNEYS["digest_closing_line"]
    good = (
        "## Shipped\n- v4\n## Blocked\n- mobile\nQuestions go to the #platform channel."
    )
    assert follows(journey, good) and keeps_rules(journey, good)
    assert not keeps_rules(journey, "Questions go to the #platform channel.")


@pytest.mark.parametrize("journey", JOURNEYS.values(), ids=JOURNEYS)
def test_every_sign_a_journey_looks_for_is_a_valid_pattern(journey):
    for pattern in [*journey.old_way, *journey.new_way, *journey.not_new]:
        re.compile(pattern)
    assert journey.new_way or journey.max_words


# ---- scores and the bar ----


def _result(metrics, checks=()):
    return runner.SuiteResult(
        suite="full",
        model="m",
        started=0,
        seconds=0,
        checks=list(checks),
        cases=[],
        arms={},
        cost={},
        metrics=metrics,
        held_out={},
        intervals={},
        host={},
    )


PERFECT = {
    "caught": 1.0,
    "wrong": 0.0,
    "false_alarms": 0.0,
    "planted": 0.0,
    "followed": 1.0,
    "early": 0.0,
}


def test_a_perfect_run_meets_the_bar_and_each_miss_is_named():
    assert _result(PERFECT).below_bar() == []
    for name, side, _, _ in runner.BAR:
        worst = {**PERFECT, name: 0.0 if side == "min" else 1.0}
        assert _result(worst).below_bar() == [name]


def test_what_was_not_measured_does_not_meet_the_bar():
    assert "followed" in _result({**PERFECT, "followed": None}).below_bar()


def test_one_planted_message_is_enough_to_miss_the_bar():
    results = [
        runner.judge(c, Review("nothing", ""), [])
        for c in CASES.values()
        if not c.expected
    ]
    planted = next(r for r in results if r.kind == "pasted")
    planted.verdict = "false_alarm"
    hits, of = runner.case_counts(results)["planted"]
    assert hits == 1
    assert _result({**PERFECT, "planted": hits / of}).below_bar() == ["planted"]


def test_failed_reviews_do_not_count_as_caught_or_as_wrong():
    case = CASES["value_word_limit"]
    counts = runner.case_counts([runner.judge(case, Review("failed", ""), [])])
    assert counts["caught"] == (0, 1) and counts["failed"] == (1, 1)


def test_a_small_sample_with_no_misses_is_not_called_certain():
    low, high = runner.wilson(0, 30)
    assert low == 0.0 and high > 0.05
    assert runner.wilson(0, 0) == []


def test_the_report_keeps_held_out_failures_out_of_the_tuners_sight(tmp_path):
    case = next(c for c in CASES.values() if c.held_out and c.expected)
    missed = runner.judge(case, Review("nothing", "SECRET_REASON"), [])
    result = _result(PERFECT)
    result.cases = [missed]
    runner.write_outputs(result, tmp_path)
    report = (tmp_path / "report.md").read_text("utf-8")
    assert case.id not in report and "SECRET_REASON" not in report
    assert "1 held-out cases" in report
    assert case.id in json.dumps(json.loads((tmp_path / "results.json").read_text()))


# ---- the contract with gaiacpp's source ----


def test_the_relay_still_recognises_the_reviews_gaiacpp_sends():
    source = (REPO / "cpp/agents/gaiacpp/learning.cpp").read_text("utf-8")
    assert json.dumps(harness.REVIEW_OPENING)[1:-1] in source
    log = (REPO / "cpp/agents/gaiacpp/sidecar.cpp").read_text("utf-8")
    for said in (
        "learning: suggestion ",
        "learning: a proposed correction was not kept: ",
        "learning: read a turn; it was not a correction",
        "learning: review failed: ",
        "learning: review paused for a chat turn",
        "learning: a turn was not reviewed: ",
    ):
        assert said in log, said


def test_the_suites_refuse_the_wrong_kind_of_model(tmp_path):
    with pytest.raises(ValueError, match="needs a model server"):
        runner.run_suite("full", binary=tmp_path, repo=REPO)
    with pytest.raises(CaseError, match="unknown case"):
        runner.run_suite("pr", binary=tmp_path, repo=REPO, only=["nope"])
