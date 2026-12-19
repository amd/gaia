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
from gaia.eval.learning.harness import LearningWorld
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
