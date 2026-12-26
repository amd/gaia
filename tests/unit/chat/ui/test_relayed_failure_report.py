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


@pytest.fixture(autouse=True)
def _isolated_gateway(tmp_path, monkeypatch):
    from gaia.llm import gateway

    monkeypatch.setattr(gateway, "GATEWAY_STATE_FILE", tmp_path / "gateway.json")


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


@pytest.mark.failure_records
@pytest.mark.parametrize(
    "status, cause, retryable",
    [
        (404, "provider_model_missing", False),
        (403, "provider_refused", False),
        (429, "provider_rate_limited", True),
    ],
)
def test_relayed_provider_refusal_keeps_the_model_and_reason(
    status, cause, retryable, tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:1")
    handler = _RecordingHandler()
    answer = "Provider explanation."
    model = "fireworks.gpt-oss-120b"
    relay._dispatch_one(
        handler,
        {
            "type": "final",
            "answer": answer,
            "failed": True,
            "failure": "Provider explanation.",
            "provider_error": {"status_code": status, "model": model},
        },
        GAIA_PROFILE,
        model_id="some-other-selection",
    )
    (event,) = handler.events
    assert event["content"].startswith(answer)
    record = RECORD_ID_RE.search(event["content"])
    assert record
    path = tmp_path / "failures" / f"{record.group(0)}.json"
    assert json.loads(path.read_text(encoding="utf-8"))["model"]["id"] == model
    assert event["provider_model"] == model
    assert helpers._turn_failure_kind(event, None) == cause
    assert helpers._turn_retryable(event, None, answer) is retryable
    assert helpers._failed_turn_program("gaia", cause) is None


@pytest.mark.parametrize("refusal", [None, 404, {}, {"status_code": [], "model": "m"}])
def test_untyped_failure_keeps_the_sidecars_words(refusal):
    handler = _RecordingHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "final",
            "answer": "Unavailable. GF-20261207-102853-eaee",
            "failed": True,
            "failure": "Unavailable.",
            "provider_error": refusal,
        },
        GAIA_PROFILE,
    )
    (event,) = handler.events
    assert event["failure"] == "Unavailable."
    assert "provider_model" not in event
    assert "retryable" not in event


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


def test_only_a_real_reply_clears_a_relayed_cloud_404(tmp_path, monkeypatch):
    from gaia.llm import gateway

    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    model = "fireworks.gpt-oss-120b"

    def send(status=None, text="Sorry.", **extra):
        event = {"type": "final", "answer": text, **extra}
        if status:
            event["failed"] = True
            event["provider_error"] = {"status_code": status, "model": model}
        relay._dispatch_one(_RecordingHandler(), event, GAIA_PROFILE, model_id="hybrid")
        return gateway.GatewayState.load().unavailable(model)

    assert send(404, cancelled=True) is None
    assert send(failed=True, failure="provider_model_missing") is None
    assert send(403) is None
    assert send(429) is None
    assert send(404)["status"] == 404
    assert send(429)["status"] == 404
    assert send(route={"model": "amd.other"})["status"] == 404
    assert send(cancelled=True, route={"model": model})["status"] == 404
    assert send(text="", route={"model": model})["status"] == 404
    assert send(failed=True, route={"model": model})["status"] == 404
    assert send(route={"model": model}, text="It works.") is None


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
@pytest.mark.parametrize("cause", ["model_server_down", "provider_model_missing"])
async def test_stream_preserves_symbolic_failure_code(cause):
    """The live event and reloaded turn agree, even if a different model was selected."""
    model = "fireworks.gpt-oss-120b"
    if cause == "provider_model_missing":
        handler = _RecordingHandler()
        text = "Fireworks AI no longer offers gpt-oss-120b. GF-20261207-102853-eaee"
        relay._dispatch_one(
            handler,
            {
                "type": "final",
                "answer": text,
                "failed": True,
                "failure": text,
                "provider_error": {"status_code": 404, "model": model},
            },
            GAIA_PROFILE,
        )
        (event,) = handler.events
    else:
        text = "GAIA's model server isn't running."
        event = {"type": "answer", "content": text, "failed": True, "failure": cause}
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
            agent = _ScriptedAgent([event], {"result": text, "model_failed": True})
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
            assert done["failure"] == saved["failure"] == cause
            if cause == "provider_model_missing":
                assert (
                    done["stats"]["model"] == saved["inference_stats"]["model"] == model
                )
                assert done["retryable"] is False
                assert saved["retryable"] == 0
                assert "GF-20261207-102853-eaee" in saved["content"]
    finally:
        helpers._agent_cache.clear()
        db.close()
