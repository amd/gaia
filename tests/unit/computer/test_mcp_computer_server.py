# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The computer-use MCP server: drift against build_tools, start gating, confirmation."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import os
import subprocess
import sys
import textwrap
import typing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

# The [mcp] extra: test_unit.yml does not install it, test_agent_mcp_server.yml does.
pytest.importorskip("mcp")

from mcp import Client  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp.types import (
    ClientCapabilities,
    ElicitationCapability,
    ElicitResult,
    FormElicitationCapability,
    InputRequiredResult,
)
from mcp.types.version import MODERN_PROTOCOL_VERSIONS

import gaia.computer.gate as gate_module
import gaia.mcp.servers.computer_mcp as computer_mcp
from gaia.computer.engine import Computer
from gaia.computer.errors import AppNotGranted
from gaia.computer.gate import CapabilityStore, Gate
from gaia.computer.model import Level
from gaia.computer.names import CHANGING_TOOLS, READ_ONLY_TOOLS, REQUEST_TOOLS
from gaia.computer.providers.sim import sim_providers
from gaia.computer.tools import TOOL_NAMES, build_tools
from gaia.mcp.servers.computer_mcp import (
    MCP_SWITCH_ENV,
    PENDING_LIMIT,
    PENDING_SECONDS,
    ComputerMCPDisabled,
    ComputerMCPServer,
    PendingConfirmations,
    build_computer,
    create_computer_mcp,
    describe_call,
)

MODES = ("legacy", "auto")  # 2025-11-25 server->client request; 2026-07-28 round trip
_JSON_TYPES = {str: "string", int: "integer", float: "number", list: "array"}


class Store(CapabilityStore):
    """A saved level the test can change while the server runs."""

    def __init__(self, level: Level) -> None:
        self.level = level

    def load(self) -> Level:
        return self.level

    def save(self, level: Level) -> None:
        self.level = level


@pytest.fixture(autouse=True)
def _sim_backend(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    monkeypatch.delenv(gate_module.LOCK_ENV, raising=False)
    monkeypatch.delenv(MCP_SWITCH_ENV, raising=False)


@pytest.fixture
def no_person_approval(monkeypatch):
    """Fail the test if anything builds a PersonApproval."""
    built: List[Any] = []

    def _record(self, *args, **kwargs):
        built.append((args, kwargs))
        raise AssertionError("the MCP server must never construct a PersonApproval")

    monkeypatch.setattr(gate_module.PersonApproval, "__init__", _record)
    return built


def _server(level: Level = Level.APPS, store: Optional[Store] = None):
    store = store or Store(level)
    computer = Computer(sim_providers(), gate=Gate(store), verify_seconds=0.2)
    return create_computer_mcp(computer), computer, store


class Asker:
    """A fake client user who answers the confirmation form."""

    def __init__(self, action: str = "accept", approve: bool = True) -> None:
        self.action, self.approve = action, approve
        self.asked: List[str] = []

    async def __call__(self, ctx, params):
        self.asked.append(params.message)
        if self.action != "accept":
            return ElicitResult(action=self.action)
        return ElicitResult(action="accept", content={"approve": self.approve})


def _payload(result) -> Dict[str, Any]:
    return json.loads(result.content[0].text)


def _running(computer: Computer, app: str) -> bool:
    return computer.get(f"app:{app}", "running")["value"]


# -- drift: the server serves build_tools, nothing else, nothing different ----


async def test_served_tools_are_exactly_build_tools():
    server, computer, _ = _server()
    functions = build_tools(computer)
    async with Client(server, mode="legacy") as client:
        listed = (await client.list_tools()).tools

    # The engine tools, then the one request tool this server adds.
    assert [t.name for t in listed] == [f.__name__ for f in functions] + [
        REQUEST_TOOLS[1]
    ]
    assert tuple(t.name for t in listed[:-1]) == TOOL_NAMES
    for tool, fn in zip(listed, functions):
        assert tool.description == fn.__doc__, tool.name
        signature = inspect.signature(fn)
        schema = tool.input_schema
        assert list(schema["properties"]) == list(signature.parameters), tool.name
        required = [
            n
            for n, p in signature.parameters.items()
            if p.default is inspect.Parameter.empty
        ]
        assert sorted(schema.get("required", [])) == sorted(required), tool.name
        hints = typing.get_type_hints(fn)
        for name, param in signature.parameters.items():
            prop = schema["properties"][name]
            annotation = typing.get_origin(hints[name]) or hints[name]
            assert prop["type"] == _JSON_TYPES[annotation], (tool.name, name)
            if param.default is not inspect.Parameter.empty:
                assert prop["default"] == param.default, (tool.name, name)
            else:
                assert "default" not in prop, (tool.name, name)


async def test_batch_steps_are_typed_for_the_client():
    """A client sees each step's verbs and keys, not an untyped object."""
    server, _, _ = _server()
    async with Client(server, mode="legacy") as client:
        listed = {t.name: t for t in (await client.list_tools()).tools}
    schema = listed["pc_batch"].input_schema
    items = schema["properties"]["steps"]["items"]
    if "$ref" in items:
        items = schema["$defs"][items["$ref"].rsplit("/", 1)[-1]]
    assert items["required"] == ["do"]
    assert set(items["properties"]["do"]["enum"]) == {
        "find",
        "get",
        "set",
        "act",
        "wait",
        "save",
        "restore",
    }
    assert "address" in items["properties"]


def test_registered_callables_are_the_build_tools_functions():
    server, computer, _ = _server()
    functions = build_tools(computer)
    for fn in functions:
        registered = server._tool_manager.get_tool(fn.__name__)
        assert registered is not None, fn.__name__
        assert registered.fn.__code__ is fn.__code__, fn.__name__
    assert len(server._tool_manager.list_tools()) == len(functions) + 1


# -- start gating ------------------------------------------------------------


def test_refuses_to_start_with_computer_use_off(monkeypatch):
    monkeypatch.setenv(MCP_SWITCH_ENV, "1")
    with pytest.raises(ComputerMCPDisabled, match="computer use is off") as e:
        build_computer(Store(Level.OFF))
    assert MCP_SWITCH_ENV not in str(e.value)


def test_refuses_to_start_with_the_mcp_switch_off():
    with pytest.raises(ComputerMCPDisabled, match=f"set {MCP_SWITCH_ENV}=1") as e:
        build_computer(Store(Level.SYSTEM))
    assert "computer use is off" not in str(e.value)


def test_refuses_when_both_are_off_and_names_both():
    with pytest.raises(ComputerMCPDisabled) as e:
        build_computer(Store(Level.OFF))
    assert "computer use is off" in str(e.value)
    assert MCP_SWITCH_ENV in str(e.value)


def test_admin_lock_keeps_it_off(monkeypatch):
    monkeypatch.setenv(MCP_SWITCH_ENV, "1")
    monkeypatch.setenv(gate_module.LOCK_ENV, "off")
    with pytest.raises(ComputerMCPDisabled, match="computer use is off"):
        build_computer(Store(Level.APPS))


def test_starts_when_both_are_on(monkeypatch):
    monkeypatch.setenv(MCP_SWITCH_ENV, "1")
    computer = build_computer(Store(Level.SYSTEM))
    try:
        assert "setting" in computer.kinds()
    finally:
        computer.close()


def test_main_exits_with_the_message(monkeypatch):
    monkeypatch.setenv(MCP_SWITCH_ENV, "1")
    monkeypatch.setattr(computer_mcp, "saved_store", lambda: Store(Level.OFF))
    with pytest.raises(SystemExit) as e:
        computer_mcp.main([])
    assert "computer use is off" in str(e.value.code)


def test_a_level_refusal_names_the_app_control_not_a_tool_it_lacks(monkeypatch):
    monkeypatch.setenv(MCP_SWITCH_ENV, "1")
    computer = build_computer(Store(Level.SYSTEM))
    try:
        said = build_tools(computer)[0]("control", "night light")["error"]
    finally:
        computer.close()
    assert "gaia computer-use enable" in said and "--level apps" in said
    assert said.index("Settings under Computer use") < said.index("gaia computer-use")
    assert "`/computer-use` in the terminal app" in said
    assert "request_computer_use" not in said


def test_a_refused_start_answers_the_first_request_with_the_reason():
    import io

    asked = io.StringIO(
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "initialize"}) + "\n"
    )
    said = io.StringIO()
    computer_mcp.refuse_first_request("computer use is off", asked, said)
    reply = json.loads(said.getvalue())
    assert reply["id"] == 7
    assert reply["error"]["message"] == "computer use is off"
    assert "result" not in reply


@pytest.mark.parametrize("sent", ["", "not json\n", "[1]\n", '{"method": "x"}\n'])
def test_a_refused_start_answers_nothing_it_was_not_asked(sent):
    import io

    said = io.StringIO()
    computer_mcp.refuse_first_request("off", io.StringIO(sent), said)
    assert said.getvalue() == ""


def test_the_simulated_pc_starts_at_its_own_level(monkeypatch):
    monkeypatch.setenv(MCP_SWITCH_ENV, "1")
    monkeypatch.setenv("GAIA_COMPUTER_SIM_LEVEL", "system")
    computer = build_computer()
    try:
        assert computer.gate.level() is Level.SYSTEM
    finally:
        computer.close()
    monkeypatch.setenv("GAIA_COMPUTER_SIM_LEVEL", "off")
    with pytest.raises(ComputerMCPDisabled, match="computer use is off"):
        build_computer()


async def test_engine_rechecks_the_level_on_every_call():
    server, _, store = _server(Level.SYSTEM)
    async with Client(server, mode="legacy") as client:
        ok = await client.call_tool("pc_get", {"address": "setting:dark_mode"})
        assert _payload(ok)["properties"] == {"value": "off"}
        store.level = Level.OFF
        off = await client.call_tool("pc_get", {"address": "setting:dark_mode"})
    assert _payload(off)["status"] == "error"
    assert "Computer use is off" in _payload(off)["error"]


# -- calls through the MCP path ----------------------------------------------


@pytest.mark.parametrize("mode", MODES)
async def test_read_tool_end_to_end(mode, no_person_approval):
    server, _, _ = _server(Level.SYSTEM)
    asker = Asker()
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        found = await client.call_tool(
            "pc_find", {"kind": "setting", "query": "dark mode"}
        )
        got = await client.call_tool(
            "pc_get", {"address": "setting:dark_mode", "property": "value"}
        )
    assert not found.is_error
    assert [r["address"] for r in _payload(found)["results"]] == ["setting:dark_mode"]
    assert _payload(got) == {
        "address": "setting:dark_mode",
        "property": "value",
        "value": "off",
    }
    assert asker.asked == []


@pytest.mark.parametrize("mode", MODES)
async def test_reversible_change_runs_without_asking(mode):
    server, computer, _ = _server(Level.SYSTEM)
    asker = Asker()
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool(
            "pc_set",
            {"address": "setting:dark_mode", "property": "value", "value": "on"},
        )
    assert _payload(result)["confirmed"] is True
    assert computer.get("setting:dark_mode", "value")["value"] == "on"
    assert asker.asked == []


@pytest.mark.parametrize("mode", MODES)
async def test_consequential_call_refused_when_client_cannot_confirm(mode):
    server, computer, _ = _server(Level.SYSTEM)
    async with Client(server, mode=mode) as client:
        result = await client.call_tool(
            "pc_act", {"address": "app:slack", "action": "quit"}
        )
    assert result.is_error
    text = result.content[0].text
    assert "pc_act was not run" in text
    assert "cannot ask its user to confirm" in text
    assert "Approve it in GAIA" in text
    assert _running(computer, "slack") is True


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "asker", [Asker("decline"), Asker("cancel"), Asker("accept", approve=False)]
)
async def test_consequential_call_refused_when_user_says_no(mode, asker):
    server, computer, _ = _server(Level.SYSTEM)
    asker.asked.clear()
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool(
            "pc_act", {"address": "app:slack", "action": "quit"}
        )
    assert result.is_error
    refusal = result.content[0].text
    assert "did not approve" in refusal
    assert "Do not retry" in refusal
    assert "Approve it in GAIA" not in refusal
    assert len(asker.asked) == 1
    assert _running(computer, "slack") is True


@pytest.mark.parametrize("mode", MODES)
async def test_consequential_call_runs_when_confirmed(mode, no_person_approval):
    server, computer, _ = _server(Level.SYSTEM)
    asker = Asker()
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool(
            "pc_act", {"address": "app:slack", "action": "quit"}
        )
    assert not result.is_error
    assert _payload(result)["confirmed"] is True
    assert _running(computer, "slack") is False
    assert len(asker.asked) == 1
    assert "quit app:slack" in asker.asked[0] and "pc_act" in asker.asked[0]
    assert no_person_approval == []


@pytest.mark.parametrize("mode", MODES)
async def test_unresolvable_address_is_treated_as_consequential(mode):
    server, _, _ = _server(Level.SYSTEM)
    async with Client(server, mode=mode) as client:
        result = await client.call_tool(
            "pc_act", {"address": "app:nonexistent", "action": "launch"}
        )
    assert result.is_error
    assert "was not run" in result.content[0].text


@pytest.mark.parametrize("mode", MODES)
async def test_app_not_granted_is_passed_through(mode, no_person_approval):
    server, computer, _ = _server(Level.APPS)
    computer.act("app:settings", "launch")
    asker = Asker()
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool(
            "pc_act", {"address": "control:settings/night_light", "action": "toggle"}
        )
    assert _payload(result) == {
        "status": "error",
        "error": str(AppNotGranted("settings")),
    }
    assert asker.asked == []
    assert computer.gate.granted() == {}


async def test_consequential_call_without_a_client_is_refused():
    server, computer, _ = _server(Level.SYSTEM)
    with pytest.raises(ToolError, match="connected client"):
        await server.call_tool("pc_act", {"address": "app:slack", "action": "quit"})
    assert _running(computer, "slack") is True


# -- the 2026-07-28 round trip: only answers to questions this server asked --

QUIT = {"address": "app:slack", "action": "quit"}
YES = {"confirm": ElicitResult(action="accept", content={"approve": True})}


def _round(server, args, state, responses=YES, name="pc_act"):
    return server.confirm_by_round_trip(
        name,
        args,
        SimpleNamespace(request_state=state, input_responses=responses),
        "allow?",
    )


def _issued(server, args=QUIT, name="pc_act") -> str:
    asked = _round(server, args, None, None, name)
    assert isinstance(asked, InputRequiredResult)
    return asked.request_state


def test_legit_round_trip_is_accepted_once():
    server, _, _ = _server(Level.SYSTEM)
    state = _issued(server)
    assert _round(server, QUIT, state) is None


@pytest.mark.parametrize(
    "forged",
    [
        "gaia-computer-confirm:"
        + hashlib.sha256(
            json.dumps({"tool": "pc_act", "args": QUIT}, sort_keys=True).encode()
        ).hexdigest(),
        "made-up",
        "",
        None,
        12345,
    ],
)
def test_forged_state_is_never_accepted_and_is_asked_again(forged):
    server, _, _ = _server(Level.SYSTEM)
    _issued(server)  # a real question is pending; the forgery must not match it
    again = _round(server, QUIT, forged)
    assert isinstance(again, InputRequiredResult)
    assert again.request_state != forged


def test_replayed_answer_is_refused():
    server, _, _ = _server(Level.SYSTEM)
    state = _issued(server)
    assert _round(server, QUIT, state) is None
    replay = _round(server, QUIT, state)
    assert isinstance(replay, InputRequiredResult)


def test_answer_for_another_call_is_refused_and_burns_the_question():
    server, _, _ = _server(Level.SYSTEM)
    state = _issued(server)
    with pytest.raises(ToolError, match="different call"):
        _round(server, {"address": "session:current", "action": "restart"}, state)
    with pytest.raises(ToolError, match="different call"):
        _round(server, QUIT, _issued(server), name="pc_set")
    assert isinstance(_round(server, QUIT, state), InputRequiredResult)


def test_expired_answer_is_refused():
    now = [1000.0]
    pending = PendingConfirmations(clock=lambda: now[0])
    computer = Computer(sim_providers(), gate=Gate(Store(Level.SYSTEM)))
    server = ComputerMCPServer(computer, pending=pending)
    state = _issued(server)
    now[0] += PENDING_SECONDS + 0.01
    assert isinstance(_round(server, QUIT, state), InputRequiredResult)


def test_pending_table_is_bounded():
    pending = PendingConfirmations(limit=4)
    first = pending.issue("pc_act", QUIT)
    later = [pending.issue("pc_act", QUIT) for _ in range(4)]
    assert len(pending) == 4
    assert pending.spend(first, "pc_act", QUIT) == "unknown"
    assert pending.spend(later[-1], "pc_act", QUIT) == "ok"
    big = PendingConfirmations()
    for _ in range(PENDING_LIMIT * 3):
        big.issue("pc_act", QUIT)
    assert len(big) == PENDING_LIMIT


def test_nonces_do_not_cross_server_processes():
    a, b = PendingConfirmations(), PendingConfirmations()
    assert b.spend(a.issue("pc_act", QUIT), "pc_act", QUIT) == "unknown"


def test_declined_round_trip_is_refused():
    server, _, _ = _server(Level.SYSTEM)
    no = {"confirm": ElicitResult(action="decline")}
    with pytest.raises(ToolError, match="did not approve.*Do not retry"):
        _round(server, QUIT, _issued(server), no)
    unticked = {"confirm": ElicitResult(action="accept", content={"approve": False})}
    with pytest.raises(ToolError, match="did not approve.*Do not retry"):
        _round(server, QUIT, _issued(server), unticked)


async def test_forged_and_replayed_answers_over_a_real_connection():
    """Through the SDK: a forged first call and a replayed sealed answer both fail."""
    server, computer, _ = _server(Level.SYSTEM)
    async with Client(server, mode="auto", elicitation_callback=Asker()) as client:
        assert client.protocol_version in MODERN_PROTOCOL_VERSIONS
        session = client.session
        with pytest.raises(MCPError):
            await session.call_tool(
                "pc_act",
                QUIT,
                input_responses=YES,
                request_state=_issued(server),
                allow_input_required=True,
            )
        assert _running(computer, "slack") is True

        asked = await session.call_tool("pc_act", QUIT, allow_input_required=True)
        assert isinstance(asked, InputRequiredResult)
        done = await session.call_tool(
            "pc_act",
            QUIT,
            input_responses=YES,
            request_state=asked.request_state,
            allow_input_required=True,
        )
        assert _payload(done)["confirmed"] is True
        computer.act("app:slack", "launch")
        replay = await session.call_tool(
            "pc_act",
            QUIT,
            input_responses=YES,
            request_state=asked.request_state,
            allow_input_required=True,
        )
    assert isinstance(replay, InputRequiredResult)
    assert _running(computer, "slack") is True


# -- annotations and content shape, for clients such as gaiacpp --------------


async def test_annotations_follow_names():
    server, _, _ = _server()
    async with Client(server, mode="legacy") as client:
        listed = {t.name: t.annotations for t in (await client.list_tools()).tools}
    for name in TOOL_NAMES:
        assert listed[name].read_only_hint is (name in READ_ONLY_TOOLS), name
        assert listed[name].destructive_hint is (name in CHANGING_TOOLS), name
    assert listed[REQUEST_TOOLS[1]].read_only_hint is False


async def test_every_result_is_text_only():
    server, computer, _ = _server()
    computer.act("app:settings", "launch")
    calls = [
        ("pc_find", {"kind": "window"}),
        ("pc_get", {"address": "window:1"}),
        ("pc_set", {"address": "setting:volume", "property": "value", "value": "40"}),
        ("pc_act", {"address": "media:1", "action": "pause"}),
        ("pc_wait", {"address": "media:1", "property": "playing", "equals": "false"}),
        ("pc_save", {"scope": "layout"}),
        ("pc_restore", {"handle": "last"}),
        ("pc_look", {"address": "window:1", "question": "what is open?"}),
        ("pc_batch", {"steps": [{"do": "get", "address": "setting:mute"}]}),
        ("request_app_access", {"app": "notepad", "reason": "write a note"}),
        ("pc_act", QUIT),
    ]
    async with Client(server, mode="legacy", elicitation_callback=Asker()) as client:
        for name, args in calls:
            result = await client.call_tool(name, args)
            assert result.content, name
            assert {block.type for block in result.content} == {"text"}, name


async def test_look_without_a_vision_model_says_so():
    server, computer, _ = _server()
    computer.gate.grant_app("chrome", gate_module.PersonApproval("test"))
    async with Client(server, mode="legacy") as client:
        result = await client.call_tool("pc_look", {"address": "window:1"})
    assert "No vision model is available" in _payload(result)["error"]


async def test_confirmation_form_is_one_required_boolean_and_says_what_happens():
    server, _, _ = _server(Level.SYSTEM)
    seen: List[Any] = []

    async def capture(ctx, params):
        seen.append(params)
        return ElicitResult(action="decline")

    async with Client(server, mode="legacy", elicitation_callback=capture) as client:
        await client.call_tool("pc_act", QUIT)
    schema = seen[0].requested_schema
    assert list(schema["properties"]) == ["approve"]
    assert schema["properties"]["approve"]["type"] == "boolean"
    assert schema["required"] == ["approve"]
    message = seen[0].message
    for words in ("quit app:slack", "pc_act", "cannot be undone"):
        assert words in message, words


@pytest.mark.parametrize("mode", MODES)
async def test_long_replacement_is_shown_in_full(mode, monkeypatch):
    server, computer, _ = _server(Level.SYSTEM)
    # Replacing an existing Windows field requires a decision before execution.
    monkeypatch.setattr(computer, "needs_person", lambda name, args: True)
    asker = Asker(approve=False)
    value = "document line\n" * 600 + "last line"
    args = {"address": "app:notes", "action": "type", "value": value}
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool("pc_act", args)
    assert result.is_error
    assert len(asker.asked) == 1
    assert repr(value) in asker.asked[0]
    assert 4096 < len(asker.asked[0].encode("utf-8")) <= 65536


@pytest.mark.parametrize("mode", MODES)
async def test_batch_over_the_question_byte_limit_stops_before_acting(mode):
    server, computer, _ = _server(Level.SYSTEM)
    asker = Asker(approve=False)
    wait = {
        "do": "wait",
        "address": "setting:dark_mode",
        "property": "value",
        "equals": "é" * 33000,
    }
    steps = [{"do": "act", **QUIT}, wait]
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool("pc_batch", {"steps": steps})
    assert result.is_error
    assert not asker.asked
    text = result.content[0].text
    assert "65,536" in text and "UTF-8" in text
    assert "é" not in text and "MCP client" not in text
    assert _running(computer, "slack") is True


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("timeout", [10, 2.5])
async def test_batch_approves_the_same_typed_steps_that_run(mode, timeout):
    server, computer, _ = _server(Level.SYSTEM)
    asker = Asker()
    wait = {
        "do": "wait",
        "address": "setting:dark_mode",
        "property": "value",
        "equals": "off",
        "timeout_seconds": timeout,
    }
    plan = {"steps": [wait, {"do": "act", **QUIT}]}
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool("pc_batch", plan)
    assert not result.is_error
    assert _payload(result)["completed"] == 2, _payload(result)
    assert len(asker.asked) == 1
    assert _running(computer, "slack") is False


@pytest.mark.parametrize("mode", MODES)
async def test_batch_shows_the_last_action_before_a_decision(mode):
    server, computer, _ = _server(Level.SYSTEM)
    asker = Asker(approve=False)
    steps = [{"do": "get", "address": "setting:mute"} for _ in range(19)]
    steps.append({"do": "act", **QUIT})
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool("pc_batch", {"steps": steps})
    assert result.is_error
    assert len(asker.asked) == 1
    text = asker.asked[0]
    assert text.count("setting:mute") == 19
    assert text.rfind("setting:mute") < text.index("quit app:slack")
    assert _running(computer, "slack") is True


@pytest.mark.parametrize("mode", MODES)
async def test_invalid_batch_is_rejected_before_asking(mode):
    server, computer, _ = _server(Level.SYSTEM)
    asker = Asker()
    steps = [{"do": "act", **QUIT}, {"do": "wait", "timeout_seconds": "oops"}]
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        result = await client.call_tool("pc_batch", {"steps": steps})
    assert result.is_error
    assert not asker.asked
    assert _running(computer, "slack") is True


@pytest.mark.parametrize("verb", ["set", "act", "wait"])
def test_batch_describes_the_whole_value_on_one_line(verb):
    value = "a" * 180 + "\nlast part"
    step = {"do": verb, "address": "app:notes"}
    step["equals" if verb == "wait" else "value"] = value
    text = describe_call("pc_batch", {"steps": [step]})
    assert repr(value) in text
    assert len(text.splitlines()) == 2


def test_batch_description_lists_each_step():
    text = describe_call(
        "pc_batch",
        {
            "steps": [
                {
                    "do": "set",
                    "address": "setting:mute",
                    "property": "value",
                    "value": "on",
                },
                {"do": "act", "address": "app:slack", "action": "quit"},
            ]
        },
    )
    assert "run 2 steps" in text
    assert "set value of setting:mute to 'on'" in text
    assert "quit app:slack" in text


# -- app grants: always asked, person-only, the one PersonApproval ------------


@pytest.fixture
def approvals(monkeypatch):
    """Record every PersonApproval the server builds; still returns the real one."""
    built: List[str] = []
    real = gate_module.PersonApproval

    def _record(source):
        built.append(source)
        return real(source)

    monkeypatch.setattr(computer_mcp, "PersonApproval", _record)
    return built


@pytest.mark.parametrize("mode", MODES)
async def test_app_grant_after_the_user_accepts(mode, approvals):
    server, computer, _ = _server(Level.APPS)
    computer.act("app:settings", "launch")
    asker = Asker()
    async with Client(server, mode=mode, elicitation_callback=asker) as client:
        granted = await client.call_tool(
            "request_app_access", {"app": "settings", "reason": "turn on night light"}
        )
        found = await client.call_tool("pc_find", {"kind": "control"})
    assert _payload(granted)["tier"] == "full"
    assert computer.gate.granted() == {"settings": "full"}
    assert approvals == ["mcp elicitation"]
    assert len(asker.asked) == 1
    assert "settings" in asker.asked[0] and "press and type" in asker.asked[0]
    assert "turn on night light" in asker.asked[0]
    assert _payload(found)["total"] > 0


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("asker", [None, Asker("decline"), Asker("accept", False)])
async def test_app_grant_refused_without_a_yes(mode, asker, approvals):
    server, computer, _ = _server(Level.APPS)
    extra = {"elicitation_callback": asker} if asker else {}
    async with Client(server, mode=mode, **extra) as client:
        result = await client.call_tool(
            "request_app_access", {"app": "notepad", "reason": "x"}
        )
    assert result.is_error
    assert computer.gate.granted() == {}
    assert approvals == []


@pytest.mark.parametrize("app", ["1password", "gaia", "", "taskmgr"])
async def test_never_apps_are_refused_before_asking(app, approvals):
    server, computer, _ = _server(Level.APPS)
    asker = Asker()
    async with Client(server, mode="legacy", elicitation_callback=asker) as client:
        result = await client.call_tool(
            "request_app_access", {"app": app, "reason": "x"}
        )
    assert result.is_error and "never controls" in result.content[0].text
    assert asker.asked == [] and approvals == []
    assert computer.gate.granted() == {}


async def test_app_grant_never_raises_the_level(approvals):
    server, computer, store = _server(Level.SYSTEM)
    asker = Asker()
    async with Client(server, mode="legacy", elicitation_callback=asker) as client:
        result = await client.call_tool(
            "request_app_access", {"app": "notepad", "reason": "x"}
        )
    assert result.is_error
    said = result.content[0].text
    assert "gaia computer-use enable --level apps" in said
    assert said.index("Settings under Computer use") < said.index("gaia computer-use")
    assert asker.asked == [] and approvals == []
    assert computer.gate.level() is Level.SYSTEM and store.level is Level.SYSTEM


@pytest.mark.parametrize(
    "app, words",
    [
        ("chrome", "not click or type"),
        ("windowsterminal", "click in them, but not type"),
        ("control", "every click or change in them asks you first"),
    ],
)
async def test_app_prompt_states_the_tier(app, words):
    server, _, _ = _server(Level.APPS)
    asker = Asker("decline")
    async with Client(server, mode="legacy", elicitation_callback=asker) as client:
        await client.call_tool("request_app_access", {"app": app, "reason": "x"})
    assert words in asker.asked[0]


@pytest.mark.parametrize(
    "state",
    [
        "forged",
        None,
        "issued-for-another-app",
        "issued-for-a-pc-call",
        "replayed",
    ],
)
async def test_app_grant_needs_a_server_issued_nonce(state, approvals):
    """No path reaches PersonApproval without an accepted answer to our own question."""
    server, computer, _ = _server(Level.APPS)
    args = {"app": "notepad", "reason": "x"}
    if state == "issued-for-another-app":
        state = server.pending.issue(
            REQUEST_TOOLS[1], {"app": "settings", "reason": "x"}
        )
    elif state == "issued-for-a-pc-call":
        state = server.pending.issue("pc_act", QUIT)
    elif state == "replayed":
        state = server.pending.issue(REQUEST_TOOLS[1], args)
        assert server.pending.spend(state, REQUEST_TOOLS[1], args) == "ok"
    ctx = SimpleNamespace(
        client_capabilities=ClientCapabilities(
            elicitation=ElicitationCapability(form=FormElicitationCapability())
        ),
        protocol_version=MODERN_PROTOCOL_VERSIONS[0],
        request_state=state,
        input_responses=YES,
    )
    fn = server._tool_manager.get_tool(REQUEST_TOOLS[1]).fn
    try:
        result = await fn(ctx=ctx, **args)
    except ToolError:
        result = None
    assert result is None or isinstance(result, InputRequiredResult)
    assert approvals == [] and computer.gate.granted() == {}


def test_person_approval_is_built_in_exactly_one_place():
    source = Path(computer_mcp.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    sites = []
    for func in ast.walk(tree):
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(func):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "PersonApproval"
                ):
                    sites.append(func.name)
    # Nested walk reports the call once per enclosing function.
    assert set(sites) == {"_app_access_tool", "request_app_access"}
    assert source.count("PersonApproval(") == 1
    assert "set_level" not in source


# -- messages ------------------------------------------------------------------


def test_off_message_names_the_app_control_before_the_command():
    with pytest.raises(ComputerMCPDisabled) as e:
        build_computer(Store(Level.OFF))
    text = str(e.value)
    assert text.index("Settings under Computer use") < text.index(
        "gaia computer-use enable"
    )
    assert "`/computer-use` in the terminal app" in text
    assert "an agent cannot do it" in text
    assert "only as trustworthy as that app" in text


async def test_refusal_states_the_trust_limit():
    server, _, _ = _server(Level.SYSTEM)
    async with Client(server, mode="legacy") as client:
        result = await client.call_tool("pc_act", QUIT)
    assert "only as trustworthy as that app" in result.content[0].text


REPO = Path(__file__).resolve().parents[3]


def test_the_server_loads_nothing_of_the_agents_or_a_windows_provider():
    """gaia.computer and its MCP server stand alone, and cost nothing while off."""
    script = textwrap.dedent("""
        import sys

        def harness():
            prefixes = ("gaia.agents", "gaia.ui", "gaiapy", "gaia_agent")
            return {m for m in sys.modules if m.startswith(prefixes)}

        import gaia.computer, gaia.computer.store, gaia.computer.tools
        import gaia.connectors.app_routes
        import gaia.computer_use_cli
        print("AGENTS", sorted(harness()))
        # The gaia.mcp package itself imports its client mixin; the server adds nothing.
        import gaia.mcp
        before = harness()
        import gaia.mcp.servers.computer_mcp
        print("SERVER_AGENTS", sorted(harness() - before))
        print("PROVIDERS", sorted(m for m in sys.modules if m.startswith("gaia.computer.providers.")))
        """)
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        cwd=REPO,
        env={
            **os.environ,
            "PYTHONPATH": str(REPO / "src"),
            "LEMONADE_BASE_URL": "http://127.0.0.1:9",
        },
    )
    assert done.returncode == 0, done.stderr[-3000:]
    assert "\nAGENTS []" in "\n" + done.stdout, done.stdout
    assert "SERVER_AGENTS []" in done.stdout, done.stdout
    assert "PROVIDERS []" in done.stdout, done.stdout


def test_the_mcp_server_builds_the_shared_engine_with_connector_hints(monkeypatch):
    import gaia.computer.factory as factory
    from gaia.connectors import app_routes

    class On(CapabilityStore):
        def load(self):
            return Level.SYSTEM

    seen = {}

    def providers(hint_fn=None):
        seen["hint_fn"] = hint_fn
        return sim_providers()

    monkeypatch.setenv(computer_mcp.MCP_SWITCH_ENV, "1")
    monkeypatch.delenv("GAIA_COMPUTER_USE", raising=False)
    monkeypatch.setattr(factory, "platform_providers", providers)
    computer = computer_mcp.build_computer(On())
    try:
        assert seen["hint_fn"] is app_routes.connector_hint
    finally:
        computer.close()


def test_the_mcp_server_reads_the_keyring_store(monkeypatch):
    from gaia.computer.store import KeyringCapabilityStore

    monkeypatch.delenv("GAIA_COMPUTER_BACKEND", raising=False)
    assert isinstance(computer_mcp.saved_store(), KeyringCapabilityStore)
