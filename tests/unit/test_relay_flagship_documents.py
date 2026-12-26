# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A chat's attached documents reach a relayed flagship (#4166).

A Hub-installed flagship runs as a daemon sidecar, and the Agent UI relays each
turn over its ``/query`` contract. That body used to carry the transcript but
not the chat's attached files, so the agent answered "no documents are
indexed". These drive the real chat stream — session row, attached document,
relay, proxy — against the real flagship app over HTTP, because a stubbed
proxy cannot catch a field the sidecar refuses or never reads.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import gaia.ui._chat_helpers as chat_helpers_module
from gaia.agents.registry import AgentRegistry
from gaia.hub.installer import register_installed_sidecars
from gaia.security import PathValidator
from gaia.ui import permissions as session_permissions
from gaia.ui import session_environment
from gaia.ui._chat_helpers import _stream_chat_impl
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client as daemon_client_module
from gaia.ui.sidecar.profiles import (
    _NO_PROFILE,
    GAIA_PROFILE,
    documents_supported,
)
from gaia.ui.sidecar.proxy import SidecarProxy

pytestmark = pytest.mark.allow_network


@pytest.mark.parametrize(
    "version, expected",
    [("2.16", True), ("3.0", True), ("2.15", False), (None, False), ("x", False)],
)
def test_only_a_flagship_at_2_16_takes_documents(version, expected):
    assert documents_supported(GAIA_PROFILE, version) is expected


def test_a_profile_without_the_floor_never_takes_documents():
    assert documents_supported(_NO_PROFILE, "9.9") is False


class _Rag:
    """Indexes only what the shared validator allows, like ``RAGSDK``."""

    def __init__(self, validator):
        self.validator = validator
        self.indexed_files: set = set()
        self.removed: list = []

    def index_document(self, path):
        if not self.validator.is_path_allowed(path, prompt_user=False):
            return {"success": False, "error": f"Access denied: {path}"}
        self.indexed_files.add(path)
        return {"success": True, "num_chunks": 1}

    def is_full(self):
        return False

    def remove_document(self, path):
        self.indexed_files.discard(path)
        self.removed.append(path)
        return True


class _DocAgent:
    """Stands in for GaiaAgent: answers with the documents it can read."""

    def __init__(self, scope, **kwargs):
        self.built_with = kwargs
        self.console = None
        self.conversation_history = []
        self._cancel_event = None
        self.indexed_files: set = set()
        self.path_validator = PathValidator([str(scope)])
        self.rag = _Rag(self.path_validator)
        self.queries: list = []

    def rebuild_system_prompt(self):
        pass

    def process_query(self, query, max_steps=None):
        from pathlib import Path

        self.queries.append(query)
        readable = sorted(
            Path(p).read_text(encoding="utf-8") for p in self.indexed_files
        )
        return {"answer": " | ".join(readable) or "no documents are indexed"}

    def close(self):
        pass


@pytest.fixture
def live_gaia_sidecar(monkeypatch, tmp_path):
    """The real flagship ``/v1/gaia`` app on a real port, with a document agent."""
    uvicorn = pytest.importorskip("uvicorn")
    pytest.importorskip("gaiapy")
    import requests
    from gaia_reference import server as server_mod
    from gaia_reference import session_registry as sr
    from gaiapy import caller_auth

    import gaia.ui.turn_insights as turn_insights
    from gaia.daemon.sidecars.manager import find_free_port
    from gaia.llm.lemonade_manager import LemonadeManager

    caller_auth.reset()
    LemonadeManager.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    # Context measurement is exercised by the relay after every turn. Keep it
    # local: the document contract does not need a real Lemonade health check.
    monkeypatch.setattr(turn_insights, "_loaded_chat_model", lambda *_args: None)

    # Keep history sizing local on both sides of the relay. Otherwise the UI
    # or sidecar can reach a shared Lemonade server before a relayed turn.
    import gaia.agents.base.history as history

    monkeypatch.setattr(
        history, "model_context_window", lambda *_args, **_kwargs: 32768
    )
    monkeypatch.setattr(
        history, "relayed_history_budget", lambda *_args, **_kwargs: 32768
    )

    scope = tmp_path / "agent-scope"
    scope.mkdir()
    agents: list = []

    def build(**kw):
        agents.append(_DocAgent(scope, **kw))
        return agents[-1]

    monkeypatch.setattr(server_mod, "build_query_agent", build)
    monkeypatch.setattr(sr, "build_session_agent", build)
    monkeypatch.setattr(server_mod, "_warmup_blocking", lambda: None)
    # /init would probe a real Lemonade; the relay only needs a ready answer.
    monkeypatch.setattr(
        server_mod,
        "_probe_lemonade",
        lambda: {
            "base_url": "http://lemonade.invalid/api/v1",
            "reachable": True,
            "version": "9999.0.0",
            "present": True,
            "ctx_size": None,
            "model_id": "m",
        },
    )
    sr.registry.clear()
    server_mod._registry = server_mod._RunRegistry()

    port = find_free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            server_mod.build_app(), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            if requests.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                break
        except requests.exceptions.RequestException:
            time.sleep(0.05)
    else:
        server.should_exit = True
        raise RuntimeError("flagship sidecar test server never became reachable")
    original_connect = socket.create_connection
    blocked_connections = []

    def connect_only_to_sidecar(address, *args, **kwargs):
        """Record and reject connections other than the fixture sidecar."""
        host, target_port = address[:2]
        if host == "127.0.0.1" and target_port == port:
            return original_connect(address, *args, **kwargs)
        # httpx reaches this seam. A later assertion is needed because context
        # measurement intentionally catches connection errors and logs a warning.
        blocked_connections.append(address)
        raise OSError(
            "live_gaia_sidecar may connect only to its own loopback port; "
            f"got {address!r}"
        )

    monkeypatch.setattr(socket, "create_connection", connect_only_to_sidecar)
    try:
        yield base_url, agents, server_mod.API_VERSION
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        LemonadeManager.reset()
        sr.registry.clear()
        caller_auth.reset()
        assert not blocked_connections, (
            "live_gaia_sidecar reached outside the fixture sidecar: "
            f"{blocked_connections!r}"
        )


@pytest.fixture
def sidecar_flagship_registry(tmp_path, monkeypatch):
    """The registry after a binary Hub install of the flagship — no wheel."""
    root = tmp_path / "agents"
    (root / "gaia").mkdir(parents=True)
    (root / "gaia" / ".installed").write_text(
        json.dumps(
            {
                "id": "gaia",
                "version": "0.2.0",
                "language": "python",
                "installed_at": "2026-09-23T00:00:00Z",
                "artifact_sha256": "0" * 64,
                "artifact_kind": "binary",
                "executable": "gaia-agent-gaia",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "gaia.hub.installer.default_install_root", lambda: root, raising=False
    )
    registry = AgentRegistry()
    registry._agents.clear()
    register_installed_sidecars(registry)
    assert registry.get("gaia").is_sidecar is True
    return registry


@pytest.fixture
def chat(monkeypatch, sidecar_flagship_registry, tmp_path):
    """A flagship chat in the UI database, and a way to send it a turn."""
    session_permissions.reset_all()

    async def _noop_retitle(**_kwargs):
        return None

    monkeypatch.setattr(
        chat_helpers_module, "_agent_registry", sidecar_flagship_registry
    )
    monkeypatch.setattr(
        chat_helpers_module, "_maybe_update_session_title", _noop_retitle
    )
    db = ChatDatabase(":memory:")
    session_id = db.create_session(agent_type="gaia")["id"]

    def send(message):
        session = db.get_session(session_id)
        request = ChatRequest(
            session_id=session_id, message=message, stream=True, agent_type="gaia"
        )
        events: list = []

        async def _drive():
            async for chunk in _stream_chat_impl(
                SimpleNamespace(handler=None), db, session, request
            ):
                for line in str(chunk).splitlines():
                    if line.startswith("data: "):
                        events.append(json.loads(line[len("data: ") :]))

        asyncio.run(_drive())
        return events

    def attach(path):
        content = path.read_bytes()
        doc = db.add_document(
            path.name, str(path), hashlib.sha256(content).hexdigest(), len(content)
        )
        db.attach_document(session_id, doc["id"])
        return doc["id"]

    yield SimpleNamespace(db=db, send=send, attach=attach, session_id=session_id)
    session_permissions.reset_all()


def _point_ui_at(monkeypatch, base_url, api_version):
    class _Handle:
        def __init__(self):
            self.api_version = api_version

        def proxy(self):
            return SidecarProxy(base_url, agent_id="gaia")

    monkeypatch.setattr(daemon_client_module, "acquire_handle", lambda _id: _Handle())


def _answer(events):
    answers = [e["content"] for e in events if e.get("type") == "answer"]
    assert answers, events
    return answers[-1]


def test_a_document_attached_on_turn_three_is_read_by_the_relayed_flagship(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    doc = tmp_path / "launch.txt"
    doc.write_text("The launch code word is HERON-42.", encoding="utf-8")
    sibling = tmp_path / "unattached.txt"
    sibling.write_text("never attached", encoding="utf-8")

    assert _answer(chat.send("hi")) == "no documents are indexed"
    assert _answer(chat.send("anything new?")) == "no documents are indexed"
    chat.attach(doc)
    events = chat.send("What is the launch code word?")

    assert _answer(events) == "The launch code word is HERON-42."
    # The user sees which file was indexed, not a bare "Result with keys".
    [step] = [
        e
        for e in events
        if e.get("tool") == "index_documents" and e.get("type") == "tool_result"
    ]
    assert step["summary"] == "indexed: launch.txt: 1 chunks"
    # One retained sidecar agent for the whole chat, granted that file only.
    assert len(agents) == 1
    assert agents[0].indexed_files == {str(doc.resolve())}
    assert (
        agents[0].path_validator.is_path_allowed(str(sibling), prompt_user=False)
        is False
    )


@pytest.mark.parametrize("remove", ["detach", "delete"])
def test_a_document_taken_off_the_chat_is_no_longer_searched_by_the_relayed_flagship(
    monkeypatch, live_gaia_sidecar, chat, tmp_path, remove
):
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    kept = tmp_path / "kept.txt"
    kept.write_text("KEPT-1", encoding="utf-8")
    gone = tmp_path / "gone.txt"
    gone.write_text("GONE-2", encoding="utf-8")
    chat.attach(kept)
    gone_id = chat.attach(gone)
    assert _answer(chat.send("codes?")) == "GONE-2 | KEPT-1"

    if remove == "detach":
        chat.db.detach_document(chat.session_id, gone_id)
    else:
        chat.db.delete_document(gone_id)
    answer = _answer(chat.send("codes?"))

    assert answer == "KEPT-1"
    [agent] = agents
    assert agent.rag.removed == [str(gone.resolve())]


def test_a_file_dropped_into_an_earlier_message_stays_searchable(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    import gaia.ui.utils as ui_utils

    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(ui_utils, "uploads_dir", lambda: uploads)
    (uploads / "report.txt").write_text("UPLOAD-4", encoding="utf-8")
    linked = "Read this [report.txt](/api/files/uploads/report.txt)"
    chat.db.add_message(chat.session_id, "user", linked)
    assert _answer(chat.send(ui_utils.resolve_upload_links(linked))) == "UPLOAD-4"

    chat.db.add_message(chat.session_id, "user", "and section 3?")
    answer = _answer(chat.send("and section 3?"))

    assert answer == "UPLOAD-4"
    [agent] = agents
    assert agent.rag.removed == []


def test_an_attachment_taken_off_the_chat_leaves_the_relayed_flagship(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    """A composer upload is listed as the chat's document; detaching it ends its use (#8812)."""
    import gaia.ui.utils as ui_utils

    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(ui_utils, "uploads_dir", lambda: uploads)
    (uploads / "brief.txt").write_text("BRIEF-9", encoding="utf-8")
    linked = ui_utils.resolve_upload_links(
        "Read this [brief.txt](/api/files/uploads/brief.txt)"
    )
    chat.db.add_message(chat.session_id, "user", linked)
    assert _answer(chat.send(linked)) == "BRIEF-9"
    [doc] = chat.db.get_session_documents(chat.session_id)

    chat.db.detach_document(chat.session_id, doc["id"])
    chat.db.add_message(chat.session_id, "user", "code?")

    assert _answer(chat.send("code?")) == "no documents are indexed"


def test_detaching_every_document_empties_the_relayed_flagship(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    doc = tmp_path / "only.txt"
    doc.write_text("ONLY-3", encoding="utf-8")
    doc_id = chat.attach(doc)
    assert _answer(chat.send("code?")) == "ONLY-3"

    chat.db.detach_document(chat.session_id, doc_id)

    assert _answer(chat.send("code?")) == "no documents are indexed"


def test_an_older_flagship_says_documents_need_an_update(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, _ = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, "2.15")
    doc = tmp_path / "launch.txt"
    doc.write_text("HERON-42", encoding="utf-8")
    chat.attach(doc)

    events = chat.send("What is the launch code word?")

    errors = [e for e in events if e.get("type") == "agent_error"]
    assert errors, events
    assert "can't read them" in json.dumps(errors)
    assert "Update GAIA to the latest version" in json.dumps(errors)
    assert agents == []


def test_an_older_flagship_still_chats_without_documents(
    monkeypatch, live_gaia_sidecar, chat
):
    base_url, _, _ = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, "2.15")

    assert _answer(chat.send("hi")) == "no documents are indexed"


def test_a_folder_added_to_the_chat_reaches_the_relayed_flagship(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    folder = tmp_path / "q3-report"
    folder.mkdir()
    session_environment.grant_folder(chat.db, chat.session_id, str(folder))

    _answer(chat.send("what's in my folder?"))

    [agent] = agents
    assert str(folder.resolve()) in agent.built_with["allowed_paths"]
    # The model is told which folder "my folder" is; the chat keeps the question.
    [query] = agent.queries
    assert query.startswith(f"[This chat is working in the folder {folder.resolve()}.")
    assert query.endswith("\n\nwhat's in my folder?")
    assert all(
        "This chat is working in" not in (m["content"] or "")
        for m in chat.db.get_messages(chat.session_id)
    )


def test_a_bare_file_name_lands_in_the_folder_picked_for_the_chat(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    # The chip shows the picked folder, so that is where "notes.txt" belongs.
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    folder = tmp_path / "picked"
    folder.mkdir()
    session_environment.grant_folder(chat.db, chat.session_id, str(folder))

    _answer(chat.send("create notes.txt"))

    [agent] = agents
    assert agent.built_with["working_directory"] == str(folder.resolve())


def test_an_older_flagship_says_folders_need_an_update(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, _ = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, "2.17")
    folder = tmp_path / "q3-report"
    folder.mkdir()
    session_environment.grant_folder(chat.db, chat.session_id, str(folder))

    events = chat.send("what's in my folder?")

    [error] = [e for e in events if e.get("type") == "agent_error"]
    assert "too old to be given folders" in error["content"]
    assert "Update GAIA to the latest version" in error["content"]
    assert agents == []


def test_a_relayed_chat_with_a_removed_sub_folder_stops(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    # Made while the agent ran in-process: a folder, with one sub-folder taken
    # away. Relayed, the folder would go as a whole and hand back the secret.
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    folder = tmp_path / "project"
    secret = folder / "secrets"
    secret.mkdir(parents=True)
    chat.db.set_session_environment(
        chat.session_id,
        folders=[str(folder.resolve())],
        withheld=[str(secret.resolve())],
        internet_off=False,
    )

    events = chat.send("list everything in this folder")

    [error] = [e for e in events if e.get("type") == "agent_error"]
    assert "Start a new chat" in error["content"]
    assert agents == []


def test_a_relayed_chat_with_a_removed_default_folder_stops(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    chat.db.set_session_environment(
        chat.session_id,
        folders=[],
        withheld=[str(Path.cwd().resolve())],
        internet_off=False,
    )

    events = chat.send("hi")

    assert [e for e in events if e.get("type") == "agent_error"]
    assert agents == []


def test_a_folder_reaches_the_relayed_flagship_without_its_siblings(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    folder = tmp_path / "picked"
    sibling = tmp_path / "picked-not"
    folder.mkdir()
    sibling.mkdir()
    session_environment.grant_folder(chat.db, chat.session_id, str(folder))

    _answer(chat.send("what's here?"))

    [agent] = agents
    scope = agent.built_with["allowed_paths"]
    assert str(folder.resolve()) in scope
    assert str(tmp_path.resolve()) not in scope
    assert str(sibling.resolve()) not in scope
    validator = PathValidator(scope)
    assert validator.is_path_allowed(str(folder / "a.txt"), prompt_user=False)
    assert not validator.is_path_allowed(str(sibling / "a.txt"), prompt_user=False)


def test_gaia_allowed_paths_still_narrows_a_relayed_folder(
    monkeypatch, live_gaia_sidecar, chat, tmp_path
):
    base_url, agents, api_version = live_gaia_sidecar
    _point_ui_at(monkeypatch, base_url, api_version)
    ceiling = tmp_path / "ceiling"
    ceiling.mkdir()
    folder = tmp_path / "outside"
    folder.mkdir()
    session_environment.grant_folder(chat.db, chat.session_id, str(folder))
    monkeypatch.setenv("GAIA_ALLOWED_PATHS", str(ceiling))

    _answer(chat.send("what's here?"))

    [agent] = agents
    assert str(folder.resolve()) not in agent.built_with["allowed_paths"]
