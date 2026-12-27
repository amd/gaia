# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for the model_id kwarg selection logic in _chat_helpers.py.

Covers the three-branch precedence chain introduced by the #841 fix:
  1. custom_model setting wins over everything
  2. Session-explicit model (anything != DB default) is honored
  3. model_id kwarg OMITTED when session is at the DB default, so that the
     custom agent's kwargs.setdefault("model_id", ...) fires (the #841 fix)

Also pins: streaming vs non-streaming silent_mode values, static source-grep
guard against reintroduction of the antipattern, post-construction pre-flight
contract, and the native relay behind the legacy "chat" id.
"""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from gaia.ui.database import SESSION_DEFAULT_MODEL as _DB_DEFAULT

# ── Helpers ──────────────────────────────────────────────────────────────────


def _run_sync(coro):
    return asyncio.run(coro)


def _make_session(model=_DB_DEFAULT, agent_type="bot"):
    return {
        "document_ids": [],
        "model": model,
        "agent_type": agent_type,
        "session_id": "sess-1",
    }


def _make_db(custom_model=None):
    db = MagicMock()
    db.get_setting.return_value = custom_model
    db.list_documents.return_value = []
    db.update_session.return_value = None
    db.get_session.return_value = {}
    return db


def _make_registry(resolve_model_return=None, setdefault_model="SetdefaultChose-GGUF"):
    """Return (registry_mock, captured_dict).

    captured["kwargs"] holds the kwargs received by create_agent.
    The fake agent's model_id mimics kwargs.setdefault: if model_id was NOT
    passed, it is set to setdefault_model; otherwise it keeps the passed value.
    """
    registry = MagicMock()
    registry.get.return_value = True  # agent_type is registered
    registry.resolve_model.return_value = resolve_model_return

    captured = {}

    def _spy(agent_id, **kwargs):
        captured["kwargs"] = dict(kwargs)
        fake = MagicMock()
        fake.model_id = kwargs.get("model_id", setdefault_model)
        fake.process_query.return_value = "ok"
        fake.device = None
        fake.system_prompt = "Test prompt"
        fake._openai_tools = []
        fake.chat.config.max_tokens = 8192
        fake.conversation_history = []
        fake.indexed_files = set()
        return fake

    registry.create_agent.side_effect = _spy
    return registry, captured


def _call_non_streaming(session, db, agent_type_override=None, session_id="sess-1"):
    import gaia.ui._chat_helpers as _helpers
    from gaia.ui._chat_helpers import _get_chat_response
    from gaia.ui.models import ChatRequest

    # Clear the agent cache so tests don't interfere with each other.
    with _helpers._agent_cache_lock:
        _helpers._agent_cache.clear()

    request = ChatRequest(
        session_id=session_id,
        message="hi",
        stream=False,
        agent_type=agent_type_override,
    )
    session = dict(session)
    session.setdefault("session_id", session_id)
    return _run_sync(_get_chat_response(db, session, request))


# ── Tests ─────────────────────────────────────────────────────────────────────


class TestModelKwargSelection:
    """Verify the three-branch model_id selection at both call sites."""

    def test_custom_model_setting_wins_over_everything(self):
        """db.get_setting('custom_model') result always reaches create_agent as model_id."""
        registry, captured = _make_registry(setdefault_model="AgentPref-GGUF")
        db = _make_db(custom_model="UserPicked-GGUF")
        session = _make_session(model=_DB_DEFAULT)

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert captured["kwargs"].get("model_id") == "UserPicked-GGUF"

    def test_session_explicit_model_honored(self):
        """A session model that differs from the DB default is forwarded as model_id."""
        registry, captured = _make_registry()
        db = _make_db(custom_model=None)
        session = _make_session(model="UserChose-GGUF")

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert captured["kwargs"].get("model_id") == "UserChose-GGUF"

    def test_model_id_kwarg_omitted_when_session_at_db_default(self):
        """Core #841 fix: model_id kwarg must be ABSENT when session == DB default.

        kwargs.setdefault only fires when the key is absent. The pre-fix code
        always passes model_id=<session default> explicitly, defeating setdefault.
        After the fix, model_id is omitted so the agent's __init__ governs.
        """
        registry, captured = _make_registry(setdefault_model="SetdefaultChose-GGUF")
        db = _make_db(custom_model=None)
        session = _make_session(model=_DB_DEFAULT)

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert "model_id" not in captured.get("kwargs", {}), (
            "Issue #841: model_id kwarg must be omitted when session is at DB default; "
            f"got kwargs={captured.get('kwargs')}"
        )
        # The spy's setdefault model should be what the agent ends up with.
        assert (
            captured.get("kwargs", {}).get("model_id", "SetdefaultChose-GGUF")
            == "SetdefaultChose-GGUF"
        )

    def test_model_id_kwarg_omitted_when_session_model_is_none(self):
        """model_id kwarg is omitted when session model is None (unset session)."""
        registry, captured = _make_registry(setdefault_model="SetdefaultChose-GGUF")
        db = _make_db(custom_model=None)
        session = _make_session(model=None)

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert "model_id" not in captured.get("kwargs", {}), (
            f"model_id kwarg must be omitted when session model is None; "
            f"got kwargs={captured.get('kwargs')}"
        )

    def test_non_streaming_path_silent_mode_true_preserved(self):
        """Non-streaming create_agent call must pass silent_mode=True."""
        registry, captured = _make_registry()
        db = _make_db(custom_model=None)
        session = _make_session(model=_DB_DEFAULT)

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert captured.get("kwargs", {}).get("silent_mode") is True, (
            "Non-streaming path must pass silent_mode=True to create_agent; "
            f"got kwargs={captured.get('kwargs')}"
        )
        assert "streaming" not in captured.get(
            "kwargs", {}
        ), "Non-streaming path must not pass streaming=True to create_agent"

    def test_cache_hit_on_second_turn_for_setdefault_agent(self):
        """Cache regression guard for #842 fix: custom agents must hit the cache
        on turn 2 even when their setdefault model differs from the session model.

        Pre-fix _store_agent used _effective_model(agent, model_id) (the
        post-construction value, e.g. "SetdefaultChose-GGUF") as the cache key,
        while _get_cached_agent looked up using the pre-construction model_id
        (the DB default). The keys never matched → cache miss every turn.

        After the fix, _store_agent uses model_id (pre-construction intent)
        and the keys agree regardless of what setdefault chose.
        """
        import gaia.ui._chat_helpers as _helpers
        from gaia.ui._chat_helpers import _get_chat_response
        from gaia.ui.models import ChatRequest

        sid = "cache-test-session"
        registry, _ = _make_registry(setdefault_model="SetdefaultChose-GGUF")
        db = _make_db(custom_model=None)
        session = dict(_make_session(model=_DB_DEFAULT))
        session["session_id"] = sid

        # Clear cache once; do NOT clear between turns (that's the whole point).
        with _helpers._agent_cache_lock:
            _helpers._agent_cache.clear()

        request = ChatRequest(session_id=sid, message="hi", stream=False)

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            # Turn 1 — agent constructed, stored in cache.
            _run_sync(_get_chat_response(db, session, request))
            first_agent = _helpers._agent_cache.get(sid, {}).get("agent")

            # Turn 2 — must hit the cache; no second create_agent call.
            _run_sync(_get_chat_response(db, session, request))
            second_agent = _helpers._agent_cache.get(sid, {}).get("agent")

        # 1. Only one construction (cache hit on turn 2).
        assert registry.create_agent.call_count == 1, (
            f"Cache regression: create_agent called {registry.create_agent.call_count} "
            "times; expected 1 (turn 2 must be a cache hit, not a rebuild)"
        )
        # 2. Object identity proves the cache returned the same agent.
        assert second_agent is first_agent, (
            "Cache regression: turn 2 returned a different agent object — "
            "cache hit must return the SAME instance, not a reconstructed one"
        )
        # 3. Stored key is the pre-construction intent (the actual regression pin).
        stored_model = _helpers._agent_cache.get(sid, {}).get("model_id")
        assert stored_model == _DB_DEFAULT, (
            f"Cache regression: stored model_id={stored_model!r} must equal the "
            f"pre-construction session model {_DB_DEFAULT!r}, not the agent's "
            "post-setdefault value — otherwise lookup/store keys diverge"
        )
        # 4. Agent's own model_id reflects what setdefault chose.
        assert first_agent.model_id == "SetdefaultChose-GGUF", (
            f"Agent model_id={first_agent.model_id!r} must reflect kwargs.setdefault "
            "value 'SetdefaultChose-GGUF'"
        )


class TestStaticRegressionGuard:
    """Source-level pin against reintroduction of the antipattern."""

    def test_no_direct_model_id_kwarg_in_create_agent_calls(self):
        """registry.create_agent must never be called with model_id=model_id directly.

        The pre-fix antipattern was:
            registry.create_agent(agent_type, model_id=model_id, ...)
        which always passes the kwarg explicitly, defeating kwargs.setdefault.

        ChatAgentConfig(model_id=model_id, ...) is legitimate and intentionally
        excluded from this check — only create_agent calls are guarded.

        This test catches future regressions at the source level in <5ms.
        """
        import re

        src = (Path(__file__).parents[4] / "src/gaia/ui/_chat_helpers.py").read_text(
            encoding="utf-8"
        )
        # Matches the old antipattern: create_agent(... model_id=model_id ...) as a
        # DIRECT kwarg (not inside a nested call like _build_create_kwargs).
        # [^()]* stops at any parenthesis so nested helper calls aren't matched.
        match = re.search(r"create_agent\([^()]*model_id=model_id", src, re.DOTALL)
        assert not match, (
            "Issue #841 regression: registry.create_agent must not receive "
            "model_id=model_id as a direct kwarg. Build create_kwargs conditionally "
            "and omit model_id when no explicit user choice exists.\n"
            f"Match found at: {match.group()[:80]!r}"
        )

    def test_no_effective_model_in_store_agent_calls(self):
        """Cache-key divergence guard for the #842 fix. _store_agent is the cache
        STORE; its 2nd arg must be the pre-construction model_id so it matches
        the lookup key used by _get_cached_agent. Passing _effective_model(...)
        (post-construction) causes the store/lookup keys to diverge whenever the
        agent's setdefault differs from the session model — agents rebuild every turn.
        """
        import re

        src = (Path(__file__).parents[4] / "src/gaia/ui/_chat_helpers.py").read_text(
            encoding="utf-8"
        )
        match = re.search(r"_store_agent\([^()]*_effective_model", src, re.DOTALL)
        assert not match, (
            "Cache regression (#842): _store_agent must not receive _effective_model(...) "
            "as a positional arg — store/lookup keys would diverge for setdefault agents. "
            f"Match: {match.group()[:80]!r}"
        )


class TestDynamicToolsContractShape:
    """The UI must not pass ``dynamic_tools``: an explicit kwarg would beat
    ``~/.gaia/config.json``, the one place the sidecar reads too, and the two
    paths to the same agent would disagree."""

    def test_factory_kwargs_leave_the_setting_to_the_config_file(self):
        registry, captured = _make_registry()
        db = MagicMock()
        db.list_documents.return_value = []
        db.update_session.return_value = None
        db.get_session.return_value = {}
        db.get_setting.side_effect = lambda _key, default=None: default
        session = _make_session(model=_DB_DEFAULT)

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert "dynamic_tools" not in captured["kwargs"]


class TestPostConstructionPreflight:
    """Verify pre-flight uses agent.model_id (not pre-call model_id variable)."""

    def test_preflight_receives_agent_effective_model(self):
        """_maybe_load_expected_model must be called with the agent's actual model_id.

        When model_id kwarg is omitted, the agent's __init__ sets model_id via
        setdefault AFTER construction. The pre-fix code called
        _maybe_load_expected_model(model_id) with the pre-call variable (DB
        default), missing the agent's actual effective model. The fix calls it
        with agent.model_id so Lemonade pre-flight fires for the right model.
        """
        registry, captured = _make_registry(setdefault_model="SetdefaultChose-GGUF")
        db = _make_db(custom_model=None)
        session = _make_session(model=_DB_DEFAULT)

        preflight_calls = []

        def _spy_preflight(model_id, *args, **kwargs):
            preflight_calls.append(model_id)

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch(
                "gaia.ui._chat_helpers._maybe_load_expected_model",
                side_effect=_spy_preflight,
            ),
        ):
            _call_non_streaming(session, db)

        assert preflight_calls, "_maybe_load_expected_model was never called"
        # After the fix, pre-flight must use the agent's actual model_id
        # ("SetdefaultChose-GGUF"), not the DB default it was seeded with.
        assert preflight_calls[-1] == "SetdefaultChose-GGUF", (
            f"Pre-flight must use agent.model_id after construction; "
            f"got {preflight_calls[-1]!r} (expected 'SetdefaultChose-GGUF')"
        )


class TestDeviceModelOverride:
    """B1: the selected device dictates the model passed to create_agent.

    Pre-fix the device dropdown was a silent no-op — the agent was always
    (re)built on the session model (GPU) regardless of the chosen device.
    """

    def test_npu_device_switches_model_and_threads_device(self):
        registry, captured = _make_registry()
        db = _make_db(custom_model=None)
        session = _make_session(model=_DB_DEFAULT)
        session["device"] = "npu"

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        kwargs = captured["kwargs"]
        assert kwargs.get("model_id") == "gemma4-it-e4b-FLM"
        assert kwargs.get("device") == "npu"
        assert kwargs.get("min_context_size") == 65536

    def test_explicit_npu_overrides_session_pinned_model(self):
        """A non-GPU device wins even over a session-pinned model (it can't run there)."""
        registry, captured = _make_registry()
        db = _make_db(custom_model=None)
        session = _make_session(model="UserChose-GGUF")
        session["device"] = "npu"

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert captured["kwargs"].get("model_id") == "gemma4-it-e4b-FLM"

    def test_gpu_device_does_not_clobber_pinned_model(self):
        """On the default GPU device, an agent's own model preference is kept."""
        registry, captured = _make_registry()
        db = _make_db(custom_model=None)
        session = _make_session(model="UserChose-GGUF")
        session["device"] = "gpu"

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert captured["kwargs"].get("model_id") == "UserChose-GGUF"

    def test_custom_model_override_beats_device(self):
        """An explicit custom_model setting still wins over the device model."""
        registry, captured = _make_registry()
        db = _make_db(custom_model="UserPicked-GGUF")
        session = _make_session(model=_DB_DEFAULT)
        session["device"] = "npu"

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            _call_non_streaming(session, db)

        assert captured["kwargs"].get("model_id") == "UserPicked-GGUF"


class TestChatAgentGoesThroughTheRegistry:
    """A distinct registration under `chat` wins over the legacy GAIA alias."""

    def test_a_distinct_chat_agent_is_created_through_the_registry(self):
        registry, _ = _make_registry()
        registrations = {
            "chat": MagicMock(is_sidecar=False),
            "gaia": MagicMock(is_sidecar=True),
        }
        registry.get.side_effect = registrations.get
        db = _make_db(custom_model=None)
        session = _make_session(model=_DB_DEFAULT, agent_type="chat")

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            answer = _call_non_streaming(session, db)

        assert answer == "ok"
        registry.create_agent.assert_called_once()
        assert registry.create_agent.call_args.args[0] == "chat"

    @pytest.mark.parametrize("agent_type", ["gaia", "chat"])
    def test_a_native_wheel_still_requires_streaming(self, agent_type):
        registry, _ = _make_registry()
        # Both names resolve to the same wheel registration on an upgrade.
        registry.get.return_value = MagicMock(is_sidecar=False)
        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            pytest.raises(HTTPException) as error,
        ):
            _call_non_streaming(_make_session(agent_type=agent_type), _make_db())
        assert error.value.status_code == 400
        assert "stream=true" in error.value.detail
        registry.create_agent.assert_not_called()

    @pytest.mark.parametrize("agent_type", ["gaia", "chat"])
    @pytest.mark.parametrize("installed_at_startup", [True, False])
    def test_omitting_the_native_id_still_refuses_before_saving(
        self, agent_type, installed_at_startup, monkeypatch
    ):
        from gaia.agents.registry import AgentRegistry
        from gaia.ui import _chat_helpers as chat
        from gaia.ui.server import create_app

        client = TestClient(create_app(db_path=":memory:"))
        db = client.app.state.db
        sid = db.create_session(agent_type=agent_type, title="New Task")["id"]
        registry = AgentRegistry()
        if installed_at_startup:
            registry.register_sidecar("gaia", "GAIA", [])
        else:
            # First-run setup can install GAIA after the server has started.
            monkeypatch.setattr(
                registry,
                "refresh_installed",
                lambda: registry.register_sidecar("gaia", "GAIA", []),
            )
        monkeypatch.setattr(chat, "_agent_registry", registry)
        with patch(
            "gaia.ui.server._get_chat_response", return_value="unexpected"
        ) as reply:
            response = client.post(
                "/api/chat/send",
                json={"session_id": sid, "message": "hello", "stream": False},
            )
        assert response.status_code == 400
        assert "stream=true" in response.json()["detail"]
        assert db.get_messages(sid) == []
        assert db.get_session(sid)["title"] == "New Task"
        assert db.turns_in_progress() == []
        reply.assert_not_called()

    @pytest.mark.parametrize("agent_type", ["gaia", "chat"])
    @pytest.mark.parametrize("init_status", [200, 503])
    def test_native_stream_checks_readiness_and_relays_the_picked_model(
        self, agent_type, init_status, monkeypatch
    ):
        from gaia.agents.registry import AgentRegistry
        from gaia.ui import _chat_helpers as chat
        from gaia.ui.server import create_app

        client = TestClient(create_app(db_path=":memory:"))
        db = client.app.state.db
        db.set_setting("custom_model", "Picked-GGUF")
        sid = db.create_session(agent_type=agent_type)["id"]
        # The previous registry had a distinct in-process 'chat' agent.
        # Refreshing to the native alias must evict that stale session.
        stale = MagicMock()
        monkeypatch.setattr(chat, "_agent_cache", {})
        with patch.object(chat, "_agent_registry", None):
            chat._store_agent(sid, "Picked-GGUF", [], stale, "chat")
        registry = AgentRegistry()
        registry.register_sidecar("gaia", "GAIA", [])
        monkeypatch.setattr(chat, "_agent_registry", registry)
        monkeypatch.setattr(chat, "_maybe_update_session_title", AsyncMock())
        handle = MagicMock(api_version="2.13")
        proxy = handle.proxy.return_value
        proxy.capabilities.return_value = {}
        proxy.init.return_value = (init_status, {"hint": "setup incomplete"})

        def answer(handler, proxy, **kwargs):
            handler._emit({"type": "answer", "content": "Native reply"})

        with (
            patch.object(registry, "create_agent") as create,
            patch(
                "gaia.ui.sidecar.daemon_client.acquire_handle", return_value=handle
            ) as acquire,
            patch("gaia.ui.sidecar.relay.relay_query", side_effect=answer) as relay,
        ):
            response = client.post(
                "/api/chat/send",
                json={"session_id": sid, "message": "hello", "stream": True},
            )

        assert response.status_code == 200
        events = [
            json.loads(line[6:])
            for line in response.iter_lines()
            if line.startswith("data: {")
        ]
        stale.process_query.assert_not_called()
        stale.close.assert_called_once()
        create.assert_not_called()
        acquire.assert_called_once_with("gaia")
        proxy.init.assert_called_once_with()
        saved = db.get_messages(sid)[-1]
        assert saved["role"] == "assistant" and saved["agent_program"] == "gaiacpp"
        if init_status == 503:
            relay.assert_not_called()
            assert any(
                e["type"] == "agent_error" and "setup incomplete" in e["content"]
                for e in events
            ), events
            assert any(e["type"] == "done" and e.get("failed") for e in events), events
            assert "setup incomplete" in saved["content"]
            assert "Settings > Models > Setup" in saved["content"]
            assert saved["failure"] == "agent_failed"
            assert db.get_session(sid)["last_run_status"] == "failed"
        else:
            relay.assert_called_once()
            assert relay.call_args.kwargs["model_id"] == "Picked-GGUF"
            assert relay.call_args.kwargs["query"] == "hello"
            assert any(
                e["type"] == "answer" and e["content"] == "Native reply" for e in events
            ), events
            assert saved["content"] == "Native reply"

    def test_a_missing_chat_registration_is_not_silently_substituted(self):
        """No direct `from gaia_reference.chat_agent import ChatAgent` left to fall
        back on: an unregistered `chat` points the user at Setup instead."""
        registry, _ = _make_registry()
        registry.get.return_value = None
        registry.get_load_error.return_value = None
        db = _make_db(custom_model=None)
        session = _make_session(model=_DB_DEFAULT, agent_type="chat")

        with (
            patch("gaia.ui._chat_helpers._agent_registry", registry),
            patch("gaia.ui._chat_helpers._maybe_load_expected_model"),
        ):
            result = _call_non_streaming(session, db, agent_type_override=None)

        registry.create_agent.assert_not_called()
        assert "GAIA's assistant isn't installed" in str(result)
