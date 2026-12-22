# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Relayed failed turns save a GF-* report when the sidecar did not, and scrub TUI wording."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from gaia.llm.failure_record import RECORD_ID_RE
from gaia.llm.surface_hints import AGENT_UI_MODEL_SWITCH_HINT, TUI_MODEL_SWITCH_HINT
from gaia.ui import _chat_helpers as helpers
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.run_manager import RunManager
from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE

_GAIACPP_MISSING_MODEL = (
    "There is no model called `nonexistent-model-xyz` to download: the model "
    f"server doesn't list it. Check the name for a typo. {TUI_MODEL_SWITCH_HINT}"
)


class _RecordingHandler:
    def __init__(self):
        self.events = []
        self.relay_context = {"used": 100}

    def set_relay_confirmation(self, *_args, **_kwargs):
        pass

    def set_relay_question(self, *_args, **_kwargs):
        pass

    def _emit(self, event):
        self.events.append(event)


class _ScriptedAgent:
    def __init__(self, events, result=None):
        self.model_id = "nonexistent-model-xyz"
        self.conversation_history = []
        self.indexed_files = set()
        self._cancel_event = None
        self.console = None
        self._session_id = None
        self.events = events
        self.result = result or {"result": ""}

    def _register_tools(self):
        pass

    def process_query(self, _message):
        handler = helpers._active_sse_handlers.get(self._session_id)
        assert handler is not None
        for event in self.events:
            handler._emit(event)
        return self.result


@pytest.mark.failure_records
def test_relayed_failed_final_records_failure_bundle(tmp_path, monkeypatch):
    """A native sidecar's failed final without a GF-* id saves a local record and note."""
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://remote.invalid:8000/api/v1")

    handler = _RecordingHandler()
    terminal = relay._dispatch_one(
        handler,
        {
            "type": "final",
            "answer": _GAIACPP_MISSING_MODEL,
            "failed": True,
            "failure": _GAIACPP_MISSING_MODEL,
        },
        GAIA_PROFILE,
        model_id="nonexistent-model-xyz",
    )

    assert terminal is True
    (answer_event,) = [e for e in handler.events if e.get("type") == "answer"]
    assert answer_event["failed"] is True
    match = RECORD_ID_RE.search(answer_event["content"])
    assert match is not None
    assert (
        "A problem report for this was saved on this PC as" in answer_event["content"]
    )

    record_file = gaia_home / "failures" / f"{match.group(0)}.json"
    assert record_file.is_file()
    saved = json.loads(record_file.read_text(encoding="utf-8"))
    assert saved["id"] == match.group(0)
    assert saved["where"] == "ui_chat"
    assert saved["model"]["id"] == "nonexistent-model-xyz"
    assert "nonexistent-model-xyz" in saved["error"]["message"]


def test_relayed_failed_final_keeps_existing_record_without_duplicating(monkeypatch):
    """A Python sidecar's failed final already carrying a GF-* id is not recorded twice."""
    existing_id = "GF-20261207-102853-eaee"
    existing_note = (
        f"A problem report for this was saved on this PC as {existing_id}; "
        "nothing was sent anywhere."
    )
    called = []

    def _fail_if_called(*_args, **_kwargs):
        called.append(True)
        return "GF-20261207-999999-ffff"

    monkeypatch.setattr("gaia.llm.failure_record.record_local_failure", _fail_if_called)

    handler = _RecordingHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "final",
            "answer": f"The model call failed.\n\n{existing_note}",
            "failed": True,
        },
        GAIA_PROFILE,
        model_id="M-GGUF",
    )

    assert called == []
    (answer_event,) = [e for e in handler.events if e.get("type") == "answer"]
    assert answer_event["content"].count(existing_id) == 1


@pytest.mark.failure_records
def test_relayed_unrecordable_refusal_writes_no_failure_bundle(tmp_path, monkeypatch):
    """User-fixable refusals (like context overflow) still skip saving a GF-* bundle."""
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://remote.invalid:8000/api/v1")

    handler = _RecordingHandler()
    msg = "The request exceeds the available context size (4096 tokens)."
    relay._dispatch_one(
        handler,
        {"type": "final", "answer": msg, "failed": True, "failure": msg},
        GAIA_PROFILE,
        model_id="M-GGUF",
    )

    (answer_event,) = [e for e in handler.events if e.get("type") == "answer"]
    assert answer_event["content"] == msg
    assert RECORD_ID_RE.search(answer_event["content"]) is None
    assert not (gaia_home / "failures").exists()


@pytest.mark.failure_records
def test_a_reply_cut_off_keeps_its_text_and_reports_the_technical_reason(
    tmp_path, monkeypatch
):
    """The chat keeps what was written; the socket error goes to the report, the story doesn't."""
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://remote.invalid:8000/api/v1")
    raw = "POST http://localhost:1/api/v1/chat/completions streaming failed: closed"
    answer = (
        "Once upon a time\n\nThe model server stopped before it finished this answer."
    )

    handler = _RecordingHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "final",
            "answer": answer,
            "failed": True,
            "failure": "reply_cut",
            "failure_detail": raw,
        },
        GAIA_PROFILE,
        model_id="M-GGUF",
    )

    (answer_event,) = [e for e in handler.events if e.get("type") == "answer"]
    assert answer_event["content"].startswith(answer)
    assert raw not in json.dumps(answer_event)
    assert answer_event["failure"] == "reply_cut"
    assert answer_event["retryable"] is True
    record_id = RECORD_ID_RE.search(answer_event["content"]).group(0)
    record = (gaia_home / "failures" / f"{record_id}.json").read_text(encoding="utf-8")
    assert "streaming failed: closed" in record
    assert "Once upon a time" not in record
    assert helpers._failed_turn_program("gaia", "reply_cut") is None


def test_relayed_successful_final_never_records_failure(monkeypatch):
    called = []
    monkeypatch.setattr(
        "gaia.llm.failure_record.record_local_failure",
        lambda *_a, **_k: called.append(True),
    )

    handler = _RecordingHandler()
    relay._dispatch_one(
        handler,
        {"type": "final", "answer": "All good."},
        GAIA_PROFILE,
        model_id="M-GGUF",
    )

    assert called == []
    (answer_event,) = [e for e in handler.events if e.get("type") == "answer"]
    assert answer_event["content"] == "All good."


@pytest.mark.asyncio
async def test_stream_scrubs_tui_wording_in_answer_failure_field():
    """Both streamed SSE events and persisted message.failure scrub /model in the TUI."""
    db = ChatDatabase(":memory:")
    helpers._agent_cache.clear()
    try:
        with (
            patch("gaia.ui.run_manager.run_manager", RunManager()),
            patch.object(helpers, "_agent_registry", None),
            patch.object(helpers, "_maybe_load_expected_model"),
            patch.object(helpers, "_maybe_update_session_title", AsyncMock()),
        ):
            session = db.create_session(
                model="nonexistent-model-xyz", agent_type="chat"
            )
            agent = _ScriptedAgent(
                [
                    {
                        "type": "answer",
                        "content": _GAIACPP_MISSING_MODEL,
                        "failed": True,
                        "failure": _GAIACPP_MISSING_MODEL,
                    }
                ],
                {"result": _GAIACPP_MISSING_MODEL, "model_failed": True},
            )
            agent._session_id = session["id"]
            helpers._store_agent(
                session["id"], "nonexistent-model-xyz", [], agent, "chat"
            )
            request = ChatRequest(
                session_id=session["id"], message="Say hi.", stream=True
            )
            events = []

            async def consume():
                async for frame in helpers._stream_chat_response(db, session, request):
                    for line in frame.splitlines():
                        if line.startswith("data: "):
                            events.append(json.loads(line[len("data: ") :]))

            await asyncio.wait_for(consume(), timeout=15)
            (answer,) = [e for e in events if e.get("type") == "answer"]
            (done,) = [e for e in events if e.get("type") == "done"]
            saved = db.get_messages(session["id"])[-1]

            for text in (
                answer["content"],
                answer["failure"],
                done["content"],
                done["failure"],
                saved["content"],
                saved["failure"],
            ):
                assert "/model in the TUI" not in text
                assert AGENT_UI_MODEL_SWITCH_HINT in text
    finally:
        helpers._agent_cache.clear()
        db.close()


@pytest.mark.asyncio
async def test_stream_preserves_symbolic_failure_code():
    """Named failure codes like model_server_down are preserved unchanged."""
    db = ChatDatabase(":memory:")
    helpers._agent_cache.clear()
    try:
        with (
            patch("gaia.ui.run_manager.run_manager", RunManager()),
            patch.object(helpers, "_agent_registry", None),
            patch.object(helpers, "_maybe_load_expected_model"),
            patch.object(helpers, "_maybe_update_session_title", AsyncMock()),
        ):
            session = db.create_session(model="M-GGUF", agent_type="chat")
            agent = _ScriptedAgent(
                [
                    {
                        "type": "answer",
                        "content": "GAIA's model server isn't running.",
                        "failed": True,
                        "failure": "model_server_down",
                    }
                ],
                {"result": "GAIA's model server isn't running.", "model_failed": True},
            )
            agent._session_id = session["id"]
            helpers._store_agent(session["id"], "M-GGUF", [], agent, "chat")
            request = ChatRequest(
                session_id=session["id"], message="Say hi.", stream=True
            )
            events = []

            async def consume():
                async for frame in helpers._stream_chat_response(db, session, request):
                    for line in frame.splitlines():
                        if line.startswith("data: "):
                            events.append(json.loads(line[len("data: ") :]))

            await asyncio.wait_for(consume(), timeout=15)
            (done,) = [e for e in events if e.get("type") == "done"]
            saved = db.get_messages(session["id"])[-1]
            assert done["failure"] == "model_server_down"
            assert saved["failure"] == "model_server_down"
    finally:
        helpers._agent_cache.clear()
        db.close()
