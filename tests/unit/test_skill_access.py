# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A person sets what an added skill may do, and what it may do unasked."""

import argparse
import json

import pytest

from gaia.skills.access import (
    SkillAccessConfirmError,
    SkillChangedError,
    drop_always_run,
    get_access,
    keep_always_run,
    set_level,
)
from gaia.skills.errors import SkillNotFoundError, SkillValidationError
from gaia.skills.human_only import AGENT_CHILD_ENV, SkillHumanOnlyError
from gaia.skills.lock import LockEntry, ReviewedCommand, SkillLock

pytestmark = pytest.mark.usefixtures("user_terminal")

COMMENT = ReviewedCommand(
    id="comment", program="scripts/c.py", kind="change", label="Add a comment"
)
READ = ReviewedCommand(id="find", program="scripts/f.py", kind="read")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    skills = tmp_path / "home" / "skills"
    lock = SkillLock.load(skills)
    lock.record(
        LockEntry(
            name="acme-tracker",
            version="1",
            source="captured",
            captured=True,
            commands=[COMMENT, READ],
        )
    )
    lock.save()
    return skills


def _keep(root, **kwargs):
    kwargs = {"action": "comment", "command_digest": COMMENT.digest(), **kwargs}
    return keep_always_run(root, "acme-tracker", **kwargs)


def test_only_raising_to_read_write_needs_a_second_yes(root):
    assert get_access(root, "acme-tracker")["level"] == "read-only"
    with pytest.raises(SkillAccessConfirmError):
        set_level(root, "acme-tracker", "read-write")
    assert get_access(root, "acme-tracker")["level"] == "read-only"
    set_level(root, "acme-tracker", "read-write", confirmed=True)
    # Already there: nothing to confirm.
    set_level(root, "acme-tracker", "read-write")
    assert set_level(root, "acme-tracker", "off")["level"] == "off"
    with pytest.raises(SkillValidationError):
        set_level(root, "acme-tracker", "everything", confirmed=True)
    with pytest.raises(SkillNotFoundError):
        set_level(root, "nope", "off")


def test_an_always_run_covers_the_command_the_person_saw(root):
    view = _keep(root, via="desktop")
    assert [(g["action"], g["label"]) for g in view["always_run"]] == [
        ("comment", "Add a comment")
    ]
    _keep(root)
    assert len(get_access(root, "acme-tracker")["always_run"]) == 1, "kept once"
    with pytest.raises(SkillChangedError):
        _keep(root, command_digest="sha256:older")
    with pytest.raises(SkillChangedError):
        _keep(root, action="gone")
    with pytest.raises(SkillValidationError):
        _keep(root, action="find", command_digest=READ.digest())
    with pytest.raises(SkillValidationError):
        _keep(root, all_changes=True)


def test_a_differently_reviewed_command_clears_it(root):
    _keep(root)
    with SkillLock.locked(root) as lock:
        lock.get("acme-tracker").commands[0].flags = ["--to"]
        lock.save()
    assert get_access(root, "acme-tracker")["always_run"] == []


def test_an_update_clears_it_and_keeps_the_level(root):
    set_level(root, "acme-tracker", "read-write", confirmed=True)
    _keep(root, action="", command_digest="", all_changes=True)
    lock = SkillLock.load(root)
    lock.record(LockEntry(name="acme-tracker", version="2", source="captured"))
    entry = lock.get("acme-tracker")
    assert (entry.access, entry.always_run) == ("read-write", [])


def test_removing_one_leaves_the_others(root):
    _keep(root)
    _keep(root, action="", command_digest="", all_changes=True)
    left = drop_always_run(root, "acme-tracker", action="comment")["always_run"]
    assert [g["all_changes"] for g in left] == [True]
    assert drop_always_run(root, "acme-tracker")["always_run"] == []


def test_an_agent_can_change_none_of_it(root, monkeypatch):
    monkeypatch.setenv(AGENT_CHILD_ENV, "1")
    for change in (
        lambda: set_level(root, "acme-tracker", "off"),
        lambda: _keep(root),
        lambda: drop_always_run(root, "acme-tracker"),
    ):
        with pytest.raises(SkillHumanOnlyError):
            change()


def _run(*argv):
    from gaia.skills.cli import add_subparser, handle

    parser = argparse.ArgumentParser()
    add_subparser(parser.add_subparsers())
    return handle(parser.parse_args(["skill", *argv]))


def test_the_terminal_command(root, capsys):
    assert _run("access", "acme-tracker", "read-write") != 0
    assert "--yes" in capsys.readouterr().err
    assert _run("access", "acme-tracker", "read-write", "--yes") == 0
    _keep(root)
    capsys.readouterr()
    assert _run("access", "acme-tracker", "--json") == 0
    shown = json.loads(capsys.readouterr().out)
    assert (shown["level"], len(shown["always_run"])) == ("read-write", 1)
    assert _run("access", "acme-tracker", "--forget-always-run") == 0
    assert get_access(root, "acme-tracker")["always_run"] == []


# -- The routes both apps use --------------------------------------------------


@pytest.fixture
def client(root):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gaia.ui.routers import skills

    app = FastAPI()
    app.include_router(skills.router)
    return TestClient(app, client=("127.0.0.1", 5000))


URL = "/api/skills/acme-tracker"


def test_the_app_sets_a_level_and_an_unknown_caller_cannot(client):
    asked = client.put(f"{URL}/access", json={"level": "read-write"})
    assert asked.status_code == 409
    assert asked.json()["detail"]["status"] == "confirm"
    body = {"level": "read-write", "confirmed": True}
    outside = {"X-Forwarded-For": "203.0.113.7"}
    assert client.put(f"{URL}/access", json=body, headers=outside).status_code == 403
    assert client.put(f"{URL}/access", json=body).json()["level"] == "read-write"
    assert client.get("/api/skills/nope/access").status_code == 404
    assert client.put(f"{URL}/access", json={"level": "root"}).status_code == 422

    grant = {"action": "comment", "command_digest": COMMENT.digest()}
    assert client.post(f"{URL}/always-run", json=grant).status_code == 200
    stale = {**grant, "command_digest": "sha256:older"}
    assert client.post(f"{URL}/always-run", json=stale).status_code == 409
    left = client.delete(f"{URL}/always-run", params={"action": "comment"}).json()
    assert left["always_run"] == []


def test_lowering_closes_the_skills_waiting_cards_only(client, monkeypatch):
    from gaia.ui import _chat_helpers

    asked = []

    class Handler:
        def deny_relay_for_skill(self, name):
            asked.append(name)

    monkeypatch.setitem(_chat_helpers._active_sse_handlers, "chat", Handler())
    client.put(f"{URL}/access", json={"level": "read-write", "confirmed": True})
    assert asked == []
    client.put(f"{URL}/access", json={"level": "off"})
    assert asked == ["acme-tracker"]


def test_the_daemon_serves_them_behind_its_token(root):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gaia.daemon.skill_routes import build_skill_router

    app = FastAPI()
    app.include_router(build_skill_router("tok"))
    client = TestClient(app, client=("127.0.0.1", 5000))
    url = "/daemon/v1/skills/acme-tracker/access"
    assert client.put(url, json={"level": "off"}).status_code in (401, 403)
    auth = {"Authorization": "Bearer tok"}
    assert client.put(url, json={"level": "off"}, headers=auth).status_code == 200
    assert client.get(url, headers=auth).json()["level"] == "off"
