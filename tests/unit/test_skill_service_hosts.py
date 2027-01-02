# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every bundled skill tool, called through the native service against fakes.

A tool that can't find its mailbox, calendar or browser pane answers in words, so
"the call returned" proves nothing: each call here must get past its host.
"""

import base64
import json
import sys
from pathlib import Path

import httpx
import pytest

from gaia.agents.base import tools as tools_mod
from gaia.agents.tools._email import fixture as mail_fixture
from gaia.browser import driver as browser_driver
from gaia.browser._pane_bridge import DISCOVERY_ENV
from gaia.skill_service import SkillService, _SkillHost
from gaia.skills import parse_skill_file

from .browser_pane_fake import FakeBridge, fixture

pytestmark = pytest.mark.allow_network

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "hub" / "skills"
MBOX = REPO / "tests" / "fixtures" / "gaia" / "email" / "eval_inbox.mbox"
ACCOUNT = "me@example.com"
MAIL = {"to": "dana@example.com", "subject": "Hi", "body": "Hello there"}
EVENT = {
    "id": "g1",
    "summary": "Budget review",
    "start": {"dateTime": "2026-11-03T14:00:00Z"},
    "end": {"dateTime": "2026-11-03T15:00:00Z"},
    "organizer": {"email": ACCOUNT, "self": True},
    "attendees": [{"email": "dana@example.com"}],
}
TARGET = {
    "event_id": "g1",
    "expected_title": "Budget review",
    "expected_start": "2026-11-03T14:00:00Z",
    "notify_attendees": ["dana@example.com"],
}
WINDOW = {"start": "2026-11-03T00:00:00Z", "end": "2026-11-04T00:00:00Z"}
DECK = {"title": "Plan", "slides": [{"title": "One", "bullets": ["a", "b"]}]}

# Arguments for every declared tool: a new bundled tool needs a row here.
CALLS = {
    "browser-pane/browser_screenshot": {},
    "browser-pane/browser_logs": {},
    "browser-pane/browser_press": {"key": "End"},
    "browser-pane/browser_viewport": {"preset": "mobile"},
    "browser-pane/browser_tabs": {},
    "browser-pane/browser_dialog": {},
    "browser-pane/browser_eval": {"expression": "document.title"},
    "browser-pane/browser_batch": {"steps": [{"tool": "browser_snapshot"}]},
    "browser-pane/dev_server": {"action": "list"},
    "calculators/show_tip_calculator": {"bill": 42},
    "calculators/show_loan_calculator": {
        "price": 1000,
        "annual_rate_percent": 5,
        "years": 2,
    },
    "calendar/list_calendar_events": WINDOW,
    "calendar/check_calendar_availability": WINDOW,
    "calendar/create_calendar_event": {
        "title": "Lunch",
        "start": "2026-11-03T12:00:00Z",
        "end": "2026-11-03T13:00:00Z",
        "calendar_account": ACCOUNT,
        "notify_attendees": ["kit@example.com"],
    },
    "calendar/update_calendar_event": {**TARGET, "new_title": "Budget"},
    "calendar/cancel_calendar_event": TARGET,
    "guides/show_recipe": {
        "title": "Toast",
        "servings": 1,
        "ingredients": ["1 slice bread"],
        "steps": ["Toast 2 minutes"],
    },
    "guides/show_workout": {"title": "Push", "exercises": ["Push-ups: 3 sets of 12"]},
    "guides/show_how_to": {"title": "Fix it", "steps": ["Turn it off"]},
    "guides/show_checklist": {"title": "Camping", "items": ["Tent"]},
    "guides/show_itinerary": {"title": "Lisbon", "days": ["Day 1 - Lisbon: walk"]},
    "log-triage/triage_logs": {"paths": ["app.log"]},
    "office-docs/verify_workbook": {"file_path": "missing.xlsx"},
    "office-docs/verify_document": {"file_path": "missing.docx"},
    "report-from-sources/inventory_data_files": {"folder": "."},
    "report-from-sources/series_from_workbook": {
        "file_path": "missing.xlsx",
        "labels": ["Sales"],
    },
    "report-from-sources/chart_into_workbook": {
        "file_path": "missing.xlsx",
        "output_path": "out.xlsx",
        "labels": ["Sales"],
    },
    "rss-digest/fetch_rss": {"url": "https://example.invalid/feed"},
    "send-email/list_drafts": {},
    "send-email/create_draft": MAIL,
    "send-email/update_draft": {"draft_id": "draft", "body": "B"},
    "send-email/discard_draft": {"draft_id": "draft"},
    "send-email/send_draft": {"draft_id": "draft"},
    "send-email/send_now": MAIL,
    "send-email/reply_to_message": {"message_id": "inbox", "body": "Thanks"},
    "send-email/forward_message": {"message_id": "inbox", "to": "kit@example.com"},
    "slide-decks/build_deck": {"outline": DECK, "output_path": "deck.pptx"},
    "slide-decks/verify_deck": {"path": "missing.pptx"},
    "slide-decks/export_slide_image": {"deck_path": "missing.pptx"},
    "slide-decks/build_deck_from_markdown": {"markdown": "# Plan\n\n- a\n"},
    "slide-decks/add_slide": {"deck_path": "missing.pptx", "slide": {"title": "x"}},
    "slide-decks/update_slide": {
        "deck_path": "missing.pptx",
        "index": 1,
        "slide": {"title": "x"},
    },
    "slide-decks/list_blueprints": {},
    "slide-decks/outline_from_blueprint": {"name": "missing"},
    "slide-decks/deck_outline_from_markdown": {"markdown": "# Plan\n\n- a\n"},
    "slide-decks/update_deck_prefs": {},
}
#: Their fakes hold what they need, so nothing but the host can fail them.
MUST_SUCCEED = {
    name
    for name in CALLS
    if name.split("/")[0]
    in ("browser-pane", "calculators", "calendar", "guides", "send-email")
} - {"browser-pane/browser_dialog"}
ASKS = {
    "browser-pane/browser_eval",
    "calendar/create_calendar_event",
    "calendar/update_calendar_event",
    "calendar/cancel_calendar_event",
    "send-email/create_draft",
    "send-email/update_draft",
    "send-email/discard_draft",
    "send-email/send_draft",
    "send-email/send_now",
    "send-email/reply_to_message",
    "send-email/forward_message",
}
OUTSIDE_UNDO = set(
    json.loads((REPO / "tests/fixtures/gaiacpp_tools.json").read_text("utf-8"))[
        "skill_outside_undo"
    ]
)
NEEDS_PERSON = ASKS - {
    "send-email/create_draft",
    "send-email/update_draft",
    "send-email/discard_draft",
}
NO_HOST = (
    "no mailbox connection",
    "no browser tools",
    "does not ask",
    "browser-pane tools work only",
    "works only inside a skill tool",
    "has no attribute",
)


def _starter(name):
    folder = SKILLS / name
    return {
        str(path.relative_to(folder))
        .replace("\\", "/"): base64.b64encode(path.read_bytes())
        .decode()
        for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def _google(request):
    path = request.url.path
    if request.method == "GET" and path.endswith("/events"):
        return httpx.Response(200, json={"items": [EVENT]})
    if path.endswith("/freeBusy"):
        return httpx.Response(200, json={"calendars": {"primary": {"busy": []}}})
    return httpx.Response(204 if request.method == "DELETE" else 200, json=EVENT)


@pytest.fixture
def service(tmp_path, monkeypatch):
    from gaia.agents.tools._calendar import GoogleCalendarBackend
    from gaia.agents.tools._calendar.scopes import SCOPE_GOOGLE_CALENDAR_EVENTS

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_AUTO_APPROVE_TOOLS", raising=False)
    monkeypatch.setattr(browser_driver, "installed", lambda: False)
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: "UTC")
    monkeypatch.setattr(
        "gaia.connectors.api.get_connection",
        lambda p: (
            {"account_email": ACCOUNT, "scopes": [SCOPE_GOOGLE_CALENDAR_EVENTS]}
            if p == "google"
            else None
        ),
    )
    monkeypatch.setattr(
        "gaia.connectors.grants.list_agent_grants",
        lambda p: {"installed:gaia": [SCOPE_GOOGLE_CALENDAR_EVENTS]},
    )
    monkeypatch.setattr(
        _SkillHost,
        "_calendar_backend",
        GoogleCalendarBackend(
            lambda: "tok",
            http_client=httpx.Client(transport=httpx.MockTransport(_google)),
        ),
        raising=False,
    )
    monkeypatch.setattr(_SkillHost, "_calendar_provider", "google", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    (work / "app.log").write_text("2026-01-02 10:00:00 ERROR disk full\n")
    monkeypatch.chdir(work)
    bridge = FakeBridge()
    bridge.serve(5000)
    bridge.replies["script"] = fixture("script_ok.json")
    discovery = tmp_path / "run" / "browser-pane.json"
    bridge.write_discovery(discovery)
    monkeypatch.setenv(DISCOVERY_ENV, str(discovery))
    saved = dict(tools_mod._TOOL_REGISTRY)
    saved_path = list(sys.path)
    made = SkillService()
    made.work = work
    made.bridge = bridge
    yield made
    made.close()
    bridge.close()
    tools_mod._TOOL_REGISTRY.clear()
    tools_mod._TOOL_REGISTRY.update(saved)
    # The app gives each call its own process; here a skill's modules would outlive its temp copy.
    sys.path[:] = saved_path
    for name, module in list(sys.modules.items()):
        if "gaia-skill-call-" in (getattr(module, "__file__", None) or ""):
            del sys.modules[name]


@pytest.fixture
def mailbox(monkeypatch):
    """The offline mailbox, one for the whole test: each call builds a new host."""
    monkeypatch.setenv(mail_fixture.EVAL_MAILBOX_ENV, str(MBOX))
    mail_fixture.set_attached(True)
    backend = mail_fixture.build_fixture_backend(str(MBOX))
    monkeypatch.setattr(
        mail_fixture, "build_fixture_backend", lambda *_args, **_kwargs: backend
    )
    yield backend
    mail_fixture.set_attached(True)


def _params(service, qualified, arguments, **extra):
    skill, tool = qualified.split("/")
    return {
        "args": {"skill": skill, "tool": tool, "arguments": arguments},
        "starter": _starter(skill),
        "online": True,
        "cwd": str(service.work),
        "roots": [str(service.work)],
        "surface": "agent_ui",
        "session": "chat-1",
        "attended": True,
        "sites": [],
        **extra,
    }


def _call(service, qualified, arguments, **extra):
    checked = service.dispatch(
        "prepare_skill_tool", _params(service, qualified, arguments, **extra)
    )
    if "refused" in checked:
        return checked, checked["refused"]
    return checked, service.dispatch("run_skill_tool", {})


def test_every_bundled_tool_has_a_row():
    declared = {
        skill.namespaced_tool_name(tool)
        for folder in SKILLS.iterdir()
        if (folder / "tools.py").is_file()
        for skill in [parse_skill_file(folder)]
        for tool in skill.tool_names
    }
    assert declared == set(CALLS)


@pytest.mark.parametrize("qualified", sorted(CALLS))
def test_the_tool_reaches_its_host(service, monkeypatch, request, qualified):
    if qualified.startswith("slide-decks/"):
        pytest.importorskip("pptx")
    arguments = dict(CALLS[qualified])
    if qualified.startswith("send-email/"):
        request.getfixturevalue("mailbox")
        if "draft_id" in arguments:
            _, made = _call(service, "send-email/create_draft", MAIL)
            arguments["draft_id"] = made["result"]["draft_id"]
        if "message_id" in arguments:
            host = _SkillHost(_params(service, qualified, {}))
            inbox = json.loads(_mail_tool(host, "list_inbox")(limit=1))
            arguments["message_id"] = inbox["messages"][0]["id"]
    if qualified.startswith("rss-digest/"):
        monkeypatch.setattr(
            "gaia.web.client.WebClient.get",
            lambda self, url, **_: (_ for _ in ()).throw(ValueError("offline")),
        )
    checked, reply = _call(service, qualified, arguments)
    said = json.dumps(reply)
    assert not [words for words in NO_HOST if words in said], said
    if qualified in {
        "slide-decks/build_deck",
        "slide-decks/build_deck_from_markdown",
        "slide-decks/add_slide",
        "slide-decks/update_slide",
        "slide-decks/export_slide_image",
        "slide-decks/update_deck_prefs",
        "report-from-sources/chart_into_workbook",
    }:
        assert checked["asks"] is True, checked
    if "refused" not in checked:
        # The undo line names this call when it can change something.
        assert not checked["changes"] or qualified in OUTSIDE_UNDO, (
            f"{qualified} changes something undo can't put back: list it under "
            '"skill_outside_undo" in tests/fixtures/gaiacpp_tools.json'
        )
        assert checked["changes"] is checked["asks"]
    if qualified in MUST_SUCCEED:
        assert reply["status"] == "success", said
        assert checked["asks"] is (qualified in ASKS), checked
        # Only a new draft may be answered "always", for the rest of the chat.
        assert bool(checked.get("chat_grant")) is (
            qualified == "send-email/create_draft"
        ), checked
        assert bool(checked["shown"].get("_needs_person")) is (
            qualified in NEEDS_PERSON and not qualified.startswith("send-email/")
        ), checked


@pytest.mark.parametrize(
    "tool, option, value",
    [
        ("slide-decks/verify_deck", "render_dir", "images"),
        ("log-triage/triage_logs", "output_path", "errors.csv"),
    ],
)
def test_optional_skill_outputs_ask_only_when_requested(service, tool, option, value):
    if tool.startswith("slide-decks/"):
        pytest.importorskip("pptx")
    args = CALLS[tool]
    prepare = "prepare_skill_tool"
    assert service.dispatch(prepare, _params(service, tool, args))["asks"] is False
    output = {**args, option: str(service.work / value)}
    assert service.dispatch(prepare, _params(service, tool, output))["asks"] is True
    assert tool in OUTSIDE_UNDO
    assert not (service.work / value).exists()


def test_replacing_a_deck_waits_for_approval_and_respects_cancel(service):
    pptx = pytest.importorskip("pptx")
    path = service.work / "plan.pptx"
    pptx.Presentation().save(path)
    original = path.read_bytes()
    params = _params(
        service, "slide-decks/build_deck", {"outline": DECK, "output_path": str(path)}
    )
    check = service.dispatch("prepare_skill_tool", params)
    assert check["asks"] is True
    assert check["shown"]["output_path"] == str(path)
    assert path.read_bytes() == original
    service.dispatch("cancel_skill_tool", {})
    with pytest.raises(PermissionError, match="not checked"):
        service.dispatch("run_skill_tool", {})
    assert path.read_bytes() == original


def test_with_nobody_there_only_a_new_deck_is_saved_unasked(service):
    pptx = pytest.importorskip("pptx")

    def asks(path):
        args = {"outline": DECK, "output_path": str(path)}
        params = _params(service, "slide-decks/build_deck", args, attended=False)
        checked = service.dispatch("prepare_skill_tool", params)
        assert checked["changes"] is True
        return checked["asks"]

    theirs = service.work / "theirs.pptx"
    pptx.Presentation().save(theirs)
    assert asks(service.work / "new.pptx") is False
    assert asks(theirs) is True
    with pytest.raises(PermissionError, match="not in allowed paths"):
        asks(service.work.parent / "elsewhere.pptx")


def test_an_unattended_save_counts_for_undo_but_cannot_replace_a_user_edit(service):
    pytest.importorskip("pptx")
    path = service.work / "created.pptx"
    tool = "slide-decks/build_deck"
    args = {"outline": DECK, "output_path": str(path)}
    checked, saved = _call(service, tool, args, attended=False)
    assert checked["changes"] is True and checked["asks"] is False
    assert saved["status"] == "success" and saved["made"] and path.is_file(), saved
    assert "saved_files" not in saved  # Older clients don't strip private fields.
    params = _params(service, tool, args, attended=False, made=saved["made"])
    assert not service.dispatch("prepare_skill_tool", params)["asks"]
    service.dispatch("cancel_skill_tool", {})
    path.write_bytes(b"edited by the user")
    checked = service.dispatch("prepare_skill_tool", params)
    assert checked["changes"] is True and checked["asks"] is True
    service.dispatch("cancel_skill_tool", {})
    assert path.read_bytes() == b"edited by the user"


@pytest.mark.parametrize("surface", ["agent_ui", "cli"])
def test_only_report_a_saved_log_export_to_the_desktop(service, surface):
    target = service.work / "errors.csv"
    name = "log-triage/triage_logs"
    args = {**CALLS[name], "output_path": str(target)}
    _, exported = _call(service, name, args, report_saved_files=True, surface=surface)
    assert exported["status"] == "success" and target.is_file()
    if surface == "agent_ui":
        assert exported["saved_files"] == [str(target)]
    else:
        assert "saved_files" not in exported
    _, read = _call(
        service, name, CALLS[name], made=exported["made"], report_saved_files=True
    )
    assert read["status"] == "success" and "saved_files" not in read


def test_only_the_deck_this_call_actually_saved_is_reported(service, monkeypatch):
    from pptx.presentation import Presentation

    monkeypatch.setenv("GAIA_REPORT", "Spring")
    path = service.work / "Plan $GAIA_REPORT.pptx"
    args = {"outline": DECK, "output_path": str(path)}
    tool = "slide-decks/build_deck"
    _, created = _call(service, tool, args, report_saved_files=True)
    assert path.is_file()
    assert created["saved_files"] == [str(path)]
    assert "saved_files" not in created["result"]

    # An existing file and a successful reply naming it don't prove a write.
    monkeypatch.setattr(Presentation, "save", lambda *_args, **_kwargs: None)
    _, same = _call(service, tool, args, made=created["made"], report_saved_files=True)
    assert same["status"] == "success"
    assert "saved_files" not in same


def _mail_tool(host, name):
    registry = {}
    host.register_email_tools(registry=registry)
    return registry[name]["function"]


@pytest.mark.parametrize(
    ("status", "unknown"), [(403, False), (429, False), (503, True), (None, True)]
)
def test_calendar_write_outcome_after_approval(service, monkeypatch, status, unknown):
    from gaia.agents.tools._calendar import GoogleCalendarBackend

    writes = []

    def provider(request):
        if request.method == "POST" and request.url.path.endswith("/events"):
            writes.append(request.url.path)
            if status is None:
                raise httpx.ReadTimeout("lost reply", request=request)
            return httpx.Response(status, json={})
        return _google(request)

    backend = GoogleCalendarBackend(
        lambda: "tok", http_client=httpx.Client(transport=httpx.MockTransport(provider))
    )
    monkeypatch.setattr(_SkillHost, "_calendar_backend", backend)
    tool = "calendar/create_calendar_event"
    checked, reply = _call(service, tool, CALLS[tool])
    assert checked["asks"] and checked["changes"]
    assert len(writes) == 1 and reply["status"] == "error"
    assert reply.get("may_have_acted", False) is unknown


def test_an_event_that_disappears_during_approval_was_not_edited(service, monkeypatch):
    from gaia.agents.tools._calendar import CalendarEventNotFound

    def missing(_event_id):
        raise CalendarEventNotFound("gone")

    tool = "calendar/update_calendar_event"
    params = _params(service, tool, CALLS[tool])
    assert service.dispatch("prepare_skill_tool", params)["asks"]
    monkeypatch.setattr(_SkillHost._calendar_backend, "get_event", missing)
    reply = service.dispatch("run_skill_tool", {})
    assert reply["status"] == "error" and "nothing was changed" in reply["error"]
    assert "may_have_acted" not in reply


@pytest.mark.parametrize("missing_at", ["get_event", "cancel_event"])
def test_an_already_gone_event_is_a_successful_no_op(service, monkeypatch, missing_at):
    from gaia.agents.tools._calendar import CalendarEventGone, CalendarEventNotFound

    def missing(_event):
        if missing_at == "get_event":
            raise CalendarEventGone("already cancelled")
        raise CalendarEventNotFound("deleted after the check")

    tool = "calendar/cancel_calendar_event"
    params = _params(service, tool, CALLS[tool])
    assert service.dispatch("prepare_skill_tool", params)["asks"]
    monkeypatch.setattr(_SkillHost._calendar_backend, missing_at, missing)
    reply = service.dispatch("run_skill_tool", {})
    assert reply["status"] == "success" and reply["result"]["already_gone"]
    assert reply["acted"] is False and "may_have_acted" not in reply


def test_the_card_shows_the_event_as_the_calendar_holds_it(service):
    arguments = {**TARGET, "notify_attendees": ["DANA@example.com"]}
    checked, reply = _call(service, "calendar/cancel_calendar_event", arguments)
    assert checked["shown"]["notify_attendees"] == ["dana@example.com"]
    assert checked["shown"]["calendar_account"] == ACCOUNT
    assert reply["result"]["notified"] == ["dana@example.com"]


@pytest.mark.parametrize("tool", ["send_now", "create_draft"])
def test_the_card_shows_the_whole_email(service, mailbox, tool):
    checked, _ = _call(service, f"send-email/{tool}", MAIL)
    text = checked["shown"]["_exact_text"]
    assert all(part in text for part in MAIL.values())


def test_sending_from_a_real_mailbox_needs_a_person(service, monkeypatch):
    from gaia.agents.tools._email.gmail import GmailWriteBackend
    from gaia.agents.tools._email.scopes import (
        SCOPE_GMAIL_COMPOSE,
        SCOPE_GMAIL_READONLY,
    )

    sent = []

    def gmail(request):
        if request.method == "POST":
            sent.append(request.url.path)
        return httpx.Response(
            200, json={"emailAddress": ACCOUNT, "id": "s1", "threadId": "t1"}
        )

    monkeypatch.delenv(mail_fixture.EVAL_MAILBOX_ENV, raising=False)
    monkeypatch.setattr(
        "gaia.connectors.api.get_connection",
        lambda p: (
            {
                "account_email": ACCOUNT,
                "scopes": [SCOPE_GMAIL_COMPOSE, SCOPE_GMAIL_READONLY],
            }
            if p == "google"
            else None
        ),
    )
    monkeypatch.setattr(
        "gaia.connectors.grants.list_agent_grants",
        lambda p: {"installed:gaia": [SCOPE_GMAIL_COMPOSE, SCOPE_GMAIL_READONLY]},
    )
    monkeypatch.setattr("gaia.connectors.api.get_access_token_sync", lambda **_: "tok")
    monkeypatch.setattr(
        _SkillHost,
        "_new_write_backend",
        lambda self, provider, token: GmailWriteBackend(
            token, http_client=httpx.Client(transport=httpx.MockTransport(gmail))
        ),
    )
    checked = service.dispatch(
        "prepare_skill_tool", _params(service, "send-email/send_now", MAIL)
    )
    assert checked["asks"] is True and checked["shown"]["_needs_person"] is True
    assert not sent
    assert service.dispatch("run_skill_tool", {})["status"] == "success"
    assert len(sent) == 1


def test_invalid_draft_arguments_never_reach_the_mailbox(service, mailbox, monkeypatch):
    def unexpected(*_args):
        pytest.fail("validation should run before opening the mailbox")

    monkeypatch.setattr(_SkillHost, "_email_writer", unexpected)
    args = {**MAIL, "reply_to_message_id": "a", "forward_message_id": "b"}
    checked, reply = _call(service, "send-email/create_draft", args)
    assert checked == {"refused": reply}
    assert reply["status"] == "error" and "not both" in reply["error"]
    assert reply["acted"] is False and "may_have_acted" not in reply


@pytest.mark.parametrize("provider", ["google", "microsoft"])
def test_mailbox_http_timeout_leaves_the_write_uncertain(
    service, mailbox, monkeypatch, provider
):
    from gaia.agents.tools._email.gmail import GmailWriteBackend
    from gaia.agents.tools._email.graph import OutlookWriteBackend

    writes = []

    def timeout(request):
        writes.append(request.method)
        return httpx.Response(408, json={})

    writer = GmailWriteBackend if provider == "google" else OutlookWriteBackend
    backend = writer(
        lambda: "tok", http_client=httpx.Client(transport=httpx.MockTransport(timeout))
    )
    monkeypatch.setattr(_SkillHost, "_email_writer", lambda *_: backend)
    _, send = _call(service, "send-email/send_now", MAIL)
    assert send["status"] == "error" and send["result"]["sent"] == "unknown"
    assert send["may_have_acted"] is True and send["uncertain"]
    _, draft = _call(service, "send-email/create_draft", MAIL)
    assert draft["status"] == "error" and draft["may_have_acted"] is True
    assert writes == ["POST", "POST"]


@pytest.mark.parametrize(
    ("phase", "status", "draft", "sent"),
    [
        ("createReply", 201, "unknown", False),
        ("createReply", 204, "unknown", False),
        ("createReply", 408, "unknown", False),
        ("PATCH", 403, True, False),
        ("send", 403, True, False),
        ("send", 408, None, "unknown"),
    ],
)
def test_a_graph_reply_can_leave_a_draft_without_sending(
    service, mailbox, monkeypatch, phase, status, draft, sent
):
    from gaia.agents.tools._email.graph import OutlookWriteBackend

    writes = []

    def graph(request):
        if request.method == "GET":
            if request.url.path.endswith("/me"):
                return httpx.Response(200, json={"mail": ACCOUNT})
            return httpx.Response(
                200,
                json={
                    "id": "m1",
                    "subject": "Lunch",
                    "from": {"emailAddress": {"address": "dana@example.com"}},
                },
            )
        step = (
            "PATCH" if request.method == "PATCH" else request.url.path.rsplit("/", 1)[1]
        )
        writes.append(step)
        if step == phase:
            if status == 204:
                return httpx.Response(status)
            return httpx.Response(status, json={})
        if step == "createReply":
            return httpx.Response(201, json={"id": "draft-id"})
        return httpx.Response(200, json={})

    backend = OutlookWriteBackend(
        lambda: "tok", http_client=httpx.Client(transport=httpx.MockTransport(graph))
    )
    monkeypatch.setattr(_SkillHost, "_email_writer", lambda *_: backend)
    args = {"message_id": "m1", "body": "Thanks"}
    _, reply = _call(service, "send-email/reply_to_message", args)
    steps = ["createReply", "PATCH", "send"]
    assert writes == steps[: steps.index(phase) + 1]
    assert reply["status"] == "error" and reply["result"]["sent"] == sent
    assert reply.get("draft_created") == draft
    if sent == "unknown":
        assert reply["may_have_acted"] is True and reply["uncertain"]
    else:
        assert "may_have_acted" not in reply and not reply["uncertain"]
        assert "next_step" not in reply["result"]
        if draft is True:
            assert "draft-id" in reply["error"]
        else:
            assert "Nothing was sent" in reply["error"]


@pytest.mark.parametrize("tool", ["update_draft", "discard_draft"])
@pytest.mark.parametrize("before_write", [True, False], ids=["refused", "interrupted"])
def test_draft_failure_outcome(service, mailbox, monkeypatch, tool, before_write):
    from gaia.agents.base.tool_outcome import note_change
    from gaia.agents.tools._email.errors import MailboxOutcomeUnknown

    def disconnected(*_args, **_kwargs):
        note_change("a draft")
        raise MailboxOutcomeUnknown("lost the reply")

    _, made = _call(service, "send-email/create_draft", MAIL)
    arguments = {"draft_id": made["result"]["draft_id"]}
    if tool == "update_draft":
        arguments["body"] = "New words"
    params = _params(service, f"send-email/{tool}", arguments)
    assert service.dispatch("prepare_skill_tool", params)["asks"]
    if before_write:
        monkeypatch.setattr(
            _SkillHost, "_email_account_label", lambda _: "other@example.com"
        )
    else:
        monkeypatch.setattr(type(mailbox), "_write", disconnected)
    reply = service.dispatch("run_skill_tool", {})
    assert reply["status"] == "error"
    if before_write:
        assert "other@example.com" in reply["error"]
        assert reply["acted"] is False
        assert "may_have_acted" not in reply
    else:
        assert "lost the reply" in reply["error"]
        assert reply["may_have_acted"] is True


def _answer(monkeypatch, outcome):
    """Google answers every change with *outcome*: a status code or an exception."""
    from gaia.agents.tools._calendar import GoogleCalendarBackend
    from gaia.agents.tools._email.gmail import GmailWriteBackend

    def handler(request):
        if request.method == "GET":
            return _google(request)
        if isinstance(outcome, int):
            return httpx.Response(outcome, json={"error": {"message": "no"}})
        raise outcome

    def client():
        return httpx.Client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(
        _SkillHost,
        "_calendar_backend",
        GoogleCalendarBackend(lambda: "tok", http_client=client()),
        raising=False,
    )
    gmail = GmailWriteBackend(lambda: "tok", http_client=client())
    monkeypatch.setattr(_SkillHost, "_email_writer", lambda *_: gmail)


CHANGES = {
    "calendar/create_calendar_event": CALLS["calendar/create_calendar_event"],
    "calendar/update_calendar_event": CALLS["calendar/update_calendar_event"],
    "send-email/create_draft": MAIL,
}


@pytest.mark.parametrize("qualified", sorted(CHANGES))
@pytest.mark.parametrize(
    "outcome, unknown",
    [
        (400, False),
        (401, False),
        (403, False),
        (404, False),
        (409, False),
        (429, False),
        (httpx.ConnectError("offline"), False),
        (503, True),
        (httpx.ReadTimeout("no answer"), True),
        (httpx.RemoteProtocolError("dropped"), True),
    ],
)
def test_only_a_lost_answer_leaves_a_change_uncertain(
    service, mailbox, monkeypatch, qualified, outcome, unknown
):
    _answer(monkeypatch, outcome)
    _, reply = _call(service, qualified, CHANGES[qualified])
    assert reply["status"] == "error", reply
    assert reply.get("may_have_acted", False) is unknown, reply


@pytest.mark.parametrize("qualified", sorted(CHANGES))
def test_not_signed_in_changes_nothing(service, mailbox, monkeypatch, qualified):
    from gaia.connectors.errors import ConnectorsError

    _answer(monkeypatch, 200)

    def signed_out():
        raise ConnectorsError("Sign in to Google first.")

    writer = _SkillHost._email_writer(None)
    monkeypatch.setattr(writer, "_access_token_fn", signed_out)
    monkeypatch.setattr(_SkillHost._calendar_backend, "_access_token_fn", signed_out)
    _, reply = _call(service, qualified, CHANGES[qualified])
    assert reply["status"] == "error" and "may_have_acted" not in reply


def test_a_pane_step_is_uncertain_only_when_its_answer_was_lost(service, monkeypatch):
    from gaia.browser._pane_bridge import PaneBridge
    from gaia.browser.errors import PaneNoReply, PaneStepFailed, PaneUnreachable

    real = PaneBridge.call
    row = "browser-pane/browser_eval"
    for error, said in (
        (PaneStepFailed("No such page.", "gone"), {"acted": False}),
        (PaneUnreachable("script failed: refused"), {"acted": False}),
        (PaneNoReply("script failed: reset"), {"may_have_acted": True}),
    ):

        def call(self, op, *args, _error=error, **kwargs):
            if op == "script":
                raise _error
            return real(self, op, *args, **kwargs)

        monkeypatch.setattr(PaneBridge, "call", call)
        _, reply = _call(service, row, CALLS[row])
        shown = {k: reply[k] for k in ("acted", "may_have_acted") if k in reply}
        assert shown == said, reply


@pytest.mark.parametrize(
    "ensure, page_fails, expected",
    [
        ("started", False, {}),
        ("started", True, {"may_have_acted": True}),
        ("dev_server_failed", False, {"may_have_acted": True}),
        ("internal", False, {"may_have_acted": True}),
        ("timeout", False, {"may_have_acted": True}),
        ("incomplete", False, {"may_have_acted": True}),
        ("port_in_use", False, {"acted": False}),
        ("not_in_desktop", False, {"acted": False}),
        ("reused", False, {"acted": False}),
        ("reused", True, {"acted": False}),
    ],
)
def test_undo_tracks_the_preview_command_separately_from_its_page(
    service, ensure, page_fails, expected
):
    launch = service.work / ".gaia" / "launch.json"
    launch.parent.mkdir(exist_ok=True)
    web = {
        "name": "web",
        "runtimeExecutable": "node",
        "runtimeArgs": ["server.js"],
        "port": 5000,
    }
    launch.write_text(json.dumps({"configurations": [web]}))
    bridge = service.bridge
    visible = []

    def dev(body):
        if body["op"] == "list":
            # Another chat can already run the server without this chat seeing it.
            return {"servers": visible}
        if ensure in ("started", "reused"):
            visible.append(bridge.servers[0])
            return {"server": visible[0], "reused": ensure == "reused", "ms": 4}
        if ensure == "incomplete":
            return {"server": bridge.servers[0], "ms": 4}
        # Only the bridge code counts, even when a log line says otherwise.
        return 409, {
            "error": {"code": ensure, "message": "server exited (exit code 1)"}
        }

    bridge.replies["devServers"] = dev
    bridge.replies["tabs"]["tabs"][0]["openedBy"] = "chat-1"
    if page_fails:
        bridge.replies["navigate"] = (
            409,
            {"error": {"code": "navigation_failed", "message": "page did not load"}},
        )
    checked, reply = _call(
        service,
        "browser-pane/dev_server",
        {"action": "start", "project": str(service.work)},
    )
    assert checked["changes"] is True, checked
    assert sum(r["body"].get("op") == "ensure" for r in bridge.requests) == 1
    ready = ensure in ("started", "reused")
    assert bridge.ops().count("navigate") == int(ready)
    status = "success" if ready and not page_fails else "error"
    assert reply["status"] == status, reply
    shown = {k: reply[k] for k in ("acted", "may_have_acted") if k in reply}
    assert shown == expected, reply


def test_a_file_tool_that_fails_is_uncertain_only_once_it_may_write(
    service, monkeypatch
):
    pytest.importorskip("pptx")
    _, bad = _call(service, "slide-decks/build_deck", {"outline": {}})
    assert bad["status"] == "error" and "may_have_acted" not in bad, bad

    def full(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("pptx.presentation.Presentation.save", full)
    _, broke = _call(
        service,
        "slide-decks/build_deck",
        CALLS["slide-decks/build_deck"],
        report_saved_files=True,
    )
    assert broke["status"] == "error" and broke["may_have_acted"] is True, broke
    assert "saved_files" not in broke


def test_an_unknown_send_is_that_calls_alone(service, mailbox, monkeypatch):
    _answer(monkeypatch, httpx.ReadTimeout("no answer"))
    _, lost = _call(service, "send-email/send_now", MAIL)
    assert lost["status"] == "error" and lost["may_have_acted"] is True
    asked_before = lost["uncertain"]
    assert asked_before

    _answer(monkeypatch, httpx.ConnectError("offline"))
    _, unsent = _call(service, "send-email/send_now", MAIL, uncertain=asked_before)
    assert unsent["status"] == "error" and "may_have_acted" not in unsent
    assert unsent["uncertain"] == asked_before

    _, refused = _call(
        service, "send-email/send_now", {**MAIL, "to": "nobody"}, uncertain=asked_before
    )
    assert "may_have_acted" not in refused


def test_a_bad_address_is_refused_before_anyone_is_asked(service, mailbox):
    checked, reply = _call(service, "send-email/send_now", {**MAIL, "to": "nobody"})
    assert "refused" in checked
    assert reply["status"] == "error" and "nobody" in reply["error"]


def test_a_failure_in_words_is_a_failure(service, mailbox):
    # The tool answers with JSON text; the wrapper must read it.
    _, reply = _call(service, "send-email/list_drafts", {"limit": "many"})
    assert reply["status"] == "error"
    assert reply["error"] and reply["result"]["success"] is False


def test_the_pane_skill_says_when_the_chat_has_no_pane(service):
    checked, reply = _call(service, "browser-pane/browser_logs", {}, session=None)
    assert "refused" in checked
    assert reply["status"] == "error" and "GAIA desktop" in reply["error"]


def test_the_pane_tools_use_the_window_the_call_names(service, tmp_path):
    # The environment names one window's browser; the call comes from another.
    own = FakeBridge()
    own.serve(5000)
    try:
        path = own.write_discovery(tmp_path / "own" / "browser-pane.json")
        _call(service, "browser-pane/browser_logs", {}, pane_file=str(path))
        assert own.requests and not service.bridge.requests
    finally:
        own.close()


def test_a_new_site_asks_until_the_chat_allowed_it(service, monkeypatch):
    # Without this chat's dev server, the page is a site like any other.
    monkeypatch.setattr(
        "gaia.browser.pane_driver.PaneDriver.trusted_origins", lambda self: frozenset()
    )
    checked, _ = _call(service, "browser-pane/browser_logs", {})
    assert checked["asks"] is True
    site = checked["shown"]["_site"]
    checked, _ = _call(service, "browser-pane/browser_logs", {}, sites=[site])
    assert checked["asks"] is False


def test_a_site_it_may_only_read_shows_in_a_picture_and_still_asks(service):
    site = "https://pay.example"
    page = fixture("origin_loopback.json")
    service.bridge.replies["origin"] = {**page, "frameOrigins": [site]}
    for read_sites in ([], [site]):
        _call(service, "browser-pane/browser_screenshot", {}, read_sites=read_sites)
        sent = service.bridge.last("screenshot")["body"]["allowedOrigins"]
        assert (site in sent) is bool(read_sites)

    # The same site as the open page: a step there needs its own yes.
    service.bridge.replies["origin"] = {
        **page,
        "url": f"{site}/",
        "origin": site,
        "frameOrigins": [],
    }
    checked, _ = _call(
        service, "browser-pane/browser_press", {"key": "End"}, read_sites=[site]
    )
    assert checked["asks"] is True


def _project(folder, script="server.js", port=4173):
    (folder / ".gaia").mkdir(parents=True, exist_ok=True)
    config = {
        "name": "web",
        "runtimeExecutable": "node",
        "runtimeArgs": [script],
        "port": port,
    }
    (folder / ".gaia" / "launch.json").write_text(
        json.dumps({"version": "0.0.1", "configurations": [config]})
    )
    return folder


def _start(service, folder):
    """What the check says about starting *folder*'s server; nothing runs."""
    arguments = {"action": "start", "project": str(folder)}
    checked = service.dispatch(
        "prepare_skill_tool", _params(service, "browser-pane/dev_server", arguments)
    )
    # Full access answers a card, unless the card says it needs a person.
    assert bool(checked["shown"].get("_needs_person")) is checked["asks"], checked
    return checked


def _dev_ops(service):
    return [r["body"].get("op") for r in service.bridge.requests]


def _now_running(service, checked, **changed):
    """The pane reports the server *checked* describes as running, with *changed*."""
    from gaia.browser.dev_servers import resolve_spec

    folder = Path(checked["shown"]["folder"])
    spec = resolve_spec(
        folder,
        "",
        allowed=lambda _folder: True,
        static_port=lambda _key: checked["shown"]["port"],
    )
    state = {
        "key": spec.key,
        "name": spec.name,
        "status": "ready",
        "argv": list(spec.argv),
        "cwd": str(spec.cwd),
        "port": spec.port,
        "env": {},
        "url": spec.url,
    }
    service.bridge.servers = [{**state, **changed}]


def test_a_start_that_cannot_run_asks_nobody(service):
    empty = service.work / "empty"
    empty.mkdir()
    checked, reply = _call(
        service, "browser-pane/dev_server", {"action": "start", "project": str(empty)}
    )
    assert checked["asks"] is False
    assert "_needs_person" not in checked["shown"]
    assert reply["status"] == "error" and "index.html" in reply["error"]


def test_a_page_written_after_the_check_is_not_served_unasked(service):
    folder = service.work / "late"
    folder.mkdir()
    assert _start(service, folder)["asks"] is False
    (folder / "index.html").write_text("<h1>x</h1>")
    reply = service.dispatch("run_skill_tool", {})
    assert reply["status"] == "error" and "never approved" in reply["error"]
    assert "ensure" not in _dev_ops(service)


@pytest.mark.parametrize("plain", [False, True])
def test_only_the_very_server_already_running_is_reused_unasked(service, plain):
    folder = service.work / "app"
    if plain:
        folder.mkdir()
        (folder / "index.html").write_text("<h1>x</h1>")
    else:
        _project(folder)
    first = _start(service, folder)
    assert first["asks"] is True
    assert _start(service, folder)["asks"] is True, "a yes covers one start"

    _now_running(service, first)
    assert _start(service, folder)["asks"] is False

    changes = {"status": "exited"}, {"argv": ["node", "x.js"]}, {"env": {"A": "1"}}
    for change in (*changes, {"cwd": str(service.work)}):
        _now_running(service, first, **change)
        assert _start(service, folder)["asks"] is True, change


def test_a_project_command_asks_again_for_an_edit_or_another_folder(service):
    app = _project(service.work / "app")
    _now_running(service, _start(service, app))
    assert _start(service, app)["asks"] is False
    assert _start(service, _project(service.work / "copy"))["asks"] is True
    assert _start(service, _project(app, script="other.js"))["asks"] is True
    assert _start(service, _project(app, port=4174))["asks"] is True


def test_a_yes_covers_only_the_command_on_the_card(service, monkeypatch):
    """An edit while the card is being made never runs in place of what it shows."""
    from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin

    app = _project(service.work / "app")
    look_up = BrowserUseToolsMixin._dev_server_prompt

    def then_edit(self, tool_args):
        found = look_up(self, tool_args)
        _project(app, script="other.js")
        return found

    monkeypatch.setattr(BrowserUseToolsMixin, "_dev_server_prompt", then_edit)
    checked = _start(service, app)
    assert checked["asks"] is True and checked["shown"]["command"] == "node server.js"
    reply = service.dispatch("run_skill_tool", {})
    assert reply["status"] == "error" and "command changed" in reply["error"]
    assert "ensure" not in _dev_ops(service)


def test_a_server_that_stops_after_the_check_is_not_restarted_unasked(service):
    app = _project(service.work / "app")
    _now_running(service, _start(service, app))
    assert _start(service, app)["asks"] is False
    service.bridge.servers = []
    reply = service.dispatch("run_skill_tool", {})
    assert reply["status"] == "error" and "just stopped" in reply["error"]
    assert "ensure" not in _dev_ops(service)
    assert _start(service, app)["asks"] is True


def test_a_server_that_exits_after_the_last_listing_is_not_relaunched(service):
    app = _project(service.work / "app", port=5000)
    _now_running(service, _start(service, app))
    assert _start(service, app)["asks"] is False
    bridge = service.bridge
    server = bridge.servers[0]

    def dev(body):
        if body["op"] == "list":
            listed = list(bridge.servers)
            bridge.servers.clear()
            return {"servers": listed}
        # Desktop's ensure would start it again after that exit.
        bridge.servers.append(server)
        return {"server": server, "reused": False, "ms": 10}

    def tabs(body):
        if body["op"] == "open" and not bridge.servers:
            return 409, {"error": {"code": "navigation_failed", "message": "stopped"}}
        return fixture("tabs_user_page.json")

    bridge.replies.update(devServers=dev, tabs=tabs)
    reply = service.dispatch("run_skill_tool", {})
    assert "ensure" not in _dev_ops(service), reply
    assert reply["status"] == "error" and "did not load" in reply["error"]
    assert _start(service, app)["asks"] is True


def test_a_no_forgets_what_was_prepared(service, mailbox):
    service.dispatch(
        "prepare_skill_tool", _params(service, "send-email/send_now", MAIL)
    )
    service.dispatch("cancel_skill_tool", {})
    with pytest.raises(PermissionError, match="not checked"):
        service.dispatch("run_skill_tool", {})


def test_every_bundled_skill_tool_has_a_step_label():
    english = REPO / "src/gaia/apps/webui/src/i18n/locales/en.ts"
    words = english.read_text(encoding="utf-8")
    missing = [n for n in CALLS if f"'tool.{n.split('/')[1]}.done'" not in words]
    assert not missing, f"add tool.<name>.done/.active/.action to en.ts for {missing}"


def test_a_call_allowed_for_the_chat_still_counts_as_a_change(service, monkeypatch):
    monkeypatch.setattr(
        "gaia.skill_service._NativeConsole.call_is_granted", lambda *_: True
    )
    tool = "slide-decks/build_deck_from_markdown"
    checked = service.dispatch(
        "prepare_skill_tool", _params(service, tool, CALLS[tool])
    )
    assert checked["asks"] is False
    assert checked["changes"] is True
