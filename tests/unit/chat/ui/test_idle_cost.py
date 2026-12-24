# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An idle app stays idle: status polls and chat turns never reload the CA bundle.

Counts the loads instead of timing them, so a busy runner can't fail it.
"""

import ssl
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from gaia import tls
from gaia.llm.lemonade_client import LemonadeClient
from gaia.ui import _chat_helpers as helpers
from gaia.ui import turn_insights
from gaia.ui.server import create_app
from tests.fixtures.fake_lemonade import ANSWER, FakeLemonade

MODEL = "Gemma-4-E4B-it-GGUF"
POLLS = 5


@pytest.fixture
def ca_loads(monkeypatch):
    """Every load of a CA bundle into any TLS context, from any library."""
    # aiohttp loads the CAs once, on import, and some openai versions import it.
    import aiohttp  # noqa: F401
    import openai  # noqa: F401

    tls._client_ssl_context.cache_clear()
    loads = []
    for name in ("load_verify_locations", "load_default_certs"):
        real = getattr(ssl.SSLContext, name)

        def counted(self, *args, _name=name, _real=real, **kwargs):
            loads.append(_name)
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(ssl.SSLContext, name, counted)
    yield loads
    tls._client_ssl_context.cache_clear()


@pytest.mark.allow_network
def test_status_polls_and_a_chat_turn_load_the_ca_bundle_once(ca_loads, monkeypatch):
    class Agent:
        console = None
        model_id = MODEL
        device = "gpu"
        system_prompt = "test"
        indexed_files = set()
        conversation_history = []

        def process_query(self, query):
            chunks = LemonadeClient(model=MODEL, verbose=False).chat_completions(
                model=MODEL,
                messages=[{"role": "user", "content": query}],
                stream=True,
            )
            text = "".join(
                c["choices"][0]["delta"].get("content") or ""
                for c in chunks
                if c.get("choices")
            )
            return {"result": text}

    registry = MagicMock()
    registry.get.return_value = True
    registry.resolve_model.return_value = None
    registry.create_agent.side_effect = lambda *a, **k: Agent()
    monkeypatch.setattr(helpers, "_agent_registry", registry)
    monkeypatch.setattr(helpers, "_get_cached_agent", lambda *a: None)
    monkeypatch.setattr(helpers, "_store_agent", lambda *a: None)
    monkeypatch.setattr(helpers, "_maybe_update_session_title", AsyncMock())
    monkeypatch.setattr("gaia.ui.routers.chat._notify_loop", lambda *a: None)

    with FakeLemonade(downloaded=(MODEL,)) as server:
        monkeypatch.setenv("LEMONADE_BASE_URL", server.base_url)
        app = create_app(db_path=":memory:")
        client = TestClient(app)
        for _ in range(POLLS):
            status = client.get("/api/system/status").json()
            assert status["lemonade_running"] is True, status
        assert len(ca_loads) <= 1, ca_loads

        session = app.state.db.create_session(agent_type="idle-test")["id"]
        reply = client.post(
            "/api/chat/send",
            json={"session_id": session, "message": "hello", "stream": True},
        )
        assert reply.status_code == 200, reply.text
        assert ANSWER in reply.text
        turn_insights.ModelTokenCounter(server.base_url, {}).close()
        asked = [r.path for r in server.requests]
        assert sum("/health" in p for p in asked) >= POLLS, asked
        assert any("chat/completions" in p for p in asked), asked
        app.state.db.close()
    assert len(ca_loads) <= 1, ca_loads
