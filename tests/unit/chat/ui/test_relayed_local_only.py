# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Local only holds for a relayed agent, whichever harness runs it.

A relayed agent calls its model itself, so GAIA's guarded model client never
saw the request: Fast and light answered from a cloud model with Local only on.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import gaia.ui._chat_helpers as helpers
from gaia.llm.lemonade_client import LemonadeClient
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sse_handler import SSEOutputHandler

CLOUD = "fireworks.deepseek-v4p1-flash"
LOCAL = "Gemma-4-E4B-it-GGUF"
LISTED_LOCAL = "Bonsai-4B-gguf"
CATALOG = {
    "data": [
        {"id": CLOUD, "recipe": "cloud"},
        {"id": LISTED_LOCAL, "recipe": "llamacpp"},
    ]
}


class _Proxy:
    agent_id = "gaia"

    def __init__(self):
        self.bodies: list = []

    def capabilities(self):
        return {}

    def init(self):
        return 200, {}

    def query_stream(self, body, read_timeout, on_response):
        self.bodies.append(body)
        yield {"type": "final", "answer": "ok"}

    def cancel_query(self, _rid):
        pass


@pytest.fixture
def policy(tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    monkeypatch.setenv("GAIA_POLICY_FILE", str(path))

    def write(value):
        path.write_text(json.dumps({"network_policy": value}), encoding="utf-8")

    return write


@pytest.fixture
def catalog_reads(monkeypatch):
    reads = []

    def list_models(self, show_all=False):
        reads.append(show_all)
        return CATALOG

    monkeypatch.setattr(LemonadeClient, "list_models", list_models)
    return reads


def _send(monkeypatch, model_id):
    proxy = _Proxy()
    started = []

    def acquire(agent_id):
        started.append(agent_id)
        return SimpleNamespace(api_version="9.9", proxy=lambda: proxy)

    monkeypatch.setattr(daemon_client, "acquire_handle", acquire)
    monkeypatch.setattr(helpers, "_replay_cloud_key_for_relay", lambda *_a: True)
    handler = SSEOutputHandler()
    helpers._dispatch_sidecar_query(
        handler,
        ChatRequest(session_id="s", message="plan my weekend", agent_type="gaia"),
        [],
        model_id,
        "gaia",
    )
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    errors = [e for e in events if e and e.get("type") == "agent_error"]
    return proxy.bodies, started, errors


def test_local_only_stops_a_cloud_model_before_the_agent_is_asked(
    monkeypatch, policy, catalog_reads
):
    policy("local_ai_only")

    bodies, started, errors = _send(monkeypatch, CLOUD)

    assert bodies == [] and started == []
    assert errors == [
        {
            "type": "agent_error",
            "content": (
                f"Local only is on, so '{CLOUD}' was blocked: it is a cloud model. "
                "Pick a local model. To allow cloud models again, turn off Local "
                "only under Settings > Safety and privacy."
            ),
            "fatal": True,
            "failure": helpers.MODEL_UNAVAILABLE,
        }
    ]


def test_local_only_relays_a_local_model_the_catalog_lists(
    monkeypatch, policy, catalog_reads
):
    policy("local_ai_only")

    bodies, _started, errors = _send(monkeypatch, LISTED_LOCAL)

    assert len(bodies) == 1 and errors == []
    assert catalog_reads == [True]


def test_local_only_relays_a_model_gaia_declares_without_asking_the_server(
    monkeypatch, policy, catalog_reads
):
    policy("local_ai_only")

    bodies, _started, errors = _send(monkeypatch, LOCAL)

    assert len(bodies) == 1 and errors == []
    assert catalog_reads == []


def test_cloud_allowed_relays_a_cloud_model_without_reading_the_catalog(
    monkeypatch, policy, catalog_reads
):
    policy("cloud_allowed")

    bodies, _started, errors = _send(monkeypatch, CLOUD)

    assert len(bodies) == 1 and errors == []
    assert catalog_reads == []
