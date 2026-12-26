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


def _dispatch(monkeypatch, version, turns, session_id="s1", *, errors=None):
    proxy = _Proxy()

    class _Handle:
        api_version = version

        def proxy(self):
            return proxy

    monkeypatch.setattr(daemon_client, "acquire_handle", lambda _id: _Handle())
    handler = SSEOutputHandler()
    if errors is not None:
        monkeypatch.setattr(handler, "_emit", errors.append)
    chat_helpers._dispatch_sidecar_query(
        handler,
        ChatRequest(session_id=session_id or "", message="next", agent_type="gaia"),
        [(t[0]["content"], t[-1]["content"]) for t in turns],
        "Qwen3.6-35B-A3B-GGUF",
        "gaia",
        session_id=session_id,
        turns=turns,
    )
    if errors is not None:
        assert proxy.bodies == []
        return None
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


def _save_resize_summary(turns, boundary):
    hc.SummaryStore("session:s1").add(
        hc.SummaryRecord(
            boundary=boundary,
            chain=hc.chain_keys(turns)[boundary - 1],
            requests=["Question 0"],
            notes="- saved notes",
            text="- saved notes",
            tokens_before=8000,
        )
    )


def test_native_relay_replays_only_a_matching_saved_prefix(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    monkeypatch.setattr(_Proxy, "capabilities", lambda self: {"turns_complete": True})
    turns = _turns(5, 20)
    _save_resize_summary(turns, 3)
    body = _dispatch(monkeypatch, "2.27", turns)
    assert body["turns_complete"] is True
    assert body["turns"] == hc.with_summary(turns[3:], "- saved notes")
    assert turns == _turns(5, 20)
    assert _dispatch(monkeypatch, "2.27", turns, session_id="other")["turns"] == turns
    assert _dispatch(monkeypatch, "2.27", turns[:3])["turns"] == turns[:3]
    turns[4][0]["content"] = "Changed recent question"
    assert _dispatch(monkeypatch, "2.27", turns)["turns"] == hc.with_summary(
        turns[3:], "- saved notes"
    )
    turns[1][1]["content"] = "Changed earlier answer"
    assert _dispatch(monkeypatch, "2.27", turns)["turns"] == turns


def test_saved_prefix_is_pinned_in_fitted_relays_until_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    turns = _turns(5, 20)
    _save_resize_summary(turns, 3)
    expected = hc.with_summary(turns[3:], "- saved notes")
    fitted = _dispatch(monkeypatch, "2.27", turns)
    assert "turns_complete" not in fitted
    assert fitted["turns"] == expected
    paired = _dispatch(monkeypatch, "2.24", turns)
    assert "turns" not in paired
    assert paired["context"] == [m for t in expected for m in t]
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "off")
    assert _dispatch(monkeypatch, "2.34", turns)["turns"] == turns
    assert hc.saved_resize_summary("session:s1", turns) is None


def test_damaged_resize_summary_is_reported_before_sending_a_query(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    turns = _turns(5, 20)
    _save_resize_summary(turns, 3)
    path = hc.SummaryStore("session:s1").path
    path.write_text("truncated", encoding="utf-8")
    events = []
    _dispatch(monkeypatch, "2.34", turns, errors=events)
    [error] = [event for event in events if event["type"] == "agent_error"]
    assert "damaged" in error["content"]
    assert not path.exists()
    assert _dispatch(monkeypatch, "2.34", turns)["turns"] == turns


def test_multipart_relay_preserves_the_native_summary_delimiter(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    turns = _turns(5, 20)
    parts = [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        {"type": "text", "text": "Which locker?"},
    ]
    turns[3][0]["content"] = parts
    _save_resize_summary(turns, 3)
    body = _dispatch(monkeypatch, "2.34", turns)
    content = body["turns"][0][0]["content"]
    assert content[0]["text"] == hc.render_block("- saved notes")
    assert content[1:] == parts
    assert hc.strip_summary(body["turns"][0]) == turns[3]
