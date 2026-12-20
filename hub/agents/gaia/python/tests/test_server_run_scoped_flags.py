# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``/query``'s run-scoped fields (contract 2.32): the ``gaia -p`` flags.

On an installed GAIA, ``gaia -p`` runs its turn on this sidecar. These drive
the real app with a scripted agent and check each flag's effect on the run, not
just that the request was accepted: the time limit stops the turn, a withheld
tool is not offered, and a permission override approves a gated call for that
run alone. Agent UI chats share this sidecar, so the override must never reach
a session.
"""

from __future__ import annotations

import json
import threading
import time
import types
import uuid
from unittest.mock import patch

import pytest
import requests

pytest.importorskip("gaiapy")

from fastapi.testclient import TestClient  # noqa: E402
from gaia_reference import server as server_mod  # noqa: E402
from gaia_reference import session_registry as sr  # noqa: E402
from gaiapy import caller_auth  # noqa: E402

from gaia import print_mode  # noqa: E402
from gaia.agents.base.agent import Agent  # noqa: E402
from gaia.agents.base.console import (  # noqa: E402
    cli_refusal_message,
    cli_skipped_step_note,
)
from gaia.daemon import agent_query  # noqa: E402
from gaia.print_mode import NO_SKILLS_NOTE, NO_WEB_NOTE  # noqa: E402

_BASE_URL = "http://127.0.0.1:8141"
_TOKEN = "test-caller-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}

_TOOLS = (
    "read_file",
    "write_file",
    "run_shell_command",
    "search_web",
    "fetch_page",
    "list_skills",
    "load_skill",
)


class _ToolAgent:
    """GaiaAgent's tool gate and loop seams, with no model behind them."""

    #: (tool, args) the turn asks approval for before answering.
    gated_call = None
    #: Spin until the turn's cancel fires, as the loop does between steps.
    wait_for_stop = False
    #: Park the turn here, deaf to the stop, like a model call in flight.
    hang = None
    #: (tool, result, gated) calls run through a real Agent's tool path, then
    #: :attr:`answer` is the turn's answer.
    script = None
    answer = "2305843009213693951"

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.console = None
        self.conversation_history = []
        self._cancel_event = None
        self._tools_registry = {name: {} for name in _TOOLS}
        self._denied_tool_patterns = ()
        self._learned_skills_enabled = True
        self.time_limit_s = None
        self.queries: list = []
        self.offered = None
        self.approved = None
        self.closed = 0

    deny_tools = Agent.deny_tools

    def get_tools_info(self):
        return dict(self._tools_registry)

    def rebuild_system_prompt(self):
        pass

    def time_limit_abandoned_result(self, message):
        return {
            "status": "incomplete",
            "result": message,
            "time_limit_reached": True,
            "steps_taken": 1,
        }

    def process_query(self, query, max_steps=None):
        self.queries.append(query)
        self.offered = sorted(
            n for n in self._tools_registry if Agent._tool_permitted(self, n)
        )
        if self.hang is not None:
            self.hang.wait(timeout=20)
        if self.wait_for_stop:
            deadline = time.monotonic() + 10
            while not self._cancel_event.is_set() and time.monotonic() < deadline:
                time.sleep(0.02)
            return {
                "status": "incomplete",
                "result": self._cancel_event.message or "no stop",
                "time_limit_reached": True,
            }
        if self.script is not None:
            self.results = _run_script(self.console, self.script)
            return {"answer": self.answer}
        if self.gated_call is not None:
            tool, args = self.gated_call
            self.approved = self.console.confirm_tool_execution(tool, args)
            return {"answer": f"approved={self.approved}"}
        return {"answer": "done"}

    def close(self):
        self.closed += 1


def _run_script(console, script):
    """Run *script* through the base Agent's real gate and success tracking."""

    class _Real(Agent):
        def _get_system_prompt(self):
            return "test"

        def _register_tools(self):
            pass

        def load_declared_skills(self, *args, **kwargs):
            # This module sits under the flagship's manifest; a bare Agent needs none.
            return {}

    with patch("gaia.agents.base.agent.AgentSDK"):
        real = _Real(silent_mode=True, skip_lemonade=True)
    real.streaming = False
    real.console = console
    results = []
    for tool, result, gated in script:
        real._tools_registry[tool] = {
            "name": tool,
            "function": lambda _result=result, **_: _result,
            "description": tool,
            "parameters": {},
            "requires_confirmation": gated,
        }
        results.append(real._execute_tool_timed(tool, {}))
    return results


@pytest.fixture
def built(monkeypatch):
    caller_auth.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.TOKEN_ENV_VAR, _TOKEN)
    monkeypatch.delenv("GAIA_AUTO_APPROVE_TOOLS", raising=False)
    agents: list = []

    def build(**kw):
        agents.append(_ToolAgent(**kw))
        return agents[-1]

    monkeypatch.setattr(server_mod, "build_query_agent", build)
    monkeypatch.setattr(sr, "build_session_agent", build)
    sr.registry.clear()
    server_mod._registry = server_mod._RunRegistry()
    try:
        yield TestClient(
            server_mod.build_app(), base_url=_BASE_URL, headers=_AUTH
        ), agents
    finally:
        sr.registry.clear()
        server_mod._registry = server_mod._RunRegistry()
        caller_auth.reset()


def _query(client, **fields):
    body = {"query": "make the file", "run_id": str(uuid.uuid4()), "context": []}
    body.update(fields)
    return client.post("/v1/gaia/query", json=body)


def _events(response):
    return [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def _final(response):
    assert response.status_code == 200, response.text
    events = _events(response)
    assert events[-1]["type"] == "final", events
    return events[-1]


_WRITE = ("write_file", {"file_path": "/tmp/greeting.txt", "content": "hi"})


def test_the_contract_advertises_the_run_scoped_fields():
    major, minor = (int(x) for x in server_mod.API_VERSION.split(".")[:2])
    assert (major, minor) >= (2, 32)
    for field in server_mod.RUN_SCOPED_FIELDS:
        assert field in server_mod.QueryRequest.model_fields


# --- permissions ----------------------------------------------------------


def test_without_an_override_a_headless_gated_call_is_refused_naming_the_flag(
    built, monkeypatch
):
    client, agents = built
    monkeypatch.setattr(_ToolAgent, "gated_call", _WRITE)
    final = _final(_query(client, surface="cli", can_answer_questions=False))
    assert final["failed"] is True
    # The CLI's remedy, not "a surface that supports confirmation".
    assert "--dangerously-skip-permissions" in final["answer"]
    assert "surface that supports confirmation" not in final["answer"]
    assert agents[-1].approved is False


def test_a_path_prompt_names_full_access_not_the_pre_approval_flag(built, monkeypatch):
    client, _ = built
    monkeypatch.setattr(
        _ToolAgent, "gated_call", ("allow_path_access", {"path": "/elsewhere"})
    )
    final = _final(
        _query(client, surface="cli", can_answer_questions=False, skip_permissions=True)
    )
    assert "--full-access" in final["answer"]
    assert "--dangerously-skip-permissions" not in final["answer"]


@pytest.mark.parametrize(
    "flag, unguarded", [("skip_permissions", False), ("full_access", True)]
)
def test_a_permission_override_runs_the_gated_call_without_asking(
    built, monkeypatch, flag, unguarded
):
    client, agents = built
    monkeypatch.setattr(_ToolAgent, "gated_call", _WRITE)
    final = _final(_query(client, can_answer_questions=False, **{flag: True}))
    assert final["answer"] == "approved=True"
    assert not final.get("failed")
    handler = agents[-1].console
    assert handler.auto_approve_gated_tools is True
    # Only --full-access lifts the shell guardrails, as in-process.
    assert handler.full_access is unguarded


@pytest.mark.parametrize("flag", ["skip_permissions", "full_access"])
def test_an_override_needs_an_authenticated_caller(monkeypatch, flag):
    """As /sessions/{id}/bypass: a sidecar with no token can't tell callers apart."""
    caller_auth.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    agents: list = []
    monkeypatch.setattr(
        server_mod, "build_query_agent", lambda **kw: agents.append(kw) or _ToolAgent()
    )
    try:
        client = TestClient(server_mod.build_app(), base_url=_BASE_URL)
        response = _query(client, **{flag: True})
    finally:
        caller_auth.reset()
    assert response.status_code == 403
    assert "caller authentication" in response.text
    assert agents == []


def test_skip_permissions_alone_never_widens_the_file_scope(built, monkeypatch):
    client, agents = built
    monkeypatch.setattr(
        _ToolAgent, "gated_call", ("allow_path_access", {"path": "/elsewhere"})
    )
    final = _final(_query(client, can_answer_questions=False, skip_permissions=True))
    assert final["failed"] is True
    assert agents[-1].approved is False


@pytest.mark.parametrize("flag", sorted(server_mod.RUN_SCOPED_FIELDS))
def test_a_run_scoped_field_is_refused_on_a_session(built, flag):
    client, agents = built
    value = {
        "time_limit": 30,
        "disallowed_tools": ["write_file"],
    }.get(flag, True)
    response = _query(client, session_id="chat-1", **{flag: value})
    assert response.status_code == 422
    assert "one-shot" in response.text
    assert agents == []


def test_an_override_never_reaches_a_session_that_runs_after_it(built, monkeypatch):
    client, agents = built
    monkeypatch.setattr(_ToolAgent, "gated_call", _WRITE)
    assert _final(_query(client, full_access=True))["answer"] == "approved=True"

    chat = _final(_query(client, session_id="chat-1", can_answer_questions=False))
    assert chat["failed"] is True
    assert agents[-1].approved is False
    session = sr.registry.get("chat-1")
    assert session.permissions.full_access is False
    assert session.agent.console.auto_approve_gated_tools is False


def test_an_override_never_reaches_a_session_running_alongside_it(built, monkeypatch):
    client, agents = built
    monkeypatch.setattr(_ToolAgent, "gated_call", _WRITE)
    hold = threading.Event()
    monkeypatch.setattr(_ToolAgent, "hang", hold)
    one_shot: dict = {}

    def run_one_shot():
        one_shot["final"] = _final(_query(client, full_access=True))

    worker = threading.Thread(target=run_one_shot)
    worker.start()
    deadline = time.monotonic() + 5
    while not agents and time.monotonic() < deadline:
        time.sleep(0.01)
    # The chat's turn needs no hold; only the one-shot parks.
    monkeypatch.setattr(_ToolAgent, "hang", None)
    try:
        chat = _final(_query(client, session_id="chat-1", can_answer_questions=False))
    finally:
        hold.set()
        worker.join(timeout=10)
    assert chat["failed"] is True
    assert agents[-1].approved is False
    assert one_shot["final"]["answer"] == "approved=True"


# --- gaia -p: an answer reached after a denied step -----------------------

_OK = {"status": "success"}
_DENIED_SHELL = ("run_shell_command", _OK, True)
_CALC = ("calculate", _OK, False)
_ANSWER = "2305843009213693951"


def _cli_run(client, monkeypatch, script, **fields):
    monkeypatch.setattr(_ToolAgent, "script", script)
    response = _query(client, surface="cli", can_answer_questions=False, **fields)
    assert response.status_code == 200, response.text
    return _events(response)


def test_a_tool_that_succeeds_after_a_denial_keeps_the_answer(built, monkeypatch):
    client, agents = built
    events = _cli_run(client, monkeypatch, [_DENIED_SHELL, _CALC])
    final = events[-1]
    assert agents[-1].results[0]["status"] == "denied"  # the gate really fired
    assert final["type"] == "final" and not final.get("failed")
    assert final["answer"] == (
        f"{_ANSWER}\n\n{cli_skipped_step_note('run_shell_command')}"
    )
    # Denied in place: no prompt nobody can answer, and the run went on.
    assert not any(e["type"] == "needs_confirmation" for e in events)


def test_a_denial_with_no_tool_after_it_is_still_a_refusal(built, monkeypatch):
    client, _ = built
    final = _cli_run(client, monkeypatch, [_DENIED_SHELL])[-1]
    assert final["failed"] is True
    assert final["answer"] == cli_refusal_message("run_shell_command")


def test_a_success_before_the_denial_is_no_recovery(built, monkeypatch):
    client, _ = built
    final = _cli_run(client, monkeypatch, [_CALC, _DENIED_SHELL])[-1]
    assert final["failed"] is True
    assert final["answer"] == cli_refusal_message("run_shell_command")


@pytest.mark.parametrize(
    "after",
    [
        {"status": "error", "error": "boom"},
        {"status": "denied"},
        {"status": "success", "exit_code": 2},
        {"success": False, "error": "nope"},
        "Error: the command failed",
    ],
    ids=["error", "denied", "nonzero-exit", "success-false", "plain-error"],
)
def test_a_failed_call_after_the_denial_is_no_recovery(built, monkeypatch, after):
    client, _ = built
    script = [_DENIED_SHELL, ("calculate", after, False)]
    final = _cli_run(client, monkeypatch, script)[-1]
    assert final["failed"] is True
    assert final["answer"] == cli_refusal_message("run_shell_command")


def test_a_new_denial_after_a_recovery_decides(built, monkeypatch):
    client, _ = built
    script = [_DENIED_SHELL, _CALC, ("write_file", _OK, True)]
    final = _cli_run(client, monkeypatch, script)[-1]
    assert final["failed"] is True
    assert final["answer"] == cli_refusal_message("write_file")


def test_the_note_names_the_last_of_several_denials(built, monkeypatch):
    client, _ = built
    script = [("write_file", _OK, True), _DENIED_SHELL, _CALC]
    final = _cli_run(client, monkeypatch, script)[-1]
    assert not final.get("failed")
    assert final["answer"].endswith(cli_skipped_step_note("run_shell_command"))
    assert "write_file" not in final["answer"]


def test_a_blank_answer_after_recovery_is_not_a_success(built, monkeypatch):
    client, _ = built
    monkeypatch.setattr(_ToolAgent, "answer", "   ")
    terminal = _cli_run(client, monkeypatch, [_DENIED_SHELL, _CALC])[-1]
    assert terminal["type"] == "error" or terminal.get("failed") is True


def test_a_cli_run_with_no_denial_is_untouched(built, monkeypatch):
    client, _ = built
    final = _cli_run(client, monkeypatch, [_CALC])[-1]
    assert final["answer"] == _ANSWER
    assert not final.get("failed")


def test_a_path_denial_then_a_recovery_names_full_access(built, monkeypatch):
    client, _ = built
    script = [("allow_path_access", _OK, True), _CALC]
    final = _cli_run(client, monkeypatch, script, skip_permissions=True)[-1]
    assert not final.get("failed")
    assert final["answer"].endswith(cli_skipped_step_note("allow_path_access"))
    assert "--full-access" in final["answer"]
    assert "--dangerously-skip-permissions" not in final["answer"]


def test_skip_permissions_runs_the_gated_call_with_no_note(built, monkeypatch):
    client, agents = built
    script = [_DENIED_SHELL, _CALC]
    final = _cli_run(client, monkeypatch, script, skip_permissions=True)[-1]
    assert agents[-1].results[0] == _OK
    assert final["answer"] == _ANSWER


def test_a_recovered_run_cut_by_the_time_limit_stays_incomplete(built, monkeypatch):
    client, _ = built
    monkeypatch.setattr(
        _ToolAgent,
        "process_query",
        lambda self, query, max_steps=None: {
            "answer": "partial",
            "time_limit_reached": True,
            "denied": _run_script(self.console, [_DENIED_SHELL, _CALC]),
        },
    )
    response = _query(client, surface="cli", can_answer_questions=False, time_limit=60)
    final = _final(response)
    assert final["time_limit_reached"] is True
    assert final["answer"] == "partial"
    assert not final.get("failed")


@pytest.mark.parametrize("surface", [None, "tui", "agent_ui"])
def test_other_surfaces_still_end_a_one_shot_at_the_prompt(built, monkeypatch, surface):
    client, _ = built
    monkeypatch.setattr(_ToolAgent, "gated_call", _WRITE)
    fields = {"can_answer_questions": False}
    if surface is not None:
        fields["surface"] = surface
    events = _events(_query(client, **fields))
    assert any(e["type"] == "needs_confirmation" for e in events)
    assert events[-1]["failed"] is True
    assert "surface that supports confirmation" in events[-1]["answer"]


class _Streamed:
    """A TestClient response, read the way the relay reads a requests stream."""

    def __init__(self, response):
        self.status_code = response.status_code
        self._text = response.text

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self, decode_unicode=False):
        return iter(self._text.splitlines())


@pytest.mark.parametrize(
    "script, is_error",
    [([_DENIED_SHELL, _CALC], False), ([_DENIED_SHELL], True)],
    ids=["recovered", "refused"],
)
def test_gaia_p_over_the_relay_judges_a_denial_as_in_process(
    built, monkeypatch, tmp_path, script, is_error
):
    client, _ = built
    sent = []

    def _post(url, json=None, **_):
        sent.append(json)
        return _Streamed(client.post(url[len(_BASE_URL) :], json=json))

    monkeypatch.setattr(
        agent_query.client,
        "ensure_agent",
        lambda agent_id: types.SimpleNamespace(base_url=_BASE_URL, token=_TOKEN),
    )
    monkeypatch.setattr(requests, "post", _post)
    monkeypatch.setattr(_ToolAgent, "script", script)
    monkeypatch.chdir(tmp_path)
    record = print_mode._relay_turn(
        "What is 2**61 - 1?",
        model=None,
        verbose=False,
        max_steps=None,
        skip_permissions=False,
        full_access=False,
        base_url=None,
    )
    assert (sent[0]["surface"], sent[0]["can_answer_questions"]) == ("cli", False)
    assert record["is_error"] is is_error
    if is_error:
        assert record["error"] == cli_refusal_message("run_shell_command")
    else:
        assert record["result"] == (
            f"{_ANSWER}\n\n{cli_skipped_step_note('run_shell_command')}"
        )


# --- tool restrictions ----------------------------------------------------


def test_disallowed_tools_are_not_offered_and_are_reported(built):
    client, agents = built
    final = _final(_query(client, disallowed_tools=["write_file", "run_shell_*"]))
    assert "write_file" not in agents[-1].offered
    assert "run_shell_command" not in agents[-1].offered
    assert "read_file" in agents[-1].offered
    assert final["withheld_tools"] == ["run_shell_command", "write_file"]


def test_a_disallowed_pattern_matching_no_tool_is_a_loud_400(built):
    client, agents = built
    response = _query(client, disallowed_tools=["no_such_tool"])
    assert response.status_code == 400
    assert "No tool matches no_such_tool" in response.text
    # The one-shot agent built for it is torn down, not leaked.
    assert agents[-1].closed == 1


def test_no_web_withholds_the_web_tools_and_tells_the_model(built):
    client, agents = built
    final = _final(_query(client, no_web=True))
    agent = agents[-1]
    assert "search_web" not in agent.offered and "fetch_page" not in agent.offered
    assert "write_file" in agent.offered
    assert agent.queries == ["make the file" + NO_WEB_NOTE]
    assert set(final["withheld_tools"]) == {"search_web", "fetch_page"}


def test_no_skills_turns_skill_discovery_off_and_withholds_the_skill_tools(built):
    client, agents = built
    _final(_query(client, no_skills=True))
    agent = agents[-1]
    assert agent.kwargs["skill_discovery"] is False
    assert agent.kwargs["skill_suggestions"] is False
    assert agent._learned_skills_enabled is False
    assert "load_skill" not in agent.offered and "list_skills" not in agent.offered
    assert agent.queries == ["make the file" + NO_SKILLS_NOTE]


def test_an_unrestricted_run_offers_every_tool(built):
    client, agents = built
    final = _final(_query(client))
    assert agents[-1].offered == sorted(_TOOLS)
    assert "withheld_tools" not in final
    assert "skill_discovery" not in agents[-1].kwargs


def test_cli_denial_verdict_attaches_all_skipped_tools_on_recovery():
    from gaia_reference import server

    from gaia.agents.base.console import SilentConsole

    handler = SilentConsole()
    handler.deny_tool_execution("run_shell_command", "no", unattended=True)
    handler.deny_tool_execution("write_file", "no", unattended=True)
    handler.note_tool_succeeded()

    final = server._cli_denial_verdict({"type": "final", "answer": "done"}, handler)
    assert final.get("failed") is not True
    assert final["skipped_tools"] == ["run_shell_command", "write_file"]
    assert "'write_file'" in final["answer"]


# --- time limit -----------------------------------------------------------


def test_the_time_limit_stops_the_turn_and_final_says_so(built, monkeypatch):
    client, agents = built
    monkeypatch.setattr(_ToolAgent, "wait_for_stop", True)
    started = time.monotonic()
    final = _final(_query(client, time_limit=1))
    assert time.monotonic() - started < 5
    assert agents[-1].time_limit_s == 1
    assert final["time_limit_reached"] is True
    assert "1-second time limit" in final["answer"]


def test_a_turn_deaf_to_the_stop_is_abandoned_past_the_grace(built, monkeypatch):
    client, _ = built
    hold = threading.Event()
    monkeypatch.setattr(_ToolAgent, "hang", hold)
    monkeypatch.setattr(server_mod, "_HARD_STOP_GRACE_S", 0.3)
    started = time.monotonic()
    try:
        final = _final(_query(client, time_limit=1))
    finally:
        hold.set()
    assert time.monotonic() - started < 5
    assert final["time_limit_reached"] is True
    assert "time limit" in final["answer"]


def test_a_run_with_no_time_limit_has_none(built):
    client, agents = built
    final = _final(_query(client))
    assert agents[-1].time_limit_s is None
    assert "time_limit_reached" not in final


def test_a_time_limit_must_be_positive(built):
    client, _ = built
    assert _query(client, time_limit=0).status_code == 422
