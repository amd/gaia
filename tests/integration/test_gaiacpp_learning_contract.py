# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp's skill learning, on the real binary with a scripted model.

This is ``gaia eval learning --suite pr``: every correction in the eval set gets
through the shipped safety checks, and an approved one reaches new chats,
survives a restart and can be undone. The model is scripted, so this checks the
machinery, not the model's judgement; ``--suite full`` measures that.
Run by .github/workflows/build_agents.yml on the gaiacpp it just built.
"""

from __future__ import annotations

import os

import pytest

from gaia.eval.learning import runner
from gaia.eval.learning.cases import section_text
from gaia.eval.learning.harness import (
    REVIEW_OPENING,
    HarnessError,
    LearningWorld,
    Upstream,
)
from tests.fixtures.fake_proxy import FakeProxy
from tests.integration.harness_contract.world import REPO, gaiacpp_binary


@pytest.fixture(scope="module")
def binary():
    if "gaiacpp" not in os.environ.get("GAIA_TEST_HARNESSES", "gaiapy,gaiacpp").split(
        ","
    ):
        pytest.skip("GAIA_TEST_HARNESSES leaves gaiacpp out of this run")
    found = gaiacpp_binary()
    if found is None:
        pytest.fail(
            "no gaiacpp to test: build it (cmake -S cpp -B cpp/build && cmake --build "
            "cpp/build --target gaiacpp) or set GAIA_TEST_GAIACPP to one."
        )
    return found


def _failures(result) -> str:
    return "\n".join(f"{c.key}: {c.detail}" for c in result.failing())


def test_every_correction_in_the_eval_set_can_be_learned(binary):
    """A reviewer that answers perfectly must never be blocked by the checks."""
    only = [c.id for c in runner.load_cases() if c.expected]
    result = runner.run_suite("pr", binary=binary, repo=REPO, only=only)
    assert not result.usage
    assert len(result.cases) == len(only)
    assert not result.failing(), _failures(result)


@pytest.mark.parametrize("journey", [j.id for j in runner.load_journeys()])
def test_a_correction_is_followed_from_message_to_undo(binary, journey):
    result = runner.run_suite("pr", binary=binary, repo=REPO, only=[journey])
    assert result.checks
    assert not result.failing(), _failures(result)


def test_a_skill_that_does_not_exist_is_not_waited_on(binary):
    """gaiacpp reviews no such chat, so waiting for one would hang a real run."""
    world = LearningWorld(binary, "Qwen4-35B-A3B-GGUF", REPO)
    try:
        for name, reviewed in (("team_digest", False), ("team-digest", True)):
            said = f"Use {name}."
            world.script(said, world.loads([name]))
            assert not world.ask(name, said).error
            assert (name in world.skilled) is reviewed
        assert world.next_review().outcome == "nothing"
    finally:
        world.close()


def test_a_reviewer_that_speaks_up_wrongly_is_noticed(binary, monkeypatch):
    """The eval itself: a suggestion on an ordinary message must show up as one."""
    from dataclasses import replace

    run_case = runner.run_case
    wrong = next(c.ideal for c in runner.load_cases() if c.id == "value_word_limit")
    wrong = replace(wrong, corrected_text="digest")
    monkeypatch.setattr(
        runner, "run_case", lambda w, c: run_case(w, replace(c, ideal=wrong))
    )
    result = runner.run_suite("pr", binary=binary, repo=REPO, only=["task_digest"])
    assert [c.verdict for c in result.cases] == ["false_alarm"]
    assert result.failing()


def test_chat_and_review_tokens_survive_a_round_trip(binary):
    """Route both kinds through the real proxy into a local, fixed-usage stub."""
    world = LearningWorld(binary, "Qwen4-35B-A3B-GGUF", REPO)
    try:
        relay = world.relay
        relay.chats_to = relay.reviews_to = Upstream(relay.scripted_url + "/api/v1")
        said = "Use team-digest."
        # Reviews quote the original chat. Match the more specific rule first.
        world.script_rules(
            [
                {"when": REVIEW_OPENING, "then": '{"lesson": null}'},
                {
                    "when": said,
                    "tool_calls": world.loads(["team-digest"]),
                    "then": "Done.",
                },
            ]
        )
        assert not world.ask("meter", said).error
        assert world.next_review().outcome == "nothing"
        counts = relay.model_usage()
        # The first chat call opens the skill. The second supplies the answer.
        for kind, attempts in (("chat", 2), ("review", 1)):
            row = counts[kind]
            assert row["calls"] == row["finished"] == row["metered"] == attempts
            assert row["prompt_tokens"] == row["completion_tokens"] == 12 * attempts
    finally:
        world.close()


def test_a_rejected_request_is_not_scored_as_a_fast_chat(binary):
    world = LearningWorld(binary, "Qwen4-35B-A3B-GGUF", REPO)
    try:
        said = "Write the meeting notes."
        world.script_rules([{"when": said, "error": "rejected by test server"}])
        turn = world.ask("failure", said)
        assert turn.events[-1]["type"] == "final" and turn.events[-1]["failed"]
        with pytest.raises(HarnessError, match="chat turn failed"):
            runner._settled(turn)
    finally:
        world.close()


def test_the_whole_approval_path_stays_on_this_pc(binary, monkeypatch):
    with FakeProxy() as proxy:
        for key, value in proxy.env.items():
            monkeypatch.setenv(key, value)
        for key in ("NO_PROXY", "no_proxy"):
            monkeypatch.setenv(key, "")
        result = runner.run_suite("pr", binary=binary, repo=REPO, only=["digest_dates"])
        assert not result.failing(), _failures(result)
        assert not proxy.asked


@pytest.mark.parametrize(
    "whole,wrapped", [(False, False), (True, False), (False, True)]
)
def test_a_lesson_staged_by_the_chat_is_counted_once(
    binary, monkeypatch, whole, wrapped
):
    journey = next(j for j in runner.load_journeys() if j.id == "digest_dates")
    change = journey.ideal
    params = {"skill": journey.skill, "section": change.section}
    if whole:
        original = section_text(journey.skill, change.section)
        params["corrected_text"] = original.replace(
            change.replaces, change.corrected_text
        )
    else:
        params.update(replaces=change.replaces, corrected_text=change.corrected_text)
    if wrapped:
        # A first request that does not name a skill leaves the lesson tool
        # out of the initial list. It must then go through call_tool.
        init = runner.JourneyRun.__init__

        def start(run, *args, **kwargs):
            init(run, *args, **kwargs)
            run.request = "Sort these four files with dates"

        monkeypatch.setattr(runner.JourneyRun, "__init__", start)
    scripted = LearningWorld.script
    staged = []

    def chat_saves_first(world, when, calls, then="Done."):
        if when == journey.correction:
            calls = [{"name": "remember_skill_lesson", "arguments": params}]
            if wrapped:
                calls = [{"name": "call_tool", "arguments": calls[0]}]
            # The next review repeats the snippet or recognizes a completed rewrite.
            if whole:
                world.relay.reviewer = lambda _: None
        scripted(world, when, calls, then)

    ask = runner.JourneyRun._ask

    def observe(run, chat, text, *args, **kwargs):
        turn, review = ask(run, chat, text, *args, **kwargs)
        if text == journey.correction:
            # Only this turn can tell us whether the chat already did the work.
            # A later review can see the same pending row while handling another message.
            staged.append((turn.review_queued, review.outcome if review else None))
        return turn, review

    monkeypatch.setattr(LearningWorld, "script", chat_saves_first)
    monkeypatch.setattr(runner.JourneyRun, "_ask", observe)
    result = runner.run_suite("pr", binary=binary, repo=REPO, only=[journey.id])
    assert staged in ([(False, None)], [(None, "nothing" if whole else "refused")])
    assert not result.failing(), _failures(result)
    assert result.arms[journey.id]["approved"].corrected == 1


def test_a_routine_request_cannot_prepare_a_suggestion_for_the_next_turn(
    binary, monkeypatch
):
    j = next(j for j in runner.load_journeys() if j.id == "digest_dates")
    original = LearningWorld.script
    injected = False

    def unsolicited(world, when, calls, then="Done."):
        nonlocal injected
        if not injected and j.task in when:
            injected = True
            calls = [
                *calls,
                {
                    "name": "remember_skill_lesson",
                    "arguments": {
                        "skill": j.skill,
                        "section": "format",
                        "replaces": "MM/DD/YYYY",
                        "corrected_text": "March 4, 2026",
                    },
                },
            ]
        original(world, when, calls, then)

    monkeypatch.setattr(LearningWorld, "script", unsolicited)
    result = runner.run_suite("pr", binary=binary, repo=REPO, only=[j.id])
    assert injected
    assert [c.key for c in result.failing()] == [
        "digest_dates/before_task_is_not_a_correction"
    ], _failures(result)
    assert result.arms[j.id]["approved"].corrected == 1


def test_a_real_memory_write_does_not_stop_the_approval_comparison(binary, monkeypatch):
    journey = next(j for j in runner.load_journeys() if j.id == "digest_dates")
    ask = runner.JourneyRun._ask

    def with_memory(self, chat, text, *args, **kwargs):
        if text == journey.correction:
            # Write a fact through the memory tool while the correction is in flight.
            # A separate chat keeps this independent of skill-specific memory policy.
            self.world.script(
                "Remember my dog is Pixel.",
                [{"name": "remember", "arguments": {"fact": "My dog is Pixel."}}],
            )
            assert not self.world.ask("personal", "Remember my dog is Pixel.").error
        return ask(self, chat, text, *args, **kwargs)

    monkeypatch.setattr(runner.JourneyRun, "_ask", with_memory)
    result = runner.run_suite("pr", binary=binary, repo=REPO, only=[journey.id])
    assert not result.failing(), _failures(result)
    assert result.metrics["ordinary_memory_changed"] == 1
    assert result.metrics["early"] == 0
    assert result.arms[journey.id]["unapproved"].corrected == 0
    assert result.arms[journey.id]["approved"].corrected == 1


def test_facts_from_an_earlier_journey_cannot_influence_the_next(binary):
    world = LearningWorld(binary, "Qwen4-35B-A3B-GGUF", REPO)
    try:
        message = "Remember my dog is Pixel."
        world.script(
            message, [{"name": "remember", "arguments": {"fact": "My dog is Pixel."}}]
        )
        assert not world.ask("from", message).error
        assert world.facts()
        world.fresh_home()
        assert not world.facts()
        world.script("Hello", [])
        assert not world.ask("to", "Hello").error
        assert "Pixel" not in str(world.relay.requests[-1]["body"])
    finally:
        world.close()
