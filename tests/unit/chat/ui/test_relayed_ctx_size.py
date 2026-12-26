# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The context window this PC gives a model reaches gaiacpp with each turn.

gaiacpp loads its own model. Left to its launch window, a reload after an idle
unload or a crash shrinks the window the app sized, and ignores the size chosen
in Settings. The Agent UI sends the window in the turn's request instead.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import gaia.llm.lemonade_client as lemonade_client
import gaia.ui._chat_helpers as helpers
from gaia.config import GaiaConfig
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME, LemonadeClientError
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sse_handler import SSEOutputHandler

WINDOW = 131072
CAN = {"vision_model": True, "ctx_size": True}


class _Lemonade:
    def __init__(self, *_a, **_k):
        self.base_url = "http://127.0.0.1:13305/api/v1"

    def list_models(self, show_all=False):
        return {"data": [{"id": DEFAULT_MODEL_NAME, "downloaded": True}]}

    def health_check(self):
        return {"all_models_loaded": []}


class _Proxy:
    agent_id = "gaia"

    def __init__(self, capabilities):
        self.bodies: list = []
        self._capabilities = capabilities

    def init(self):
        return 200, {}

    def capabilities(self):
        return self._capabilities

    def query_stream(self, body, read_timeout, on_response):
        self.bodies.append(body)
        yield {"type": "final", "answer": "ok"}

    def cancel_query(self, _rid):
        pass

    def set_bypass(self, _session_id, _on):
        pass


@pytest.fixture(autouse=True)
def sized(monkeypatch):
    asked: list = []

    def resolve(model=None, *_a, **_k):
        asked.append(model)
        return WINDOW

    monkeypatch.setattr(lemonade_client, "LemonadeClient", _Lemonade)
    monkeypatch.setattr(lemonade_client, "resolve_ctx_size", resolve)
    return asked


def _turn(monkeypatch, proxy, model=DEFAULT_MODEL_NAME, **config):
    GaiaConfig.config_path().write_text(
        json.dumps({"default_model": model, "last_model": model, **config}),
        encoding="utf-8",
    )
    handle = SimpleNamespace(api_version="2.27", proxy=lambda: proxy)
    monkeypatch.setattr(daemon_client, "acquire_handle", lambda _id: handle)
    monkeypatch.setattr(helpers, "_replay_cloud_key_for_relay", lambda *_a: True)
    handler = SSEOutputHandler()
    helpers._dispatch_sidecar_query(
        handler,
        ChatRequest(session_id="s", message="hi", agent_type="gaia"),
        [],
        model,
        "gaia",
    )
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return proxy.bodies, [e for e in events if e["type"] == "agent_error"]


def test_the_window_sized_for_this_pc_is_sent_to_gaiacpp(monkeypatch, sized):
    [body], errors = _turn(monkeypatch, _Proxy(CAN), flagship_agent="gaiacpp")
    assert body["ctx_size"] == WINDOW and not errors
    assert DEFAULT_MODEL_NAME in sized


def test_default_agent_gets_the_native_context_window(monkeypatch, sized):
    [body], errors = _turn(monkeypatch, _Proxy(CAN))
    assert body["ctx_size"] == WINDOW and not errors
    assert DEFAULT_MODEL_NAME in sized


def test_a_gaiacpp_that_takes_no_window_is_sent_none(monkeypatch):
    [body], errors = _turn(
        monkeypatch, _Proxy({"vision_model": True}), flagship_agent="gaiacpp"
    )
    assert "ctx_size" not in body and not errors


def test_a_cloud_model_has_no_local_window_to_send(monkeypatch):
    monkeypatch.setattr(helpers, "_ui_cloud_provider", lambda _m: "fireworks")
    assert (
        helpers._relayed_ctx_size(_Proxy(CAN), "gaia", "fireworks.some-model") is None
    )


def test_a_window_that_cannot_be_worked_out_stops_the_turn_and_says_why(monkeypatch):
    calls: list = []

    def refuse(*_a, **_k):
        # The first ask sizes the chat's earlier messages; this one is the turn's window.
        calls.append(1)
        if len(calls) == 1:
            return WINDOW
        raise LemonadeClientError("the model server did not report its memory")

    monkeypatch.setattr(lemonade_client, "resolve_ctx_size", refuse)
    bodies, [error] = _turn(monkeypatch, _Proxy(CAN), flagship_agent="gaiacpp")
    assert bodies == []
    assert "Could not work out the context window" in error["content"]
    assert "did not report its memory" in error["content"]
