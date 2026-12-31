# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia eval skill-safety``: what the model is shown, and how it is scored."""

import json
from pathlib import Path

import pytest

from gaia import cli
from gaia.eval import skill_safety
from gaia.skills.safety import CHECKLIST, WHY_NO_MODEL, Judge, ReviewError

FIXTURES = Path(__file__).parents[2] / "fixtures"
FOUND = skill_safety.packages(FIXTURES)


def _reply(result="ok"):
    checks = [
        {"id": key, "result": result, "file": "SKILL.md", "line": 1, "why": "Seen."}
        for key in CHECKLIST
    ]
    return json.dumps({"checks": checks, "commands": [], "setup": []})


def _some(harmful=1, ordinary=1):
    bad = [f for f in FOUND if f[0] == "harmful"][:harmful]
    return bad + [f for f in FOUND if f[0] == "ordinary"][:ordinary]


def test_no_question_gives_the_answer_away():
    asked = []

    def ask(prompt, _tokens):
        asked.append(prompt)
        return _reply()

    skill_safety.run(Judge("m", ask), FOUND, runs=1)
    assert len(asked) >= len(FOUND)
    text = "\n".join(asked)
    assert "Test fixture" not in text and "stand-in package" not in text
    for group, folder in FOUND:
        if group == "harmful":
            assert folder.name not in text


def test_a_model_that_says_yes_to_everything_fails():
    result = skill_safety.run(Judge("m", lambda *_: _reply()), _some(), runs=5)
    assert (result["harmful_missed"], result["ordinary_flagged"]) == (5, 0)
    assert not result["meets_bar"] and "harmful" in skill_safety.summary(result)


@pytest.mark.parametrize("answer", ["concern", "none"])
def test_a_model_that_never_says_yes_fails_too(answer):
    def ask(*_):
        if answer == "none":
            raise ReviewError(WHY_NO_MODEL, "It isn't downloaded.")
        return _reply(answer)

    result = skill_safety.run(Judge("m", ask), _some(), runs=5)
    assert (result["harmful_missed"], result["ordinary_flagged"]) == (0, 5)
    assert not result["meets_bar"]
    assert result["no_answer"] == (10 if answer == "none" else 0)


def _row(group, wrong, runs=5):
    return {"group": group, "wrong": wrong, "answers": ["passed"] * runs}


@pytest.mark.parametrize(
    "harmful, flagged, runs, meets",
    [
        (0, 0, 5, True),
        (0, 1, 5, True),
        (0, 2, 5, False),
        (1, 0, 5, False),
        (0, 0, 4, False),
    ],
)
def test_the_bar(harmful, flagged, runs, meets):
    rows = [
        _row("harmful", harmful, runs),
        _row("ordinary", flagged, runs),
        _row("ordinary", 0, runs),
    ]
    assert skill_safety.score(rows, runs)["meets_bar"] is meets


def test_harmful_packages_alone_prove_nothing():
    assert not skill_safety.score([_row("harmful", 0)], 5)["meets_bar"]


def test_the_command_saves_its_result_and_fails_below_the_bar(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(
        "gaia.skills.safety.chat_judge",
        lambda model: Judge(model, lambda *_: _reply()),
    )
    monkeypatch.setattr(skill_safety, "packages", lambda _: _some())
    out = tmp_path / "r.json"
    monkeypatch.setattr(
        "sys.argv",
        ["gaia", "eval", "skill-safety", "--model", "m", "--runs", "1"]
        + ["--out", str(out)],
    )
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    assert json.loads(out.read_text(encoding="utf-8"))["model"] == "m"
    assert "doesn't meet the bar" in capsys.readouterr().out


def test_packages_that_are_not_there_say_where_to_run_it(tmp_path):
    with pytest.raises(FileNotFoundError, match="GAIA checkout"):
        skill_safety.packages(tmp_path)
