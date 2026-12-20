# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""With chat compaction on, the Agent UI relays the whole chat (contract 2.34)."""

from __future__ import annotations

import pytest

import gaia.ui._chat_helpers as chat_helpers
from gaia.agents.base import history_compaction as hc
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sidecar.profiles import GAIA_PROFILE, complete_turns_supported
from gaia.ui.sse_handler import SSEOutputHandler


def _turns(n, size=3000):
    return [
        [
            {"role": "user", "content": f"Question {i}"},
            {"role": "assistant", "content": f"Answer {i}. " + "detail " * size},
        ]
        for i in range(n)
    ]


class _Proxy:
    agent_id = "gaia"

    def __init__(self):
        self.bodies = []

    def capabilities(self):
        return {}

    def init(self):
        return 200, {}

    def list_grants(self, session_id):
        return {"grants": []}

    def __getattr__(self, name):
        # Session calls the relay makes around the query (bypass, internet, …).
        return lambda *args, **kwargs: {}

    def query_stream(self, body, read_timeout, on_response):
        self.bodies.append(body)
        yield {"type": "final", "answer": "ok"}


def _dispatch(monkeypatch, version, turns, session_id="s1"):
    proxy = _Proxy()

    class _Handle:
        api_version = version

        def proxy(self):
            return proxy

    monkeypatch.setattr(daemon_client, "acquire_handle", lambda _id: _Handle())
    chat_helpers._dispatch_sidecar_query(
        SSEOutputHandler(),
        ChatRequest(session_id=session_id or "", message="next", agent_type="gaia"),
        [],
        "Qwen3.6-35B-A3B-GGUF",
        "gaia",
        session_id=session_id,
        turns=turns,
    )
    [body] = proxy.bodies
    return body


@pytest.mark.parametrize(
    "version, expected", [("2.34", True), ("3.0", True), ("2.33", False), (None, False)]
)
def test_only_a_flagship_at_2_34_takes_turns_complete(version, expected):
    assert complete_turns_supported(GAIA_PROFILE, version) is expected


def test_with_compaction_on_every_turn_is_sent_and_flagged(monkeypatch):
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    turns = _turns(40)
    body = _dispatch(monkeypatch, "2.34", turns)
    assert body["turns_complete"] is True
    assert body["turns"] == turns, "no turn left out: the sidecar summarizes"


def test_with_compaction_off_the_window_is_fitted_as_before(monkeypatch):
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "off")
    turns = _turns(40)
    body = _dispatch(monkeypatch, "2.34", turns)
    assert "turns_complete" not in body
    assert len(body["turns"]) < len(turns)


@pytest.fixture
def config_file(monkeypatch, tmp_path):
    from gaia import config as config_mod
    from gaia.config import GaiaConfig

    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv(hc.COMPACTION_ENV_VAR, raising=False)
    return GaiaConfig


@pytest.mark.parametrize("mode", [None, "light"])
def test_by_default_every_turn_is_sent_and_flagged(monkeypatch, config_file, mode):
    if mode:
        config_file.save_key("harness_mode", mode)
    turns = _turns(40)
    body = _dispatch(monkeypatch, "2.34", turns)
    assert body["turns_complete"] is True
    assert body["turns"] == turns


def test_settings_off_fits_the_window_as_before(monkeypatch, config_file):
    config_file.save_key("history_compaction", False)
    turns = _turns(40)
    body = _dispatch(monkeypatch, "2.34", turns)
    assert "turns_complete" not in body
    assert len(body["turns"]) < len(turns)


def test_an_older_flagship_never_gets_the_flag(monkeypatch):
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    turns = _turns(40)
    body = _dispatch(monkeypatch, "2.33", turns)
    assert "turns_complete" not in body
    assert len(body["turns"]) < len(turns)


def test_a_gaiacpp_that_says_it_summarizes_gets_the_whole_chat(monkeypatch):
    # gaiacpp stays at contract 2.27 and says so with a capability instead.
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    monkeypatch.setattr(
        _Proxy, "capabilities", lambda self: {"turns_complete": True}, raising=False
    )
    turns = _turns(40)
    body = _dispatch(monkeypatch, "2.27", turns)
    assert body["turns_complete"] is True
    assert body["turns"] == turns


def test_a_gaiacpp_without_the_capability_gets_a_fitted_chat(monkeypatch):
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    turns = _turns(40)
    body = _dispatch(monkeypatch, "2.27", turns)
    assert "turns_complete" not in body
    assert len(body["turns"]) < len(turns)
