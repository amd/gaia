# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A voice turn's ``reply_style`` reaches the relayed flagship (2.36)."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

import gaia.ui._chat_helpers as helpers
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sidecar.profiles import (
    GAIA_PROFILE,
    VOICE_NEEDS_FULL_FEATURED_MESSAGE,
    VOICE_NEEDS_NEWER_AGENT_MESSAGE,
    VOICE_UNAVAILABLE,
    reply_style_supported,
)
from gaia.ui.sse_handler import SSEOutputHandler


class _Proxy:
    agent_id = "gaia"

    def __init__(self):
        self.bodies: list = []

    def init(self):
        return 200, {}

    def query_stream(self, body, read_timeout, on_response):
        self.bodies.append(body)
        yield {"type": "final", "answer": "<spoken>Done.</spoken> Detail."}

    def cancel_query(self, _rid):
        pass

    def set_bypass(self, _session_id, _on):
        pass


def _dispatch(monkeypatch, version, reply_style, program="gaiapy"):
    proxy = _Proxy()
    handle = SimpleNamespace(api_version=version, program=program, proxy=lambda: proxy)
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


@pytest.mark.parametrize(
    "version, expected", [("2.36", True), ("3.0", True), ("2.35", False), (None, False)]
)
def test_only_a_flagship_at_2_36_takes_reply_style(version, expected):
    assert reply_style_supported(GAIA_PROFILE, version) is expected
    other = dataclasses.replace(
        GAIA_PROFILE, agent_id="other", min_reply_style_api_version=None
    )
    assert reply_style_supported(other, "9.9") is False


def test_a_voice_turn_sends_reply_style(monkeypatch):
    bodies, events = _dispatch(monkeypatch, "2.36", "voice")
    [body] = bodies
    assert body["reply_style"] == "voice"
    assert not [e for e in events if e["type"] == "agent_error"]


def test_a_text_turn_sends_nothing(monkeypatch):
    bodies, _ = _dispatch(monkeypatch, "2.36", "text")
    assert "reply_style" not in bodies[0]


def test_a_voice_turn_stops_before_an_old_flagship(monkeypatch):
    bodies, events = _dispatch(monkeypatch, "2.35", "voice")
    assert bodies == []
    [error] = [e for e in events if e["type"] == "agent_error"]
    assert error["content"] == VOICE_NEEDS_NEWER_AGENT_MESSAGE
    assert error["failure"] == VOICE_UNAVAILABLE


def test_a_voice_turn_on_fast_and_light_names_full_featured(monkeypatch):
    # Updating never helps here, so the refusal must not say to update.
    bodies, events = _dispatch(monkeypatch, "2.27", "voice", program="gaiacpp")
    assert bodies == []
    [error] = [e for e in events if e["type"] == "agent_error"]
    assert error["content"] == VOICE_NEEDS_FULL_FEATURED_MESSAGE
    assert "Settings › Models › Agent" in error["content"]
    assert "Update" not in error["content"]
    assert error["failure"] == VOICE_UNAVAILABLE


def test_chat_request_refuses_unknown_style():
    with pytest.raises(ValueError):
        ChatRequest(session_id="s", message="x", reply_style="sung")


def test_an_in_process_agent_gets_the_style_each_turn():
    from types import SimpleNamespace

    agent = SimpleNamespace()
    helpers._apply_reply_style(
        agent, ChatRequest(session_id="s", message="x", reply_style="voice")
    )
    assert agent.reply_style == "voice"
    helpers._apply_reply_style(agent, ChatRequest(session_id="s", message="x"))
    assert agent.reply_style == "text"
