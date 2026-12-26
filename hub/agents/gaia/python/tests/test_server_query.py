# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run lifecycle on ``POST /v1/gaia/query``.

Every test here drives the real ``build_app()`` over HTTP with a scripted agent
injected at the two construction seams. A mocked route would prove the handler
was called; only the real app proves a one-shot agent is actually torn down, a
duplicate ``run_id`` is actually refused, and the SSE contract still ends each
run with exactly one terminal event.

What these pin, and the bug each one caught:

* **One-shot teardown** — ``/query`` without a ``session_id`` built an agent that
  nothing ever closed, so a host issuing one-shot queries accumulated a RAG/vector
  index, a scratchpad DB handle and an HTTP session per request until the process
  died.
* **Duplicate run_id** — the run table took the newer run over the older one, so
  the older became uncancellable and either stream's teardown dropped the other's
  entry. ``run_id`` is client-minted, so a client bug reaches this.
* **Per-turn model** — a retained session ignored a changed ``model``, answering
  on the old one with no error at all.
* **Cancel before start** — ``run_id`` is minted before the POST, so a cancel can
  legitimately arrive first; it used to be dropped and the run proceeded.
* **Unsafe session_id** — an id that can't be a session file name (``../x``,
  ``a:b``) came back as a 500; it is the caller's error and must be a 400.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from unittest import mock

import pytest

pytest.importorskip("gaiapy")

from fastapi.testclient import TestClient  # noqa: E402
from gaia_reference import server as server_mod  # noqa: E402
from gaia_reference import session_registry as sr  # noqa: E402
from gaiapy import caller_auth  # noqa: E402

_BASE_URL = "http://127.0.0.1:8141"
_TOKEN = "test-caller-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


class _ScriptedAgent:
    """Stands in for GaiaAgent: identity, teardown, and a scriptable loop."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = 0
        self.console = None
        self.conversation_history = []
        self.loaded_skills = {}
        self._cancel_event = None
        self.saw_cancelled = None
        self.raise_on_query = False
        self.block = None  # optional threading.Event to park the loop on
        self.approved = None  # outcome of a gated_call, once answered
        self.streaming = False  # GaiaAgentConfig's default

    #: When set, the run is stopped part-way through its streamed answer.
    stop_midway = False

    #: When set, the loop asks for approval of this (tool, args) before
    #: answering — the real handler emits needs_confirmation and blocks the
    #: agent thread, exactly as the base loop does for a gated tool.
    gated_call = None

    #: When set, the loop calls this (tool, result) before answering, the way
    #: the base loop reports a tool's result to the console.
    tool_call = None

    def process_query(self, query, max_steps=None):
        if self.block is not None:
            self.block.wait(timeout=10)
        if self.tool_call is not None:
            tool, result = self.tool_call
            self.console.print_tool_usage(tool)
            self.console.pretty_print_json({}, title="Arguments")
            self.console.pretty_print_json(result, title="Result")
        if self.gated_call is not None:
            tool, args = self.gated_call
            self.approved = self.console.confirm_tool_execution(tool, args)
            return {"answer": f"approved={self.approved}"}
        # Mirrors the base loop, which checks the flag at its first step
        # boundary — before any model call.
        self.saw_cancelled = bool(
            self._cancel_event is not None and self._cancel_event.is_set()
        )
        if self.raise_on_query:
            raise RuntimeError("scripted failure")
        if self.saw_cancelled:
            return {"answer": "stopped before doing any work"}
        if self.streaming and self.stop_midway:
            # Stop lands mid-generation: the base loop breaks out of the
            # stream and returns no text; the handler flushes its held tail.
            self.console.print_streaming_text("A bicycle ")
            self._cancel_event.set()
            self.console.print_streaming_text('{"answer": "half-wri')
            return {"status": "cancelled", "result": ""}
        if self.streaming:
            # What the base loop does with a streamed model call.
            for piece in ("ans", "wered: ", query):
                self.console.print_streaming_text(piece)
            self.console.print_streaming_text("", end_of_stream=True)
        return {"answer": f"answered: {query}"}

    def close(self):
        self.closed += 1


@pytest.fixture
def switched(monkeypatch):
    """Records every live model switch, in place of a real client swap.

    ``_AgentSession.switch_model`` delegates to the stdio transport's real
    machinery, which builds an LLM client and talks to Lemonade — neither of
    which belongs in a route test.
    """
    calls: list = []

    def fake_switch(self, target):
        calls.append((target,))
        self.model_id = target
        return target

    monkeypatch.setattr(sr._AgentSession, "switch_model", fake_switch)
    return calls


@pytest.fixture
def built(monkeypatch):
    """The real app, with both agent-construction seams scripted.

    Yields a ``(client, agents)`` pair; ``agents`` collects every agent built,
    in construction order, so a test can assert on teardown.
    """
    caller_auth.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    # Full access over HTTP needs caller auth, as the shipped sidecar has.
    monkeypatch.setenv(caller_auth.TOKEN_ENV_VAR, _TOKEN)

    agents: list[_ScriptedAgent] = []

    def build(**kw):
        agent = _ScriptedAgent(**kw)
        agents.append(agent)
        return agent

    monkeypatch.setattr(server_mod, "build_query_agent", build)
    monkeypatch.setattr(sr, "build_session_agent", build)

    sr.registry.clear()
    server_mod._registry = server_mod._RunRegistry()

    client = TestClient(server_mod.build_app(), base_url=_BASE_URL, headers=_AUTH)
    try:
        yield client, agents
    finally:
        sr.registry.clear()
        server_mod._registry = server_mod._RunRegistry()
        caller_auth.reset()


def _body(**overrides):
    payload = {
        "query": "hello",
        "run_id": str(uuid.uuid4()),
        "context": [],
    }
    payload.update(overrides)
    return payload


def _events(response):
    """Parse the canonical events out of an SSE response body."""
    out = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[len("data: ") :]))
    return out


@pytest.mark.parametrize("early_cancel", [False, True])
def test_failed_skill_reload_is_reported_once_in_chat(built, monkeypatch, early_cancel):
    from gaia.skills.errors import SkillNotFoundError

    client, agents = built
    changed = False

    def load_skill(self, name):
        if name == "broken":
            raise SkillNotFoundError("synthetic private path /example/private/SKILL.md")
        self.loaded_skills[name] = object()

    monkeypatch.setattr(
        _ScriptedAgent, "built_settings_changed", lambda self: changed, raising=False
    )
    monkeypatch.setattr(_ScriptedAgent, "load_skill", load_skill, raising=False)

    def turn(**kwargs):
        response = client.post(
            "/v1/gaia/query", json=_body(session_id="loaded", **kwargs)
        )
        assert response.status_code == 200, response.text
        return _events(response)

    def warnings(events):
        return [e for e in events if e.get("level") == "warning"]

    assert not warnings(turn())
    agents[0].loaded_skills.update({"coding": object(), "broken": object()})
    changed = True
    if early_cancel:
        run_id = str(uuid.uuid4())
        client.post(f"/v1/gaia/query/{run_id}/cancel")
        assert not warnings(turn(run_id=run_id))
        assert agents[-1].saw_cancelled is True
        assert len(agents) == 2
        changed = False

    events = turn()
    assert len(agents) == 2
    assert set(agents[-1].loaded_skills) == {"coding"}
    assert warnings(events) == [
        {
            "type": "status",
            "level": "warning",
            "message": "Skill 'broken' was not restored after settings changed: "
            "its files could not be found. Reload it if needed.",
        }
    ]
    assert events[-1]["type"] == "final"
    assert events[-1]["answer"] == "answered: hello"
    changed = False
    assert not warnings(turn())


def _terminals(response):
    from gaia.ui.sse_translation import TERMINAL_TYPES

    return [e for e in _events(response) if e.get("type") in TERMINAL_TYPES]


def _wait_until(predicate, timeout=5.0):
    """Poll for a condition the run thread satisfies after the response ends.

    The stream returns as soon as the done-sentinel lands; teardown happens a
    moment later in the worker thread's ``finally``.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# ---------------------------------------------------------------------------
# Bypass over HTTP (#3373)
#
# Bypass is two grants: skip the confirmation prompt, and lift the shell
# guardrails. A query starts with both off. A chat turns them on only through
# /sessions/{id}/bypass; a one-shot run (``gaia -p``) only through its own body,
# for that run alone. Both need an authenticated caller.
# ---------------------------------------------------------------------------


def test_a_query_runs_with_the_shell_gates_on(built):
    client, agents = built

    r = client.post("/v1/gaia/query", json=_body())

    assert r.status_code == 200, r.text
    assert agents[0].console is not None
    assert agents[0].console.full_access is False


@pytest.mark.parametrize("field", ["full_access", "skip_permissions", "bypass"])
def test_a_session_turn_cannot_ask_for_bypass_in_its_body(built, field):
    """A chat's full access is /sessions/{id}/bypass alone. The body's
    full_access/skip_permissions are a one-shot run's own (``gaia -p``), so a
    request naming a session is refused rather than letting it outlive the turn;
    any other bypass-shaped field is unknown (extra='forbid')."""
    client, agents = built

    r = client.post(
        "/v1/gaia/query", json=_body(session_id=f"s-{uuid.uuid4()}", **{field: True})
    )

    assert r.status_code == 422, r.text
    assert agents == []


def test_session_bypass_is_full_access_shell_included(built):
    """``/sessions/{id}/bypass`` is full access, as over stdio.

    It rides the session's ``PermissionState``, and ``attach`` writes it onto
    each turn's fresh handler: prompts stop and the shell runs any command.
    Turning it off takes both away again.
    """
    client, agents = built
    session_id = f"s-{uuid.uuid4()}"

    assert (
        client.post("/v1/gaia/query", json=_body(session_id=session_id)).status_code
        == 200
    )
    assert agents[0].console.full_access is False, "a session starts in ask"

    r = client.post(f"/v1/gaia/sessions/{session_id}/bypass", json={"enabled": True})
    assert r.status_code == 200, r.text

    assert (
        client.post("/v1/gaia/query", json=_body(session_id=session_id)).status_code
        == 200
    )

    console = agents[0].console
    assert console.auto_approve_gated_tools is True, "bypass must stop the prompts"
    assert console.full_access is True, "bypass must open the shell too"

    r = client.post(f"/v1/gaia/sessions/{session_id}/bypass", json={"enabled": False})
    assert r.status_code == 200, r.text
    assert (
        client.post("/v1/gaia/query", json=_body(session_id=session_id)).status_code
        == 200
    )

    console = agents[0].console
    assert console.auto_approve_gated_tools is False
    assert console.full_access is False


def test_a_query_with_no_session_never_runs_with_full_access(built):
    """Full access belongs to a session; the query body cannot ask for it."""
    client, agents = built

    assert client.post("/v1/gaia/query", json=_body()).status_code == 200

    assert agents[0].console.full_access is False


def _served_paths(app) -> set:
    """Every path the app serves, spelled as a client would call it.

    Read from the OpenAPI schema rather than by walking ``app.routes``.
    FastAPI 0.141 / Starlette 1.7 stopped flattening ``include_router`` into
    that list and leave a lazy ``_IncludedRouter`` carrying neither ``.path``
    nor ``.routes``, so a walk sees only what was declared on the app itself
    and silently misses every mounted route.
    """
    return set(app.openapi()["paths"])


def _declared_paths() -> set:
    """The same surface from the shared router, with the mount prefix applied.

    Checked alongside the schema because the two can disagree: an
    ``include_in_schema=False`` route is served but absent above, and would
    slip a second bypass control past the assertion below.
    """
    prefix = f"/v1/{server_mod.AGENT_ID}"
    return {f"{prefix}{route.path}" for route in server_mod.router.routes}


def test_the_http_transport_exposes_only_the_session_bypass_control():
    """HTTP carries exactly one bypass route, and it is the approval-only one.

    The session endpoint may stop the confirmation prompts; nothing over HTTP
    may lift the shell guardrails. A second bypass route is the shape that
    mistake would take, so pin the set rather than merely forbidding the word —
    a new one fails here instead of shipping.
    """
    served = _served_paths(server_mod.build_app())
    declared = _declared_paths()

    # Guard the guard, on a route the ROUTER contributes. Keying on the
    # "/v1/gaia/" prefix let "/v1/gaia/version" — declared on the app, not the
    # router — satisfy it alone, so the check below passed against an empty set
    # on the FastAPI version CI installs.
    assert "/v1/gaia/query" in served, sorted(served)
    assert "/v1/gaia/query" in declared, sorted(declared)

    for source, paths in (("served", served), ("declared", declared)):
        assert {p for p in paths if "bypass" in p.lower()} == {
            "/v1/gaia/sessions/{session_id}/bypass"
        }, f"unexpected bypass routes in {source}: {sorted(paths)}"


# ---------------------------------------------------------------------------
# One-shot teardown
# ---------------------------------------------------------------------------


def test_a_one_shot_run_closes_its_agent(built):
    """Without this, every session-less /query leaks a whole agent."""
    client, agents = built
    r = client.post("/v1/gaia/query", json=_body())

    assert r.status_code == 200, r.text
    assert len(agents) == 1
    assert _wait_until(lambda: agents[0].closed == 1), "one-shot agent was never closed"


def test_a_one_shot_agent_is_closed_even_when_the_run_raises(built, monkeypatch):
    """The leak must not come back on the failure path."""
    client, agents = built

    def build(**kw):
        agent = _ScriptedAgent(**kw)
        agent.raise_on_query = True
        agents.append(agent)
        return agent

    monkeypatch.setattr(server_mod, "build_query_agent", build)
    r = client.post("/v1/gaia/query", json=_body())

    assert r.status_code == 200, r.text
    assert _wait_until(lambda: agents[0].closed == 1)
    assert len(_terminals(r)) == 1, _events(r)


def test_a_retained_session_agent_is_never_closed_by_the_run(built):
    """The registry owns a session agent; closing it here would hand the next
    turn a dead agent with shut SQLite handles."""
    client, agents = built
    r = client.post("/v1/gaia/query", json=_body(session_id="s-1"))

    assert r.status_code == 200, r.text
    assert len(agents) == 1
    # Give the worker thread the same window the one-shot test allows.
    assert not _wait_until(lambda: agents[0].closed > 0, timeout=0.5)
    assert sr.registry.get("s-1") is not None


def test_one_terminal_event_per_run(built):
    """The frozen contract: exactly one final-or-error, always."""
    client, _ = built
    r = client.post("/v1/gaia/query", json=_body())
    assert len(_terminals(r)) == 1, _events(r)


# ---------------------------------------------------------------------------
# Streamed model calls
#
# The sidecar built its agent with streaming off, so a relayed turn showed
# "Waiting on the model" until the whole answer landed at once, and Stop could
# not cut a model call short. test_relayed_answer_streams.py drives the whole
# hop on a real socket; these pin the route's side of it.
# ---------------------------------------------------------------------------


def test_a_render_tool_result_carries_its_card_type(built, monkeypatch):
    """The sidecar's translator once had no render map, so no card ever drew."""
    client, _ = built
    card = {"kind": "guide", "guideType": "checklist", "title": "Camping"}
    monkeypatch.setattr(
        _ScriptedAgent,
        "tool_call",
        ("guides/show_checklist", {"ok": True, "data": card}),
    )

    r = client.post("/v1/gaia/query", json=_body())

    assert r.status_code == 200, r.text
    (result,) = [e for e in _events(r) if e["type"] == "tool_result"]
    assert result["tool"] == "guides/show_checklist"
    assert result["render"] == "guide"
    assert result["data"] == card


@pytest.mark.parametrize("session_id", [None, "s-stream"])
def test_a_query_streams_its_answer_as_tokens(built, session_id):
    client, agents = built
    body = _body(session_id=session_id) if session_id else _body()

    r = client.post("/v1/gaia/query", json=body)

    assert r.status_code == 200, r.text
    assert agents[0].streaming is True
    events = _events(r)
    types = [e["type"] for e in events]
    deltas = [e["delta"] for e in events if e["type"] == "token"]
    assert "".join(deltas) == "answered: hello", events
    assert types.index("token") < types.index("final"), types


def test_a_retained_session_streams_even_if_its_agent_was_turned_off(built):
    """The flag is set per turn, not trusted from construction."""
    client, agents = built
    assert (
        client.post("/v1/gaia/query", json=_body(session_id="s-2")).status_code == 200
    )
    agents[0].streaming = False

    r = client.post("/v1/gaia/query", json=_body(session_id="s-2"))

    assert len(agents) == 1
    assert any(e["type"] == "token" for e in _events(r)), _events(r)


def test_a_run_stopped_mid_answer_ends_cleanly(built, monkeypatch):
    """A stopped turn ends with the empty final stdio sends, not a "this is a
    bug" error, and the half-written tail flushed at teardown stays off the
    wire."""
    client, _ = built
    monkeypatch.setattr(_ScriptedAgent, "stop_midway", True)

    r = client.post("/v1/gaia/query", json=_body())

    events = _events(r)
    sent = "".join(e["delta"] for e in events if e["type"] == "token")
    assert "half-wri" not in sent, events
    assert _terminals(r) == [{"type": "final", "answer": ""}], events


# ---------------------------------------------------------------------------
# Duplicate run_id
# ---------------------------------------------------------------------------


def test_a_duplicate_in_flight_run_id_is_refused(built):
    """A reused run_id used to overwrite the live run, stranding it."""
    client, _ = built
    run_id = str(uuid.uuid4())

    live = server_mod._QueryRun(run_id, object(), object())
    server_mod._registry.add(live)

    r = client.post("/v1/gaia/query", json=_body(run_id=run_id))

    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert run_id in detail
    assert "fresh UUID" in detail


def test_the_refused_duplicate_leaves_the_live_run_registered(built):
    """The sharp half of the bug: the loser's cleanup dropped the winner's entry,
    which is what made the live run uncancellable."""
    client, _ = built
    run_id = str(uuid.uuid4())
    live = server_mod._QueryRun(run_id, object(), object())
    server_mod._registry.add(live)

    client.post("/v1/gaia/query", json=_body(run_id=run_id))

    assert server_mod._registry.get(run_id) is live


def test_the_refused_duplicate_does_not_leak_its_agent(built):
    """The rejected request still built a one-shot agent; it must be torn down."""
    client, agents = built
    run_id = str(uuid.uuid4())
    server_mod._registry.add(server_mod._QueryRun(run_id, object(), object()))

    r = client.post("/v1/gaia/query", json=_body(run_id=run_id))

    assert r.status_code == 409
    assert len(agents) == 1
    assert agents[0].closed == 1


def test_run_registry_rejects_a_duplicate_directly():
    run_id = str(uuid.uuid4())
    reg = server_mod._RunRegistry()
    reg.add(server_mod._QueryRun(run_id, object(), object()))

    with pytest.raises(server_mod.DuplicateRunError):
        reg.add(server_mod._QueryRun(run_id, object(), object()))


def test_a_reused_run_id_is_fine_once_the_first_run_finished(built):
    """Only an IN-FLIGHT collision is refused — the table is keyed on live runs."""
    client, _ = built
    run_id = str(uuid.uuid4())

    first = client.post("/v1/gaia/query", json=_body(run_id=run_id))
    assert first.status_code == 200
    assert _wait_until(lambda: server_mod._registry.get(run_id) is None)

    second = client.post("/v1/gaia/query", json=_body(run_id=run_id))
    assert second.status_code == 200, second.text


# ---------------------------------------------------------------------------
# Per-turn model on a retained session
# ---------------------------------------------------------------------------


def test_switching_model_on_a_live_session_switches_it(built, switched):
    """It used to answer 409 and tell the caller to start a new session_id.

    That was honest but lossy: a new session throws away the conversation and
    every loaded skill, which is exactly what a retained session is for. The
    stdio transport has always switched in place (``/model``), and the two
    transports must not disagree about what switching a model costs.
    """
    client, agents = built

    first = client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))
    assert first.status_code == 200, first.text

    second = client.post(
        "/v1/gaia/query", json=_body(session_id="s-1", model="model-b")
    )

    assert second.status_code == 200, second.text
    assert switched == [("model-b",)], "the live switch must have been performed"
    # The whole point: the SAME agent, so history and loaded skills survive.
    assert len(agents) == 1


def test_a_switched_session_reports_its_new_model(built, switched):
    """A later turn on the old id must not re-switch, or every turn pays for it."""
    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-b"))
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-b"))

    assert switched == [("model-b",)], "the second turn on model-b must be a no-op"


def test_a_failed_switch_leaves_the_session_on_its_old_model(built, monkeypatch):
    """All-or-nothing: a bad credential must not strand the conversation."""
    client, _ = built

    def explode(self, target):
        raise RuntimeError("ANTHROPIC_API_KEY is not set")

    monkeypatch.setattr(sr._AgentSession, "switch_model", explode)

    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))
    failed = client.post(
        "/v1/gaia/query", json=_body(session_id="s-1", model="claude-opus-5")
    )

    assert failed.status_code == 409, failed.text
    detail = failed.json()["detail"]
    assert "ANTHROPIC_API_KEY" in detail, "the real reason must reach the caller"
    assert "still running" in detail, "the caller must learn nothing was lost"


def test_the_session_survives_a_failed_switch(built, monkeypatch):
    """A 409 must release the run lock, or the session 409s forever after."""
    client, _ = built

    def explode(self, target):
        raise RuntimeError("nope")

    monkeypatch.setattr(sr._AgentSession, "switch_model", explode)
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-b"))

    again = client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))
    assert again.status_code == 200, again.text


def test_the_same_model_across_turns_is_allowed(built):
    client, agents = built
    body = dict(session_id="s-1", model="model-a")
    assert client.post("/v1/gaia/query", json=_body(**body)).status_code == 200
    assert client.post("/v1/gaia/query", json=_body(**body)).status_code == 200
    assert len(agents) == 1  # same retained agent both turns


def test_omitting_model_continues_on_the_session_model(built):
    """A caller expressing no preference is not a switch request."""
    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))
    r = client.post("/v1/gaia/query", json=_body(session_id="s-1"))
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# Cancel arriving before the run registers
# ---------------------------------------------------------------------------


def test_a_cancel_that_beats_the_run_still_stops_it(built):
    """run_id is minted before the POST, so cancel-arrives-first is a real
    ordering. It used to be dropped and the run went on to call the model."""
    client, agents = built
    run_id = str(uuid.uuid4())

    cancel = client.post(f"/v1/gaia/query/{run_id}/cancel")
    assert cancel.status_code == 200
    # No live run was stopped, and saying otherwise would be a lie...
    assert cancel.json()["cancelled"] is False

    r = client.post("/v1/gaia/query", json=_body(run_id=run_id))

    assert r.status_code == 200, r.text
    # ...but the run that arrives afterwards starts already cancelled.
    assert agents[0].saw_cancelled is True
    assert len(_terminals(r)) == 1


def test_cancelling_a_run_that_just_finished_does_not_arm_a_tombstone(built):
    """A cancel racing the run's own completion is the documented normal case,
    so it must not leave an entry behind that nothing can ever consume — and
    must not pre-cancel a reuse of that id, which the run table allows once the
    first run is done."""
    client, agents = built
    run_id = str(uuid.uuid4())

    first = client.post("/v1/gaia/query", json=_body(run_id=run_id))
    assert first.status_code == 200
    assert _wait_until(lambda: server_mod._registry.get(run_id) is None)

    late = client.post(f"/v1/gaia/query/{run_id}/cancel")
    assert late.json()["cancelled"] is False
    assert run_id not in server_mod._registry._precancelled

    second = client.post("/v1/gaia/query", json=_body(run_id=run_id))
    assert second.status_code == 200, second.text
    assert agents[1].saw_cancelled is False, (
        "a reused run_id was pre-cancelled by a cancel aimed at the run that "
        "already finished under it"
    )


def test_a_late_cancel_still_reports_it_stopped_nothing(built):
    """The response contract for the completion race is unchanged."""
    client, _ = built
    run_id = str(uuid.uuid4())
    client.post("/v1/gaia/query", json=_body(run_id=run_id))
    assert _wait_until(lambda: server_mod._registry.get(run_id) is None)

    assert client.post(f"/v1/gaia/query/{run_id}/cancel").json()["cancelled"] is False


def test_a_cancel_for_a_never_seen_id_is_still_remembered(built):
    """The distinction the fix turns on: unknown-and-unstarted still arms, so
    the cancel-beats-the-POST race stays closed."""
    client, _ = built
    run_id = str(uuid.uuid4())

    client.post(f"/v1/gaia/query/{run_id}/cancel")

    assert run_id in server_mod._registry._precancelled


def test_an_early_cancel_applies_once_and_only_to_its_own_run_id(built):
    """The tombstone is consumed on use, so a later run under the same id — or
    any other id — is unaffected."""
    client, agents = built
    run_id = str(uuid.uuid4())
    client.post(f"/v1/gaia/query/{run_id}/cancel")

    client.post("/v1/gaia/query", json=_body(run_id=run_id))
    assert _wait_until(lambda: server_mod._registry.get(run_id) is None)

    client.post("/v1/gaia/query", json=_body(run_id=run_id))
    assert agents[1].saw_cancelled is False

    client.post("/v1/gaia/query", json=_body())
    assert agents[2].saw_cancelled is False


def test_cancelling_a_live_run_reports_it_stopped(built, monkeypatch):
    """The existing contract for the normal case must not have moved."""
    client, agents = built
    run_id = str(uuid.uuid4())
    gate = threading.Event()

    def build(**kw):
        agent = _ScriptedAgent(**kw)
        agent.block = gate
        agents.append(agent)
        return agent

    monkeypatch.setattr(server_mod, "build_query_agent", build)

    result = {}

    def run():
        result["response"] = client.post("/v1/gaia/query", json=_body(run_id=run_id))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        assert _wait_until(lambda: server_mod._registry.get(run_id) is not None)
        cancel = client.post(f"/v1/gaia/query/{run_id}/cancel")
        assert cancel.json()["cancelled"] is True
    finally:
        gate.set()
        worker.join(timeout=10)

    assert result["response"].status_code == 200


# ---------------------------------------------------------------------------
# A turn sent right after Stop
#
# A stopped turn keeps its session's run lock until its in-flight model call
# returns. The next message used to get 409 for that whole time, so the user
# hit Stop, asked again, and was told the chat was busy until the stopped
# answer would have finished.
# ---------------------------------------------------------------------------


@pytest.fixture
def parked_session(built, monkeypatch):
    """A retained session whose first turn is parked until ``gate`` is set."""
    client, agents = built
    gate = threading.Event()

    def build(**kw):
        agent = _ScriptedAgent(**kw)
        agent.block = gate
        agents.append(agent)
        return agent

    monkeypatch.setattr(sr, "build_session_agent", build)
    session_id = f"s-{uuid.uuid4()}"
    first_run = str(uuid.uuid4())
    results: dict = {}

    def post(name, run_id):
        results[name] = client.post(
            "/v1/gaia/query", json=_body(session_id=session_id, run_id=run_id)
        )

    first = threading.Thread(target=post, args=("first", first_run), daemon=True)
    first.start()
    assert _wait_until(lambda: server_mod._registry.get(first_run) is not None)
    try:
        yield client, session_id, first_run, gate, post, results
    finally:
        gate.set()
        first.join(timeout=10)


def test_a_turn_sent_after_stop_waits_for_the_stopped_one(parked_session):
    client, _session_id, first_run, gate, post, results = parked_session

    assert client.post(f"/v1/gaia/query/{first_run}/cancel").json()["cancelled"]
    second = threading.Thread(
        target=post, args=("second", str(uuid.uuid4())), daemon=True
    )
    second.start()
    second.join(timeout=0.5)
    assert second.is_alive(), "the new turn must wait, not fail, while Stop lands"

    gate.set()
    second.join(timeout=10)

    assert results["second"].status_code == 200, results["second"].text
    [final] = _terminals(results["second"])
    assert final.pop("context")["turns_in_view"] == 1
    assert final == {"type": "final", "answer": "answered: hello"}, _events(
        results["second"]
    )


def test_a_turn_sent_while_one_is_live_is_still_refused(parked_session):
    client, session_id, _first_run, _gate, _post, _results = parked_session

    r = client.post("/v1/gaia/query", json=_body(session_id=session_id))

    assert r.status_code == 409, r.text
    assert "already running a turn" in r.json()["detail"]


def test_a_stopped_turn_that_never_ends_is_not_waited_on_forever(
    parked_session, monkeypatch
):
    client, session_id, first_run, _gate, _post, _results = parked_session
    monkeypatch.setattr(server_mod, "STOPPED_TURN_WAIT_S", 0.2)

    client.post(f"/v1/gaia/query/{first_run}/cancel")
    r = client.post("/v1/gaia/query", json=_body(session_id=session_id))

    assert r.status_code == 409, r.text


# ---------------------------------------------------------------------------
# Inference backend
# ---------------------------------------------------------------------------
#
# The stdio transport has always taken --use-claude. Refusing it here is what
# made moving the TUI onto the daemon a downgrade rather than a move
# (docs/plans/daemon-convergence.mdx §3.2).


def test_the_claude_provider_configures_the_backend_not_just_an_id(built):
    """`model` names a CLAUDE model under this provider.

    Threading it through as ``model_id`` would point the LOCAL client at an id
    Lemonade cannot serve — a failure that surfaces much later and much less
    clearly than the 400 this replaced.
    """
    client, agents = built

    response = client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model="claude-opus-5", provider="claude"),
    )

    assert response.status_code == 200, response.text
    assert len(agents) == 1
    built_with = agents[0].kwargs
    assert built_with.get("use_claude") is True
    assert built_with.get("claude_model") == "claude-opus-5"
    assert "model_id" not in built_with, "a Claude id must not reach the local client"


def test_the_local_provider_still_threads_a_model_id(built):
    client, agents = built

    client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model="Gemma-4-E4B-it-GGUF", provider="lemonade"),
    )

    built_with = agents[0].kwargs
    assert built_with.get("model_id") == "Gemma-4-E4B-it-GGUF"
    assert not built_with.get("use_claude")


def test_omitting_the_provider_stays_local(built):
    """The default must not change: this is the overwhelmingly common request."""
    client, agents = built

    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))

    assert agents[0].kwargs.get("model_id") == "model-a"
    assert not agents[0].kwargs.get("use_claude")


def test_an_unknown_provider_is_still_refused_loudly(built):
    """Widening the set must not turn it into 'anything goes'."""
    client, _ = built

    response = client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model="gpt-4", provider="openai"),
    )

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "openai" in detail
    assert "claude" in detail and "lemonade" in detail, "name what IS allowed"


def test_a_brand_new_claude_session_is_not_immediately_switched(built, switched):
    """A session built with exactly what was asked for must not then 'change'.

    The two backends name their model in different kwargs — local passes
    ``model_id``, Claude passes ``claude_model``. While the registry recorded
    only the first, a Claude session reported no model at all, so the very
    request that created it looked like a model change and tried to switch an
    agent that had just been constructed correctly.
    """
    client, agents = built

    response = client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model="claude-opus-5", provider="claude"),
    )

    assert response.status_code == 200, response.text
    assert switched == [], "construction already applied the model; nothing to switch"
    assert len(agents) == 1


def test_a_second_turn_on_the_same_claude_model_does_not_re_switch(built, switched):
    client, _ = built
    body = _body(session_id="s-1", model="claude-opus-5", provider="claude")
    client.post("/v1/gaia/query", json=body)
    client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model="claude-opus-5", provider="claude"),
    )

    assert switched == []


@pytest.fixture
def switched_backend(monkeypatch):
    """Records live switches below the session, so its own bookkeeping runs.

    ``switched`` replaces ``_AgentSession.switch_model`` wholesale, which also
    skips the provider it records — the thing the tests below are about.
    """
    from gaia_reference import stdio

    calls: list = []

    def fake_switch(agent, target):
        calls.append((target,))
        return target

    monkeypatch.setattr(stdio, "switch_model", fake_switch)
    return calls


def test_a_claude_session_asked_for_lemonade_switches_to_local(built, switched_backend):
    """Naming only the provider used to leave the turn going to Anthropic."""
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

    client, agents = built
    client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model="claude-opus-5", provider="claude"),
    )

    r = client.post("/v1/gaia/query", json=_body(session_id="s-1", provider="lemonade"))

    assert r.status_code == 200, r.text
    assert switched_backend == [(DEFAULT_MODEL_NAME,)]
    session = sr.registry.get("s-1")
    assert session.provider == "lemonade"
    assert len(agents) == 1, "the conversation must survive the switch"


def test_a_local_session_asked_for_claude_switches_to_claude(built, switched_backend):
    """Naming only the provider used to leave the turn running locally."""
    # The symbol `_default_model_for` actually reads. Identical to
    # ChatAgentConfig's today by inheritance, but naming that one instead would
    # fail confusingly the day the flagship overrides the default.
    from gaia_reference.agent import GaiaAgentConfig

    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))

    r = client.post("/v1/gaia/query", json=_body(session_id="s-1", provider="claude"))

    assert r.status_code == 200, r.text
    assert switched_backend == [(GaiaAgentConfig.claude_model,)]
    assert sr.registry.get("s-1").provider == "claude"


def test_a_provider_switch_is_not_repeated_on_the_next_turn(built, switched_backend):
    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))
    client.post("/v1/gaia/query", json=_body(session_id="s-1", provider="claude"))
    client.post("/v1/gaia/query", json=_body(session_id="s-1", provider="claude"))

    assert len(switched_backend) == 1


@pytest.mark.parametrize(
    "provider, model",
    [("lemonade", "claude-sonnet-5"), ("claude", "Gemma-4-E4B-it-GGUF")],
)
def test_a_model_from_the_other_provider_is_refused_on_a_new_session(
    built, provider, model
):
    """Accepted before, then failed deep in the wrong backend, or ran there."""
    client, agents = built

    r = client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model=model, provider=provider),
    )

    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert model in detail and provider in detail
    assert agents == [], "nothing may be built for a contradictory request"


@pytest.mark.parametrize(
    "provider, model",
    [("lemonade", "claude-sonnet-5"), ("claude", "Gemma-4-E4B-it-GGUF")],
)
def test_a_model_from_the_other_provider_is_refused_on_a_one_shot(
    built, provider, model
):
    client, agents = built

    r = client.post("/v1/gaia/query", json=_body(model=model, provider=provider))

    assert r.status_code == 400, r.text
    assert agents == []


@pytest.mark.parametrize(
    "start, provider, model",
    [
        (dict(model="model-a"), "lemonade", "claude-sonnet-5"),
        (
            dict(model="claude-opus-5", provider="claude"),
            "claude",
            "Gemma-4-E4B-it-GGUF",
        ),
    ],
)
def test_a_model_from_the_other_provider_is_refused_on_a_live_session(
    built, switched_backend, start, provider, model
):
    """``lemonade`` + a Claude id used to switch the session TO Claude."""
    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1", **start))
    before = sr.registry.get("s-1").provider

    r = client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model=model, provider=provider),
    )

    assert r.status_code == 400, r.text
    assert switched_backend == []
    assert sr.registry.get("s-1").provider == before
    again = client.post("/v1/gaia/query", json=_body(session_id="s-1"))
    assert again.status_code == 200, "a refused turn must not hold the run lock"


# `provider` is optional, so an absent one is decided by the model. A retained
# session already resolved it that way (`switch_model` reads the id); a new one
# did not, and put a Claude id straight into the local client's `model_id`.


def test_a_claude_model_without_a_provider_builds_a_claude_agent(built):
    """The gap the refusals above leave open.

    ``{"model": "claude-opus-5"}`` never reached ``_check_model_matches_provider``
    (nothing to disagree with) and fell to the local branch, so the request built
    a LOCAL agent pointed at an id Lemonade cannot serve — the exact failure
    ``_check_model_matches_provider`` exists to prevent, one branch over.
    """
    client, agents = built

    r = client.post(
        "/v1/gaia/query", json=_body(session_id="s-1", model="claude-opus-5")
    )

    assert r.status_code == 200, r.text
    assert len(agents) == 1
    built_with = agents[0].kwargs
    assert built_with.get("use_claude") is True
    assert built_with.get("claude_model") == "claude-opus-5"
    assert "model_id" not in built_with, "a Claude id must not reach the local client"


def test_a_claude_model_without_a_provider_agrees_on_new_and_live_sessions(
    built, switched_backend
):
    """A bare Claude ``model`` switched a LIVE session to Anthropic but broke a
    new one. Whichever answer is right, the two paths must not disagree."""
    client, agents = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1", model="model-a"))

    r = client.post(
        "/v1/gaia/query", json=_body(session_id="s-1", model="claude-opus-5")
    )

    assert r.status_code == 200, r.text
    assert switched_backend == [("claude-opus-5",)]
    assert sr.registry.get("s-1").provider == "claude"


def test_a_one_shot_claude_model_without_a_provider_builds_a_claude_agent(built):
    client, agents = built

    r = client.post("/v1/gaia/query", json=_body(model="claude-opus-5"))

    assert r.status_code == 200, r.text
    assert agents[0].kwargs.get("use_claude") is True
    assert "model_id" not in agents[0].kwargs


def test_an_ordinary_turn_never_drags_a_claude_session_back_to_local(
    built, switched_backend
):
    """Resolving the default provider up front would do exactly that.

    An absent ``provider`` means "leave this session where it is", not
    ``lemonade`` — otherwise every follow-up turn on a Claude session, which
    sends neither field, silently switches it back.
    """
    client, _ = built
    client.post(
        "/v1/gaia/query",
        json=_body(session_id="s-1", model="claude-opus-5", provider="claude"),
    )
    switched_backend.clear()

    r = client.post("/v1/gaia/query", json=_body(session_id="s-1"))

    assert r.status_code == 200, r.text
    assert switched_backend == [], "an ordinary turn must not switch backends"
    assert sr.registry.get("s-1").provider == "claude"


# ---------------------------------------------------------------------------
# Tool confirmations over HTTP
# ---------------------------------------------------------------------------
#
# Before this the stream REFUSED a needs_confirmation and cancelled the run —
# "this streaming surface cannot collect that yet" — so a gated tool could not
# run over the daemon transport at all. These pin the seam that changed
# (docs/plans/daemon-convergence.mdx §3.4).


def test_a_decision_for_a_finished_run_is_refused_rather_than_dropped(built):
    """Dropping it would leave the caller believing it approved something."""
    client, _ = built
    run_id = str(uuid.uuid4())
    client.post("/v1/gaia/query", json=_body(session_id="s-1", run_id=run_id))

    response = client.post(
        f"/v1/gaia/query/{run_id}/tool_decision",
        json={"decision": "allow", "confirm_id": "c1"},
    )

    assert response.status_code == 404, response.text
    assert "not delivered" in response.json()["detail"]


@pytest.mark.parametrize("decision", ["allow", "deny", "always"])
def test_every_decision_the_stdio_channel_accepts_is_accepted_here(decision):
    """The two transports must not disagree about the vocabulary."""
    from gaia_reference import stdio

    assert decision in {
        stdio.DECISION_ALLOW,
        stdio.DECISION_DENY,
        stdio.DECISION_ALWAYS,
    }
    assert decision in server_mod._TOOL_DECISIONS


def test_an_unknown_decision_is_refused_not_guessed(built):
    """Fail closed: an unreadable decision is not consent."""
    client, _ = built
    response = client.post(
        f"/v1/gaia/query/{uuid.uuid4()}/tool_decision", json={"decision": "maybe"}
    )
    assert response.status_code == 422, response.text


def test_a_decision_for_an_unknown_run_is_a_404(built):
    client, _ = built
    response = client.post(
        "/v1/gaia/query/11111111-1111-4111-8111-111111111111/tool_decision",
        json={"decision": "allow"},
    )
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Bypass
# ---------------------------------------------------------------------------


def test_full_access_is_refused_on_a_sidecar_without_caller_auth(built, monkeypatch):
    """Without a token any local process could turn on an unrestricted shell.

    Turning it off still works, and the session stays in ask.
    """
    client, agents = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1"))
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR)
    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    caller_auth.reset()
    open_client = TestClient(server_mod.build_app(), base_url=_BASE_URL)

    on = open_client.post("/v1/gaia/sessions/s-1/bypass", json={"enabled": True})
    off = open_client.post("/v1/gaia/sessions/s-1/bypass", json={"enabled": False})

    assert on.status_code == 403, on.text
    assert caller_auth.TOKEN_FILE_ENV_VAR in on.json()["detail"]
    assert off.status_code == 200, off.text
    assert sr.registry.get("s-1").permissions.full_access is False
    open_client.post("/v1/gaia/query", json=_body(session_id="s-1"))
    assert agents[0].console.full_access is False


def test_full_access_applies_to_the_session_and_survives_the_turn(built):
    """Bypass outliving a turn is the entire point of it."""
    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1"))

    response = client.post("/v1/gaia/sessions/s-1/bypass", json={"enabled": True})

    assert response.status_code == 200, response.text
    assert response.json() == {"session_id": "s-1", "enabled": True}
    assert sr.registry.get("s-1").permissions.full_access is True


def test_full_access_can_be_turned_back_off(built):
    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1"))
    client.post("/v1/gaia/sessions/s-1/bypass", json={"enabled": True})
    client.post("/v1/gaia/sessions/s-1/bypass", json={"enabled": False})

    assert sr.registry.get("s-1").permissions.full_access is False


def test_bypass_on_an_unknown_session_is_a_404_not_a_new_session(built):
    """Building an agent as a side effect of a settings toggle would be a bug,
    and a typo'd id would silently 'succeed' against it."""
    client, agents = built

    response = client.post(
        "/v1/gaia/sessions/never-seen/bypass", json={"enabled": True}
    )

    assert response.status_code == 404, response.text
    assert agents == [], "no agent may be built by a bypass toggle"


# ---------------------------------------------------------------------------
# Session-id validation
# ---------------------------------------------------------------------------

_ALLOWED_CHARS = "A-Z, a-z, 0-9, '.', '_' and '-'"


@pytest.mark.parametrize("bad_id", ["../x", "a:b", "a/b", "...", "x" * 129])
def test_query_refuses_an_unsafe_session_id_as_a_400(built, bad_id):
    """The id names a file under ~/.gaia/sessions; one it can't name used to
    surface as a 500 from deep inside the run."""
    client, agents = built

    response = client.post("/v1/gaia/query", json=_body(session_id=bad_id))

    assert response.status_code == 400, response.text
    assert _ALLOWED_CHARS in response.json()["detail"]
    assert agents == [], "no agent may be built for a refused session id"


@pytest.mark.parametrize("bad_id", ["a:b", "...", "x" * 129])
def test_bypass_refuses_an_unsafe_session_id_as_a_400(built, bad_id):
    """A slash never reaches this route (the router 404s it), so only
    single-segment bad ids can be exercised here."""
    client, _ = built

    response = client.post(f"/v1/gaia/sessions/{bad_id}/bypass", json={"enabled": True})

    assert response.status_code == 400, response.text
    assert _ALLOWED_CHARS in response.json()["detail"]


@pytest.mark.parametrize("good_id", ["3f2b8c1e-6d4a-4e0b-9c7a-1b2d3e4f5a6b", "s1"])
def test_ordinary_session_ids_still_work_on_both_routes(built, good_id):
    client, _ = built

    query = client.post("/v1/gaia/query", json=_body(session_id=good_id))
    bypass = client.post(f"/v1/gaia/sessions/{good_id}/bypass", json={"enabled": True})

    assert query.status_code == 200, query.text
    assert bypass.status_code == 200, bypass.text
    assert sr.registry.get(good_id).permissions.full_access is True


def test_the_session_hands_each_turn_its_accumulated_permission_state(built):
    """A fresh handler per turn means bypass and 'always' grants reset unless
    the session re-applies them."""
    client, _ = built
    client.post("/v1/gaia/query", json=_body(session_id="s-1"))
    client.post("/v1/gaia/sessions/s-1/bypass", json={"enabled": True})

    session = sr.registry.get("s-1")
    handler = _RecordingHandler()
    session.permissions.attach(handler)

    assert handler.auto_approve_gated_tools is True


class _RecordingHandler:
    """Minimal stand-in for SSEOutputHandler's permission surface."""

    def __init__(self):
        self.auto_approve_gated_tools = False
        self.confirm_timeout_seconds = 60.0
        self._grants = set()
        self._scopes = {}

    def session_grants(self):
        return self._grants

    def session_grant_scopes(self):
        return self._scopes


def test_a_gated_tool_runs_once_the_decision_arrives(built):
    """The whole point of §3.4, end to end over the real stream.

    The agent parks in ``confirm_tool_execution``; the client answers on
    ``/tool_decision``; the run resumes and reports what it was told. Before
    this the stream emitted a refusal and cancelled the run instead.
    """
    client, agents = built
    run_id = str(uuid.uuid4())

    def answer_when_asked():
        # The decision endpoint 409s until the prompt is actually pending, so
        # poll rather than sleep a guessed interval.
        for _ in range(400):
            response = client.post(
                f"/v1/gaia/query/{run_id}/tool_decision",
                json={"decision": "allow"},
            )
            if response.status_code == 200:
                return
            time.sleep(0.01)

    answerer = threading.Thread(target=answer_when_asked, daemon=True)

    def arm(**kw):
        agent = _ScriptedAgent(**kw)
        agent.gated_call = ("run_shell_command", {"command": "pwd"})
        agents.append(agent)
        answerer.start()
        return agent

    with mock.patch.object(sr, "build_session_agent", arm):
        response = client.post(
            "/v1/gaia/query", json=_body(session_id="s-gated", run_id=run_id)
        )

    assert response.status_code == 200, response.text
    events = _events(response)
    types = [e.get("type") for e in events]
    assert "needs_confirmation" in types, f"the prompt must reach the client: {types}"
    final = [e for e in events if e.get("type") == "final"]
    assert final, f"the run must finish, not be cancelled: {types}"
    assert "approved=True" in final[-1].get("answer", ""), final
    assert agents[0].approved is True


def test_a_one_shot_still_refuses_a_gated_tool(built):
    """Nobody is there to answer, so parking the run would read as a hang."""
    client, agents = built

    def arm(**kw):
        agent = _ScriptedAgent(**kw)
        agent.gated_call = ("run_shell_command", {"command": "pwd"})
        agents.append(agent)
        return agent

    with mock.patch.object(server_mod, "build_query_agent", arm):
        response = client.post("/v1/gaia/query", json=_body(can_answer_questions=False))

    events = _events(response)
    final = [e for e in events if e.get("type") == "final"]
    assert final, events
    assert "needs your explicit approval" in final[-1].get("answer", "")


def test_a_refused_gated_tool_ends_failed_with_what_the_turn_spent(built):
    """`gaia -p` read the stop as a free, zero-step success (#8034)."""
    client, _ = built

    class _Spent(_ScriptedAgent):
        def process_query(self, query, max_steps=None):
            self.console.confirm_tool_execution("allow_path_access", {"path": "x"})
            return {
                "status": "cancelled",
                "result": "",
                "steps_taken": 1,
                "input_tokens": 5120,
                "output_tokens": 48,
            }

    with mock.patch.object(server_mod, "build_query_agent", _Spent):
        response = client.post("/v1/gaia/query", json=_body(can_answer_questions=False))

    [final] = [e for e in _events(response) if e.get("type") == "final"]
    assert final["failed"] is True
    assert final["usage"] == {"steps": 1, "input_tokens": 5120, "tokens": 48}
    assert "needs your explicit approval" in final["answer"]


def test_a_caller_that_cannot_answer_is_never_asked(built):
    """A question on a run nobody can answer would wait out its whole timeout."""
    client, agents = built
    asked = []

    class _Asking(_ScriptedAgent):
        def process_query(self, query, max_steps=None):
            started = time.monotonic()
            reply = self.console.request_user_input_blocking(
                "Allow it once?", choices=["Allow once"], timeout_seconds=300
            )
            asked.append((reply, time.monotonic() - started))
            return {"answer": reply}

    def arm(**kw):
        agent = _Asking(**kw)
        agents.append(agent)
        return agent

    with mock.patch.object(server_mod, "build_query_agent", arm):
        response = client.post("/v1/gaia/query", json=_body(can_answer_questions=False))

    assert response.status_code == 200, response.text
    [(reply, waited)] = asked
    assert reply == "__NO_RESPONSE__"
    assert waited < 5
    assert agents[0].console.answers_questions is False
    types = [e.get("type") for e in _events(response)]
    assert "needs_input" not in types, types


# ---------------------------------------------------------------------------
# A turn waiting for the model is shown as waiting, on the sidecar stream too
#
# The TUI reads this stream. Without the queued state it cannot tell a turn
# queued behind another process's request from a broken one (#5319).
# ---------------------------------------------------------------------------

_QUEUED = {
    "event": "queued",
    "scope": "daemon",
    "position": 2,
    "queue_length": 3,
    "holder": "email",
    "holder_model": "M-GGUF",
    "held_for_s": 12.0,
    "waited_s": 4.0,
    "model": "M-GGUF",
}


def test_a_queued_turn_streams_its_place_in_line(built, monkeypatch):
    from gaia.daemon import broker_client

    client, agents = built
    seen = {}

    def queued_query(self, query, max_steps=None):
        seen["priority"] = broker_client.current_priority()
        broker_client.notify_wait(_QUEUED)
        broker_client.notify_wait(
            {"event": "granted", "scope": "daemon", "model": "M-GGUF", "waited_s": 9.4}
        )
        return {"answer": "done"}

    monkeypatch.setattr(_ScriptedAgent, "process_query", queued_query)

    r = client.post("/v1/gaia/query", json=_body())

    assert r.status_code == 200, r.text
    queue = [e for e in _events(r) if e.get("phase") == "model_queue"]
    assert [e["queue"]["event"] for e in queue] == ["queued", "granted"]
    assert queue[0]["type"] == "status"
    assert queue[0]["queue"]["position"] == 2
    assert queue[0]["queue"]["waited_s"] == 4.0
    assert "'email' is using it" in queue[0]["message"]
    assert queue[1]["message"] == "Got the model after waiting 9s"
    assert seen["priority"] == "interactive"


def test_a_cancel_reaches_a_turn_waiting_for_the_model(built, monkeypatch):
    from gaia.daemon import broker_client

    client, agents = built
    run_id = str(uuid.uuid4())
    outcome = {}

    def waiting_query(self, query, max_steps=None):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                broker_client.check_cancelled("the model slot")
            except broker_client.LeaseWaitCancelled:
                outcome["cancelled"] = True
                return {"answer": "stopped"}
            time.sleep(0.02)
        outcome["cancelled"] = False
        return {"answer": "never stopped"}

    monkeypatch.setattr(_ScriptedAgent, "process_query", waiting_query)

    def cancel_soon():
        time.sleep(0.3)
        client.post(f"/v1/gaia/query/{run_id}/cancel")

    threading.Thread(target=cancel_soon, daemon=True).start()
    r = client.post("/v1/gaia/query", json=_body(run_id=run_id))

    assert r.status_code == 200, r.text
    assert outcome == {"cancelled": True}


# ---------------------------------------------------------------------------
# /debug/turns — the turn log's last records, only while recording is on
# ---------------------------------------------------------------------------


def test_debug_turns_is_404_unless_turn_recording_is_on(built, monkeypatch):
    monkeypatch.delenv("GAIA_TURN_LOG", raising=False)
    client, _ = built
    r = client.get("/v1/gaia/debug/turns")
    assert r.status_code == 404
    assert "GAIA_TURN_LOG" in r.json()["detail"]


def test_debug_turns_returns_the_newest_records(built, monkeypatch, tmp_path):
    from collections import deque

    from gaia.agents.base import turn_metrics

    monkeypatch.setenv("GAIA_TURN_LOG", str(tmp_path / "turns.jsonl"))
    recent = deque([{"turn_id": t} for t in "abc"], maxlen=50)
    monkeypatch.setattr(turn_metrics, "RECENT_TURNS", recent)
    client, _ = built
    r = client.get("/v1/gaia/debug/turns", params={"limit": 2})
    assert r.status_code == 200
    assert [t["turn_id"] for t in r.json()["turns"]] == ["b", "c"]
    assert client.get("/v1/gaia/debug/turns", params={"limit": 0}).status_code == 422


# ---------------------------------------------------------------------------
# A turn a model failure ended is reported failed, not done
#
# The relay records a chat's last run from the terminal event. A model that
# stopped responding mid-turn used to end on a plain final, so the Agent UI
# listed the chat as done with only the model's opening sentence on screen.
# ---------------------------------------------------------------------------

_STOPPED = (
    "The model stopped responding at step 13, so this request is unfinished. "
    "Fireworks AI: 5 attempts failed, the last with connection error."
)


def test_a_failed_turn_ends_on_a_final_marked_failed(built, monkeypatch):
    client, _ = built

    def failing_turn(self, query, max_steps=None):
        self.console.print_streaming_text("I'll start by loading the skill. ")
        self.console.mark_turn_failed()
        self.console.print_final_answer(_STOPPED)
        return {"result": _STOPPED, "status": "failed", "model_failed": True}

    monkeypatch.setattr(_ScriptedAgent, "process_query", failing_turn)
    r = client.post("/v1/gaia/query", json=_body())

    (final,) = _terminals(r)
    assert final["type"] == "final"
    assert final["failed"] is True
    assert final["answer"].startswith("The model stopped responding at step 13")


def test_a_failed_turn_that_printed_nothing_is_still_marked_failed(built, monkeypatch):
    client, _ = built
    monkeypatch.setattr(
        _ScriptedAgent,
        "process_query",
        lambda self, query, max_steps=None: {
            "result": _STOPPED,
            "status": "failed",
            "model_failed": True,
        },
    )
    r = client.post("/v1/gaia/query", json=_body())

    (final,) = _terminals(r)
    assert final == {"type": "final", "answer": _STOPPED, "failed": True}


def test_an_ordinary_answer_is_not_marked_failed(built):
    client, _ = built
    r = client.post("/v1/gaia/query", json=_body())
    (final,) = _terminals(r)
    assert final["type"] == "final" and "failed" not in final


# ---------------------------------------------------------------------------
# A failed model request is worded for the caller's front-end (#5295)
#
# A headless caller whose model endpoint returned 502 was told to check "the
# TUI provider settings", a screen it doesn't have. The caller now says which
# front-end it is, and a caller that says nothing is a headless service.
# ---------------------------------------------------------------------------


def _endpoint_failure():
    from gaia.llm.lemonade_client import _cloud_request_error

    return str(_cloud_request_error(502, "fireworks", endpoint="10.0.0.5:8080"))


def _answering(text):
    def turn(self, query, max_steps=None):
        self.console.mark_turn_failed()
        self.console.print_final_answer(text)
        return {"result": text, "status": "failed", "model_failed": True}

    return turn


def test_a_headless_caller_is_pointed_at_the_endpoint_not_the_tui(built, monkeypatch):
    from gaia.llm.surface_hints import SERVICE_PROVIDER_SETTINGS

    client, _ = built
    monkeypatch.setattr(
        _ScriptedAgent, "process_query", _answering(_endpoint_failure())
    )

    (final,) = _terminals(client.post("/v1/gaia/query", json=_body()))

    assert final["failed"] is True
    assert "10.0.0.5:8080" in final["answer"]
    assert SERVICE_PROVIDER_SETTINGS in final["answer"]
    assert "TUI" not in final["answer"]


@pytest.mark.parametrize(
    "surface,expected",
    [
        ("tui", "in the TUI provider settings"),
        ("agent_ui", "under Settings > Models > Model provider"),
    ],
)
def test_a_front_end_that_names_itself_gets_its_own_advice(
    built, monkeypatch, surface, expected
):
    client, _ = built
    monkeypatch.setattr(
        _ScriptedAgent, "process_query", _answering(_endpoint_failure())
    )

    r = client.post("/v1/gaia/query", json=_body(surface=surface))

    (final,) = _terminals(r)
    assert expected in final["answer"] and "10.0.0.5:8080" in final["answer"]


def test_an_unknown_surface_is_refused(built):
    client, _ = built
    r = client.post("/v1/gaia/query", json=_body(surface="webui"))
    assert r.status_code == 422, r.text


@pytest.fixture(autouse=True)
def _no_model_server(monkeypatch):
    """The turn-end context count reads no live Lemonade in these tests."""
    from gaia.ui import turn_insights

    def offline(base_url, headers):
        raise ConnectionError("no model server in unit tests")

    monkeypatch.setattr(turn_insights, "_loaded_chat_model", offline)
