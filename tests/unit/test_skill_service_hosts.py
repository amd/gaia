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
        return service.dispatch("prepare_skill_tool", params)["asks"]

    theirs = service.work / "theirs.pptx"
    pptx.Presentation().save(theirs)
    assert asks(service.work / "new.pptx") is False
    assert asks(theirs) is True
    with pytest.raises(PermissionError, match="not in allowed paths"):
        asks(service.work.parent / "elsewhere.pptx")


def _mail_tool(host, name):
    registry = {}
    host.register_email_tools(registry=registry)
    return registry[name]["function"]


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
