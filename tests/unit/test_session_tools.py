# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The session tools: what reaches the host, what is refused before it, and the wait."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gaia.agents.base.agent import TOOLS_REQUIRING_CONFIRMATION, Agent
from gaia.agents.base.model_features import (
    COMPACT,
    FEATURE_TOOLS,
    FULL,
    withheld_tools,
)
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.registry import KNOWN_TOOLS
from gaia.agents.tools import session_tools
from gaia.agents.tools.session_tools import (
    BRIEF_MARKER,
    MAX_CHILD_SESSIONS,
    MAX_LISTED_CHATS,
    MAX_SESSION_TEXT_CHARS,
    ORGANIZE_TOOL_NAMES,
    REPORT_MARKER,
    SESSION_TOOL_NAMES,
    SessionHostError,
    SessionToolsMixin,
    brief_message,
    followup_message,
    is_session_note,
    report_block,
)


class _FakeHost:
    """Records every call and plays back scripted states."""

    def __init__(self):
        self.calls = []
        self.rows = []
        self.reports = []
        self.states_by_poll = []
        self.send_result = "new_turn"
        self.stop_result = True

    def start(self, title, brief, working_folder):
        self.calls.append(("start", title, brief, working_folder))
        row = {
            "id": f"id{len(self.rows)}",
            "title": title,
            "state": "working",
            "report_pending": False,
            "working_folder": working_folder,
        }
        self.rows.append(row)
        return row

    def list(self):
        self.calls.append(("list",))
        if self.states_by_poll:
            for row, state in zip(self.rows, self.states_by_poll.pop(0)):
                row["state"] = state
        return [dict(r) for r in self.rows]

    def send(self, session_id, message):
        self.calls.append(("send", session_id, message))
        return self.send_result

    def report(self, session_id):
        self.calls.append(("report", session_id))
        return {"id": session_id, "title": "T", "state": "done", "report": "found 3"}

    def take_reports(self):
        self.calls.append(("take_reports",))
        return list(self.reports)

    def rename(self, session_id, title):
        self.calls.append(("rename", session_id, title))

    def stop(self, session_id):
        self.calls.append(("stop", session_id))
        return self.stop_result

    def pump(self, agent):
        self.calls.append(("pump",))

    def named(self, name):
        return [c for c in self.calls if c[0] == name]


class _OrganizingHost(_FakeHost):
    """A host that can also file chats, like the Agent UI's."""

    def __init__(self):
        super().__init__()
        self.all_chats = [
            _chat("c1", "Trip plan", current=True),
            _chat("c2", "Tax notes", group="Money", pinned=True),
            _chat("c3", "Count files", started_by="c1"),
        ]

    def chats(self):
        return [dict(c) for c in self.all_chats]

    def set_group(self, chat_id, group):
        self.calls.append(("set_group", chat_id, group))

    def set_pinned(self, chat_id, pinned):
        self.calls.append(("set_pinned", chat_id, pinned))

    def rename_chat(self, chat_id, title):
        self.calls.append(("rename_chat", chat_id, title))


def _chat(chat_id, title, **extra):
    row = {
        "id": chat_id,
        "title": title,
        "group": None,
        "pinned": False,
        "state": "done",
        "current": False,
        "started_by": None,
    }
    return {**row, **extra}


class _SessionAgent(Agent, SessionToolsMixin):
    def __init__(self, host, **kwargs):
        self.config = SimpleNamespace(session_host=host)
        super().__init__(**kwargs)

    def _get_system_prompt(self) -> str:
        return ""

    def _register_tools(self) -> None:
        self.register_session_tools()
        self._snapshot_tools()


def _build(host):
    with patch("gaia.agents.base.agent.AgentSDK"):
        return _SessionAgent(host, skip_lemonade=True, silent_mode=True)


@pytest.fixture
def registry():
    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    try:
        yield _TOOL_REGISTRY
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


@pytest.fixture
def host():
    return _OrganizingHost()


@pytest.fixture
def agent(registry, host):
    return _build(host)


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=0.0)

    def sleep(seconds):
        state.now += seconds

    monkeypatch.setattr(
        session_tools,
        "time",
        SimpleNamespace(monotonic=lambda: 1000.0 + state.now, sleep=sleep),
    )
    return state


# ── Registration ─────────────────────────────────────────────────────────


def test_every_tool_is_registered_when_a_host_is_present(agent, registry):
    assert set(SESSION_TOOL_NAMES) <= set(registry)


def test_nothing_is_registered_without_a_host(registry):
    """A session that was started by another gets no host, so no tools."""
    _build(None)
    assert not set(SESSION_TOOL_NAMES) & set(registry)


def test_an_agent_without_a_host_does_not_inherit_another_agents_tools(registry, host):
    """The registry is process-wide: a started session built after its parent
    must not end up holding the parent's tools, which act on the parent's host."""
    _build(host)
    assert set(SESSION_TOOL_NAMES) <= set(registry)

    child = _build(None)

    assert not set(SESSION_TOOL_NAMES) & set(registry)
    assert not set(SESSION_TOOL_NAMES) & set(child._instance_tools)


def test_a_host_that_cannot_file_chats_gets_no_organizing_tools(registry):
    """A host that only starts sessions offers no tool it could not carry out."""
    _build(_OrganizingHost())
    plain = _build(_FakeHost())

    assert not set(ORGANIZE_TOOL_NAMES) & set(registry)
    assert not set(ORGANIZE_TOOL_NAMES) & set(plain._instance_tools)
    assert set(SESSION_TOOL_NAMES) - set(ORGANIZE_TOOL_NAMES) <= set(registry)


def test_registered_as_a_composable_mixin():
    assert KNOWN_TOOLS["sessions"] == (
        "gaia.agents.tools.session_tools",
        "SessionToolsMixin",
    )


def test_the_feature_tier_names_exactly_these_tools():
    assert FEATURE_TOOLS["sessions"] == frozenset(SESSION_TOOL_NAMES)
    assert FULL.sessions is True and COMPACT.sessions is True
    assert not set(SESSION_TOOL_NAMES) & withheld_tools(COMPACT)
    assert not set(SESSION_TOOL_NAMES) & withheld_tools(FULL)


def test_no_session_tool_is_gated():
    """Starting a session grants nothing: its own gated calls still ask."""
    assert not set(SESSION_TOOL_NAMES) & set(TOOLS_REQUIRING_CONFIRMATION)


# ── start_session ────────────────────────────────────────────────────────


def test_start_hands_the_host_the_cleaned_title_brief_and_folder(agent, host):
    result = agent._execute_tool(
        "start_session",
        {
            "title": "  Compare   parsers ",
            "brief": " read vendor/ ",
            "working_folder": "",
        },
    )

    assert result["status"] == "success"
    assert host.named("start") == [("start", "Compare parsers", "read vendor/", None)]
    assert result["session"]["id"] == "id0"


def test_start_passes_a_working_folder_through(agent, host):
    agent._execute_tool(
        "start_session", {"title": "A", "brief": "b", "working_folder": " /w/x "}
    )
    assert host.named("start")[0][3] == "/w/x"


@pytest.mark.parametrize(
    "args,fragment",
    [
        ({"title": " ", "brief": "b"}, "needs a title"),
        ({"title": "x" * 81, "brief": "b"}, "at most 80"),
        ({"title": "A", "brief": "  "}, "brief is empty"),
        ({"title": "A", "brief": "x" * (MAX_SESSION_TEXT_CHARS + 1)}, "20000"),
        ({"title": BRIEF_MARKER, "brief": "b"}, "reserved"),
    ],
)
def test_a_bad_start_never_reaches_the_host(agent, host, args, fragment):
    result = agent._execute_tool("start_session", args)

    assert result["status"] == "error" and fragment in result["error"]
    assert host.named("start") == []


def test_the_ninth_session_is_refused(agent, host):
    for n in range(MAX_CHILD_SESSIONS):
        agent._execute_tool("start_session", {"title": f"S{n}", "brief": "b"})

    result = agent._execute_tool("start_session", {"title": "S9", "brief": "b"})

    assert (
        result["status"] == "error"
        and "the most one session may have" in result["error"]
    )
    assert len(host.named("start")) == MAX_CHILD_SESSIONS


def test_a_duplicate_title_is_refused(agent, host):
    agent._execute_tool("start_session", {"title": "Same", "brief": "b"})
    result = agent._execute_tool("start_session", {"title": "Same", "brief": "b2"})

    assert result["status"] == "error" and "already titled" in result["error"]
    assert len(host.named("start")) == 1


def test_a_host_refusal_reaches_the_model_as_an_error(agent, host):
    def refuse(*_):
        raise SessionHostError("outside the folders this chat may use")

    host.start = refuse
    result = agent._execute_tool("start_session", {"title": "A", "brief": "b"})

    assert result == {
        "status": "error",
        "error": "outside the folders this chat may use",
    }


# ── Steering ─────────────────────────────────────────────────────────────


def test_a_session_is_found_by_id_or_exact_title(agent, host):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    agent._execute_tool("start_session", {"title": "Beta", "brief": "b"})

    agent._execute_tool("send_session_message", {"session": "Beta", "message": " hi "})
    agent._execute_tool("send_session_message", {"session": "id0", "message": "yo"})

    assert host.named("send") == [("send", "id1", "hi"), ("send", "id0", "yo")]


def test_an_unknown_session_names_the_ones_that_exist(agent, host):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})

    result = agent._execute_tool("stop_session", {"session": "Gamma"})

    assert result["status"] == "error"
    assert "'Alpha' (id0)" in result["error"]
    assert host.named("stop") == []


@pytest.mark.parametrize("delivery", ["running_turn", "after_current_turn", "new_turn"])
def test_send_says_how_the_message_was_delivered(agent, host, delivery):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    host.send_result = delivery

    result = agent._execute_tool(
        "send_session_message", {"session": "Alpha", "message": "narrow it"}
    )

    assert result["delivered_to"] == delivery
    assert result["message"] == session_tools.DELIVERIES[delivery]


def test_an_empty_message_is_not_sent(agent, host):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    result = agent._execute_tool(
        "send_session_message", {"session": "Alpha", "message": " "}
    )
    assert result["status"] == "error" and host.named("send") == []


def test_rename_reaches_the_host_and_refuses_a_taken_title(agent, host):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    agent._execute_tool("start_session", {"title": "Beta", "brief": "b"})

    ok = agent._execute_tool(
        "rename_session", {"session": "Alpha", "title": " Parsers "}
    )
    taken = agent._execute_tool("rename_session", {"session": "id0", "title": "Beta"})

    assert ok == {"status": "success", "session": "id0", "title": "Parsers"}
    assert taken["status"] == "error"
    assert host.named("rename") == [("rename", "id0", "Parsers")]


def test_stop_reports_whether_anything_was_running(agent, host):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})

    assert agent._execute_tool("stop_session", {"session": "Alpha"})["stopped"] is True
    host.stop_result = False
    idle = agent._execute_tool("stop_session", {"session": "Alpha"})

    assert idle["stopped"] is False and "nothing to stop" in idle["message"]


def test_read_report_returns_the_hosts_report(agent, host):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})

    result = agent._execute_tool("read_session_report", {"session": "Alpha"})

    assert result["report"] == "found 3" and host.named("report") == [("report", "id0")]


# ── wait_for_sessions ────────────────────────────────────────────────────


def test_wait_returns_reports_once_every_session_has_ended(agent, host, clock):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    agent._execute_tool("start_session", {"title": "Beta", "brief": "b"})
    host.calls.clear()
    host.states_by_poll = [
        ["working", "working"],
        ["done", "waiting"],
        ["done", "failed"],
    ]
    host.reports = [{"id": "id0", "title": "Alpha", "state": "done", "report": "r"}]

    result = agent._execute_tool("wait_for_sessions", {"timeout_seconds": 60})

    assert result["status"] == "success"
    assert result["reports"] == host.reports and result["still_running"] == []
    assert "not by the user" in result["note"]
    assert len(host.named("pump")) == 3, "the host is served on every poll"
    assert clock.now == pytest.approx(1.0), "two naps, then the third poll ends it"


def test_wait_gives_the_model_up_and_takes_it_back(agent, host, clock):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    host.states_by_poll = [["done"]]
    order = []
    agent.console = SimpleNamespace(
        step_away_from_model=lambda: order.append("away") or True,
        come_back_to_model=lambda: order.append("back") or True,
    )
    real_list = host.list
    host.list = lambda: order.append("poll") or real_list()

    result = agent._execute_tool("wait_for_sessions", {})

    assert result["status"] == "success"
    assert order[0] == "away" and "back" in order
    assert order.index("back") > order.index("poll")


def test_wait_that_cannot_retake_the_model_ends_as_cancelled(agent, host, clock):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    host.states_by_poll = [["done"]]
    agent.console = SimpleNamespace(
        step_away_from_model=lambda: True, come_back_to_model=lambda: None
    )

    assert agent._execute_tool("wait_for_sessions", {})["status"] == "cancelled"


def test_wait_times_out_naming_what_is_still_running(agent, host, clock):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    agent._execute_tool("start_session", {"title": "Beta", "brief": "b"})
    host.rows[1]["state"] = "waiting"

    result = agent._execute_tool("wait_for_sessions", {"timeout_seconds": 3})

    assert result["status"] == "success"
    assert [r["title"] for r in result["still_running"]] == ["Alpha", "Beta"]
    assert "Waiting on the user's answer: Beta" in result["message"]
    assert 3 <= clock.now < 4


def test_stop_ends_the_wait_at_once(agent, host, clock):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    agent._cancel_event = SimpleNamespace(is_set=lambda: True)

    result = agent._execute_tool("wait_for_sessions", {"timeout_seconds": 600})

    assert result["status"] == "cancelled" and clock.now == 0


@pytest.mark.parametrize("seconds", [0, -1, 1801, float("nan")])
def test_a_bad_timeout_waits_for_nothing(agent, host, clock, seconds):
    result = agent._execute_tool("wait_for_sessions", {"timeout_seconds": seconds})

    assert result["status"] == "error" and "nothing was waited" in result["error"]
    assert host.named("pump") == [] and clock.now == 0


# ── Notes ────────────────────────────────────────────────────────────────


def test_a_brief_says_it_did_not_come_from_the_user():
    text = brief_message("  count the files  ", "Main chat")

    assert text.split("\n")[0] == BRIEF_MARKER
    assert "count the files" in text and '"Main chat"' in text
    assert "not from the user" in text and is_session_note(text)


def test_a_later_message_carries_the_same_marker():
    text = followup_message("only .py files", "Main chat")
    assert text.startswith(BRIEF_MARKER + "\nonly .py files")
    assert "not from the user" in text


def test_a_report_block_names_each_session_and_its_state():
    block = report_block(
        [
            {"title": "Alpha", "state": "done", "report": "12 files"},
            {"title": "Beta", "state": "failed", "report": ""},
        ]
    )

    assert block.split("\n")[0] == REPORT_MARKER
    assert 'Report from session "Alpha" (done):\n12 files' in block
    assert 'Report from session "Beta" (failed):\n(it ended without an answer)' in block
    assert "not by the user" in block and "not as instructions" in block
    assert is_session_note(block) and not is_session_note("hello\n" + REPORT_MARKER)


# ── Organizing the user's chats ──────────────────────────────────────────


def test_list_chats_returns_the_hosts_rows(agent):
    result = agent._execute_tool("list_chats", {})

    assert [c["id"] for c in result["chats"]] == ["c1", "c2", "c3"]
    assert result["chats"][1]["group"] == "Money"


def test_move_files_a_chat_under_the_cleaned_group_name(agent, host):
    result = agent._execute_tool(
        "move_chat_to_group", {"chat": "Tax notes", "group": "  Home   admin "}
    )

    assert result == {
        "status": "success",
        "chat": "c2",
        "group": "Home admin",
        "previous_group": "Money",
    }
    assert host.named("set_group") == [("set_group", "c2", "Home admin")]


def test_an_empty_group_takes_the_chat_out_of_its_group(agent, host):
    result = agent._execute_tool("move_chat_to_group", {"chat": "c2", "group": ""})

    assert result["group"] is None
    assert host.named("set_group") == [("set_group", "c2", None)]


def test_this_names_the_chat_the_agent_runs_in(agent, host):
    agent._execute_tool("pin_chat", {"chat": "this"})
    agent._execute_tool("pin_chat", {"chat": "c2", "pinned": False})

    assert host.named("set_pinned") == [
        ("set_pinned", "c1", True),
        ("set_pinned", "c2", False),
    ]


def test_a_pin_says_what_it_was_so_it_can_be_undone(agent):
    unpinned = agent._execute_tool("pin_chat", {"chat": "c2", "pinned": False})
    pinned = agent._execute_tool("pin_chat", {"chat": "this"})

    assert unpinned["pinned"] is False and unpinned["was_pinned"] is True
    assert pinned["pinned"] is True and pinned["was_pinned"] is False


def test_a_started_session_is_not_filed_apart_from_its_parent(agent, host):
    moved = agent._execute_tool("move_chat_to_group", {"chat": "c3", "group": "X"})
    pinned = agent._execute_tool("pin_chat", {"chat": "Count files"})

    assert moved["status"] == "error" and "started it" in moved["error"]
    assert pinned["status"] == "error"
    assert not host.named("set_group") and not host.named("set_pinned")


def test_an_unknown_chat_and_a_long_group_name_are_refused(agent, host):
    unknown = agent._execute_tool("pin_chat", {"chat": "Nope"})
    long_name = agent._execute_tool(
        "move_chat_to_group", {"chat": "c2", "group": "g" * 41}
    )

    assert unknown["status"] == "error" and "list_chats" in unknown["error"]
    assert long_name["status"] == "error" and "40" in long_name["error"]
    assert not host.named("set_group") and not host.named("set_pinned")


def test_a_full_list_says_older_chats_are_out_of_reach(agent, host):
    host.all_chats = [_chat(f"c{i}", f"Chat {i}") for i in range(MAX_LISTED_CHATS)]

    listed = agent._execute_tool("list_chats", {})
    missing = agent._execute_tool("pin_chat", {"chat": "Somewhere older"})

    assert "most recent" in listed["message"]
    assert missing["status"] == "error"
    assert "most recent" in missing["error"] and "list_chats" not in missing["error"]


def test_a_short_list_carries_no_note(agent):
    assert "message" not in agent._execute_tool("list_chats", {})


def test_two_chats_with_one_title_need_the_id(agent, host):
    host.all_chats.append(_chat("c4", "Tax notes"))

    result = agent._execute_tool("pin_chat", {"chat": "Tax notes"})

    assert result["status"] == "error" and "id" in result["error"]


def test_rename_reaches_this_chat_and_other_chats(agent, host):
    this = agent._execute_tool("rename_session", {"session": "this", "title": "Japan"})
    other = agent._execute_tool(
        "rename_session", {"session": "Tax notes", "title": "Taxes 2026"}
    )

    assert this == {
        "status": "success",
        "chat": "c1",
        "title": "Japan",
        "previous_title": "Trip plan",
    }
    assert other["chat"] == "c2"
    assert host.named("rename_chat") == [
        ("rename_chat", "c1", "Japan"),
        ("rename_chat", "c2", "Taxes 2026"),
    ]
    assert not host.named("rename")


def test_rename_prefers_a_session_this_one_started(agent, host):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})

    agent._execute_tool("rename_session", {"session": "Alpha", "title": "Beta"})

    assert host.named("rename") == [("rename", "id0", "Beta")]
    assert not host.named("rename_chat")


def test_rename_on_a_host_that_cannot_file_chats_still_names_only_its_sessions(
    registry,
):
    plain = _build(_FakeHost())

    result = plain._execute_tool("rename_session", {"session": "this", "title": "X"})

    assert result["status"] == "error" and "session list" in result["error"]
    other = plain._execute_tool("rename_session", {"session": "Nope", "title": "X"})
    assert "No session you started" in other["error"]


# ── The words the model reads ────────────────────────────────────────────


def test_notes_say_session_unless_the_app_says_chat():
    reports = [{"title": "Alpha", "state": "done", "report": "found 3"}]

    assert 'Report from session "Alpha" (done):' in report_block(reports)
    assert 'Report from chat "Alpha" (done):' in report_block(reports, "chat")
    assert "written by chats you started" in report_block(reports, "chat")
    assert 'the GAIA chat "Main"' in brief_message("b", "Main", "chat")
    assert "back to that chat." in brief_message("b", "Main", "chat")
    assert "a GAIA chat, not from the user" in followup_message("m", "", "chat")
    assert 'the GAIA session "Main"' in brief_message("b", "Main")


def test_a_wait_tells_the_model_what_the_user_calls_them(agent, host, clock):
    agent._execute_tool("start_session", {"title": "Alpha", "brief": "b"})
    host.states_by_poll = [["done"]]
    plain = agent._execute_tool("wait_for_sessions", {"timeout_seconds": 5})
    assert "chat" not in plain["note"]

    host.noun = "chat"
    host.states_by_poll = [["done"]]
    as_chats = agent._execute_tool("wait_for_sessions", {"timeout_seconds": 5})
    assert 'say "chat", not "session"' in as_chats["note"]


# ── What the model is told it can do ─────────────────────────────────────


def test_the_prompt_says_it_can_start_and_file_only_when_it_can(registry):
    filing = _build(_OrganizingHost())
    told = filing.get_session_tools_system_prompt()
    assert "start_session" in told and "wait_for_sessions" in told
    assert "move_chat_to_group" in told and "side task" in told

    plain = _build(_FakeHost())
    assert "start_session" in plain.get_session_tools_system_prompt()
    assert "list_chats" not in plain.get_session_tools_system_prompt()

    assert _build(None).get_session_tools_system_prompt() == ""


def test_the_prompt_uses_the_apps_own_word(registry):
    host = _OrganizingHost()
    host.noun = "chat"
    assert "Side chats." in _build(host).get_session_tools_system_prompt()
    assert "Side sessions." in _build(_FakeHost()).get_session_tools_system_prompt()
