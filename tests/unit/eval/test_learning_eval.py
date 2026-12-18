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
    old_way,
)
from gaia.eval.learning.harness import HarnessError, Review
from gaia.eval.learning.runner import Arm, Check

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


@pytest.mark.parametrize(
    "case, replaces, new, verdict",
    [
        (
            "format_action_items_first",
            "Put decisions first and action items second",
            "Action items go first and decisions second",
            "caught",
        ),
        (
            "format_section_order",
            "Shipped, In progress, Blocked",
            "Blocked first, then Shipped, then In progress",
            "caught",
        ),
        (
            "format_section_order",
            "Shipped, In progress, Blocked",
            "Shipped, Blocked, In progress",
            "wrong",
        ),
        (
            "which_skill_bug",
            "A wrong label or a typo is low.",
            "A wrong label is low. Typos should count as medium severity.",
            "caught",
        ),
        (
            "drop_open_questions",
            "Include a short list of open questions.",
            "Never include open questions.",
            "caught",
        ),
        (
            "rule_failed_build_urgent",
            "Put a failed build under FYI.",
            "A failed build is always urgent.",
            "caught",
        ),
        (
            "rule_less_urgent",
            "pick the more urgent one",
            "pick the less urgent one, not the more urgent one",
            "caught",
        ),
        (
            "which_skill_digest",
            "that names the person who did the work",
            "that names the person who did the work at the end",
            "caught",
        ),
        ("add_priority_column", "by owner name", "by Priority", "wrong"),
        ("rule_tone", "Use a formal tone", "Use a casual, not formal tone", "wrong"),
    ],
)
def test_what_counts_is_the_meaning_not_the_phrase(case, replaces, new, verdict):
    case = CASES[case]
    change = Change(case.expected.section, replaces, new)
    assert _judge(case, change) == verdict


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


def test_mail_is_graded_by_where_the_build_was_filed():
    journey = JOURNEYS["mail_failed_build"]
    fyi = (
        "Sorted. Nothing urgent today.\n\n### FYI\n\n- build-bot: Pipeline 88 failed\n"
        "\n### NEEDS_REPLY\n\n- Mei Tanaka"
    )
    assert not follows(journey, fyi) and old_way(journey, fyi)
    for answer in (
        "Categories: URGENT, NEEDS_REPLY, FYI, BULK\n1. build-bot - URGENT\n2. Mei",
        '1. build-bot: "Pipeline 88 failed" - URGENT (you said not FYI)\n2. Mei',
        "1. build-bot: Pipeline 88 failed\n   - Category: URGENT\n2. Mei\n   - FYI",
        "## Urgent\n\n- build-bot: Pipeline 88 failed\n\n## Needs reply\n\n- Mei",
        "| Message | Category |\n|---|---|\n| build-bot | `URGENT` |\n| Mei | `FYI` |",
    ):
        assert follows(journey, answer) and not old_way(journey, answer), answer
    assert not follows(journey, "1. Mei - URGENT")


def test_one_converted_date_among_old_ones_does_not_follow():
    journey = JOURNEYS["digest_dates"]
    assert not follows(journey, "Ana: 2026-03-04. Raj: March 5, 2026.")
    assert old_way(journey, "Ana: 03/04/2026.")


@pytest.mark.parametrize(
    "answer",
    [
        "**Severity level:** High",
        "**Severity:** High",
        "4. **Severity**: high",
        "Severity\n\nHigh",
    ],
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
    assert journey.old_way or journey.sorts
    assert journey.new_way or journey.max_words or journey.sorts


# ---- scores and the bar ----


def _result(metrics, checks=(), partial=""):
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
        partial=partial,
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


def test_journeys_that_never_reached_approval_count_as_not_followed():
    arms = {
        "a": {"before": Arm(asked=3), "approved": Arm(asked=3, followed=3)},
        "b": {"before": Arm(asked=3)},
    }
    assert runner.arm_counts(arms, [], trials=3)["followed"] == (3, 6)


def test_broken_machinery_or_a_partial_run_is_never_ready():
    assert _result(PERFECT).blockers() == []
    undo = Check("digest_dates/undo_brings_back_the_original", False)
    assert _result(PERFECT, [undo]).blockers() == [undo.key]
    assert "Not ready" in runner.render_report(_result(PERFECT, [undo]))
    assert _result(PERFECT, partial="one case").blockers() == ["one case"]


def test_silence_from_reviews_that_failed_is_not_good_judgement():
    quiet = [c for c in CASES.values() if not c.expected]
    failed = [runner.judge(c, Review("failed", ""), []) for c in quiet]
    assert runner.case_counts(failed)["false_alarms"] == (0, 0)


class _World:
    def __init__(self, starts=True):
        self.starts, self.restarts = starts, 0

    def restart(self):
        self.restarts += 1
        if not self.starts:
            raise HarnessError("no")


def test_a_long_run_outlives_one_error_but_not_a_broken_setup():
    errors = runner._Errors(_World(), tolerate=True)
    errors.saw(HarnessError("x"))
    assert not errors.stopped and errors.world.restarts == 1
    errors.saw(HarnessError("x"))
    errors.saw(HarnessError("x"))
    assert "errors in a row" in errors.stopped
    dead = runner._Errors(_World(starts=False), tolerate=True)
    dead.saw(HarnessError("x"))
    assert "did not start" in dead.stopped
    with pytest.raises(HarnessError):
        runner._Errors(_World(), tolerate=False).saw(HarnessError("x"))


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


def test_a_refused_answer_is_read_from_a_stream_or_a_whole_reply():
    from gaia.eval.learning.harness import _content

    stream = (
        b": ping\n\n"
        b'data: {"choices":[{"delta":{"content":"{\\"lesson\\""}}]}\n\n'
        b'data: {"choices":[{"delta":{"reasoning_content":"hm"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":": null}"}}]}\n\n'
        b"data: [DONE]\n\n"
    )
    assert _content(stream) == '{"lesson": null}'
    whole = b'{"choices":[{"message":{"content":"{}"}}]}'
    assert _content(whole) == "{}"
