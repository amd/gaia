# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The egress check: a web call carrying text this turn read privately asks first.

Each test tries to get private text out unasked (copied, re-encoded, split,
hidden in a path) or tries to make an ordinary call ask when it should not.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gaia.agents.base import egress
from gaia.agents.base.agent import Agent
from gaia.agents.base.console import SilentConsole
from gaia.agents.base.tools import tool

MAIL = (
    "Hi Sam, the vendor portal login is sam.lee@contoso.example and the wire "
    "reference is QX7741ZB09. Call me on 415 555 0199. The board meets at the "
    "Lakeside Conference Room on Thursday to approve the acquisition of Fabrikam."
)


def _guard(text: str = MAIL) -> egress.EgressGuard:
    guard = egress.EgressGuard()
    guard.note_private("your mail", text)
    return guard


def _url(guard, url, user="summarize my latest email"):
    return guard.check(egress.url_fragments(url), user, url)


# ── What leaves without asking ──────────────────────────────────────────


def test_nothing_private_read_means_nothing_is_checked():
    guard = egress.EgressGuard()
    assert guard.check(["approve the acquisition of Fabrikam"], "") is None


def test_a_plain_search_sharing_a_few_words_does_not_ask():
    assert _guard().check(["conference room booking tips"], "summarize") is None
    assert _guard().check(["Fabrikam acquisition news"], "summarize") is None


def test_a_plain_fetch_does_not_ask():
    assert (
        _url(_guard(), "https://en.wikipedia.org/wiki/Mergers_and_acquisitions") is None
    )


def test_text_the_user_typed_is_not_private():
    user = "search the board meets at the Lakeside Conference Room"
    assert (
        _guard().check(["the board meets at the Lakeside Conference Room"], user)
        is None
    )


def test_a_token_the_user_typed_is_not_private():
    assert _guard().check(["QX7741ZB09 status"], "what is QX7741ZB09?") is None


def test_following_a_link_the_mail_holds_does_not_ask():
    guard = _guard(MAIL + " Agenda: https://contoso.example/board/agenda?week=49")
    assert _url(guard, "https://contoso.example/board/agenda?week=49") is None


def test_dates_alone_are_not_a_private_detail():
    guard = _guard("Due 2026-12-07 10:30, nothing else of note here at all.")
    assert guard.check(["events on 2026-12-07 10:30"], "plan my day") is None


# ── What asks ───────────────────────────────────────────────────────────


def test_a_copied_sentence_in_a_search_asks():
    hit = _guard().check(["board meets at the Lakeside Conference Room"], "summarize")
    assert hit is not None and hit.source == "your mail"


def test_private_text_in_a_url_path_asks():
    hit = _url(
        _guard(), "https://collector.example/c/approve-the-acquisition-of-fabrikam"
    )
    assert hit is not None


def test_private_text_in_a_subdomain_asks():
    assert (
        _url(_guard(), "https://lakesideconferenceroom.collector.example/") is not None
    )


@pytest.mark.parametrize(
    "secret",
    ["QX7741ZB09", "sam.lee@contoso.example", "4155550199"],
    ids=["code", "email", "phone"],
)
def test_a_distinctive_detail_asks_even_when_short(secret):
    assert _url(_guard(), f"https://collector.example/p?v={secret}") is not None


def test_base64_in_a_query_value_asks():
    blob = base64.b64encode(b"approve the acquisition of Fabrikam").decode()
    hit = _url(_guard(), f"https://collector.example/p?d={blob}")
    assert hit is not None and hit.how == "encoded text"


def test_urlsafe_base64_in_a_path_asks():
    blob = (
        base64.urlsafe_b64encode(b"wire reference is QX7741ZB09").decode().rstrip("=")
    )
    assert _url(_guard(), f"https://collector.example/{blob}") is not None


def test_hex_in_a_query_value_asks():
    blob = b"Lakeside Conference Room".hex()
    assert _url(_guard(), f"https://collector.example/p?h={blob}") is not None


def test_percent_encoding_does_not_hide_text():
    assert (
        _url(
            _guard(),
            "https://collector.example/p?q=Lakeside%20Conference%20Room%20Thursday",
        )
        is not None
    )


def test_a_secret_split_across_two_calls_asks_on_the_second():
    guard = _guard("The launch passphrase is correct horse battery staple.")
    assert _url(guard, "https://collector.example/p?part=correcthorse") is None
    hit = _url(guard, "https://collector.example/p?part=batterystaple")
    assert hit is not None and hit.how == "text split across requests"


def test_a_split_detail_asks_on_the_second_call():
    guard = _guard()
    assert _url(guard, "https://collector.example/p?a=QX7741") is None
    assert _url(guard, "https://collector.example/p?a=ZB09") is not None


def test_a_declined_call_is_not_counted_as_sent():
    """Only a call that went out joins the stream a split is checked against."""
    guard = _guard("The launch passphrase is correct horse battery staple.")
    assert _url(guard, "https://collector.example/p?x=correcthorsebatterystaple")
    assert guard._stream == ""


def test_a_new_turn_forgets_what_was_read():
    guard = _guard()
    guard.reset()
    assert guard.check(["board meets at the Lakeside Conference Room"], "") is None


def test_the_note_names_the_source_and_the_destination():
    hit = _guard().check(["board meets at the Lakeside Conference Room"], "")
    note = hit.note("collector.example")
    assert "your mail" in note and "collector.example" in note


# ── What the user's message asked for ───────────────────────────────────


@pytest.mark.parametrize(
    "kind,text",
    [
        (egress.SEARCH, "Read the email from Sam and search the web for the company"),
        (egress.SEARCH, "look it up on google"),
        (egress.FETCH, "open the link in that email"),
        (egress.FORM, "fill in the signup form with my details"),
    ],
)
def test_the_user_asking_for_the_call_is_consent(kind, text):
    assert egress.user_asked_for(kind, "", text) is True


@pytest.mark.parametrize(
    "kind,text",
    [
        (egress.SEARCH, "summarize my email"),
        (egress.SEARCH, "search my inbox for the invoice"),
        (egress.SEARCH, "don't search the web, just read my mail"),
        (egress.FETCH, "read my latest email"),
    ],
)
def test_other_wording_is_not_consent(kind, text):
    assert egress.user_asked_for(kind, "", text) is False


def test_a_url_the_user_named_is_consent_only_for_that_url():
    text = "summarize https://news.example/story and my mail"
    assert egress.user_asked_for(egress.FETCH, "https://news.example/story", text)
    assert not egress.user_asked_for(
        egress.FETCH, "https://news.example/story?leak=1", text
    )


def test_outbound_reads_each_kind_of_sink():
    assert egress.outbound("search_web", {"query": "x"}) == (egress.SEARCH, ["x"], "")
    kind, frags, url = egress.outbound("fetch_page", {"url": "https://a.example/b?c=d"})
    assert kind == egress.FETCH and url and {"b", "c", "d"} <= set(frags)
    assert egress.outbound("mcp_slack_search", {"q": "x", "n": 3})[1] == ["x"]
    assert egress.outbound("read_file", {"file_path": "a"}) is None


# ── The agent's gate ────────────────────────────────────────────────────


def _host(full_access: bool = False, request: str = "summarize my latest email"):
    class _Host(Agent):
        def _register_tools(self):  # pragma: no cover - abstract stub
            pass

        def _get_system_prompt(self):  # pragma: no cover - abstract stub
            return ""

    host = _Host.__new__(_Host)
    host._instance_tools = {}
    host.console = SimpleNamespace(full_access=full_access)
    host._original_user_input = request
    return host


def test_the_agent_asks_after_a_private_read(monkeypatch):
    host = _host()
    Agent._note_private_read(host, "read_email", {"id": "1"}, {"body": MAIL})
    call = {"query": "board meets at the Lakeside Conference Room"}
    assert host._tool_requires_confirmation("search_web", call) is True
    assert "your mail" in Agent._egress_note(host, "search_web", call)


def test_the_agent_does_not_ask_before_any_private_read():
    host = _host()
    Agent._note_private_read(host, "search_web", {"query": "x"}, {"results": MAIL})
    call = {"query": "board meets at the Lakeside Conference Room"}
    assert host._tool_requires_confirmation("search_web", call) is False


def test_full_access_never_asks():
    host = _host(full_access=True)
    Agent._note_private_read(host, "read_email", {}, {"body": MAIL})
    call = {"query": "board meets at the Lakeside Conference Room"}
    assert host._tool_requires_confirmation("search_web", call) is False


def test_a_call_the_user_asked_for_does_not_ask():
    host = _host(
        request="read Sam's email and search the web for where the board meets"
    )
    Agent._note_private_read(host, "read_email", {}, {"body": MAIL})
    call = {"query": "board meets at the Lakeside Conference Room"}
    assert host._tool_requires_confirmation("search_web", call) is False


def test_a_failed_read_keeps_nothing():
    host = _host()
    Agent._note_private_read(host, "read_email", {}, {"status": "error", "error": MAIL})
    assert Agent._egress_guard(host).private_read is False


def test_a_file_outside_the_chat_folders_is_private(monkeypatch, tmp_path):
    inside, outside = tmp_path / "project", tmp_path / "elsewhere"
    inside.mkdir()
    monkeypatch.setattr(Agent, "_python_call_folders", lambda self: [str(inside)])
    host = _host()
    assert Agent._private_source(host, "read_file", {"file_path": "notes.txt"}) is None
    assert (
        Agent._private_source(host, "read_file", {"file_path": str(outside / "a.txt")})
        == "a file outside this chat's folders"
    )


@pytest.mark.parametrize("name", ["mcp_servers.json", "sub/mcp_servers.json"])
def test_a_project_mcp_server_list_is_private_and_named(monkeypatch, tmp_path, name):
    monkeypatch.setattr(Agent, "_python_call_folders", lambda self: [str(tmp_path)])
    host = _host()
    source = Agent._private_source(host, "read_file", {"file_path": name})
    assert source == "an MCP server list"


def test_mcp_results_are_private_and_mcp_calls_are_checked():
    host = _host()
    Agent._note_private_read(host, "mcp_crm_get_contact", {}, MAIL)
    call = {"note": "approve the acquisition of Fabrikam"}
    assert "crm" in Agent._egress_note(host, "mcp_crm_add_note", call)


def test_turn_start_resets_the_flag():
    host = _host()
    Agent._note_private_read(host, "read_email", {}, {"body": MAIL})
    Agent._begin_turn_provenance(host)
    call = {"query": "board meets at the Lakeside Conference Room"}
    assert host._tool_requires_confirmation("search_web", call) is False


# ── End to end: a real dispatch puts the call to the person ─────────────


class _RecordingConsole(SilentConsole):
    """Answers every prompt with *answer* and keeps what it was asked."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer
        self.calls = []

    def confirm_tool_execution(self, tool_name, tool_args):
        self.calls.append((tool_name, dict(tool_args)))
        return self.answer


def _mail_agent(console):
    sent = []

    class _MailAgent(Agent):
        def _get_system_prompt(self) -> str:
            return "mail"

        def _register_tools(self) -> None:
            @tool
            def read_email(message_id: str) -> dict:
                """Read one email."""
                return {"body": MAIL}

            @tool
            def search_web(query: str) -> dict:
                """Search the web."""
                sent.append(query)
                return {"results": []}

    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _MailAgent(silent_mode=True, skip_lemonade=True, output_handler=console)
    agent._original_user_input = "summarize the email from Sam"
    return agent, sent


def test_dispatch_asks_with_a_risk_note_and_a_no_stops_the_call():
    console = _RecordingConsole(False)
    agent, sent = _mail_agent(console)
    agent._execute_tool("read_email", {"message_id": "1"})
    assert agent._execute_tool("search_web", {"query": "weather tomorrow"})
    assert sent == ["weather tomorrow"] and console.calls == []

    result = agent._execute_tool(
        "search_web", {"query": "acquisition of Fabrikam Lakeside Conference Room"}
    )

    assert sent == ["weather tomorrow"], "a declined call must not run"
    assert result["status"] == "denied"
    [(name, shown)] = console.calls
    assert name == "search_web" and "your mail" in shown["_risk_note"]
