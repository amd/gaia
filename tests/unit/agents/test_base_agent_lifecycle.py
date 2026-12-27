# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What a custom agent built directly on the base ``Agent`` gets.

Picking a hosted provider, a failure message that names who serves the model,
tool docs after a malformed call, ``close()``, and a conversation of its own.
No Lemonade or LLM is needed: the chat client is a stub.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base import agent as agent_module
from gaia.agents.base.agent import (
    Agent,
    HostedProviderError,
    TurnCancel,
    connect_hosted_provider,
    resolve_agent_provider,
)
from gaia.agents.base.history import SessionHistory
from gaia.agents.base.tools import tool
from gaia.llm import lemonade_client
from gaia.llm.cloud_keys import CloudKeyError
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

_TOOL = "lookup_for_lifecycle_test"


class _PlainAgent(Agent):
    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        @tool
        def lookup_for_lifecycle_test(term: str, limit: int) -> dict:
            """Look a term up.

            Args:
                term: What to look up.
                limit: How many results to return.
            """
            return {"status": "success", "term": term, "limit": limit}


def _agent(replies=(), **kwargs):
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _PlainAgent(
            silent_mode=True,
            skip_lemonade=True,
            model_id=kwargs.pop("model_id", DEFAULT_MODEL_NAME),
            **kwargs,
        )
    agent.streaming = False
    pending = list(replies)
    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(
        side_effect=lambda *_, **__: SimpleNamespace(text=pending.pop(0), stats={})
    )
    agent.chat = chat
    agent.sent = chat.send_messages
    return agent


# ---------------------------------------------------------------------------
# provider=
# ---------------------------------------------------------------------------


def test_no_provider_keeps_the_use_claude_switch():
    assert resolve_agent_provider(None, True, "m") == (True, "m", None)
    assert resolve_agent_provider(None, False, "m") == (False, "m", None)


def test_claude_and_lemonade_pick_their_backend():
    assert resolve_agent_provider("claude", False, None) == (True, None, None)
    assert resolve_agent_provider("Lemonade", False, "m") == (False, "m", None)


def test_a_cloud_provider_prefixes_the_model_id():
    assert resolve_agent_provider("fireworks", False, "glm-4p6") == (
        False,
        "fireworks.glm-4p6",
        "fireworks",
    )


def test_an_already_prefixed_id_is_kept():
    model = "fireworks.accounts/fireworks/models/glm-4p6"
    assert resolve_agent_provider("fireworks", False, model) == (
        False,
        model,
        "fireworks",
    )


@pytest.mark.parametrize(
    "provider,use_claude,model,match",
    [
        ("openai", False, "m", "removed"),
        ("mystery", False, "m", "Unknown provider 'mystery'"),
        ("fireworks", True, "m", "contradicts use_claude"),
        ("lemonade", True, "m", "contradicts use_claude"),
        ("fireworks", False, None, "needs model_id"),
        ("fireworks", False, "amd.Llama-3.3-70B", "names provider 'amd'"),
    ],
)
def test_a_bad_provider_choice_fails_before_anything_starts(
    provider, use_claude, model, match
):
    with pytest.raises(ValueError, match=match):
        resolve_agent_provider(provider, use_claude, model)


def test_an_unkeyed_provider_raises_naming_the_fix(monkeypatch):
    monkeypatch.setattr(
        "gaia.llm.cloud_keys.reconnect_provider", lambda provider, client: False
    )
    with pytest.raises(HostedProviderError) as raised:
        connect_hosted_provider("fireworks", "fireworks.glm-4p6", object())
    message = str(raised.value)
    assert "fireworks.glm-4p6" in message
    assert "FIREWORKS_API_KEY" in message
    assert "amd-gaia.ai/docs/" in message


def test_a_provider_error_keeps_its_cause(monkeypatch):
    def refuse(provider, client):
        raise CloudKeyError("Lemonade is not reachable at http://x:1.")

    monkeypatch.setattr("gaia.llm.cloud_keys.reconnect_provider", refuse)
    with pytest.raises(HostedProviderError, match="not reachable") as raised:
        connect_hosted_provider("amd", "amd.Llama-3.3-70B", object())
    assert isinstance(raised.value.__cause__, CloudKeyError)


def test_the_constructor_connects_the_provider_and_runs_its_model(monkeypatch):
    connected = []
    monkeypatch.setattr(
        agent_module,
        "connect_hosted_provider",
        lambda provider, model, client: connected.append((provider, model)),
    )
    agent = _agent(provider="fireworks", model_id="glm-4p6")
    assert connected == [("fireworks", "fireworks.glm-4p6")]
    assert agent.model_id == "fireworks.glm-4p6"
    assert agent._use_claude is False


def test_the_constructor_fails_loudly_when_the_provider_is_unusable(monkeypatch):
    monkeypatch.setattr(
        "gaia.llm.cloud_keys.reconnect_provider", lambda provider, client: False
    )
    with pytest.raises(HostedProviderError):
        _agent(provider="fireworks", model_id="glm-4p6")


# ---------------------------------------------------------------------------
# Failure messages name who serves the model
# ---------------------------------------------------------------------------


def test_a_cloud_model_is_named_in_the_failure_label(monkeypatch):
    monkeypatch.setattr(lemonade_client, "configured_lemonade_url", lambda: None)
    agent = _agent()
    agent.chat = SimpleNamespace(
        effective_model="fireworks.accounts/fireworks/models/glm-4p6",
        config=SimpleNamespace(use_claude=False),
        llm_client=None,
    )
    assert agent._model_service_label() == "Fireworks AI"


def test_before_the_client_exists_the_agents_own_choice_is_read():
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _PlainAgent(
            silent_mode=True,
            skip_lemonade=True,
            use_claude=True,
            claude_model="claude-sonnet-5",
        )
    del agent.chat
    location = agent._inference_location()
    assert location.provider == "claude"
    assert location.model == "claude-sonnet-5"


# ---------------------------------------------------------------------------
# A malformed call gets the tool's docs when schemas are thin
# ---------------------------------------------------------------------------


def test_a_malformed_call_gets_the_docs_once_a_turn_with_thin_schemas():
    agent = _agent()
    agent._thin_tool_schemas = lambda: True

    first = agent._execute_tool(_TOOL, {"term": "x"})
    second = agent._execute_tool(_TOOL, {"term": "x"})

    assert first["error_type"] == "invalid_arguments"
    assert first["tool_docs"].startswith(f"[Tool docs: {_TOOL}]")
    assert "limit (integer, required)" in first["tool_docs"]
    assert "tool_docs" not in second

    agent._on_task_start("next turn")
    assert "tool_docs" in agent._execute_tool(_TOOL, {"term": "x"})


def test_full_schemas_get_no_docs_the_model_already_has():
    agent = _agent()
    result = agent._execute_tool(_TOOL, {"term": "x"})
    assert result["error_type"] == "invalid_arguments"
    assert "tool_docs" not in result


# ---------------------------------------------------------------------------
# Per-conversation history and close()
# ---------------------------------------------------------------------------


def test_an_owned_history_records_each_turn_and_sends_it_next_time():
    agent = _agent(["Paris.", "About 2.1 million."])
    history = agent.start_session_history()

    agent.process_query("Capital of France?")
    agent.process_query("Its population?")

    assert isinstance(agent.conversation_history, SessionHistory)
    assert history.turns(agent)[0][0] == {
        "role": "user",
        "content": "Capital of France?",
    }
    second_request = str(agent.sent.call_args_list[1])
    assert "Capital of France?" in second_request
    assert "Paris." in second_request


def test_two_agents_keep_their_conversations_apart():
    first = _agent(["One."])
    second = _agent(["Two."])
    first.start_session_history()
    second.start_session_history()

    first.process_query("first question")

    assert second.conversation_history.turns(second) == []


def test_a_file_backed_history_resumes_in_a_new_agent(tmp_path):
    path = tmp_path / "chat.sqlite3"
    first = _agent(["Paris."])
    first.start_session_history(path)
    first.process_query("Capital of France?")
    first.close()

    second = _agent()
    second.start_session_history(path)
    assert any(
        message.get("content") == "Paris." for message in second.conversation_history
    )


def test_a_turn_that_raises_leaves_no_trace():
    agent = _agent()
    history = agent.start_session_history()
    agent._process_query_impl = MagicMock(side_effect=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        agent.process_query("question")

    assert history.turns(agent) == []


def test_a_host_assigned_history_is_left_to_the_host():
    agent = _agent(["Answer."])
    agent.conversation_history = SessionHistory()

    agent.process_query("question")

    assert agent.conversation_history.turns(agent) == []


def test_close_releases_the_history_and_is_idempotent():
    agent = _agent()
    history = agent.start_session_history()

    agent.close()
    agent.close()

    assert agent.conversation_history == []
    with pytest.raises(Exception):
        history.turns(agent)


def test_starting_a_new_history_closes_the_previous_one():
    agent = _agent()
    old = agent.start_session_history()
    new = agent.start_session_history()

    assert agent.conversation_history is new
    with pytest.raises(Exception):
        old.turns(agent)


def test_the_agent_is_a_context_manager():
    with _agent() as agent:
        history = agent.start_session_history()
    with pytest.raises(Exception):
        history.turns(agent)


# ---------------------------------------------------------------------------
# The default path: the agent talks to Lemonade while it is built
# ---------------------------------------------------------------------------


def test_the_provider_is_connected_once_before_lemonade_is_probed(monkeypatch):
    """The probe learns the model's tool calling, which needs the key in place."""
    order = []
    probe = MagicMock()
    probe.base_url = "http://localhost:13305/api/v1"
    probe.health_check.side_effect = lambda: order.append("health_check")
    manager = MagicMock()
    manager.learn_tool_calling.side_effect = lambda *a: order.append("learn")
    monkeypatch.setattr(lemonade_client, "LemonadeClient", lambda **kw: probe)
    monkeypatch.setattr("gaia.llm.lemonade_manager.LemonadeManager", manager)
    monkeypatch.setattr(
        agent_module,
        "connect_hosted_provider",
        lambda provider, model, client: order.append(("connect", model, client)),
    )

    with patch("gaia.agents.base.agent.AgentSDK"):
        _PlainAgent(silent_mode=True, provider="fireworks", model_id="glm-4p6")

    assert order == [("connect", "fireworks.glm-4p6", probe), "health_check", "learn"]
    manager.ensure_ready.assert_not_called()  # a cloud model preloads nothing


class _FakeLemonade:
    """Answers the three requests a provider connect makes, and records them."""

    def __init__(self, models_after_key=26):
        self.calls = []
        self.providers = []
        self.models_after_key = models_after_key

    def request(self, method, url, json=None, **_):
        path = url.rsplit("/api/v1/", 1)[1]
        self.calls.append((method, path, json))
        body = {}
        if path == "system-info":
            body = {"cloud": {"providers": self.providers}}
        elif path == "install":
            self.providers.append({"name": json["provider"]})
        elif path == "cloud/auth":
            self.providers[0]["runtime_key_set"] = True
            self.providers[0]["models_discovered"] = self.models_after_key
            body = {"models_discovered": self.models_after_key}
        response = MagicMock(status_code=200, content=b"{}")
        response.json.return_value = body
        return response


@pytest.fixture
def fake_lemonade(monkeypatch):
    from gaia.llm import cloud_keys

    server = _FakeLemonade()
    monkeypatch.setattr(cloud_keys.requests, "request", server.request)
    monkeypatch.setattr(cloud_keys, "cloud_blocked", lambda: False)
    monkeypatch.setattr(cloud_keys, "recall_key", lambda provider: None)
    monkeypatch.setattr("gaia.llm.lemonade_choice.is_users_server", lambda url: False)
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda url=None: True
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_choice.setup_change_refusal", lambda *a: None
    )
    monkeypatch.delenv("LEMONADE_FIREWORKS_API_KEY", raising=False)
    return server


def _client():
    return SimpleNamespace(credential_base_url=lambda: "http://localhost:13305/api/v1")


def test_a_fresh_lemonade_is_sent_a_registration_then_the_key(
    fake_lemonade, monkeypatch
):
    """The requests Lemonade must accept: register Fireworks, then key it."""
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw_test_key")

    connect_hosted_provider("fireworks", "fireworks.glm-4p6", _client())

    writes = [call for call in fake_lemonade.calls if call[0] == "POST"]
    assert [path for _, path, _ in writes] == ["install", "cloud/auth"]
    registration = writes[0][2]
    assert registration["backend"] == "cloud"
    assert registration["provider"] == "fireworks"
    assert registration["wire_format"] == "openai"
    assert registration["base_url"].startswith("https://api.fireworks.ai/")
    assert writes[1][2] == {"provider": "fireworks", "api_key": "fw_test_key"}


def test_no_key_anywhere_sends_lemonade_nothing_and_raises(fake_lemonade, monkeypatch):
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)

    with pytest.raises(HostedProviderError, match="FIREWORKS_API_KEY"):
        connect_hosted_provider("fireworks", "fireworks.glm-4p6", _client())

    assert [call for call in fake_lemonade.calls if call[0] != "GET"] == []


def test_a_key_the_provider_rejects_raises(fake_lemonade, monkeypatch):
    """Lemonade stores any key; a rejected one discovers no models."""
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw_revoked")
    fake_lemonade.models_after_key = 0

    with pytest.raises(HostedProviderError, match="no working key"):
        connect_hosted_provider("fireworks", "fireworks.glm-4p6", _client())


# ---------------------------------------------------------------------------
# Stopping a turn
# ---------------------------------------------------------------------------


def test_cancel_event_stops_the_turn_with_its_message():
    agent = _agent(["never sent"])
    stop = TurnCancel()
    stop.cancel("Stopped at your request.")
    agent.cancel_event = stop

    result = agent.process_query("question")

    assert agent.cancel_event is stop
    assert "Stopped at your request." in result["result"]
    assert agent.sent.call_count == 0


# ---------------------------------------------------------------------------
# Review findings: each of these was a bug in the first version
# ---------------------------------------------------------------------------


def test_close_runs_the_close_of_a_mixin_listed_after_agent(tmp_path):
    from gaia.database.mixin import DatabaseMixin

    class _NotesAgent(_PlainAgent, DatabaseMixin):
        pass

    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _NotesAgent(silent_mode=True, skip_lemonade=True)
    agent.init_db(str(tmp_path / "notes.db"))
    assert agent.db_ready

    agent.close()

    assert not agent.db_ready


def test_a_claude_id_given_as_model_id_is_the_model_that_runs():
    with patch("gaia.agents.base.agent.AgentSDK") as sdk:
        agent = _PlainAgent(
            silent_mode=True,
            skip_lemonade=True,
            provider="claude",
            model_id="claude-opus-5",
        )
    assert sdk.call_args.args[0].claude_model == "claude-opus-5"
    assert agent._claude_model == "claude-opus-5"


def test_two_different_claude_models_are_refused():
    with pytest.raises(ValueError, match="name two Claude models"):
        _PlainAgent(
            silent_mode=True,
            skip_lemonade=True,
            provider="claude",
            model_id="claude-opus-5",
            claude_model="claude-haiku-4-5",
        )


def test_a_local_model_id_beside_claude_keeps_the_claude_default():
    with patch("gaia.agents.base.agent.AgentSDK") as sdk:
        _PlainAgent(
            silent_mode=True,
            skip_lemonade=True,
            provider="claude",
            model_id=DEFAULT_MODEL_NAME,
        )
    assert sdk.call_args.args[0].claude_model == "claude-sonnet-5"


def test_lemonade_with_a_cloud_model_id_is_refused():
    with pytest.raises(ValueError, match="Pass provider='fireworks'"):
        resolve_agent_provider("lemonade", False, "fireworks.glm-4p6")


def test_a_gateway_error_is_reported_as_a_provider_error(monkeypatch):
    from gaia.llm.gateway import GatewayError

    def refuse(provider, client):
        raise GatewayError("Your Lemonade Server has no working AMD gateway.")

    monkeypatch.setattr("gaia.llm.cloud_keys.reconnect_provider", refuse)
    with pytest.raises(HostedProviderError, match="no working AMD gateway"):
        connect_hosted_provider("amd", "amd.Llama-3.3-70B", object())


def test_a_stand_in_chat_client_cannot_break_the_failure_label(monkeypatch):
    monkeypatch.setattr(
        lemonade_client, "configured_lemonade_url", lambda: "http://10.0.0.5:8000"
    )
    monkeypatch.setattr(
        lemonade_client, "resolve_lemonade_base_url", lambda *a: "http://10.0.0.5:8000"
    )
    agent = _agent()
    agent.chat = MagicMock()  # every attribute is another mock

    assert agent._model_service_label() == "The model server at 10.0.0.5:8000"


def test_the_history_shows_a_turn_as_soon_as_it_ends():
    agent = _agent(["Paris."])
    agent.start_session_history()

    agent.process_query("Capital of France?")

    assert [m["content"] for m in agent.conversation_history] == [
        "Capital of France?",
        "Paris.",
    ]


def test_a_turn_that_cannot_be_saved_says_so_and_leaves_no_stand_in():
    agent = _agent(["Paris."])
    history = agent.start_session_history()
    history.record = MagicMock(side_effect=OSError("disk full"))

    with pytest.raises(RuntimeError, match="could not be saved.*disk full"):
        agent.process_query("Capital of France?")

    assert history.turns(agent) == []
    assert history._pending is None


def test_a_turn_after_close_says_the_history_is_gone():
    agent = _agent(["Paris."])
    agent.start_session_history()
    agent.close()

    with pytest.raises(RuntimeError, match="closed this agent's session history"):
        agent.process_query("Capital of France?")

    assert agent.sent.call_count == 0


def test_a_new_history_after_close_works_again():
    agent = _agent(["Paris."])
    agent.start_session_history()
    agent.close()

    agent.start_session_history()
    agent.process_query("Capital of France?")

    assert len(agent.conversation_history.turns(agent)) == 1


def test_an_agent_that_never_had_a_history_still_runs_after_close():
    agent = _agent(["Paris."])
    agent.close()

    assert "Paris." in agent.process_query("Capital of France?")["result"]


def test_a_cancel_event_a_subclass_set_before_init_is_kept():
    import threading

    class _EarlyAgent(_PlainAgent):
        def __init__(self, **kwargs):
            self.cancel_event = threading.Event()
            super().__init__(**kwargs)

    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _EarlyAgent(silent_mode=True, skip_lemonade=True)

    assert isinstance(agent.cancel_event, threading.Event)


def test_cancel_event_reads_none_on_an_agent_built_without_init():
    assert _PlainAgent.__new__(_PlainAgent).cancel_event is None


# ---------------------------------------------------------------------------
# A host runs turns on worker threads
# ---------------------------------------------------------------------------


def _on_a_thread(work):
    import threading

    box = {}

    def run():
        try:
            box["value"] = work()
        except BaseException as e:  # noqa: BLE001 - re-raised on the caller
            box["error"] = e

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def test_turns_run_on_threads_other_than_the_one_that_opened_the_history(tmp_path):
    agent = _agent(["Paris.", "About 2.1 million."])
    agent.start_session_history(tmp_path / "chat.sqlite3")

    _on_a_thread(lambda: agent.process_query("Capital of France?"))
    _on_a_thread(lambda: agent.process_query("Its population?"))

    assert "Capital of France?" in str(agent.sent.call_args_list[1])
    assert len(agent.conversation_history.turns(agent)) == 2
    _on_a_thread(agent.close)


def test_many_agents_record_their_own_conversations_at_once():
    import threading

    agents = [_agent([f"answer {i}"]) for i in range(8)]
    for agent in agents:
        agent.start_session_history()
    threads = [
        threading.Thread(target=agent.process_query, args=(f"question {i}",))
        for i, agent in enumerate(agents)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    for i, agent in enumerate(agents):
        (turn,) = agent.conversation_history.turns(agent)
        assert turn[0]["content"] == f"question {i}"
        assert turn[-1]["content"] == f"answer {i}"


def test_a_history_path_that_cannot_be_opened_says_which_and_why(tmp_path):
    agent = _agent()

    with pytest.raises(RuntimeError, match="Could not open a session history at"):
        agent.start_session_history(tmp_path)  # a folder, not a file

    assert agent.conversation_history == []


def test_a_file_that_is_not_a_history_is_refused(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("these are not the rows you are looking for " * 50)
    agent = _agent()

    with pytest.raises(RuntimeError, match="Could not open a session history at"):
        agent.start_session_history(path)


# ---------------------------------------------------------------------------
# Mid-turn follow-ups, the interrupted marker, thin schemas
# ---------------------------------------------------------------------------


def _tool_call(name, args):
    import json

    return json.dumps(
        {
            "__tool_calls__": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
            "finish_reason": "tool_calls",
        }
    )


def test_a_follow_up_sent_during_a_turn_reaches_the_model():
    agent = _agent([_tool_call(_TOOL, {"term": "x", "limit": 1}), "Done."])
    accepted = []
    real = agent._execute_tool

    def run_and_queue(name, args):
        accepted.append(agent.queue_followup("also include totals"))
        return real(name, args)

    agent._execute_tool = run_and_queue

    result = agent.process_query("look x up")

    assert accepted == [True]
    assert "also include totals" in str(agent.sent.call_args_list[1])
    assert "unread_followups" not in result


def test_a_follow_up_with_no_turn_running_is_refused():
    agent = _agent()
    assert agent.queue_followup("hello") is False
    assert agent._followup_queue is None


def test_a_follow_up_nobody_read_comes_back_in_the_result():
    agent = _agent()

    def impl(*_args, **_kwargs):
        agent.queue_followup("too late")
        return {"status": "success", "result": "Done.", "model_messages": []}

    agent._process_query_impl = impl

    result = agent.process_query("question")

    assert result["unread_followups"] == ["too late"]
    assert agent._followup_queue is None
    assert agent.take_unread_followups() == []


@pytest.mark.parametrize("failure", ["turn", "record", "prepare", "cleanup"])
def test_unread_follow_ups_survive_a_failed_turn_once(failure, monkeypatch):
    monkeypatch.setattr("gaia.agents.base.history.history_budget", lambda *_: 8192)
    agent = _agent()
    history = agent.start_session_history()
    error = OSError("synthetic failure")

    def impl(*_args, **_kwargs):
        assert agent.queue_followup("already taken")
        assert agent._drain_followups([], []) == 1
        assert agent.queue_followup("one")
        assert agent.queue_followup("two")
        if failure == "turn":
            raise error
        return {"status": "success", "result": "Done."}

    agent._process_query_impl = impl
    if failure == "record":
        history.record = MagicMock(side_effect=error)
    elif failure == "prepare":
        # The first prepare precedes the turn. The second refreshes the saved view.
        history.prepare = MagicMock(side_effect=[None, error])
    elif failure == "cleanup":
        agent._run_turn_end_hooks = MagicMock(side_effect=error)

    with pytest.raises(RuntimeError if failure == "record" else OSError) as exc:
        agent.process_query("question")

    assert (exc.value.__cause__ if failure == "record" else exc.value) is error
    assert agent._followup_queue is None
    assert agent.take_unread_followups() == ["one", "two"]
    assert agent.take_unread_followups() == []
    agent.close()


def test_unread_follow_ups_are_not_replayed_or_replaced_by_later_turns():
    agent = _agent()
    messages = iter(["first", "second", "third"])

    def impl(*_args, **_kwargs):
        assert agent._drain_followups([], []) == 0
        message = next(messages)
        assert agent.queue_followup(message)
        if message != "third":
            raise RuntimeError("retry")
        return {"status": "success", "result": "Done."}

    agent._process_query_impl = impl
    for _ in range(2):
        with pytest.raises(RuntimeError, match="retry"):
            agent.process_query("question")
    assert agent.process_query("question")["unread_followups"] == ["third"]
    assert agent.take_unread_followups() == ["first", "second"]
    assert agent.take_unread_followups() == []


def test_a_send_at_turn_end_is_returned_before_detaching_the_queue():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock

    agent = _agent()
    putting = Event()
    finishing = Event()
    guard = Lock()

    class ObserveCleanup:
        def __enter__(self):
            if putting.is_set():
                finishing.set()
            guard.acquire()

        def __exit__(self, *_):
            guard.release()

    agent._followup_lock = ObserveCleanup()

    def impl(*_args, **_kwargs):
        pending = agent._followup_queue
        put = pending.put

        def pause_put(*args, **kwargs):
            putting.set()
            assert finishing.wait(timeout=5)
            return put(*args, **kwargs)

        pending.put = pause_put
        sends.append(pool.submit(agent.queue_followup, "keep this line"))
        assert putting.wait(timeout=5)
        return {"status": "success", "result": "Done."}

    agent._process_query_impl = impl
    sends = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            result = agent.process_query("go")
        finally:
            finishing.set()
    assert sends[0].result() is True
    assert result["unread_followups"] == ["keep this line"]
    assert not agent.queue_followup("next turn")


def test_a_full_host_queue_refuses_a_follow_up_without_blocking():
    import queue

    class NonBlockingOnly(queue.Queue):
        def put(self, item, block=True, timeout=None):
            assert not block, "a blocking put would hang on the full host queue"
            super().put(item, block=block, timeout=timeout)

    agent = _agent()
    agent._followup_queue = NonBlockingOnly(maxsize=1)
    assert agent.queue_followup("first")
    assert not agent.queue_followup("second")
    assert agent._followup_queue.get_nowait() == "first"


def test_a_host_can_attach_an_inbox_before_initializing_the_agent():
    from gaia.ui import followups

    agent = _PlainAgent.__new__(_PlainAgent)
    session = "before-agent-init"
    taken = []
    inbox = followups.open_inbox(session, agent, taken.append)
    try:
        assert followups.deliver(session, "from the host")
        assert agent.take_unread_followups() == []
    finally:
        unread = followups.close_inbox(session, agent, inbox)
        followups.forget(session)
    assert unread == ["from the host"]
    assert taken == []
    assert not agent.queue_followup("turn over")


def test_a_failed_turn_leaves_the_hosts_unread_follow_ups_alone():
    import queue

    agent = _agent()
    mine = agent._followup_queue = queue.Queue()

    def impl(*_args, **_kwargs):
        assert agent.queue_followup("host message")
        raise RuntimeError("retry")

    agent._process_query_impl = impl
    with pytest.raises(RuntimeError, match="retry"):
        agent.process_query("question")

    assert agent.take_unread_followups() == []
    assert agent._followup_queue is mine
    assert mine.get_nowait() == "host message"


def test_a_hosts_own_follow_up_queue_is_left_in_place():
    import queue

    agent = _agent(["Done."])
    mine = queue.Queue()
    agent._followup_queue = mine

    result = agent.process_query("question")

    assert agent._followup_queue is mine
    assert "unread_followups" not in result


def test_a_running_turn_is_saved_as_interrupted_until_it_ends():
    from gaia.agents.base.history import INTERRUPTED_NOTE

    agent = _agent(["Paris."])
    history = agent.start_session_history()
    seen = {}
    real_begin = history.begin

    def begin(messages):
        seen["stand_in"] = messages
        return real_begin(messages)

    history.begin = begin

    agent.process_query("Capital of France?")

    assert seen["stand_in"] == [
        {"role": "user", "content": "Capital of France?"},
        {"role": "assistant", "content": INTERRUPTED_NOTE},
    ]
    (turn,) = history.turns(agent)
    assert turn[-1]["content"] == "Paris."


def test_the_note_joins_a_reply_already_there():
    from gaia.agents.base.history import INTERRUPTED_NOTE, with_interrupted_note

    noted = with_interrupted_note(
        [{"role": "user", "content": "q"}, {"role": "assistant", "content": "Half an "}]
    )
    assert noted[-1]["content"] == f"Half an\n\n{INTERRUPTED_NOTE}"
    assert len(noted) == 2


def test_thin_tool_schemas_is_a_constructor_switch():
    agent = _agent(thin_tool_schemas=True)

    assert agent._thin_tool_schemas() is True
    result = agent._execute_tool(_TOOL, {"term": "x"})
    assert result["tool_docs"].startswith(f"[Tool docs: {_TOOL}]")
    assert _agent()._thin_tool_schemas() is False


# ---------------------------------------------------------------------------
# System tools as a mixin
# ---------------------------------------------------------------------------


def test_any_agent_can_compose_the_system_tools():
    from gaia.agents.registry import KNOWN_TOOLS
    from gaia.agents.tools.system_tools import SystemToolsMixin

    class _SystemAgent(Agent, SystemToolsMixin):
        def _get_system_prompt(self) -> str:
            return "test"

        def _register_tools(self) -> None:
            self.register_system_tools()

    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _SystemAgent(silent_mode=True, skip_lemonade=True)

    desktop_tools = {
        "read_clipboard",
        "write_clipboard",
        "notify_desktop",
        "list_windows",
    }
    assert desktop_tools <= set(agent._tools_registry)
    for name in desktop_tools:
        assert agent._tool_requires_confirmation(name), name
    with (
        patch("gaia.agents.tools.system_tools.get_processor_name", return_value="CPU"),
        patch.object(lemonade_client, "LemonadeClient") as client,
    ):
        client.return_value.get_system_info.return_value = {"devices": {}}
        info = agent._tools_registry["get_system_info"]["function"]()
    assert info["status"] == "success" and info["os"]
    assert info["cpu_model"] == "CPU"
    assert KNOWN_TOOLS["system"] == (
        "gaia.agents.tools.system_tools",
        "SystemToolsMixin",
    )


# ---------------------------------------------------------------------------
# gaia chat --agent
# ---------------------------------------------------------------------------


class _CliAgent:
    def __init__(self):
        self.calls = []
        self.console = MagicMock()

    def start_session_history(self):
        self.calls.append("history")

    def process_query(self, text, trace=False):
        self.calls.append(text)
        return {"status": "success"}

    def close(self):
        self.calls.append("close")


def _run_cli(monkeypatch, typed, **kwargs):
    from gaia import cli

    agent = _CliAgent()
    registry = SimpleNamespace(create_agent=lambda agent_id, **kw: agent)
    lines = iter(typed)
    monkeypatch.setattr("builtins.input", lambda *_: next(lines))
    code = cli._run_registered_agent("mine", kwargs, registry)
    return code, agent.calls


def test_an_interactive_cli_chat_remembers_and_closes(monkeypatch):
    code, calls = _run_cli(monkeypatch, ["hi", "and again", "/quit"])

    assert code == 0
    assert calls == ["history", "hi", "and again", "close"]


def test_a_one_shot_cli_run_closes_without_a_history(monkeypatch):
    code, calls = _run_cli(monkeypatch, [], query="just this")

    assert code == 0
    assert calls == ["just this", "close"]


@pytest.mark.parametrize("existing", [False, True])
def test_interactive_cli_keeps_earlier_lines_and_an_existing_store(
    monkeypatch, existing
):
    from gaia import cli

    agent = _agent(["A green door.", "Still green."])
    if existing:
        agent.start_session_history()
    lines = iter(["What do you see?", "What color was it?", "/quit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(lines))
    registry = SimpleNamespace(create_agent=lambda *a, **kw: agent)
    with patch.object(
        agent, "start_session_history", wraps=agent.start_session_history
    ) as start:
        assert cli._run_registered_agent("mine", {}, registry) == 0
    assert start.call_count == (0 if existing else 1)
    assert "A green door." in str(agent.sent.call_args_list[1])
    assert agent._owned_history is None


def test_listing_cli_tools_releases_the_agent_even_on_failure():
    from gaia import cli

    agent = _CliAgent()
    agent.list_tools = MagicMock(side_effect=ValueError("bad tool"))
    registry = SimpleNamespace(create_agent=lambda *a, **kw: agent)
    with pytest.raises(ValueError, match="bad tool"):
        cli._run_registered_agent("mine", {"list_tools": True}, registry)
    assert agent.calls == ["close"]
