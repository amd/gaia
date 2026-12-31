# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

""" "Always allow" kept for every chat: the store, its reach into turns, the routes.

Covers :mod:`gaia.ui.saved_grants`, how :mod:`gaia.ui.permissions` hands saved
grants to in-process turns, the relay answering a covered sidecar prompt, and
the confirm-tool / permissions routes that save, list and remove them.
"""

import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.agents.base.call_risk import NEEDS_PERSON_ARG, RERUN_QUESTION_ARG
from gaia.automations.files import DamagedStateFile
from gaia.ui import _chat_helpers as helpers
from gaia.ui import permissions, saved_grants
from gaia.ui.database import ChatDatabase
from gaia.ui.routers.chat import router as chat_router
from gaia.ui.sidecar import grants as relayed_grants
from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE
from gaia.ui.sse_handler import SSEOutputHandler

SCOPED_CALL = ("run_shell_command", {"command": "gh issue list --limit 5"})
SCOPED_KEY = "run_shell_command:gh issue list"
SAVED_ID = SCOPED_KEY
RELAYED_ID = "sidecar:run_shell_command:gh issue list"
UNSCOPED_CALL = ("run_shell_command", {"command": "bash -c 'rm -rf x'"})


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv(saved_grants.STORE_ENV, str(tmp_path / "always_allow.json"))
    permissions.reset_all()
    yield
    permissions.reset_all()


def _save_gh():
    return saved_grants.save(
        "run_shell_command", "gh issue list", "gh issue list", [SCOPED_KEY]
    )


def _save_gh_relayed():
    return saved_grants.save(
        "run_shell_command", "gh issue list", "running gh issue list"
    )


# ── Store ──────────────────────────────────────────────────────────────────


class TestStore:
    def test_nothing_saved_at_first(self):
        assert saved_grants.saved() == []
        assert saved_grants.families() == set()
        assert not saved_grants.store_path().exists()

    def test_save_lists_and_survives_a_fresh_read(self):
        gid, created = _save_gh()
        assert (gid, created) == (SAVED_ID, True)
        (row,) = saved_grants.saved()
        assert row["key"] == SAVED_ID
        assert row["label"] == "gh issue list"
        assert row["keys"] == [SCOPED_KEY]
        assert row["at"] > 0
        data = json.loads(saved_grants.store_path().read_text(encoding="utf-8"))
        assert data["grants"][SAVED_ID]["tool"] == "run_shell_command"

    def test_saving_again_keeps_one_and_says_it_is_not_new(self):
        _save_gh()
        assert _save_gh() == (SAVED_ID, False)
        assert len(saved_grants.saved()) == 1

    def test_two_calls_sharing_a_label_are_kept_apart(self):
        _save_gh()
        gid, created = saved_grants.save(
            "run_shell_command", "gh issue list", "gh issue list", ["other:family"]
        )
        assert created and gid != SAVED_ID
        assert [r["keys"] for r in saved_grants.saved()] == [
            [SCOPED_KEY],
            ["other:family"],
        ]

    def test_a_relayed_grant_is_kept_apart_from_an_in_process_one(self):
        _save_gh()
        assert _save_gh_relayed() == (RELAYED_ID, True)
        assert saved_grants.families() == {SCOPED_KEY}

    def test_an_in_process_grant_never_answers_a_relayed_prompt(self):
        _save_gh()
        assert not saved_grants.allows("run_shell_command", "gh issue list")

    def test_allows_matches_the_tool_and_the_scope_exactly(self):
        _save_gh_relayed()
        assert saved_grants.allows("run_shell_command", "gh issue list")
        assert not saved_grants.allows("wait_for_condition", "gh issue list")
        assert not saved_grants.allows("run_shell_command", "gh issue close")
        assert not saved_grants.allows("run_shell_command", None)

    def test_remove_one_and_all(self):
        _save_gh()
        saved_grants.save(
            "write_file", "notes.md", "editing notes.md", ["write_file:notes.md"]
        )
        assert saved_grants.remove("no-such") == []
        (gone,) = saved_grants.remove(SAVED_ID)
        assert gone["keys"] == [SCOPED_KEY]
        assert [r["key"] for r in saved_grants.saved()] == ["write_file:notes.md"]
        assert len(saved_grants.remove()) == 1
        assert not saved_grants.store_path().exists()

    def test_a_damaged_file_is_set_aside_and_reported_once(self):
        saved_grants.store_path().write_text("{not json", encoding="utf-8")
        with pytest.raises(DamagedStateFile, match="kept a copy"):
            saved_grants.saved()
        assert saved_grants.saved() == []

    def test_a_turn_in_flight_pre_approves_nothing_from_a_damaged_file(self):
        saved_grants.store_path().write_text("[1, 2]", encoding="utf-8")
        assert saved_grants.families() == set()
        assert not saved_grants.allows("run_shell_command", "gh issue list")

    def test_entries_missing_a_tool_or_scope_are_ignored(self):
        saved_grants.store_path().write_text(
            json.dumps({"grants": {"x": {"tool": "", "scope": "a"}, "y": "nope"}}),
            encoding="utf-8",
        )
        assert saved_grants.saved() == []


# ── Reach into in-process turns ───────────────────────────────────────────


class TestInProcessTurns:
    def test_every_new_turn_starts_with_saved_grants(self):
        _save_gh()
        handler = SSEOutputHandler()
        permissions.for_session("any-chat").attach(handler)
        assert handler.call_is_granted(*SCOPED_CALL)
        # Listed in Settings' own list, not as the chat's.
        assert permissions.for_session("any-chat").grants() == []

    def test_a_saved_grant_reaches_a_running_turn(self):
        handler = SSEOutputHandler()
        permissions.for_session("chat-a").attach(handler)
        assert not handler.call_is_granted(*SCOPED_CALL)
        _save_gh()
        permissions.saved_grants_changed(added={SCOPED_KEY})
        assert handler.call_is_granted(*SCOPED_CALL)

    def test_removing_it_reaches_a_running_turn(self):
        _save_gh()
        handler = SSEOutputHandler()
        permissions.for_session("chat-a").attach(handler)
        removed = saved_grants.remove(SAVED_ID)
        permissions.saved_grants_changed(removed=set(removed[0]["keys"]))
        assert not handler.call_is_granted(*SCOPED_CALL)

    def test_removing_it_keeps_what_the_chat_granted_itself(self):
        _save_gh()
        perms = permissions.for_session("chat-a")
        perms.grant(*SCOPED_CALL)
        handler = SSEOutputHandler()
        perms.attach(handler)
        saved_grants.remove(SAVED_ID)
        permissions.saved_grants_changed(removed={SCOPED_KEY})
        assert handler.call_is_granted(*SCOPED_CALL)

    def test_revoking_the_chat_grant_keeps_the_saved_one(self):
        _save_gh()
        perms = permissions.for_session("chat-a")
        perms.grant(*SCOPED_CALL)
        handler = SSEOutputHandler()
        perms.attach(handler)
        perms.revoke(SCOPED_KEY)
        assert handler.call_is_granted(*SCOPED_CALL)

    def test_a_covered_call_runs_without_a_prompt(self):
        _save_gh()
        handler = SSEOutputHandler()
        permissions.for_session("chat-a").attach(handler)
        assert handler.confirm_tool_execution(*SCOPED_CALL, timeout=0.05) is True
        events = []
        while not handler.event_queue.empty():
            events.append(handler.event_queue.get_nowait())
        assert not [e for e in events if e["type"] == "permission_request"]

    @pytest.mark.parametrize(
        "marker",
        [{NEEDS_PERSON_ARG: True}, {RERUN_QUESTION_ARG: "You declined this. Run it?"}],
    )
    def test_a_saved_grant_never_answers_what_only_a_person_may(self, marker):
        _save_gh()
        handler = SSEOutputHandler()
        handler.answers_confirmations = True
        permissions.for_session("chat-a").attach(handler)
        tool, args = SCOPED_CALL
        assert (
            handler.confirm_tool_execution(tool, {**args, **marker}, timeout=0.05)
            is False
        )
        events = []
        while not handler.event_queue.empty():
            events.append(handler.event_queue.get_nowait())
        assert [e for e in events if e["type"] == "permission_request"]


# ── Relayed turns ─────────────────────────────────────────────────────────


class _Proxy:
    agent_id = "gaia"

    def __init__(self):
        self.decisions = []
        self.grants = []

    def list_grants(self, session_id):
        return {"grants": list(self.grants)}

    def revoke_grant(self, session_id, key):
        self.grants = [g for g in self.grants if g["key"] != key]
        return {}

    def tool_decision(self, run_id, decision, confirm_id):
        self.decisions.append((run_id, decision, confirm_id))
        return {}


def _relayed_handler():
    handler = SSEOutputHandler()
    proxy = _Proxy()
    handler.active_relay_proxy = proxy
    handler.active_relay_run_id = "run-1"
    return handler, proxy


def _relayed_prompt(**extra):
    event = {
        "type": "needs_confirmation",
        "action": "run_shell_command",
        "summary": "gh issue list --limit 5",
        "confirm_id": "c-1",
        "args": {"command": "gh issue list --limit 5"},
        "always_scope": "gh issue list",
        "always_label": "running gh issue list",
    }
    event.update(extra)
    return event


def _emitted(handler):
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return events


class TestRelayedTurns:
    def test_a_covered_prompt_is_allowed_with_no_card(self):
        _save_gh_relayed()
        handler, proxy = _relayed_handler()
        event = _relayed_prompt()
        relay._dispatch_one(
            handler, event, GAIA_PROFILE, answers_confirmations=True, offers_always=True
        )
        assert proxy.decisions == [("run-1", "allow", "c-1")]
        assert not [e for e in _emitted(handler) if e["type"] == "permission_request"]
        # Nobody is waited on, so the turn keeps its model.
        assert relay._user_wait(event, True, handler) is None

    def test_an_uncovered_prompt_still_asks(self):
        handler, proxy = _relayed_handler()
        event = _relayed_prompt()
        relay._dispatch_one(
            handler, event, GAIA_PROFILE, answers_confirmations=True, offers_always=True
        )
        assert proxy.decisions == []
        (card,) = [e for e in _emitted(handler) if e["type"] == "permission_request"]
        assert card["always_scope"] == "gh issue list"
        assert relay._user_wait(event, True, handler) == "c-1"
        handler.set_relay_confirmation(None)

    @pytest.mark.parametrize(
        "extra",
        [
            {"needs_person": True},
            {"rerun_question": "You declined this earlier. Run it now?"},
            {"action": "capture_skill"},
            {"prompt_context": {"risk_note": "This deletes files outside the folder."}},
        ],
    )
    def test_a_saved_grant_never_answers_what_only_a_person_may(self, extra):
        _save_gh_relayed()
        saved_grants.save("capture_skill", "gh issue list", "x")
        handler, proxy = _relayed_handler()
        relay._dispatch_one(
            handler,
            _relayed_prompt(**extra),
            GAIA_PROFILE,
            answers_confirmations=True,
            offers_always=True,
        )
        assert proxy.decisions == []
        assert [e for e in _emitted(handler) if e["type"] == "permission_request"]
        handler.set_relay_confirmation(None)

    def _code_card(self, handler, command, scope="bash_execute:chat:python"):
        event = _relayed_prompt(
            action="bash_execute",
            args={"command": command},
            always_scope=scope,
            always_label="Run Python code",
        )
        relay._dispatch_one(
            handler, event, GAIA_PROFILE, answers_confirmations=True, offers_always=True
        )
        return [e for e in _emitted(handler) if e["type"] == "permission_request"]

    def test_a_code_grant_is_offered_for_the_chat_and_never_saved_for_every_chat(self):
        saved_grants.save("bash_execute", "bash_execute:chat:python", "x")
        handler, proxy = _relayed_handler()
        (card,) = self._code_card(handler, "python x.py")
        assert card["always_scope"] == "bash_execute:chat:python"
        assert proxy.decisions == []
        handler.set_relay_confirmation(None)

    def test_a_command_kept_before_its_program_had_a_name_still_runs(self):
        saved_grants.save("bash_execute", "bash_execute:exact:python x.py", "x")
        handler, proxy = _relayed_handler()
        assert self._code_card(handler, "python x.py") == []
        assert proxy.decisions == [("run-1", "allow", "c-1")]
        (card,) = self._code_card(handler, "python y.py")
        handler.set_relay_confirmation(None)

    def test_a_card_auto_raises_offers_the_same_always(self):
        from gaia.ui.auto_mode import Verdict

        handler, proxy = _relayed_handler()
        handler.auto_verdict = lambda *a, **k: Verdict(False, "why", code="asked")
        (card,) = self._code_card(handler, "python x.py")
        assert card["always_scope"] == "bash_execute:chat:python"
        assert handler.relay_always_scope("c-1", False) == "bash_execute:chat:python"
        assert proxy.decisions == []
        handler.set_relay_confirmation(None)


class TestExactAndSkillCards:
    """A card whose wording could fit another call is matched on its own key."""

    EXACT = {
        "action": "write_files",
        "always_scope": "saving these exact files",
        "always_label": "saving these exact files",
        "always_exact": True,
    }

    def _dispatch(self, **extra):
        handler, proxy = _relayed_handler()
        relay._dispatch_one(
            handler,
            _relayed_prompt(**{**self.EXACT, **extra}),
            GAIA_PROFILE,
            answers_confirmations=True,
            offers_always=True,
        )
        return handler, proxy

    def test_a_saved_answer_covers_that_call_and_no_other(self):
        handler, _ = self._dispatch(always_key="exact:one")
        tool, scope, label = handler.relay_saved_grant("c-1")
        assert (scope, label) == ("exact:one", "saving these exact files")
        handler.set_relay_confirmation(None)
        saved_grants.save(tool, scope, label)

        _, proxy = self._dispatch(always_key="exact:one")
        assert proxy.decisions == [("run-1", "allow", "c-1")]
        handler, proxy = self._dispatch(always_key="exact:two")
        assert proxy.decisions == []
        handler.set_relay_confirmation(None)

    @pytest.mark.parametrize(
        "card", [{}, {"always_exact": False, "skill": {"name": "acme-tracker"}}]
    )
    def test_the_wording_alone_is_never_enough(self, card):
        saved_grants.save("write_files", "saving these exact files", "x")
        handler, proxy = self._dispatch(**card)
        assert proxy.decisions == []
        handler.set_relay_confirmation(None)

    def test_the_card_says_what_the_skill_and_command_do(self):
        skill = {"name": "acme-tracker", "action": "comment", "sentence": "Add it"}
        handler, _ = self._dispatch(skill=skill, in_words={"text": "Adds a comment"})
        (card,) = [e for e in _emitted(handler) if e["type"] == "permission_request"]
        assert card["skill"] == skill
        assert card["in_words"] == {"text": "Adds a comment"}
        assert card["always_exact"] is True
        assert handler.relay_skill("c-1") == skill
        assert not handler.deny_relay_for_skill("other")
        assert handler.deny_relay_for_skill("acme-tracker")
        assert handler.active_relay_proxy.decisions == [("run-1", "deny", "c-1")]


# ── Routes ────────────────────────────────────────────────────────────────


@pytest.fixture
def skill_prompt(tmp_path, monkeypatch):
    """A relayed card about a change an added skill's review lists."""
    from gaia.skills.lock import LockEntry, ReviewedCommand, SkillLock

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    command = ReviewedCommand(id="comment", program="scripts/c.py", kind="change")
    lock = SkillLock.load(tmp_path / "home" / "skills")
    lock.record(
        LockEntry(name="acme", version="1", source="captured", commands=[command])
    )
    lock.save()
    handler, proxy = _relayed_handler()
    handler.set_relay_confirmation(
        "c-1",
        "Add a comment (acme)",
        tool="run_shell_command",
        changes_scope="all changes from acme",
        always_key="k",
        skill={
            "name": "acme",
            "action": "comment",
            "command_digest": command.digest(),
            "always_label": "Add a comment (acme)",
            "always_changes_label": "all changes from acme",
        },
    )
    helpers._active_sse_handlers["skill-chat"] = handler

    def kept():
        entry = SkillLock.load(tmp_path / "home" / "skills").get("acme")
        return [(g.action, g.all_changes) for g in entry.always_run]

    yield SimpleNamespace(handler=handler, proxy=proxy, kept=kept)
    helpers._active_sse_handlers.pop("skill-chat", None)


@pytest.mark.parametrize("changes", [False, True])
def test_a_skills_always_run_is_kept_in_its_own_record(
    client, skill_prompt, changes, user_terminal
):
    answer = client.post(
        "/api/chat/confirm-tool",
        json={
            "session_id": "skill-chat",
            "approved": True,
            "always": True,
            "everywhere": True,
            "changes": changes,
            "confirm_id": "c-1",
        },
    )
    assert answer.status_code == 200, answer.text
    assert skill_prompt.proxy.decisions == [("run-1", "allow", "c-1")]
    assert skill_prompt.kept() == [("" if changes else "comment", changes)]
    assert saved_grants.saved() == []


def test_a_skill_answer_that_never_arrives_is_not_kept(
    client, skill_prompt, user_terminal
):
    skill_prompt.handler.active_relay_run_id = None
    answer = client.post(
        "/api/chat/confirm-tool",
        json={
            "session_id": "skill-chat",
            "approved": True,
            "always": True,
            "everywhere": True,
            "confirm_id": "c-1",
        },
    )
    assert answer.status_code == 409
    assert skill_prompt.kept() == []


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(chat_router)
    app.state.db = db
    app.state.session_locks = {}
    return TestClient(app, client=("127.0.0.1", 50000))


@pytest.fixture
def live_prompt():
    handler = SSEOutputHandler()
    session_id = "saved-session"
    helpers._active_sse_handlers[session_id] = handler
    permissions.for_session(session_id).attach(handler)
    state = {}

    def _ask(call=SCOPED_CALL):
        def run():
            state["result"] = handler.confirm_tool_execution(*call, timeout=5)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        deadline = time.time() + 2
        while handler._confirm_id is None and time.time() < deadline:
            time.sleep(0.01)
        assert handler._confirm_id is not None
        state["thread"] = thread
        return handler._confirm_id

    yield SimpleNamespace(handler=handler, session_id=session_id, ask=_ask, state=state)
    handler.cancelled.set()
    if "thread" in state:
        state["thread"].join(timeout=3)
    helpers._active_sse_handlers.pop(session_id, None)


def _everywhere(client, live, confirm_id, approved=True):
    return client.post(
        "/api/chat/confirm-tool",
        json={
            "session_id": live.session_id,
            "approved": approved,
            "always": True,
            "everywhere": True,
            "confirm_id": confirm_id,
        },
    )


class TestConfirmEverywhere:
    def test_saves_for_every_chat_not_this_one_only(self, client, live_prompt):
        resp = _everywhere(client, live_prompt, live_prompt.ask())
        assert resp.status_code == 200
        assert resp.json() == {
            "status": "ok",
            "approved": True,
            "granted": "gh issue list",
            "everywhere": True,
        }
        live_prompt.state["thread"].join(timeout=3)
        assert live_prompt.state["result"] is True
        (row,) = saved_grants.saved()
        assert row["keys"] == [SCOPED_KEY]
        assert permissions.for_session(live_prompt.session_id).grants() == []
        # A brand-new chat is covered too.
        other = SSEOutputHandler()
        permissions.for_session("another-chat").attach(other)
        assert other.call_is_granted(*SCOPED_CALL)

    def test_deny_saves_nothing(self, client, live_prompt):
        resp = _everywhere(client, live_prompt, live_prompt.ask(), approved=False)
        assert resp.status_code == 200
        assert "everywhere" not in resp.json()
        assert saved_grants.saved() == []

    def test_unscoped_call_is_refused_and_saves_nothing(self, client, live_prompt):
        resp = _everywhere(client, live_prompt, live_prompt.ask(UNSCOPED_CALL))
        assert resp.status_code == 409
        assert saved_grants.saved() == []
        assert not live_prompt.handler._confirm_event.is_set()

    def test_a_stale_click_saves_nothing(self, client, live_prompt):
        live_prompt.ask()
        resp = _everywhere(client, live_prompt, "an-older-prompt")
        assert resp.status_code == 409
        assert saved_grants.saved() == []

    def test_a_prompt_that_expired_meanwhile_leaves_nothing_saved(
        self, client, live_prompt, monkeypatch
    ):
        confirm_id = live_prompt.ask()
        monkeypatch.setattr(
            live_prompt.handler, "resolve_tool_confirmation", lambda *a, **k: False
        )
        resp = _everywhere(client, live_prompt, confirm_id)
        assert resp.status_code == 409
        assert saved_grants.saved() == []

    def test_a_stale_click_never_removes_an_earlier_answer(
        self, client, live_prompt, monkeypatch
    ):
        # Saved by another chat; this turn started before, so it still asks.
        _save_gh()
        confirm_id = live_prompt.ask()
        monkeypatch.setattr(
            live_prompt.handler, "resolve_tool_confirmation", lambda *a, **k: False
        )
        resp = _everywhere(client, live_prompt, confirm_id)
        assert resp.status_code == 409
        assert [r["key"] for r in saved_grants.saved()] == [SAVED_ID]

    def test_other_chats_hear_of_it_only_once_it_is_answered(
        self, client, live_prompt, monkeypatch
    ):
        heard = []
        monkeypatch.setattr(
            permissions, "saved_grants_changed", lambda **kw: heard.append(kw)
        )
        confirm_id = live_prompt.ask()
        monkeypatch.setattr(
            live_prompt.handler, "resolve_tool_confirmation", lambda *a, **k: False
        )
        assert _everywhere(client, live_prompt, confirm_id).status_code == 409
        assert not [kw for kw in heard if kw.get("added")]

    def test_an_undo_that_fails_says_where_to_remove_it(
        self, client, live_prompt, monkeypatch
    ):
        confirm_id = live_prompt.ask()
        monkeypatch.setattr(
            live_prompt.handler, "resolve_tool_confirmation", lambda *a, **k: False
        )

        def broken(*_a, **_k):
            raise OSError("read-only")

        monkeypatch.setattr(saved_grants, "remove", broken)
        resp = _everywhere(client, live_prompt, confirm_id)
        assert resp.status_code == 500
        assert "Settings › Safety and privacy" in resp.json()["detail"]

    def test_a_declined_call_asked_again_is_allowed_once_at_most(
        self, client, live_prompt
    ):
        tool, args = SCOPED_CALL
        confirm_id = live_prompt.ask((tool, {**args, RERUN_QUESTION_ARG: "Again?"}))
        resp = _everywhere(client, live_prompt, confirm_id)
        assert resp.status_code == 409
        assert "once" in resp.json()["detail"]
        assert saved_grants.saved() == []
        assert not live_prompt.handler._confirm_event.is_set()

    def test_mobile_access_cannot_save_for_every_chat(self, client, live_prompt):
        confirm_id = live_prompt.ask()
        resp = client.post(
            "/api/chat/confirm-tool",
            headers={"X-Forwarded-For": "203.0.113.9"},
            json={
                "session_id": live_prompt.session_id,
                "approved": True,
                "always": True,
                "everywhere": True,
                "confirm_id": confirm_id,
            },
        )
        assert resp.status_code == 403
        assert saved_grants.saved() == []
        assert not live_prompt.handler._confirm_event.is_set()

    def test_a_save_that_fails_answers_nothing(self, client, live_prompt, monkeypatch):
        def broken(*_a, **_k):
            raise OSError("disk full")

        monkeypatch.setattr(saved_grants, "save", broken)
        resp = _everywhere(client, live_prompt, live_prompt.ask())
        assert resp.status_code == 500
        assert "disk full" in resp.json()["detail"]
        assert "nothing was answered" in resp.json()["detail"]
        assert not live_prompt.handler._confirm_event.is_set()


class TestConfirmEverywhereRelayed:
    @pytest.fixture
    def relayed(self):
        handler, proxy = _relayed_handler()
        session_id = "relayed-session"
        helpers._active_sse_handlers[session_id] = handler
        relay._dispatch_one(
            handler,
            _relayed_prompt(),
            GAIA_PROFILE,
            answers_confirmations=True,
            offers_always=True,
        )
        yield SimpleNamespace(handler=handler, proxy=proxy, session_id=session_id)
        handler.set_relay_confirmation(None)
        helpers._active_sse_handlers.pop(session_id, None)

    def test_answers_once_and_saves_the_sidecars_scope(self, client, relayed):
        resp = client.post(
            "/api/chat/confirm-tool",
            json={
                "session_id": relayed.session_id,
                "approved": True,
                "always": True,
                "everywhere": True,
                "confirm_id": "c-1",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["everywhere"] is True
        # The agent's own session holds nothing a chat couldn't remove.
        assert relayed.proxy.decisions == [("run-1", "allow", "c-1")]
        (row,) = saved_grants.saved()
        assert (row["tool"], row["scope"]) == ("run_shell_command", "gh issue list")
        assert row["label"] == "running gh issue list"

    def _files_card(self, relayed, **extra):
        relay._dispatch_one(
            relayed.handler,
            {
                "type": "needs_confirmation",
                "action": "write_files",
                "summary": "2 new files in /out",
                "confirm_id": "c-files",
                "args": {
                    "folder": "/out",
                    "files": [
                        {"path": "/out/a.md", "content": "a"},
                        {"path": "/out/b.md", "content": "b"},
                    ],
                },
                "always_scope": "new files in /out",
                "changes_scope": "changes to files in /out",
                "prompt_context": {"risk_note": "outside"},
                **extra,
            },
            GAIA_PROFILE,
            answers_confirmations=True,
            offers_always=True,
        )
        return [
            e for e in _emitted(relayed.handler) if e["type"] == "permission_request"
        ][-1]

    def _answer(self, client, relayed, **answer):
        return client.post(
            "/api/chat/confirm-tool",
            json={
                "session_id": relayed.session_id,
                "approved": True,
                "always": True,
                "confirm_id": "c-files",
                **answer,
            },
        )

    def test_new_files_outside_are_never_kept_for_every_chat(self, client, relayed):
        card = self._files_card(relayed)
        assert card["always_scope"] == "new files in /out"
        assert [f["path"] for f in card["args"]["files"]] == ["/out/a.md", "/out/b.md"]
        assert self._answer(client, relayed, everywhere=True).status_code == 409
        assert saved_grants.saved() == []
        assert relayed.proxy.decisions == [], "the card is still waiting"

    def test_changes_in_the_folder_can_be_kept_for_every_chat(self, client, relayed):
        self._files_card(relayed)
        resp = self._answer(client, relayed, everywhere=True, changes=True)
        assert resp.status_code == 200
        # The next card there is warned about too, and no saved grant answers it.
        assert relayed.proxy.decisions == [("run-1", "always_changes", "c-files")]
        (row,) = saved_grants.saved()
        assert (row["tool"], row["scope"]) == ("file_write", "changes to files in /out")
        assert row["label"] == "changing files in /out"

    def test_an_existing_file_outside_kept_for_every_chat_covers_this_one(
        self, client, relayed
    ):
        self._files_card(
            relayed,
            action="file_edit",
            always_scope="changes to files in /out",
            changes_scope=None,
        )
        assert self._answer(client, relayed, everywhere=True).status_code == 200
        assert relayed.proxy.decisions == [("run-1", "always", "c-files")]

    @pytest.mark.parametrize("running", [True, False])
    def test_removing_it_withdraws_this_chats_copy(self, client, relayed, running):
        held = {"key": "file_change:/out/*", "label": "changes to files in /out"}
        own = {"key": "bash:git", "label": "git status"}
        relayed.proxy.grants = [held, own]
        self._files_card(relayed)
        self._answer(client, relayed, everywhere=True, changes=True)
        perms = permissions.for_session(relayed.session_id)
        assert set(perms.relayed_keys()) == {held["key"], own["key"]}
        if not running:
            relayed.handler.active_relay_proxy = None
        (row,) = saved_grants.saved()
        resp = client.delete("/api/chat/permissions/saved", params={"key": row["key"]})
        assert resp.json() == {"saved": []}
        assert perms.relayed_keys() == [own["key"]]
        if not running:
            relayed_grants.reconcile(relayed.proxy, relayed.session_id)
        assert relayed.proxy.grants == [own]

    def test_changes_for_this_chat_is_its_own_answer(self, client, relayed):
        self._files_card(relayed)
        assert self._answer(client, relayed, changes=True).status_code == 200
        assert relayed.proxy.decisions == [("run-1", "always_changes", "c-files")]

    def test_changes_is_refused_where_it_was_not_offered(self, client, relayed):
        self._files_card(relayed, changes_scope=None)
        assert self._answer(client, relayed, changes=True).status_code == 409
        assert relayed.proxy.decisions == []

    def test_a_folder_card_offers_only_reading_its_files(self, client, relayed):
        reads = {"kind": "files", "paths": ["/out/a.md", "/out/b.md"]}
        card = self._files_card(
            relayed, action="allow_path_access", args=reads, always_scope="anything"
        )
        assert "always_scope" not in card
        card = self._files_card(
            relayed,
            action="allow_path_access",
            args=reads,
            always_scope="reading files in /out",
            changes_scope=None,
        )
        assert card["always_scope"] == "reading files in /out"
        assert relayed.handler.relay_path_access("c-files") == reads["paths"]
        assert self._answer(client, relayed, everywhere=True).status_code == 409
        assert self._answer(client, relayed).status_code == 200
        assert relayed.proxy.decisions == [("run-1", "always", "c-files")]

    def test_new_drafts_are_allowed_for_this_chat_only(self, client, relayed):
        card = self._files_card(
            relayed,
            action="send-email/create_draft",
            args=None,
            always_scope="run_skill_tool:send-email/create_draft",
            changes_scope=None,
        )
        assert card["always_scope"] == "run_skill_tool:send-email/create_draft"
        assert self._answer(client, relayed, everywhere=True).status_code == 409
        assert self._answer(client, relayed).status_code == 200
        assert relayed.proxy.decisions == [("run-1", "always", "c-files")]
        assert saved_grants.saved() == []

    def test_a_stale_relayed_click_saves_nothing(self, client, relayed):
        resp = client.post(
            "/api/chat/confirm-tool",
            json={
                "session_id": relayed.session_id,
                "approved": True,
                "always": True,
                "everywhere": True,
                "confirm_id": "c-older",
            },
        )
        assert resp.status_code == 409
        assert saved_grants.saved() == []
        assert relayed.proxy.decisions == []


class TestSavedRoutes:
    def test_list_includes_saved_grants(self, client):
        _save_gh()
        body = client.get("/api/chat/permissions").json()
        (row,) = body["saved"]
        assert row["key"] == SAVED_ID
        assert row["label"] == "gh issue list"

    def test_list_reports_a_damaged_file(self, client):
        saved_grants.store_path().write_text("{oops", encoding="utf-8")
        resp = client.get("/api/chat/permissions")
        assert resp.status_code == 500
        assert "kept a copy" in resp.json()["detail"]

    def test_remove_one_reaches_a_running_turn(self, client):
        _save_gh()
        handler = SSEOutputHandler()
        permissions.for_session("chat-a").attach(handler)
        resp = client.delete("/api/chat/permissions/saved", params={"key": SAVED_ID})
        assert resp.status_code == 200
        assert resp.json() == {"saved": []}
        assert not handler.call_is_granted(*SCOPED_CALL)

    def test_remove_unknown_is_404(self, client):
        resp = client.delete("/api/chat/permissions/saved", params={"key": "nope"})
        assert resp.status_code == 404

    def test_remove_all(self, client):
        _save_gh()
        saved_grants.save(
            "write_file", "notes.md", "editing notes.md", ["write_file:notes.md"]
        )
        resp = client.delete("/api/chat/permissions/saved")
        assert resp.status_code == 200
        assert resp.json() == {"saved": []}
