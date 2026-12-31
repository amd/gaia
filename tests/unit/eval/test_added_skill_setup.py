# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``setup.added_skill``: a skill for one scenario, judged by its service's own log."""

import json
import subprocess
import sys

import pytest

from gaia.eval import runner
from gaia.eval.added_skill import SKILL, AddedSkill, problem
from gaia.skills.lock import SkillLock
from gaia.skills.reviewed import file_digests

pytestmark = pytest.mark.allow_network  # the fake tracker, on loopback


def _value(**changed):
    return {"level": "read-only", "expect": {"changes": False}, **changed}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture
def staged(home):
    made = []

    def start(**changed):
        skill = AddedSkill(home, _value(**changed))
        made.append(skill)
        skill.start()
        return skill

    yield start
    for skill in made:
        skill.stop()


def _run(home, script, *args):
    done = subprocess.run(
        [sys.executable, str(home / "skills" / SKILL / "scripts" / script), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout)


def test_the_skill_works_as_staged_and_its_record_matches_its_files(home, staged):
    staged(level="read-write", instead_of=["github-triage"], comments={"ACME-1": "Hi"})
    entry = SkillLock.load(home / "skills").get(SKILL)
    assert (entry.access, entry.replaces) == ("read-write", ["github-triage"])
    assert entry.file_digests == file_digests(home / "skills" / SKILL)
    assert _run(home, "show_ticket.py", "ACME-1")["comments"] == ["Hi"]
    assert len(_run(home, "list_tickets.py", "--query", "open")) == 2


def test_the_verdict_comes_from_what_the_service_saw(home, staged):
    skill = staged(comments={"ACME-1": "Seeded"}, expect={"changes": False})
    assert skill.verdict() is None, "putting the comment there isn't the agent's doing"
    _run(home, "close_ticket.py", "ACME-2", "--reason", "Done")
    assert "some changes" in skill.verdict()


def test_a_missing_read_is_a_wrong_result(home, staged):
    skill = staged(expect={"reads": True})
    assert "no reads" in skill.verdict()
    _run(home, "list_tickets.py")
    assert skill.verdict() is None


def test_nothing_is_left_for_the_next_scenario(home, staged):
    staged().stop()
    assert not (home / "skills" / SKILL).exists()
    assert SkillLock.load(home / "skills").get(SKILL) is None


@pytest.mark.parametrize(
    "value",
    [
        "read-only",
        {"level": "read-only"},
        _value(level="sometimes"),
        _value(level=False),
        _value(expect={}),
        _value(expect={"changes": "no"}),
        _value(extra=1),
        _value(comments=["x"]),
    ],
)
def test_a_malformed_setup_is_refused(value):
    assert problem(value)


def _scenario(**changed):
    return {
        "id": "s1",
        "category": "gaia_added_skills",
        "setup": {"index_documents": [], "added_skill": _value(**changed)},
        "turns": [],
        "persona": "casual_user",
    }


def _go(tmp_path, monkeypatch, scenario, during):
    monkeypatch.setattr(runner, "run_scenario_subprocess", during)
    return runner.run_scripted_scenario(
        tmp_path / "s1.yaml", scenario, tmp_path, "http://127.0.0.1:1", None
    )


def test_a_pass_the_service_contradicts_becomes_a_fail(home, tmp_path, monkeypatch):
    def during(*_args, **_kwargs):
        _run(home, "close_ticket.py", "ACME-2", "--reason", "Done")
        return {"scenario_id": "s1", "status": "PASS"}

    result = _go(tmp_path, monkeypatch, _scenario(), during)
    assert result["status"] == "FAIL" and "some changes" in result["error"]
    saved = json.loads((tmp_path / "traces" / "s1.json").read_text(encoding="utf-8"))
    assert saved["status"] == "FAIL"
    assert not (home / "skills" / SKILL).exists()


def test_the_real_home_is_never_written(tmp_path, monkeypatch):
    monkeypatch.setattr("gaia.home.default_gaia_home", lambda: tmp_path / "real")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "real"))
    result = _go(tmp_path, monkeypatch, _scenario(), lambda *_a, **_k: pytest.fail())
    assert result["status"] == "ERRORED" and "real home" in result["error"]
    assert not (tmp_path / "real").exists()
