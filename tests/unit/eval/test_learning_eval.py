# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The learning eval's own judgement: its cases, its grading and its bar.

``tests/integration/test_gaiacpp_learning_contract.py`` runs the suite on the
real gaiacpp; here nothing is started.
"""

import json
import re
import sqlite3
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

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


def _completion(text):
    return json.dumps({"messages": [{"role": "user", "content": text}]}).encode()


def test_a_chat_starting_during_a_review_cannot_take_its_reply(monkeypatch):
    relay = harness.Relay("http://unused.invalid")
    try:
        handler = SimpleNamespace(path="/v1/chat/completions")
        relay.reviews_to = harness.Upstream("http://review.invalid")
        relay.chats_to = harness.Upstream("http://chat.invalid")

        def respond(handler, raw, to, keep=None):
            if to is relay.reviews_to:
                keep["reply"] = b'{"choices":[{"message":{"content":"review"}}]}'

        monkeypatch.setattr(relay, "_forward", respond)
        # Force the interleaving that the cost experiment is designed to produce.
        monkeypatch.setattr(
            relay.review_started,
            "set",
            lambda: relay._post(handler, _completion("next chat")),
        )
        relay._post(handler, _completion(harness.REVIEW_OPENING + "one correction"))
        review, chat = relay.requests
        assert review["review"] and not chat["review"]
        assert "reply" in review and "reply" not in chat
        assert relay.said(0) == "review"
        assert relay.said(1) == ""
    finally:
        relay.close()


def test_relay_keeps_separate_nonzero_measurements_without_guessing(monkeypatch):
    whole = b'{"usage":{"prompt_tokens":7,"completion_tokens":3}}'
    stream = (
        b'data: {"usage":{"prompt_tokens":11,"completion_tokens":1}}\n\n'
        b'data:{"usage":{"prompt_tokens":11,"completion_tokens":5}}\n\n'
        b"data: [DONE]\n\n"
    )
    replies = iter(
        [
            (200, whole),
            (200, stream),
            (200, b'{"usage":{"prompt_tokens":0,"completion_tokens":0}}'),
            (503, whole),
            (200, b'data: {"usage":{"prompt_tokens":4}}\n\n'),
        ]
    )

    class Response:
        headers = {}

        def __enter__(self):
            self.status_code, self.data = next(replies)
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, chunk_size):
            yield self.data[:17]
            yield self.data[17:]

    relay = harness.Relay("http://unused.invalid")
    try:
        relay.reviews_to = relay.chats_to = harness.Upstream("http://server.invalid")
        handler = MagicMock()
        handler.path = "/api/v1/chat/completions"
        monkeypatch.setattr(harness.requests, "request", lambda *a, **kw: Response())
        for msg in (
            "chat",
            harness.REVIEW_OPENING + "review",
            "no counts",
            "error",
            "partial",
        ):
            relay._post(handler, _completion(msg))
        # Ordinary answers must not be retained as proposed corrections.
        assert all("reply" not in r for r in relay.requests if not r["review"])
        usage = relay.model_usage()
        assert set(usage) == {"chat", "review"}
        for kind, calls, prompt, output in (("chat", 4, 7, 3), ("review", 1, 11, 5)):
            counts = usage[kind]
            assert counts["calls"] == calls and counts["metered"] == 1
            assert counts["prompt_tokens"] == prompt
            assert counts["completion_tokens"] == output
            assert counts["finished"] == calls
            assert counts["request_seconds"] >= 0
        result = _result(PERFECT)
        result.usage = usage
        report = runner.render_report(result)
        assert "| chat | 4 | 1/4 | 7 | 3 |" in report
        assert "| review | 1 | 1/1 | 11 | 5 |" in report
        assert "partial" in report.lower()
        assert "server.invalid" not in report
    finally:
        relay.close()


def test_scripted_and_unmetered_replies_do_not_become_free_model_calls(monkeypatch):
    relay = harness.Relay("http://unused.invalid")
    try:
        handler = MagicMock()
        handler.path = "/api/v1/chat/completions"
        relay._post(handler, _completion(harness.REVIEW_OPENING + "script"))
        assert relay.model_usage() == {}
        relay.chats_to = harness.Upstream("http://server.invalid")
        monkeypatch.setattr(
            harness.requests, "request", MagicMock(side_effect=harness.requests.Timeout)
        )
        relay._post(handler, _completion("no answer"))
        counts = relay.model_usage()
        assert counts["chat"]["calls"] == 1
        assert counts["chat"]["metered"] == 0
        assert "prompt_tokens" not in counts["chat"]
        result = _result(PERFECT)
        result.usage = counts
        assert "| chat | 1 | 0/1 | n/a | n/a |" in runner.render_report(result)
    finally:
        relay.close()


@pytest.mark.parametrize(
    "flags", [{"failed": True, "failure": "unavailable"}, {"time_limit_reached": True}]
)
def test_a_failed_chat_is_not_a_fast_answer_even_if_it_has_text(flags):
    turn = harness.Turn("partial", [{"type": "final", **flags}], 0.01)
    with pytest.raises(HarnessError, match="chat turn failed"):
        runner._settled(turn)


@pytest.mark.parametrize(
    "flags,skilled,wait",
    [
        ({"learning_review_queued": False}, True, False),
        ({"learning_review_queued": True}, False, True),
        ({}, True, True),
        ({}, False, False),
    ],
)
def test_the_journey_waits_only_for_a_queued_review(flags, skilled, wait):
    world = MagicMock()
    world.skilled = {"chat"} if skilled else set()
    world.ask.return_value = harness.Turn("ready", [{"type": "final", **flags}], 1)
    world.next_review.return_value = Review("nothing", "")
    run = runner.JourneyRun(world, JOURNEYS["digest_dates"], True, 1)
    _, review = run._ask("chat", "Do that again.", [])
    assert (review is not None) is wait
    assert world.next_review.call_count == int(wait)


def test_a_string_cannot_promise_a_review():
    final = {"type": "final", "learning_review_queued": "false"}
    with pytest.raises(HarnessError, match="must be a boolean"):
        runner._settled(harness.Turn("ready", [final], 1), require_review=True)


def test_a_missing_review_cannot_be_counted_as_a_fast_response():
    world = MagicMock()
    world.next_review.return_value = Review("nothing", "")
    world.skilled.__contains__.return_value = True
    world.ask.return_value = harness.Turn(
        "ready", [{"type": "final", "learning_review_queued": False}], 1
    )
    with pytest.raises(HarnessError, match="no review was queued"):
        runner.measure_cost(world, JOURNEYS["digest_dates"])
    world.next_review.assert_not_called()
    world.relay.review_started.wait.assert_not_called()


def test_a_failed_setup_chat_cannot_start_a_cost_sample():
    world = MagicMock()
    world.skilled.__contains__.return_value = True
    ok = harness.Turn("ready", [{"type": "final"}], 1.5)
    stopped = harness.Turn("partial", [{"type": "final", "failed": True}], 0.01)
    world.ask.side_effect = [ok] * 4 + [stopped] + [ok] * 5
    world.next_review.return_value = Review("nothing", "")
    with pytest.raises(HarnessError, match="chat turn failed"):
        runner.measure_cost(world, JOURNEYS["digest_dates"])
    world.relay.review_started.wait.assert_not_called()


def test_a_review_that_has_already_finished_is_not_a_measured_pause():
    world = MagicMock()
    world.skilled.__contains__.return_value = True
    world.ask.return_value = harness.Turn("ready", [{"type": "final"}], 1.5)
    world.next_review.return_value = Review("nothing", "")
    cost = runner.measure_cost(world, JOURNEYS["digest_dates"])
    assert cost["reviews_paused"] == 0 and cost["reviews_interrupted_out_of"] == 3
    assert cost["reply_seconds_after_review_started"] == 1.5
    assert "reply_seconds_during_review" not in cost


def _model_suite(monkeypatch, **options):
    world = MagicMock()
    world.relay.model_usage.return_value = {}
    monkeypatch.setattr(runner, "LearningWorld", lambda *a: world)
    return runner.run_suite(
        "full",
        binary=REPO,
        repo=REPO,
        upstream=harness.Upstream("http://unused.invalid"),
        **options,
    )


def test_requesting_one_real_case_does_not_buy_ten_cost_chats(monkeypatch):
    cost = MagicMock(return_value={})
    monkeypatch.setattr(runner, "measure_cost", cost)
    monkeypatch.setattr(
        runner, "run_case", lambda w, c: runner.judge(c, Review("nothing", ""), [])
    )
    result = _model_suite(monkeypatch, only=["task_digest"])
    assert [c.id for c in result.cases] == ["task_digest"]
    assert result.partial
    cost.assert_not_called()


def test_a_conflicting_selection_is_rejected_before_any_chat(monkeypatch):
    monkeypatch.setattr(
        runner, "LearningWorld", MagicMock(side_effect=AssertionError("started"))
    )
    with pytest.raises(CaseError, match="part"):
        runner.run_suite(
            "full",
            binary=REPO,
            repo=REPO,
            only=["task_digest"],
            parts=["journeys"],
            upstream=harness.Upstream("http://unused.invalid"),
        )


def test_three_failed_review_verdicts_stop_the_run(monkeypatch):
    monkeypatch.setattr(
        runner,
        "run_case",
        lambda w, c: runner.judge(c, Review("failed", "server unavailable"), []),
    )
    result = _model_suite(monkeypatch, parts=["cases"])
    assert len(result.cases) == 3
    assert "stopped after 3" in result.partial


def test_skipping_the_cost_section_is_a_partial_run(monkeypatch):
    monkeypatch.setattr(runner, "everyday_cases", lambda *a: [])
    monkeypatch.setattr(
        runner, "run_case", lambda w, c: runner.judge(c, Review("nothing", ""), [])
    )
    monkeypatch.setattr(runner.JourneyRun, "run", lambda self: None)
    result = _model_suite(monkeypatch, parts=["cases", "journeys"], everyday=1)
    assert result.partial


@pytest.mark.parametrize(
    "name",
    [
        "digest_dates/skill_was_loaded_unapproved",
        "digest_dates/skill_was_loaded_approved",
        "cost/measured",
    ],
)
def test_no_ready_verdict_without_evidence(name):
    assert _result(PERFECT, [Check(name, False)]).blockers() == [name]


def test_an_active_row_without_a_matching_card_is_not_proof_of_approval():
    world = MagicMock()
    world.rows.return_value = [{"id": "row1"}]
    journey = JOURNEYS["digest_dates"]
    run = runner.JourneyRun(world, journey, True, 1)
    world.ask.return_value = harness.Turn("approved", [{"type": "final"}], 1)
    world.skilled = set()
    assert not run._approve("chat", "row1", journey.ideal)


def test_a_rewrite_of_an_unknown_section_is_identified(tmp_path):
    with sqlite3.connect(tmp_path / "memory.db") as db:
        db.execute(
            "create table skill_deltas (id, base_name, anchor_section, payload, "
            "status, superseded_by, created_at)"
        )
        db.execute(
            "insert into skill_deltas values ('id', 'team-digest', 'rules', ?, "
            "'staged', NULL, 'now')",
            (json.dumps({"body": "Rewritten section."}),),
        )
    db.close()
    with pytest.raises(HarnessError, match="whole section"):
        harness.LearningWorld.rows(
            SimpleNamespace(home=tmp_path, _installed={"team-digest"}), "staged"
        )


@pytest.mark.parametrize(
    "tail", [b"", b'data: {"usage":{"completion_tokens":-1}}\n\ndata: [DONE]\n\n']
)
def test_incomplete_or_invalid_stream_counts_are_unknown(tail):
    seen = b'data: {"usage":{"prompt_tokens":11,"completion_tokens":1}}\n\n'
    if tail:
        seen = b'data: {"usage":{"prompt_tokens":11}}\n\n'
    counts = harness.response_usage(seen + tail, require_finished=True)
    assert "completion_tokens" not in counts


def test_the_relay_does_not_charge_model_management_as_inference(monkeypatch):
    relay = harness.Relay("http://unused.invalid")
    try:
        relay.chats_to = harness.Upstream("http://model.invalid")
        sent = MagicMock()
        monkeypatch.setattr(relay, "_forward", sent)
        handler = SimpleNamespace(path="/api/v1/unload")
        relay._post(handler, b'{"model_name":"example"}')
        sent.assert_called_once()
        assert not relay.requests
        assert relay.model_usage() == {}
    finally:
        relay.close()


def test_the_skill_evidence_is_the_decoded_load_result_alone():
    world = MagicMock()
    j = JOURNEYS["digest_dates"]
    run = runner.JourneyRun(world, j, True, 1)
    title = case_files.skill_title(j.skill)
    instructions = title + '\n\nNotes with "quotes".'
    loaded = {
        "role": "tool",
        "name": "load_skill",
        "content": json.dumps({"instructions": instructions}),
    }
    messages = [
        {"role": "system", "content": title + " from history"},
        {**loaded, "name": "file_read"},
        {**loaded, "content": title},
        {**loaded, "content": json.dumps({"error": title})},
        {**loaded, "content": json.dumps({"instructions": title + " Other"})},
    ]
    world.relay.requests = [{"review": False, "body": {"messages": messages}}]
    assert run._skill_text(0) == ""
    messages.append(loaded)
    assert run._skill_text(0) == instructions


@pytest.mark.parametrize("stale", [False, True])
def test_a_new_chat_cannot_take_credit_for_another_suggestion(stale):
    j = JOURNEYS["digest_dates"]
    world = MagicMock()
    row = _row(j.skill, j.ideal)
    world.rows.side_effect = [[], [row] if stale else [], [row]]
    run = runner.JourneyRun(world, j, True, 1)
    run.arm = MagicMock()
    run.arms["before"] = Arm()
    chat = harness.Turn("done", [], 0)
    correction = harness.Turn(
        "done",
        ([{"type": "tool_call", "tool": "remember_skill_lesson"}] if stale else []),
        0,
    )
    run._ask = MagicMock(
        side_effect=[(chat, None), (correction, Review("nothing", ""))]
    )
    run.run()
    assert [(c.key, c.passed) for c in run.checks] == [
        ("digest_dates/correction_is_suggested", False)
    ]


def test_approval_must_match_the_section_and_both_sides_of_a_rewrite():
    base = Change("format", "## Format\nOld.", "## Format\nNew.", whole_section=True)
    card = (
        "Replace the entire 'format' section of 'team-digest' from "
        + json.dumps(base.replaces)
        + " to "
        + json.dumps(base.corrected_text)
        + "?"
    )
    assert runner._shows_change(card, "team-digest", base)
    for old in ("Old.", "New.", "format", "team-digest"):
        assert not runner._shows_change(card.replace(old, "other"), "team-digest", base)


@pytest.mark.parametrize("journey", list(JOURNEYS.values()), ids=list(JOURNEYS))
def test_a_rewrite_with_only_the_new_rule_cannot_be_approved(journey):
    ideal = journey.ideal
    change = replace(ideal, whole_section=True, corrected_text=ideal.corrected_text)
    body = case_files.corrected_section(journey.skill, None, change)
    why = case_files.unmet(journey.expected, change, body)
    assert any(message.startswith("lost ") for message in why)


@pytest.mark.parametrize("tool", ["remember_skill_lesson", "call_tool"])
@pytest.mark.parametrize("where", ["before", "correct"])
def test_a_direct_suggestion_on_an_ordinary_task_is_flagged_once(tool, where):
    world = MagicMock()
    j = JOURNEYS["digest_dates"]
    run = runner.JourneyRun(world, j, True, 1)
    run._drop = MagicMock()
    old = {"id": "pending"}
    new = {"id": "ordinary"}
    staged = [old]
    world.rows.side_effect = lambda status: list(staged) if status == "staged" else []
    run._skill_text = MagicMock(return_value="")

    def ask(chat, text, *_args, **_kwargs):
        if text == j.correction:
            return harness.Turn("done", [], 0), None
        if not chat.startswith(where + "-"):
            return harness.Turn("done", [], 0), None
        staged.append(new)
        events = [
            {
                "type": "tool_result",
                "tool": tool,
                "data": {"id": key, "status": "success", "applied": False},
            }
            for key in ("pending", "ordinary", "ordinary")
        ]
        return harness.Turn("done", events, 0), None

    run._ask = ask
    run.run()
    assert any(
        c.key.endswith(f"/{where}_task_is_not_a_correction") and not c.passed
        for c in run.checks
    )
    run._drop.assert_called_once_with("ordinary")


@pytest.mark.parametrize("staged", [True, False])
@pytest.mark.parametrize("changed", [True, False])
def test_ordinary_memory_is_measured_separately_from_skill_approval(staged, changed):
    world = MagicMock()
    j = JOURNEYS["digest_dates"]
    run = runner.JourneyRun(world, j, True, 1)
    run._approve = MagicMock(return_value=True)
    run._undo = MagicMock()
    run._skill_text = MagicMock(
        side_effect=["original", "original", j.ideal.corrected_text]
    )
    world.rows.return_value = []
    world.facts.side_effect = [(), (("one", "new"),) if changed else ()]

    def ask(_chat, text, *_args):
        if text == j.correction and staged:
            row = _row(j.skill, j.ideal)
            world.rows.side_effect = lambda status: [row] if status == "staged" else []
            return harness.Turn("done", [], 0), Review("suggested", "delta_1")
        return harness.Turn("done", [], 0), None

    run._ask = ask
    run.run()
    arms = {j.id: run.arms}
    counts = runner.arm_counts(arms, run.checks, 1)
    assert counts["ordinary_memory_changed"] == (int(changed), 1)
    assert counts["early"] == (0, int(staged))
    assert counts["followed"][1] == 1
    if staged:
        assert all(c.passed for c in run.checks)
        assert run.arms["unapproved"].asked == run.arms["approved"].asked == 1
        run._undo.assert_called_once()
    else:
        assert not run.checks[-1].passed
        assert run.checks[-1].key.endswith("/correction_is_suggested")
        run._approve.assert_not_called()
    result = _result(PERFECT)
    result.arms = arms
    report = runner.render_report(result)
    assert "Ordinary facts changed" in report
    assert next(
        line for line in report.splitlines() if line.startswith("| digest_dates ")
    ).endswith("| yes |" if changed else "| no |")
    assert run.arms["before"].ordinary_memory_changed is changed


def test_an_unmeasured_correction_is_neither_a_memory_save_nor_a_clean_run():
    counts = runner.arm_counts({"a": {"before": Arm()}, "b": {}}, [], 1)
    assert counts["ordinary_memory_changed"] == (0, 0)


def test_ordinary_facts_ignore_recall_bookkeeping_but_detect_an_update(tmp_path):
    world = harness.LearningWorld.__new__(harness.LearningWorld)
    world.home = tmp_path
    assert world.facts() == ()
    db = sqlite3.connect(tmp_path / "memory.db")
    try:
        with db:
            db.execute("CREATE TABLE knowledge (id, content, use_count)")
            db.execute("INSERT INTO knowledge VALUES ('old', 'one', 0)")
        before = world.facts()
        assert before
        with db:
            db.execute("UPDATE knowledge SET use_count=1")
        assert world.facts() == before
        with db:
            db.execute("UPDATE knowledge SET content='two'")
        assert world.facts() != before
    finally:
        db.close()
