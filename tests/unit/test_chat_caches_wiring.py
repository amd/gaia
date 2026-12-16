# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Who tells the daemon a local chat's turn began and ended, and what it sends.

The relay says so for a terminal's turns, the Agent UI for its own, and the
daemon saves the open chat before it unloads or stops GAIA's model server.
"""

import json
import os
import threading
from unittest import mock

import pytest

import gaia.daemon.client as daemon_client
from gaia.daemon.chat_caches import for_owner
from gaia.daemon.errors import DaemonError
from gaia.daemon.lemonade import EmbeddedLemonadeOwner
from gaia.llm.lemonade_embedded import EmbeddedLemonade
from tests.unit.test_daemon_relay import (
    _DAEMON_TOKEN,
    _auth,
    _StubRegistry,
    _WindowUpstream,
)

# TestClient's event loop opens a loopback socket pair.
pytestmark = pytest.mark.allow_network

MODEL = "Qwen4-35B-A3B-GGUF"
CAN = {"chat_cache": True}
CHATS = "/daemon/v1/lemonade/chats"


class _Caches:
    """Records what the daemon's routes and relay ask of it."""

    def __init__(self, field=None, error=None):
        self.field = field if field is not None else {"slot": 0, "restore": "chat-a.kv"}
        self.error = error
        self.calls = []

    def begin_turn(self, model, session_id, pid=None, temporary=False):
        self.calls.append(("begin", model, session_id, pid))
        if self.error:
            raise self.error
        return "t1", self.field

    def end_turn(self, turn_id, tokens=None, wait=True):
        self.calls.append(("end", turn_id, tokens, wait))

    def usage(self):
        return {"chats": 2, "bytes": 10}

    def clear(self):
        self.calls.append(("clear",))
        return self.usage()

    def forget(self, session_id):
        self.calls.append(("forget", session_id))
        return 1


def _client(caches):
    from fastapi.testclient import TestClient

    from gaia.daemon.app import create_app

    app = create_app(
        token=_DAEMON_TOKEN,
        port=1,
        pid=1,
        started_at=0.0,
        registry=_StubRegistry(base_url="http://sidecar", known=("gaia",)),
        chat_caches=caches,
    )
    return TestClient(app, raise_server_exceptions=False)


def _relay(monkeypatch, caches, body, capabilities=CAN, path="query"):
    upstream = _WindowUpstream(capabilities=capabilities).install(monkeypatch)
    reply = _client(caches).post(f"/v1/gaia/{path}", headers=_auth(), json=body)
    assert reply.status_code == 200
    [sent] = upstream.sent
    return json.loads(sent)


# ── The relay (terminal turns) ────────────────────────────────────────


def test_a_terminal_turn_carries_its_slot_and_saved_chat(monkeypatch):
    caches = _Caches()
    body = {"query": "hi", "model": MODEL, "session_id": "chat-1"}
    assert _relay(monkeypatch, caches, body) == {**body, "chat_cache": caches.field}
    assert caches.calls == [
        ("begin", MODEL, "chat-1", None),
        ("end", "t1", None, False),
    ]


@pytest.mark.parametrize(
    "extra", [{"memory": "private", "session_id": "chat-1"}, {}, {"session_id": 7}]
)
def test_a_private_or_unnamed_chat_is_begun_without_a_name(monkeypatch, extra):
    caches = _Caches()
    _relay(monkeypatch, caches, {"query": "hi", "model": MODEL, **extra})
    assert caches.calls[0] == ("begin", MODEL, None, None)


@pytest.mark.parametrize(
    "body, capabilities, path",
    [
        ({"query": "hi", "model": MODEL}, {}, "query"),
        ({"query": "hi", "model": "fireworks.deepseek-v4p1-flash"}, CAN, "query"),
        ({"query": "hi"}, CAN, "query"),
        ({"query": "hi", "model": MODEL, "chat_cache": None}, CAN, "query"),
        ({"model": MODEL}, CAN, "query/r1/cancel"),
    ],
)
def test_other_requests_are_relayed_unchanged(monkeypatch, body, capabilities, path):
    caches = _Caches()
    assert _relay(monkeypatch, caches, body, capabilities, path) == body
    assert caches.calls == []


def test_a_cache_that_fails_never_stops_the_turn(monkeypatch):
    body = {"query": "hi", "model": MODEL, "session_id": "chat-1"}
    assert _relay(monkeypatch, _Caches(error=OSError("disk")), body) == body


# ── The routes (Agent UI turns) ───────────────────────────────────────


def test_the_routes_need_the_daemon_token():
    client = _client(_Caches())
    assert client.get(CHATS).status_code == 401
    assert client.delete(CHATS).status_code == 401
    assert client.post(f"{CHATS}/turns", json={"model": MODEL}).status_code == 401


@pytest.fixture
def through_client(monkeypatch):
    """The client helpers, calling a daemon app in-process."""
    import requests

    caches = _Caches()
    app = _client(caches)
    inst = mock.Mock(base_url="", token=_DAEMON_TOKEN, api_version="1.6")
    monkeypatch.setattr(daemon_client, "attach", lambda **_k: inst)

    def send(method, url, headers=None, timeout=None, **kwargs):
        assert timeout
        return app.request(method, url, headers=headers, **kwargs)

    monkeypatch.setattr(requests, "request", send)
    return caches, inst


def test_the_client_begins_ends_lists_clears_and_forgets(through_client):
    caches, _ = through_client
    assert daemon_client.begin_chat_turn(MODEL, "a") == ("t1", caches.field)
    daemon_client.end_chat_turn("t1", 900)
    assert daemon_client.saved_chats() == {"chats": 2, "bytes": 10}
    assert daemon_client.clear_saved_chats() == {"chats": 2, "bytes": 10}
    assert daemon_client.forget_saved_chat("chat 1") == 1
    assert caches.calls == [
        ("begin", MODEL, "a", os.getpid()),
        ("end", "t1", 900, True),
        ("clear",),
        ("forget", "chat 1"),
    ]


def test_a_daemon_that_cannot_be_asked_deletes_the_chat_later(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    folder = EmbeddedLemonade().cache_dir
    folder.mkdir(parents=True)
    monkeypatch.setattr(
        daemon_client, "_call_chats", mock.Mock(side_effect=DaemonError("busy"))
    )
    daemon_client.forget_saved_chat("a")
    assert [p.name[:7] for p in folder.iterdir()] == ["forget-"]


def test_an_older_daemon_is_not_asked(through_client):
    caches, inst = through_client
    inst.api_version = "1.5"
    assert daemon_client.begin_chat_turn(MODEL, "a") == (None, None)
    assert caches.calls == []


def test_with_no_daemon_a_deleted_chats_file_is_still_removed(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setattr(daemon_client, "attach", lambda **_k: None)
    owner = EmbeddedLemonadeOwner(factory=lambda: EmbeddedLemonade(home=tmp_path))
    folder = EmbeddedLemonade().cache_dir
    folder.mkdir(parents=True)
    path = for_owner(owner)._path("a", MODEL)
    assert path.parent == folder
    path.write_bytes(b"x")
    assert daemon_client.forget_saved_chat("a") == 1
    assert not path.exists()
    path.write_bytes(b"xyz")
    assert daemon_client.saved_chats() == {"chats": 1, "bytes": 3}
    assert daemon_client.clear_saved_chats() == {"chats": 1, "bytes": 3}
    assert daemon_client.saved_chats() == {"chats": 0, "bytes": 0}


def _cache_command(*argv):
    import argparse

    from gaia import cache_cli

    parser = argparse.ArgumentParser()
    cache_cli.add_subparser(parser.add_subparsers())
    cache_cli.handle(parser.parse_args(["cache", *argv]))


def test_the_cache_command_clears_saved_chats(through_client, capsys):
    caches, _ = through_client
    _cache_command("clear", "--chats")
    assert caches.calls == [("clear",)]
    assert "Saved chats cleared: 2 chats" in capsys.readouterr().out


def test_saved_chats_that_will_not_delete_are_not_called_cleared(
    through_client, capsys
):
    caches, _ = through_client
    caches.clear = mock.Mock(side_effect=OSError("1 saved chats could not be deleted"))
    with pytest.raises(SystemExit):
        _cache_command("clear", "--chats")
    out = capsys.readouterr().out
    assert "could not be deleted" in out and "✓" not in out


# ── Before GAIA's server unloads or stops ─────────────────────────────


def _owner(monkeypatch, order):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    embedded = mock.Mock()
    embedded.status.return_value = mock.Mock(running=True, unresponsive_pid=None)
    embedded.unload_models.side_effect = lambda: order.append("unload") or True
    embedded.stop.side_effect = lambda *_a, **_k: order.append("stop") or True
    owner = EmbeddedLemonadeOwner(factory=lambda: embedded)
    owner.before_unload = lambda _timeout: order.append("save")
    return owner


def test_the_open_chat_is_saved_before_the_models_go(monkeypatch):
    order = []
    assert _owner(monkeypatch, order).unload_models() is True
    assert order == ["save", "unload"]


def test_a_message_that_arrives_during_the_save_keeps_its_model(monkeypatch):
    order = []
    owner = _owner(monkeypatch, order)
    answers = iter([True, False])
    assert owner.unload_models(still_wanted=lambda: next(answers)) is False
    assert order == ["save"]


def test_the_open_chat_is_saved_before_the_server_stops(monkeypatch):
    order = []
    _owner(monkeypatch, order).stop()
    assert order[:2] == ["save", "stop"]


def test_a_busy_cache_does_not_hold_up_the_stop(monkeypatch, tmp_path):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    owner = EmbeddedLemonadeOwner(factory=lambda: EmbeddedLemonade(home=tmp_path))
    caches = for_owner(owner)
    held, release = threading.Event(), threading.Event()

    def hold():
        with caches._lock:
            held.set()
            release.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    owner.before_unload(0.05)  # returns rather than waiting for the lock
    release.set()
    thread.join()


def test_a_server_the_user_runs_is_never_managed(monkeypatch, tmp_path):
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:9/api/v1")
    owner = EmbeddedLemonadeOwner(factory=lambda: EmbeddedLemonade(home=tmp_path))
    assert owner.health() is None
    assert for_owner(owner).begin_turn(MODEL, "a") == (None, None)


# ── The Agent UI ──────────────────────────────────────────────────────


@pytest.fixture
def ui(monkeypatch):
    import gaia.ui._chat_helpers as helpers

    monkeypatch.setattr(helpers, "_turn_program", lambda _a: "gaiacpp")
    monkeypatch.setattr(helpers, "_ui_cloud_provider", lambda _m: None)
    return helpers


def _proxy(capabilities=CAN):
    return mock.Mock(capabilities=lambda: capabilities)


@pytest.mark.parametrize(
    "memory, named", [("on", "chat-1"), ("off", "chat-1"), ("private", None)]
)
def test_the_agent_ui_names_the_chat_unless_it_is_private(
    monkeypatch, ui, memory, named
):
    begun = mock.Mock(return_value=("t1", {"slot": 0}))
    monkeypatch.setattr(daemon_client, "begin_chat_turn", begun)
    got = ui._begin_chat_cache(_proxy(), "gaia", MODEL, "chat-1", memory)
    assert got == ("t1", {"slot": 0})
    begun.assert_called_once_with(MODEL, named)


def test_the_agent_ui_asks_only_for_gaiacpp_local_models_that_take_it(monkeypatch, ui):
    begun = mock.Mock()
    monkeypatch.setattr(daemon_client, "begin_chat_turn", begun)
    nothing = (None, None)
    assert ui._begin_chat_cache(_proxy({}), "gaia", MODEL, "c", "on") == nothing
    assert ui._begin_chat_cache(_proxy(), "gaia", None, "c", "on") == nothing
    monkeypatch.setattr(ui, "_ui_cloud_provider", lambda _m: "fireworks")
    assert ui._begin_chat_cache(_proxy(), "gaia", MODEL, "c", "on") == nothing
    monkeypatch.setattr(ui, "_ui_cloud_provider", lambda _m: None)
    monkeypatch.setattr(ui, "_turn_program", lambda _a: "gaiapy")
    assert ui._begin_chat_cache(_proxy(), "gaia", MODEL, "c", "on") == nothing
    begun.assert_not_called()


def test_an_unreachable_daemon_never_stops_an_agent_ui_turn(monkeypatch, ui, caplog):
    failing = mock.Mock(side_effect=DaemonError("gone"))
    monkeypatch.setattr(daemon_client, "begin_chat_turn", failing)
    monkeypatch.setattr(daemon_client, "end_chat_turn", failing)
    got = ui._begin_chat_cache(_proxy(), "gaia", MODEL, "c", "on")
    assert got == (None, None)
    ui._end_chat_cache("t1", 900)
    assert "without its saved chat" in caplog.text
    assert "will not be saved" in caplog.text


def test_the_token_count_in_the_agents_last_event_is_kept():
    from gaia.daemon.chat_caches import reported_chat_tokens
    from gaia.ui.sidecar.relay import _dispatch_one
    from gaia.ui.sse_handler import SSEOutputHandler

    handler = SSEOutputHandler()
    event = {"type": "final", "answer": "hi", "chat_cache": {"tokens": 900}}
    assert _dispatch_one(handler, event) is True
    assert handler.relay_chat_tokens == 900
    for odd in ({}, {"chat_cache": 5}, {"chat_cache": {"tokens": "9"}}):
        assert reported_chat_tokens(odd) is None


def test_the_relay_reads_the_token_count():
    from gaia.daemon.relay import _SSEWatcher

    final = {"type": "final", "answer": "hi", "chat_cache": {"tokens": 900}}
    watcher = _SSEWatcher()
    watcher.feed(f"data: {json.dumps(final)}\n\n".encode())
    assert watcher.terminal_seen and watcher.chat_tokens == 900


@pytest.fixture
def app_chat(monkeypatch):
    """The Agent UI's API, one chat with two messages, and what it forgot."""
    from fastapi.testclient import TestClient

    import gaia.ui.saved_chat as saved_chat
    from gaia.ui.server import create_app

    forgotten = []
    monkeypatch.setattr(saved_chat, "forget_saved_chat", forgotten.append)
    app = create_app(db_path=":memory:")
    client = TestClient(app, headers={"X-Gaia-UI": "1"})
    chat = client.post("/api/sessions", json={"title": "t"}).json()["id"]
    ids = [app.state.db.add_message(chat, role, "x") for role in ("user", "assistant")]
    return client, chat, ids, forgotten


def test_making_a_chat_private_deletes_what_was_saved_of_it(app_chat):
    client, chat, _, forgotten = app_chat
    assert client.patch(f"/api/sessions/{chat}/private").status_code == 200
    assert forgotten == [chat]
    client.patch(f"/api/sessions/{chat}/private")  # public again: nothing to delete
    assert forgotten == [chat]


@pytest.mark.parametrize("below", ["", "/and-below"])
def test_deleting_messages_deletes_the_saved_text_too(app_chat, below):
    client, chat, ids, forgotten = app_chat
    reply = client.delete(f"/api/sessions/{chat}/messages/{ids[0]}{below}")
    assert reply.status_code == 200
    assert forgotten == [chat]


def test_a_chat_is_deleted_even_when_its_saved_text_is_in_use(app_chat, monkeypatch):
    import gaia.ui.saved_chat as saved_chat

    client, chat, _, _ = app_chat
    monkeypatch.setattr(
        saved_chat, "forget_saved_chat", mock.Mock(side_effect=OSError("in use"))
    )
    assert client.delete(f"/api/sessions/{chat}").status_code == 200
    assert client.get(f"/api/sessions/{chat}").status_code == 404


def test_settings_reads_saves_and_clears(app_chat, through_client, monkeypatch):
    caches, _ = through_client
    client = app_chat[0]
    url = "/api/settings/saved-chats"
    assert client.get(url).json() == {
        "enabled": True,
        "max_gb": 10,
        "chats": 2,
        "bytes": 10,
    }
    saved = client.put(url, json={"enabled": False, "max_gb": 25}).json()
    assert (saved["enabled"], saved["max_gb"]) == (False, 25)
    assert client.get(url).json() == saved
    assert client.put(url, json={"enabled": True, "max_gb": 0}).status_code == 422
    assert client.delete(url).status_code == 200
    assert caches.calls == [("clear",)]
    caches.clear = mock.Mock(side_effect=OSError("1 file is in use"))
    refused = client.delete(url)
    assert refused.status_code == 500 and "in use" in refused.json()["detail"]


@pytest.mark.parametrize("change", ["private", "message", "chat"])
@pytest.mark.parametrize("when", ["model loading", "turn beginning"])
def test_a_change_while_a_turn_starts_keeps_the_chat_off_the_disk(
    app_chat, ui, monkeypatch, change, when
):
    from gaia.ui import saved_chat

    client, chat, ids, _ = app_chat
    savable = saved_chat.Savable(client.app.state.db, chat)

    def user_acts():
        reply = {
            "private": lambda: client.patch(f"/api/sessions/{chat}/private"),
            "message": lambda: client.delete(f"/api/sessions/{chat}/messages/{ids[0]}"),
            "chat": lambda: client.delete(f"/api/sessions/{chat}"),
        }[change]()
        assert reply.status_code == 200

    named, forgotten = [], []

    def begin(_model, session_id):
        named.append(session_id)
        if when == "turn beginning":
            user_acts()
        return "t1", {"slot": 0}

    monkeypatch.setattr(daemon_client, "begin_chat_turn", begin)
    monkeypatch.setattr(daemon_client, "forget_saved_chat", forgotten.append)
    if when == "model loading":
        user_acts()
    got = ui._begin_chat_cache(_proxy(), "gaia", MODEL, chat, "on", savable)
    assert got == ("t1", {"slot": 0})
    if when == "model loading":
        assert (named, forgotten) == ([None], [])
    else:
        assert (named, forgotten) == ([chat], [chat])


def test_a_chat_nobody_touched_stays_savable(app_chat, ui, monkeypatch):
    from gaia.ui import saved_chat

    client, chat, _, _ = app_chat
    begun = mock.Mock(return_value=("t1", None))
    monkeypatch.setattr(daemon_client, "begin_chat_turn", begun)
    monkeypatch.setattr(daemon_client, "forget_saved_chat", mock.Mock())
    savable = saved_chat.Savable(client.app.state.db, chat)
    ui._begin_chat_cache(_proxy(), "gaia", MODEL, chat, "on", savable)
    begun.assert_called_once_with(MODEL, chat)
    daemon_client.forget_saved_chat.assert_not_called()


def test_a_copy_in_use_does_not_stop_the_turn(app_chat, ui, monkeypatch, caplog):
    client, _, _, _ = app_chat
    monkeypatch.setattr(daemon_client, "begin_chat_turn", lambda *_a: ("t1", None))
    monkeypatch.setattr(
        daemon_client, "forget_saved_chat", mock.Mock(side_effect=OSError("in use"))
    )
    answers = iter([True, False])
    got = ui._begin_chat_cache(
        _proxy(), "gaia", MODEL, "c", "on", lambda: next(answers)
    )
    assert got == ("t1", None) and "not deleted yet" in caplog.text
