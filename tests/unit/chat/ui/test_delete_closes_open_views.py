# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Deleting a chat tells every window, so one that has it open leaves it (#10931).

A chat deleted from another window, the TUI, the API or retention used to stay
on screen in the Agent UI, headed "New chat" over its old messages. The delete
now emits a ``session_deleted`` event on the session event stream; the list
poll is only the fallback for a window whose stream was down.
"""

import asyncio

from fastapi.testclient import TestClient

from gaia.ui.routers import sessions as sessions_router
from gaia.ui.server import create_app


def _next_event(client, events):
    return client.portal.call(asyncio.wait_for, events.get(), 5)


def test_delete_emits_session_deleted_to_every_listener():
    with TestClient(create_app(db_path=":memory:")) as client:
        sid = client.post("/api/sessions", json={"title": "t"}).json()["id"]
        events = client.portal.call(sessions_router._system_emitter.subscribe)

        r = client.delete(f"/api/sessions/{sid}")

        assert r.status_code == 200, r.text
        event = _next_event(client, events)
        assert event == {"type": "session_deleted", "session_id": sid}
        # Not PC-only: a phone with the chat open has to leave it too.
        assert "pc_only" not in event
        client.portal.call(sessions_router._system_emitter.unsubscribe, events)


def test_a_missing_chat_emits_nothing():
    with TestClient(create_app(db_path=":memory:")) as client:
        events = client.portal.call(sessions_router._system_emitter.subscribe)

        r = client.delete("/api/sessions/no-such-chat")

        assert r.status_code == 404
        assert events.empty()
        client.portal.call(sessions_router._system_emitter.unsubscribe, events)
