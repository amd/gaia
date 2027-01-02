# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A voice turn's ``reply_style`` reaches an agent that offers spoken replies."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import gaia.ui._chat_helpers as helpers
from gaia.daemon.sidecars.errors import SidecarError
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sidecar.profiles import (
    VOICE_NEEDS_NEWER_AGENT_MESSAGE,
    VOICE_UNAVAILABLE,
)
from gaia.ui.sse_handler import SSEOutputHandler


class _Proxy:
    agent_id = "gaia"

    def __init__(self, capabilities):
        self.bodies: list = []
        self._capabilities = capabilities

    def capabilities(self, **_kwargs):
        if isinstance(self._capabilities, Exception):
            raise self._capabilities
        return self._capabilities

    def init(self):
        return 200, {}

    def query_stream(self, body, read_timeout, on_response):
        self.bodies.append(body)
        yield {"type": "final", "answer": "<spoken>Done.</spoken> Detail."}

    def cancel_query(self, _rid):
        pass

    def set_bypass(self, _session_id, _on):
        pass


def _dispatch(monkeypatch, capabilities, reply_style):
    proxy = _Proxy(capabilities)
    handle = SimpleNamespace(
        api_version="2.27", agent_version="0.28.3", proxy=lambda: proxy
    )
    monkeypatch.setattr(daemon_client, "acquire_handle", lambda _id: handle)
    monkeypatch.setattr(helpers, "_replay_cloud_key_for_relay", lambda *_a: True)
    handler = SSEOutputHandler()
    helpers._dispatch_sidecar_query(
        handler,
        ChatRequest(
            session_id="s",
            message="what's on today",
            agent_type="gaia",
            reply_style=reply_style,
        ),
        [],
        None,
        "gaia",
    )
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return proxy.bodies, events


def test_a_voice_turn_sends_reply_style(monkeypatch):
    bodies, events = _dispatch(monkeypatch, {"reply_style": True}, "voice")
    [body] = bodies
    assert body["reply_style"] == "voice"
    assert not [e for e in events if e["type"] == "agent_error"]


def test_a_text_turn_sends_nothing(monkeypatch):
    bodies, _ = _dispatch(monkeypatch, {"reply_style": True}, "text")
    assert "reply_style" not in bodies[0]


@pytest.mark.parametrize("capabilities", [{}, {"reply_style": False}])
def test_a_voice_turn_stops_before_an_agent_without_it(monkeypatch, capabilities):
    bodies, events = _dispatch(monkeypatch, capabilities, "voice")
    assert bodies == []
    [error] = [e for e in events if e["type"] == "agent_error"]
    assert error["content"] == VOICE_NEEDS_NEWER_AGENT_MESSAGE
    assert error["failure"] == VOICE_UNAVAILABLE


def test_a_voice_turn_stops_when_the_agent_cannot_be_asked(monkeypatch):
    bodies, events = _dispatch(monkeypatch, SidecarError("connection reset"), "voice")
    assert bodies == []
    [error] = [e for e in events if e["type"] == "agent_error"]
    assert "connection reset" in error["content"]
    assert "failure" not in error


def test_chat_request_refuses_unknown_style():
    with pytest.raises(ValueError):
        ChatRequest(session_id="s", message="x", reply_style="sung")
