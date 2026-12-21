# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The thinking level chosen in Settings reaches gaiacpp with each turn.

gaiacpp reads no GAIA config, so the Agent UI sends the saved level in the
turn's request. A gaiacpp too old to take it stops the turn and says so: a
level the user chose is never dropped without a word.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest

import gaia.llm.lemonade_client as lemonade_client
import gaia.ui._chat_helpers as helpers
from gaia.config import GaiaConfig
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME, find_model_requirement
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sse_handler import SSEOutputHandler

GRADED = "Graded-Test-GGUF"


class _Lemonade:
    def __init__(self, *_a, **_k):
        self.base_url = "http://127.0.0.1:13305/api/v1"

    def list_models(self, show_all=False):
        return {"data": [{"id": DEFAULT_MODEL_NAME, "downloaded": True}]}

    def health_check(self):
        return {"all_models_loaded": []}

    def get_system_info(self, timeout=None):
        return {
            "Physical Memory": "64 GB",
            "devices": {"amd_igpu": {"available": True, "vram_gb": 32}},
            "model_storage": {"free_bytes": 500e9},
        }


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
def graded_model(monkeypatch):
    real = find_model_requirement
    graded = dataclasses.replace(
        real(DEFAULT_MODEL_NAME), model_id=GRADED, thinking_levels=("low", "xhigh")
    )
    monkeypatch.setattr(
        lemonade_client,
        "find_model_requirement",
        lambda m: graded if lemonade_client._model_ids_match(m, GRADED) else real(m),
    )
    monkeypatch.setattr(lemonade_client, "LemonadeClient", _Lemonade)


def _turn(monkeypatch, proxy, **config):
    GaiaConfig.config_path().write_text(
        json.dumps({"default_model": GRADED, "last_model": GRADED, **config}),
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
        GRADED,
        "gaia",
    )
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return proxy.bodies, [e for e in events if e["type"] == "agent_error"]


CAN = {"vision_model": True, "reasoning_effort": True}


def test_the_saved_level_is_sent_to_gaiacpp(monkeypatch):
    [body], errors = _turn(
        monkeypatch,
        _Proxy(CAN),
        flagship_agent="gaiacpp",
        thinking_levels={GRADED: "xhigh"},
    )
    assert body["model"] == GRADED and body["reasoning_effort"] == "xhigh"
    assert not errors


def test_with_no_saved_level_nothing_is_sent(monkeypatch):
    [body], errors = _turn(monkeypatch, _Proxy(CAN), flagship_agent="gaiacpp")
    assert "reasoning_effort" not in body and not errors


def test_the_python_agent_is_sent_nothing_because_its_client_reads_the_setting(
    monkeypatch,
):
    [body], errors = _turn(monkeypatch, _Proxy(CAN), thinking_levels={GRADED: "low"})
    assert "reasoning_effort" not in body and not errors


def test_a_gaiacpp_too_old_for_a_level_stops_the_turn_and_says_why(monkeypatch):
    bodies, [error] = _turn(
        monkeypatch,
        _Proxy({"vision_model": True}),
        flagship_agent="gaiacpp",
        thinking_levels={GRADED: "low"},
    )
    assert bodies == []
    assert "low thinking level" in error["content"]
    assert "Choose Automatic under Settings" in error["content"]


def test_a_saved_level_the_model_dropped_stops_the_turn_and_says_why(monkeypatch):
    bodies, [error] = _turn(
        monkeypatch,
        _Proxy(CAN),
        flagship_agent="gaiacpp",
        thinking_levels={GRADED: "medium"},
    )
    assert bodies == []
    assert "Reset it, or choose another level" in error["content"]
