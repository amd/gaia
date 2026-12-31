# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Setup, health and activity over HTTP: the app, the daemon and a paired phone."""

import logging
import sys
import types
from pathlib import Path

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.connectors.store import peek_secret, save_secret
from gaia.skills import setup
from gaia.skills.lock import (
    LockEntry,
    ReviewedCommand,
    SetupStepRecord,
    SkillLock,
)
from gaia.skills.reviewed import file_digests
from gaia.ui.routers import skill_setup, skills

sys.path.insert(0, str(Path(__file__).parent / "chat" / "ui"))
from device_scope import (  # noqa: E402  pylint: disable=wrong-import-position
    ALLOWED,
    PC,
    PENDING,
    on_listener,
)

pytestmark = pytest.mark.usefixtures("user_terminal")

NAME = "acme-notes"
TOKEN = "tok-abcdef-123456"
SETUP = f"/api/skills/{NAME}/setup"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    monkeypatch.setattr(setup, "runs", setup.SetupRuns())
    skills_root = tmp_path / "gaia" / "skills"
    folder = skills_root / NAME
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {NAME}\ndescription: Notes.\n---\n\nUse `acmenote add`.\n",
        encoding="utf-8",
    )
    lock = SkillLock.load(skills_root)
    lock.record(
        LockEntry(
            name=NAME,
            version="1",
            source="captured",
            captured=True,
            file_digests=file_digests(folder),
            commands=[
                ReviewedCommand(
                    id="add", program="acmenote", kind="change", label="Add a note"
                )
            ],
            setup=[
                SetupStepRecord(id="token", kind="token", variable="ACME_TOKEN"),
                SetupStepRecord(id="program", kind="program", program="acmenote"),
            ],
            setup_state="needed",
        )
    )
    lock.save()
    return skills_root


@pytest.fixture
def daemon(root):
    from gaia.daemon.skill_routes import build_skill_router

    app = FastAPI()
    app.include_router(build_skill_router("tok"))
    return TestClient(app, client=PC)


@pytest.fixture
def app(daemon, monkeypatch):
    """The Agent UI's server, with its daemon calls going to the real daemon routes."""
    instance = types.SimpleNamespace(base_url="http://testserver", token="tok")
    monkeypatch.setattr("gaia.daemon.client.start_or_attach", lambda: instance)

    def send(method, url, headers, json, timeout):
        return daemon.request(method, url, headers=headers, json=json)

    monkeypatch.setattr(requests, "request", send)
    server = FastAPI()
    server.include_router(skills.router)
    server.include_router(skill_setup.router)
    return server


def _save_token(client):
    return client.post(SETUP, json={"action": "token", "step": "token", "token": TOKEN})


def _wait():
    for _ in range(200):
        if setup.runs.busy() is None:
            return
        setup.time.sleep(0.05)
    raise AssertionError("the step never ended")


def test_the_app_reaches_setup_through_the_daemon(app, root, caplog):
    client = TestClient(app, client=PC)
    seen = client.get(SETUP)
    assert seen.status_code == 200, seen.text
    assert [s["id"] for s in seen.json()["steps"]] == ["token", "program"]
    assert seen.json()["status"] == "needs_setup"

    with caplog.at_level(logging.DEBUG):
        saved = _save_token(client)
    assert saved.status_code == 200, saved.text
    _wait()
    assert peek_secret(f"skill:{NAME}:ACME_TOKEN") == TOKEN
    assert client.get(SETUP).json()["steps"][0]["state"] == "done"
    lines = client.get(f"/api/skills/{NAME}/activity").json()["lines"]
    assert lines[0]["text"].startswith("Token saved")
    kept = "".join(
        p.read_text(encoding="utf-8") for p in root.glob("skill-*") if p.is_file()
    )
    assert TOKEN not in caplog.text + saved.text + kept


def test_a_refusal_keeps_its_reason_and_code(app):
    client = TestClient(app, client=PC)
    bad = client.post(SETUP, json={"action": "install", "step": "program"})
    assert (bad.status_code, "nothing to install" in bad.json()["detail"]) == (
        409,
        True,
    )
    assert client.get("/api/skills/nobody/setup").status_code == 404
    assert client.post(SETUP, json={"action": "wipe"}).status_code == 422


def test_a_missing_or_older_service_says_so(app, monkeypatch):
    client = TestClient(app, client=PC)
    old = types.SimpleNamespace(status_code=404, json=lambda: {"detail": "Not Found"})
    monkeypatch.setattr(requests, "request", lambda *a, **k: old)
    answer = client.get(SETUP)
    assert answer.status_code == 503
    assert "older version" in answer.json()["detail"]

    def down(*_, **__):
        raise requests.exceptions.ConnectionError("no")

    monkeypatch.setattr(requests, "request", down)
    assert client.get(SETUP).status_code == 503


def test_the_daemon_wants_its_token(daemon):
    for path in (f"{NAME}/setup", "added", f"{NAME}/activity"):
        url = f"/daemon/v1/skills/{path}"
        assert daemon.get(url).status_code in (401, 403)
        assert daemon.get(url, headers={"Authorization": "Bearer tok"}).is_success


def test_an_allowed_phone_does_all_of_it_and_is_named(app, root):
    phone = TestClient(on_listener(app, ALLOWED), client=PC)
    added = phone.get("/api/skills/added").json()
    assert added["skills"][0]["name"] == NAME
    assert added["agent"] in ("gaiacpp", "gaiapy")
    assert _save_token(phone).status_code == 200
    _wait()
    level = phone.put(f"/api/skills/{NAME}/access", json={"level": "off"})
    assert level.status_code == 200, level.text
    lines = phone.get(f"/api/skills/{NAME}/activity").json()["lines"]
    assert [(x["text"].split(":")[0], x["by"]) for x in lines] == [
        ("Set to off", ALLOWED.device_id),
        ("Token saved", ALLOWED.device_id),
    ]
    assert phone.delete(f"/api/skills/{NAME}").status_code == 200
    assert not (root / NAME).exists()
    assert peek_secret(f"skill:{NAME}:ACME_TOKEN") is None


def test_an_unapproved_phone_and_a_remote_browser_get_nothing(app, root):
    pending = TestClient(on_listener(app, PENDING), client=PC)
    remote = TestClient(app, client=("203.0.113.7", 50000))
    for client in (pending, remote):
        assert client.get(SETUP).status_code == 403
        assert _save_token(client).status_code == 403
        assert client.get("/api/skills/added").status_code == 403
        assert client.get(f"/api/skills/{NAME}/activity").status_code == 403
        assert client.delete(f"/api/skills/{NAME}").status_code == 403
    assert (root / NAME).exists()


def test_a_refused_replacement_token_leaves_the_working_one(root, monkeypatch):
    slot = f"skill:{NAME}:ACME_TOKEN"
    save_secret(slot, "the-one-that-works")
    with SkillLock.locked(root) as lock:
        entry = lock.get(NAME)
        entry.setup = [entry.setup[0]]
        lock.record(entry)
        lock.save()
    signed_out = types.SimpleNamespace(state="signed_out", checks=[])
    monkeypatch.setattr(setup.health, "look", lambda *a, **k: signed_out)
    setup.runs.act(root, NAME, "token", "token", token=TOKEN)
    _wait()
    assert SkillLock.load(root).get(NAME).setup[0].state == "failed"
    assert peek_secret(slot) == "the-one-that-works"


def test_adding_from_a_file_can_be_turned_on_here_and_from_a_phone(app, root):
    from gaia.config import GaiaConfig

    here = TestClient(app, client=PC)
    assert here.get("/api/skills/files").json() == {"enabled": False}
    turned_on = here.put("/api/skills/files", json={"enabled": True})
    assert (turned_on.status_code, turned_on.json()) == (200, {"enabled": True})
    assert GaiaConfig.load().skill_files is True
    assert here.get("/api/skills/files").json() == {"enabled": True}

    phone = TestClient(on_listener(app, ALLOWED), client=PC)
    assert phone.put("/api/skills/files", json={"enabled": False}).status_code == 200
    assert GaiaConfig.load().skill_files is False
    waiting = TestClient(on_listener(app, PENDING), client=PC)
    assert waiting.put("/api/skills/files", json={"enabled": True}).status_code == 403
    assert GaiaConfig.load().skill_files is False


@pytest.mark.parametrize(
    "skill, saved",
    [
        (
            {"name": "a", "sentence": "Add x", "outcome": "not_done", "why": "off"},
            {"name": "a", "sentence": "Add x", "why": "off"},
        ),
        (
            {"name": "a", "label": "Add", "outcome": "not_done"},
            {"name": "a", "sentence": "Add", "why": ""},
        ),
        ({"name": "a", "sentence": "Add x", "outcome": "ran"}, None),
        ("a", None),
        (None, None),
    ],
)
def test_a_change_a_level_stopped_is_kept_with_the_answer(skill, saved):
    from gaia.ui._chat_helpers import _skill_not_done

    assert _skill_not_done({"skill": skill}) == saved
