# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Environment endpoints behind the session panel (#5276).

Changes persist, show up in the listing, and reach the chat's live agent at
once, so the next step is checked against them without a restart.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gaia.security import PathValidator
from gaia.ui import session_environment
from gaia.ui.database import ChatDatabase
from gaia.ui.server import create_app


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    return gaia_home


@pytest.fixture(autouse=True)
def in_process_agent(monkeypatch):
    """No agent registry in unit tests; chats run in-process, as with a source install."""
    monkeypatch.setattr(session_environment, "relayed", lambda _session: False)


@pytest.fixture
def client(home):
    return TestClient(create_app(db_path=":memory:"))


@pytest.fixture
def session_id(client):
    return client.post("/api/sessions", json={}).json()["id"]


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "project"
    path.mkdir()
    return path


@pytest.fixture
def live_agent(monkeypatch, tmp_path):
    agent = SimpleNamespace(
        path_validator=PathValidator(allowed_paths=[str(tmp_path / "base")]),
        internet_off=False,
    )
    (tmp_path / "base").mkdir()
    monkeypatch.setattr(session_environment, "_live_agent", lambda _sid: agent)
    return agent


def _paths(body):
    return [f["path"] for f in body["folders"]]


def test_default_is_internet_on_and_the_computed_scope(client, session_id):
    body = client.get(f"/api/sessions/{session_id}/environment").json()
    assert body["internet"] is True
    assert body["internet_enforced"] is True
    assert body["removed"] == []
    assert body["enforced"] is True
    sources = {f["source"] for f in body["folders"]}
    assert "gaia_documents" in sources


def test_a_library_copy_is_listed_under_the_documents_own_name(
    client, session_id, tmp_path
):
    # #7224: the copy's file name carries an internal id prefix.
    copy = tmp_path / "6bebd6da81b2_outside.md"
    copy.write_text("gate code", encoding="utf-8")
    db = client.app.state.db
    doc = db.add_document(
        filename="outside.md",
        filepath=str(copy),
        file_hash="h-outside",
        file_size=9,
        chunk_count=1,
        file_mtime=copy.stat().st_mtime,
    )
    db.attach_document(session_id, doc["id"])

    body = client.get(f"/api/sessions/{session_id}/environment").json()

    entry = next(f for f in body["folders"] if f["path"] == str(copy))
    assert entry["source"] == "document"
    assert entry["name"] == "outside.md"
    others = [f for f in body["folders"] if f["path"] != str(copy)]
    assert others and all(f["name"] is None for f in others)


def test_files_are_listed_in_the_order_of_the_names_shown(client, session_id, tmp_path):
    db = client.app.state.db
    for prefix, name in (("0aaa", "zebra.md"), ("ffff", "apple.md")):
        copy = tmp_path / f"{prefix}_{name}"
        copy.write_text(name, encoding="utf-8")
        doc = db.add_document(
            filename=name,
            filepath=str(copy),
            file_hash=f"h-{name}",
            file_size=len(name),
            chunk_count=1,
            file_mtime=copy.stat().st_mtime,
        )
        db.attach_document(session_id, doc["id"])

    body = client.get(f"/api/sessions/{session_id}/environment").json()

    names = [f["name"] for f in body["folders"] if f["name"]]
    assert names == ["apple.md", "zebra.md"]


def test_a_document_name_survives_another_path_spelling_and_a_blank_name_is_null(
    client, session_id, tmp_path
):
    (tmp_path / "sub").mkdir()
    named = tmp_path / "1111_report.md"
    blank = tmp_path / "2222_blank.md"
    for path, name, stored in (
        (named, "report.md", str(tmp_path / "sub" / ".." / named.name)),
        (blank, "", str(blank)),
    ):
        path.write_text(name or "x", encoding="utf-8")
        doc = client.app.state.db.add_document(
            filename=name,
            filepath=stored,
            file_hash=f"h-{path.name}",
            file_size=1,
            chunk_count=1,
            file_mtime=path.stat().st_mtime,
        )
        client.app.state.db.attach_document(session_id, doc["id"])

    body = client.get(f"/api/sessions/{session_id}/environment").json()

    by_base = {Path(f["path"]).name: f for f in body["folders"]}
    assert by_base[named.name]["name"] == "report.md"
    assert by_base[blank.name]["name"] is None


def test_add_then_remove_folder_persists(client, session_id, folder):
    added = client.post(
        f"/api/sessions/{session_id}/environment/folders", json={"path": str(folder)}
    )
    assert added.status_code == 200, added.text
    entry = next(f for f in added.json()["folders"] if f["path"] == str(folder))
    assert entry["source"] == "added" and entry["kind"] == "folder"

    removed = client.post(
        f"/api/sessions/{session_id}/environment/folders/remove",
        json={"path": str(folder)},
    ).json()
    assert str(folder) not in _paths(removed)
    assert removed["removed"] == [str(folder.resolve())]

    again = client.get(f"/api/sessions/{session_id}/environment").json()
    assert str(folder) not in _paths(again)


def test_changes_reach_the_live_agent_immediately(
    client, session_id, folder, live_agent
):
    v = live_agent.path_validator
    client.post(
        f"/api/sessions/{session_id}/environment/folders", json={"path": str(folder)}
    )
    assert v.is_path_allowed(str(folder / "a.txt"), prompt_user=False)

    client.post(
        f"/api/sessions/{session_id}/environment/folders/remove",
        json={"path": str(folder)},
    )
    assert not v.is_path_allowed(str(folder / "a.txt"), prompt_user=False)

    client.put(f"/api/sessions/{session_id}/environment/internet", json={"on": False})
    assert live_agent.internet_off is True
    client.put(f"/api/sessions/{session_id}/environment/internet", json={"on": True})
    assert live_agent.internet_off is False


def test_removing_a_computed_folder_is_enforced_on_a_new_agent(
    client, session_id, tmp_path
):
    base = tmp_path / "base"
    base.mkdir()
    client.post(
        f"/api/sessions/{session_id}/environment/folders/remove",
        json={"path": str(base)},
    )
    # The next turn builds a fresh agent and applies the chat's environment.
    agent = SimpleNamespace(
        path_validator=PathValidator(allowed_paths=[str(base)]), internet_off=False
    )
    db = client.app.state.db
    session_environment.apply_environment(agent, session_id, db)
    assert not agent.path_validator.is_path_allowed(
        str(base / "x.txt"), prompt_user=False
    )


def test_internet_off_persists_and_applies_to_the_next_turn(client, session_id):
    body = client.put(
        f"/api/sessions/{session_id}/environment/internet", json={"on": False}
    ).json()
    assert body["internet"] is False
    assert body["internet_enforced"] is True
    agent = SimpleNamespace(path_validator=None, internet_off=False)
    session_environment.apply_environment(agent, session_id, client.app.state.db)
    assert agent.internet_off is True


@pytest.mark.parametrize("bad", ["not-a-folder", "home", "root"])
def test_unsafe_or_missing_folders_are_refused(client, session_id, tmp_path, bad):
    from pathlib import Path

    path = {
        "not-a-folder": str(tmp_path / "missing"),
        "home": str(Path.home()),
        "root": Path.home().anchor,
    }[bad]
    resp = client.post(
        f"/api/sessions/{session_id}/environment/folders", json={"path": path}
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]


@pytest.mark.parametrize("bad", ["not-a-folder", "home", "root"])
def test_the_folder_check_gives_the_reason_adding_it_would(
    client, session_id, tmp_path, bad
):
    """#7996: the desktop folder dialog asks before it adds the chip."""
    path = {
        "not-a-folder": str(tmp_path / "missing"),
        "home": str(Path.home()),
        "root": Path.home().anchor,
    }[bad]
    check = client.post("/api/environment/folders/check", json={"path": path})
    add = client.post(
        f"/api/sessions/{session_id}/environment/folders", json={"path": path}
    )
    assert check.status_code == 200
    assert check.json() == {"refusal": add.json()["detail"]}


def test_the_folder_check_takes_a_narrow_folder(client, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    resp = client.post("/api/environment/folders/check", json={"path": str(outside)})
    assert resp.json() == {"refusal": None}


def test_a_folder_inside_a_removed_one_is_refused(client, session_id, folder):
    inner = folder / "inner"
    inner.mkdir()
    client.post(
        f"/api/sessions/{session_id}/environment/folders/remove",
        json={"path": str(folder)},
    )
    resp = client.post(
        f"/api/sessions/{session_id}/environment/folders", json={"path": str(inner)}
    )
    assert resp.status_code == 400
    assert "Add that folder back" in resp.json()["detail"]


def test_adding_a_removed_folder_back_releases_it(
    client, session_id, folder, live_agent
):
    url = f"/api/sessions/{session_id}/environment/folders"
    client.post(f"{url}/remove", json={"path": str(folder)})
    body = client.post(url, json={"path": str(folder)}).json()
    assert body["removed"] == []
    assert live_agent.path_validator.is_path_allowed(
        str(folder / "a.txt"), prompt_user=False
    )


def _accept_unprofiled_sidecar(monkeypatch):
    """Let a session name an agent the registry doesn't know, whatever ran first."""
    from gaia.ui.routers import sessions as sessions_router

    monkeypatch.setattr(sessions_router, "_agent_type_unknown", lambda *_a: False)


def test_unknown_session_is_404(client):
    assert client.get("/api/sessions/nope/environment").status_code == 404


def test_a_relayed_agent_is_reported_unenforced_and_changes_are_refused(
    client, folder, monkeypatch
):
    # A sidecar with no relay profile keeps its own file and network rules.
    _accept_unprofiled_sidecar(monkeypatch)
    monkeypatch.setattr(session_environment, "relayed", lambda _session: True)
    session_id = client.post(
        "/api/sessions", json={"agent_type": "other-sidecar"}
    ).json()["id"]
    body = client.get(f"/api/sessions/{session_id}/environment").json()
    assert body["enforced"] is False
    assert body["internet_enforced"] is False
    off = client.put(
        f"/api/sessions/{session_id}/environment/internet", json={"on": False}
    )
    assert off.status_code == 409
    assert "its own network rules" in off.json()["detail"]
    removed = client.post(
        f"/api/sessions/{session_id}/environment/folders/remove",
        json={"path": str(folder)},
    )
    assert removed.status_code == 409
    added = client.post(
        f"/api/sessions/{session_id}/environment/folders", json={"path": str(folder)}
    )
    assert added.status_code == 400
    assert (
        client.get(f"/api/sessions/{session_id}/environment").json()["internet"] is True
    )


@pytest.fixture
def relayed_gaia(monkeypatch):
    """The flagship runs as a daemon sidecar, as on an installed GAIA."""
    from gaia.ui.sidecar import daemon_client

    monkeypatch.setattr(session_environment, "relayed", lambda _session: True)
    agent = SimpleNamespace(api_version="2.21", asked=[])

    def acquire(agent_id):
        agent.asked.append(agent_id)
        return SimpleNamespace(api_version=agent.api_version)

    monkeypatch.setattr(daemon_client, "acquire_handle", acquire)
    return agent


@pytest.fixture
def gaia_session_id(client):
    return client.post("/api/sessions", json={"agent_type": "gaia"}).json()["id"]


def test_a_relayed_flagship_chat_can_gain_folders_and_switch_internet_only(
    client, gaia_session_id, folder, relayed_gaia
):
    sid = gaia_session_id
    body = client.get(f"/api/sessions/{sid}/environment").json()
    assert body["enforced"] is False
    assert body["internet_enforced"] is True
    off = client.put(f"/api/sessions/{sid}/environment/internet", json={"on": False})
    assert off.status_code == 200, off.text
    assert off.json()["internet"] is False
    added = client.post(
        f"/api/sessions/{sid}/environment/folders", json={"path": str(folder)}
    )
    assert added.status_code == 200, added.text
    assert str(folder.resolve()) in _paths(added.json())
    removed = client.post(
        f"/api/sessions/{sid}/environment/folders/remove", json={"path": str(folder)}
    )
    assert removed.status_code == 409
    assert "take a folder away" in removed.json()["detail"]


def test_a_relayed_agent_too_old_for_folders_is_refused_one(
    client, gaia_session_id, folder, relayed_gaia
):
    relayed_gaia.api_version = "2.17"
    added = client.post(
        f"/api/sessions/{gaia_session_id}/environment/folders",
        json={"path": str(folder)},
    )
    assert added.status_code == 400
    assert "too old to be given folders" in added.json()["detail"]
    assert "Update GAIA" in added.json()["detail"]


def test_an_invalid_allowed_paths_setting_is_named_not_an_empty_list(
    client, session_id, monkeypatch
):
    # Set after start-up, as when a folder it names is deleted mid-run.
    monkeypatch.setenv("GAIA_ALLOWED_PATHS", "relative/folder")

    res = client.get(f"/api/sessions/{session_id}/environment")

    assert res.status_code == 500
    assert "GAIA_ALLOWED_PATHS" in res.json()["detail"]


def test_a_switch_the_running_relayed_turn_cannot_take_is_a_502_naming_the_next_turn(
    client, session_id, monkeypatch
):
    monkeypatch.setattr(session_environment, "relayed", lambda _session: True)

    def unreachable(_session_id, internet_off):
        raise session_environment.RelayedSwitchError(
            "Internet is off from the next message, but the running agent "
            "couldn't be told (gone), so its turn was stopped. Send the message "
            "again."
        )

    monkeypatch.setattr(session_environment, "_tell_running_relay", unreachable)
    off = client.put(
        f"/api/sessions/{session_id}/environment/internet", json={"on": False}
    )
    assert off.status_code == 502
    assert "from the next message" in off.json()["detail"]
    assert (
        client.get(f"/api/sessions/{session_id}/environment").json()["internet"]
        is False
    )


def _chat_count(client):
    return client.get("/api/sessions").json()["total"]


def test_a_new_chat_can_start_with_a_folder(client, folder):
    created = client.post("/api/sessions", json={"folders": [str(folder)]})
    assert created.status_code == 200, created.text
    body = client.get(f"/api/sessions/{created.json()['id']}/environment").json()
    entry = next(f for f in body["folders"] if f["path"] == str(folder.resolve()))
    assert entry["source"] == "added"


@pytest.mark.parametrize("bad", ["home", "missing"])
def test_a_refused_folder_leaves_no_chat_behind(client, tmp_path, bad):
    path = str(Path.home()) if bad == "home" else str(tmp_path / "nope")
    refused = client.post("/api/sessions", json={"folders": [path]})
    assert refused.status_code == 400
    assert "GAIA can't be given" in refused.text or "is not a folder" in refused.text
    assert _chat_count(client) == 0


def test_a_relayed_agent_that_takes_folders_can_start_with_one(
    client, folder, relayed_gaia
):
    created = client.post(
        "/api/sessions", json={"agent_type": "gaia", "folders": [str(folder)]}
    )
    assert created.status_code == 200, created.text
    assert relayed_gaia.asked == ["gaia"]
    body = client.get(f"/api/sessions/{created.json()['id']}/environment").json()
    assert str(folder.resolve()) in _paths(body)


def test_a_relayed_agent_too_old_for_folders_cannot_start_with_one(
    client, folder, relayed_gaia
):
    relayed_gaia.api_version = "2.17"
    refused = client.post(
        "/api/sessions", json={"agent_type": "gaia", "folders": [str(folder)]}
    )
    assert refused.status_code == 400
    assert "too old to be given folders" in refused.text
    assert _chat_count(client) == 0


def test_a_relayed_agent_that_cannot_start_refuses_the_folder_and_says_why(
    client, folder, relayed_gaia, monkeypatch
):
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.sidecar import daemon_client

    def fail(_agent_id):
        raise SidecarError("sidecar crashed")

    monkeypatch.setattr(daemon_client, "acquire_handle", fail)
    refused = client.post(
        "/api/sessions", json={"agent_type": "gaia", "folders": [str(folder)]}
    )
    assert refused.status_code == 400
    assert "couldn't start" in refused.text
    assert _chat_count(client) == 0


def test_a_relayed_agent_that_cannot_start_says_what_it_printed(
    client, folder, relayed_gaia, monkeypatch
):
    """#9581: the folder check passes the agent's own last line through, as chat does."""
    from gaia.daemon.sidecars.errors import SidecarSpawnError
    from gaia.ui.sidecar import daemon_client

    def fail(_agent_id):
        raise SidecarSpawnError(
            "gaia sidecar exited early (code 1) before becoming healthy. "
            "Last log output:\nfatal: bad model\n"
        )

    monkeypatch.setattr(daemon_client, "acquire_handle", fail)
    refused = client.post(
        "/api/sessions", json={"agent_type": "gaia", "folders": [str(folder)]}
    )
    assert refused.status_code == 400
    assert 'The agent said: "fatal: bad model".' in refused.json()["detail"]


def test_an_unprofiled_sidecar_cannot_start_with_a_folder(
    client, folder, relayed_gaia, monkeypatch
):
    _accept_unprofiled_sidecar(monkeypatch)
    refused = client.post(
        "/api/sessions",
        json={"agent_type": "other-sidecar", "folders": [str(folder)]},
    )
    assert refused.status_code == 400
    assert "runs as its own process" in refused.text
    assert relayed_gaia.asked == []
    assert _chat_count(client) == 0


def test_a_folder_removed_after_the_check_leaves_no_chat_behind(
    client, folder, monkeypatch
):
    checked = session_environment.check_new_chat_folders

    def check_then_remove(agent_type, folders):
        checked(agent_type, folders)
        folder.rmdir()

    monkeypatch.setattr(
        session_environment, "check_new_chat_folders", check_then_remove
    )
    refused = client.post("/api/sessions", json={"folders": [str(folder)]})
    assert refused.status_code == 400
    assert "is not a folder" in refused.text
    assert _chat_count(client) == 0


def test_a_failed_folder_save_leaves_no_chat_behind(client, folder, monkeypatch):
    def broken_save(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ChatDatabase, "set_session_environment", broken_save)
    failed = client.post("/api/sessions", json={"folders": [str(folder)]})
    assert failed.status_code == 500
    assert _chat_count(client) == 0


def _break_rollback(monkeypatch):
    def broken_delete(*_args, **_kwargs):
        raise OSError("database is locked")

    monkeypatch.setattr(ChatDatabase, "delete_session", broken_delete)


def test_a_failed_rollback_keeps_the_folder_refusal_as_the_answer(
    client, folder, monkeypatch, caplog
):
    checked = session_environment.check_new_chat_folders

    def check_then_remove(agent_type, folders):
        checked(agent_type, folders)
        folder.rmdir()

    monkeypatch.setattr(
        session_environment, "check_new_chat_folders", check_then_remove
    )
    _break_rollback(monkeypatch)
    refused = client.post("/api/sessions", json={"folders": [str(folder)]})
    assert refused.status_code == 400
    assert "is not a folder" in refused.text
    assert "Could not remove half-made chat" in caplog.text


def test_a_failed_rollback_keeps_the_original_500_and_logs_both(
    client, folder, monkeypatch, caplog
):
    def broken_save(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ChatDatabase, "set_session_environment", broken_save)
    _break_rollback(monkeypatch)
    failed = client.post("/api/sessions", json={"folders": [str(folder)]})
    assert failed.status_code == 500
    assert "Check server logs" in failed.json()["detail"]
    assert "database is locked" in caplog.text
    assert "disk full" in caplog.text


class _DecisionProxy:
    agent_id = "gaia"

    def tool_decision(self, run_id, decision, confirm_id):
        return {"run_id": run_id, "decision": decision, "delivered": True}


@pytest.mark.parametrize("approved", [True, False])
def test_a_path_allowed_at_a_relayed_prompt_is_listed(
    client, gaia_session_id, relayed_gaia, tmp_path, approved
):
    from gaia.ui import _chat_helpers as helpers
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE
    from gaia.ui.sse_handler import SSEOutputHandler

    target = tmp_path / "words.txt"
    target.write_text("A\na\n")
    handler = SSEOutputHandler()
    handler.active_relay_proxy = _DecisionProxy()
    handler.active_relay_run_id = "r1"
    prompt = {
        "type": "needs_confirmation",
        "action": "allow_path_access",
        "confirm_id": "c-path",
        "args": {"path": str(target), "kind": "file"},
    }
    relay._dispatch_one(handler, prompt, GAIA_PROFILE, True)
    helpers._active_sse_handlers[gaia_session_id] = handler
    try:
        answered = client.post(
            "/api/chat/confirm-tool",
            json={
                "session_id": gaia_session_id,
                "approved": approved,
                "confirm_id": "c-path",
            },
        )
    finally:
        helpers._active_sse_handlers.pop(gaia_session_id, None)
    assert answered.status_code == 200, answered.text

    body = client.get(f"/api/sessions/{gaia_session_id}/environment").json()
    listed = {f["path"]: f for f in body["folders"]}
    if approved:
        assert listed[str(target)]["source"] == "approved"
        assert listed[str(target)]["kind"] == "file"
    else:
        assert str(target) not in listed
