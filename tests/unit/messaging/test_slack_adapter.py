"""The Slack adapter's guard rails and rendering.

This bridge drives the REAL flagship agent — shell, file writes, the lot — so
the authorization tests here are the ones that decide whether the feature is
shippable. Unlike Telegram's adapter, which reaches a tool-less ``AgentSDK``,
nothing structural stops a message from reaching a dangerous tool: only the
allowlist, the DM rule, the workspace pin, and the confirmation gate do.
"""

import logging
import threading
import time

import pytest

from gaia.messaging.bridge import (
    CONTROL_CLEAR_HISTORY,
    DECISION_ALLOW,
    DECISION_ALWAYS,
    DECISION_DENY,
    WRITE_TOOLS,
    AgentChannelError,
    Turn,
)
from gaia.messaging.slack import adapter as ad
from gaia.messaging.slack.adapter import (
    FINAL_DELIVERY_WARNING,
    ReplyTarget,
    SlackAdapter,
    SlackAllowlistError,
    SlackPostError,
    confirmation_blocks,
)

ALLOWED = "U024BE7LH"
STRANGER = "U999NOPE"
TEAM = "T01TEAM"


class FakeWeb:
    """Records every Slack API call instead of making one."""

    def __init__(self, team_id=TEAM):
        self.posted = []
        self.updated = []
        self.uploads = []
        self._team_id = team_id
        self._ts = 0

    def auth_test(self):
        return {
            "ok": True,
            "team_id": self._team_id,
            "team": "Acme",
            "user": "gaia",
            "user_id": "U0BOT",
        }

    def chat_postMessage(self, **kwargs):
        self._ts += 1
        ts = f"{self._ts}.000"
        self.posted.append({**kwargs, "ts": ts})
        return {"ok": True, "ts": ts}

    def chat_update(self, **kwargs):
        self.updated.append(kwargs)
        return {"ok": True}

    def files_upload_v2(self, **kwargs):
        self.uploads.append(kwargs)
        return {"ok": True}


class FakeChannel:
    """Stands in for AgentChannel — records turns and decisions."""

    def __init__(self, **kwargs):
        self.on_event = kwargs.get("on_event")
        self.on_busy = kwargs.get("on_busy")
        self.turns = []
        self.decisions = []
        self.cancels = 0
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def submit(self, turn):
        self.turns.append(turn)
        return 0

    def withdraw(self, turn):
        turn.withdrawn = not turn.started
        return turn.withdrawn

    def decide(self, decision, confirm_id=None):
        self.decisions.append((decision, confirm_id))

    def cancel(self, turn=None):
        self.cancels += 1

    def close(self):
        self.closed = True


@pytest.fixture
def adapter():
    """A started adapter wired to fakes, with its channel reachable."""
    web = FakeWeb()
    made = {}

    def factory(**kwargs):
        made["channel"] = FakeChannel(**kwargs)
        return made["channel"]

    a = SlackAdapter(
        bot_token="xoxb-t",
        app_token="xapp-t",
        allowed_users={ALLOWED},
        web_client=web,
        channel_factory=factory,
    )
    a.start(connect=False)
    return a, web, made["channel"]


def dm_event(user=ALLOWED, text="hello", team=TEAM, **extra):
    return {
        "team_id": team,
        "event": {
            "type": "message",
            "channel_type": "im",
            "channel": "D1",
            "user": user,
            "text": text,
            "ts": "111.000",
            **extra,
        },
    }


# ----------------------------------------------------------------------
# Construction guards
# ----------------------------------------------------------------------


@pytest.mark.parametrize("empty", [set(), None, [], frozenset()])
def test_empty_allowlist_is_refused_at_construction(empty):
    """An adapter that should serve nobody must never exist."""
    with pytest.raises(SlackAllowlistError) as excinfo:
        SlackAdapter("xoxb-t", "xapp-t", allowed_users=empty)
    assert "--allowed-users" in str(excinfo.value)
    assert "U024BE7LH,U0G9QF9C6" not in str(excinfo.value)


def test_omitted_allowlist_is_refused():
    with pytest.raises(SlackAllowlistError):
        SlackAdapter("xoxb-t", "xapp-t")


def test_refusal_is_a_valueerror_for_callers_catching_the_base():
    with pytest.raises(ValueError):
        SlackAdapter("xoxb-t", "xapp-t")


def test_a_string_allowlist_is_rejected_rather_than_split_into_characters():
    """'U024BE7LH' would become {'U','0','2',...} and deny everyone."""
    with pytest.raises(TypeError) as excinfo:
        SlackAdapter("xoxb-t", "xapp-t", allowed_users=ALLOWED)
    assert "U024BE7LH" in str(excinfo.value)


def test_the_refusal_explains_why_a_workspace_is_not_an_allowlist():
    with pytest.raises(SlackAllowlistError) as excinfo:
        SlackAdapter("xoxb-t", "xapp-t", allowed_users=set())
    message = str(excinfo.value)
    assert "read your files" in message
    assert "Everyone in the workspace" in message


# ----------------------------------------------------------------------
# Authorization on the message path
# ----------------------------------------------------------------------


def test_an_allowlisted_member_reaches_the_agent(adapter):
    a, web, channel = adapter
    a._handle_event(dm_event())
    assert [t.text for t in channel.turns] == ["hello"]
    assert channel.turns[0].context.reply_ts == web.posted[0]["ts"]


def test_every_post_turns_link_and_media_previews_off(adapter):
    """Slack fetching a URL the reply holds would send it out of the chat."""
    a, web, _channel = adapter
    a._handle_event(dm_event())
    a._post("D1", "see https://example.com/x.png", thread_ts="1.0")
    assert web.posted
    for post in web.posted:
        assert post["unfurl_links"] is False
        assert post["unfurl_media"] is False


def test_a_failed_thinking_post_reports_the_error_and_runs_no_turn(adapter):
    a, web, channel = adapter
    post = web.chat_postMessage
    calls = []

    def fail_first(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("ratelimited")
        return post(**kwargs)

    web.chat_postMessage = fail_first
    with pytest.raises(SlackPostError, match="ratelimited"):
        a._handle_event(dm_event())

    assert channel.turns == []
    assert "could not start a reply" in web.posted[-1]["text"]
    assert "ratelimited" in web.posted[-1]["text"]


def test_a_stranger_never_reaches_the_agent(adapter):
    a, web, channel = adapter
    a._handle_event(dm_event(user=STRANGER))
    assert channel.turns == []
    assert any(ad.UNAUTHORIZED_REPLY in p["text"] for p in web.posted)


def test_a_message_with_no_user_is_refused(adapter):
    a, web, channel = adapter
    a._handle_event(dm_event(user=None))
    assert channel.turns == []


def test_a_message_from_another_workspace_is_dropped(adapter):
    """A token installed elsewhere must not be served, even for an id that
    happens to match the allowlist."""
    a, web, channel = adapter
    a._handle_event(dm_event(team="T_OTHER"))
    assert channel.turns == []
    assert web.posted == [], "a foreign workspace gets no reply at all"


def test_a_channel_message_is_ignored(adapter):
    """Anyone in a channel can address a bot in it."""
    a, web, channel = adapter
    event = dm_event()
    event["event"]["channel_type"] = "channel"
    a._handle_event(event)
    assert channel.turns == []


@pytest.mark.parametrize("channel_type", ["group", "mpim", "channel", None])
def test_only_direct_messages_are_served(adapter, channel_type):
    a, web, channel = adapter
    event = dm_event()
    event["event"]["channel_type"] = channel_type
    a._handle_event(event)
    assert channel.turns == []


def test_the_bots_own_message_does_not_start_a_turn(adapter):
    """Answering your own reply is an infinite loop with an LLM at the bottom."""
    a, web, channel = adapter
    a._handle_event(dm_event(bot_id="B1"))
    assert channel.turns == []


@pytest.mark.parametrize(
    "subtype", ["bot_message", "message_changed", "message_deleted"]
)
def test_edits_and_deletions_do_not_start_a_turn(adapter, subtype):
    a, web, channel = adapter
    a._handle_event(dm_event(subtype=subtype))
    assert channel.turns == []


def test_an_empty_message_asks_for_a_question_instead_of_running_a_turn(adapter):
    a, web, channel = adapter
    a._handle_event(dm_event(text="   "))
    assert channel.turns == []
    assert any("empty message" in p["text"] for p in web.posted)


def test_allowed_predicate_admits_nobody_when_emptied_after_construction(adapter):
    """Defence in depth behind the constructor's refusal."""
    a, _, _ = adapter
    a.allowed_users.clear()
    assert a._allowed(ALLOWED) is False


# ----------------------------------------------------------------------
# Authorization on the button path
# ----------------------------------------------------------------------


def _pending(a, confirm_id="c1", action="run a shell command"):
    """Post a real approval prompt, so a click has something to answer."""
    a._ask_confirmation(
        ReplyTarget(channel="D1", thread_ts="111.000"),
        {"action": action, "summary": "ls", "confirm_id": confirm_id},
    )


def _click(action_id=ad.ACTION_ALLOW, user=ALLOWED, team=TEAM, value="c1"):
    return {
        "user": {"id": user},
        "team": {"id": team},
        "actions": [{"action_id": action_id, "value": value}],
    }


@pytest.mark.parametrize("outcome", ["posted", "failed", "closed"])
def test_click_while_slack_is_returning_the_message_timestamp(
    adapter, monkeypatch, outcome
):
    """Slack can deliver button clicks before chat.postMessage returns."""
    a, web, channel = adapter
    post = web.chat_postMessage

    def click_before_return(**kwargs):
        response = post(**kwargs)
        a._handle_interactive(_click(user=STRANGER, action_id=ad.ACTION_DENY))
        a._handle_interactive(_click())
        a._handle_interactive(_click(action_id=ad.ACTION_DENY))
        assert not channel.decisions
        if outcome == "failed":
            raise OSError("Slack did not acknowledge the post")
        if outcome == "closed":
            a.close()
        return response

    monkeypatch.setattr(web, "chat_postMessage", click_before_return)
    _pending(a)
    a._handle_interactive(_click(action_id=ad.ACTION_DENY))
    a._expire_confirmation("c1")
    expected = {
        "posted": [(DECISION_ALLOW, "c1")],
        "failed": [(DECISION_DENY, "c1")],
        "closed": [],
    }
    assert channel.decisions == expected[outcome]
    if outcome == "posted":
        assert [update["ts"] for update in web.updated] == [web.posted[-1]["ts"]]
    else:
        assert not web.updated


def test_repeated_prompt_id_preserves_the_original_buttons(adapter):
    a, web, channel = adapter
    _pending(a)
    _pending(a)
    a._handle_interactive(_click())
    assert len(web.posted) == 1
    assert channel.decisions == [(DECISION_ALLOW, "c1")]
    assert web.updated[-1]["ts"] == web.posted[0]["ts"]


def test_prompt_without_an_id_is_denied_without_showing_buttons(adapter):
    a, web, channel = adapter
    _pending(a, confirm_id="")
    assert channel.decisions == [(DECISION_DENY, None)]
    assert not web.posted


def test_an_allowlisted_member_can_approve(adapter):
    a, web, channel = adapter
    _pending(a)
    a._handle_interactive(_click())
    assert channel.decisions == [(DECISION_ALLOW, "c1")]


def test_a_stranger_cannot_approve_a_tool(adapter):
    """The buttons are visible to anyone who can see the conversation; a
    workspace admin reading it must not be able to run a command on the
    owner's machine."""
    a, web, channel = adapter
    _pending(a)
    a._handle_interactive(_click(user=STRANGER))
    assert channel.decisions == []


def test_a_click_from_another_workspace_is_dropped(adapter):
    a, web, channel = adapter
    _pending(a)
    a._handle_interactive(_click(team="T_OTHER"))
    assert channel.decisions == []


@pytest.mark.parametrize(
    "action_id, expected",
    [
        (ad.ACTION_ALLOW, DECISION_ALLOW),
        (ad.ACTION_ALWAYS, DECISION_ALWAYS),
        (ad.ACTION_DENY, DECISION_DENY),
    ],
)
def test_each_button_maps_to_its_decision(adapter, action_id, expected):
    a, web, channel = adapter
    _pending(a)
    a._handle_interactive(_click(action_id=action_id))
    assert channel.decisions == [(expected, "c1")]


def test_an_unrecognised_action_is_ignored(adapter):
    """A button from some other app's message must not answer our prompt."""
    a, web, channel = adapter
    _pending(a)
    a._handle_interactive(_click(action_id="someone_elses_button"))
    assert channel.decisions == []


def test_answering_replaces_the_buttons_with_the_decision(adapter):
    """Live buttons after the turn moved on look like they still do something."""
    a, web, channel = adapter
    _pending(a)
    a._handle_interactive(_click(value="c1"))
    assert "Allowed" in web.updated[-1]["text"]
    assert web.updated[-1]["blocks"] == []


def test_a_second_click_on_the_same_prompt_sends_nothing(adapter):
    """The agent already has its answer; a repeat could resolve a later prompt."""
    a, web, channel = adapter
    _pending(a)
    a._handle_interactive(_click())
    a._handle_interactive(_click(action_id=ad.ACTION_DENY))
    assert channel.decisions == [(DECISION_ALLOW, "c1")]


def test_a_click_for_a_prompt_that_is_not_pending_sends_nothing(adapter):
    a, web, channel = adapter
    a._handle_interactive(_click(value="never-posted"))
    assert channel.decisions == []


# ----------------------------------------------------------------------
# The confirmation prompt
# ----------------------------------------------------------------------


def test_confirmation_buttons_carry_the_confirm_id(adapter):
    """Without it a late click resolves whatever prompt replaced this one."""
    a, web, channel = adapter
    target = ReplyTarget(channel="D1", thread_ts="111.000")
    a._ask_confirmation(
        target, {"action": "write a file", "summary": "/tmp/x", "confirm_id": "c7"}
    )
    blocks = web.posted[-1]["blocks"]
    values = {e["value"] for e in blocks[1]["elements"]}
    assert values == {"c7"}


def test_always_allow_is_offered_only_with_a_scope():
    """Offering it without one grants far more than the user believes."""
    with_scope = confirmation_blocks("run", "ls -la", "ls")
    without = confirmation_blocks("run", "ls -la", "")
    assert ad.ACTION_ALWAYS in {e["action_id"] for e in with_scope[1]["elements"]}
    assert ad.ACTION_ALWAYS not in {e["action_id"] for e in without[1]["elements"]}


def test_deny_gated_tools_refuses_without_ever_showing_a_button():
    """The read-only posture: a gated tool is denied, not offered."""
    web = FakeWeb()
    made = {}
    a = SlackAdapter(
        "xoxb-t",
        "xapp-t",
        allowed_users={ALLOWED},
        web_client=web,
        deny_gated_tools=True,
        channel_factory=lambda **kw: made.setdefault("c", FakeChannel(**kw)),
    )
    a.start(connect=False)
    target = ReplyTarget(channel="D1", thread_ts="111.000")
    a._ask_confirmation(target, {"action": "run a shell command", "confirm_id": "c1"})
    assert made["c"].decisions == [(DECISION_DENY, "c1")]
    assert all("blocks" not in p for p in web.posted)
    assert any("read-only" in p["text"] for p in web.posted)


# ----------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------


def _target_for(adapter_tuple):
    a, web, channel = adapter_tuple
    a._handle_event(dm_event())
    return channel.turns[-1]


def test_the_final_answer_replaces_the_streamed_text(adapter):
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event({"type": "token", "delta": "partial"}, turn)
    channel.on_event({"type": "final", "answer": "the whole answer"}, turn)
    assert any(u["text"] == "the whole answer" for u in web.updated)


def test_a_failed_final_update_posts_a_warning_in_the_original_thread(adapter, caplog):
    """The user sees a failure without the answer or the Slack error being repeated."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    original = web.chat_update

    def fail_final(**kwargs):
        if kwargs.get("text") == "the whole answer":
            raise RuntimeError("invalid_blocks")
        return original(**kwargs)

    web.chat_update = fail_final
    with caplog.at_level(logging.WARNING, logger="gaia.messaging.slack.adapter"):
        channel.on_event({"type": "final", "answer": "the whole answer"}, turn)

    fallbacks = [p for p in web.posted if p["text"] == FINAL_DELIVERY_WARNING]
    assert len(fallbacks) == 1
    assert fallbacks[0]["thread_ts"] == turn.context.thread_ts
    assert "the whole answer" not in fallbacks[0]["text"]
    assert "invalid_blocks" not in fallbacks[0]["text"]
    assert any(
        record.levelno == logging.WARNING
        and "Could not finish the Slack reply" in record.getMessage()
        for record in caplog.records
    )


def test_a_failed_final_fallback_post_raises_instead_of_hiding_the_error(adapter):
    """A warning the user cannot see must still surface to the bridge."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    original_update = web.chat_update
    original_post = web.chat_postMessage

    def fail_final(**kwargs):
        if kwargs.get("text") == "the whole answer":
            raise RuntimeError("invalid_blocks")
        return original_update(**kwargs)

    def fail_fallback(**kwargs):
        if kwargs.get("text") == FINAL_DELIVERY_WARNING:
            raise RuntimeError("ratelimited")
        return original_post(**kwargs)

    web.chat_update = fail_final
    web.chat_postMessage = fail_fallback

    with pytest.raises(SlackPostError, match="ratelimited"):
        channel.on_event({"type": "final", "answer": "the whole answer"}, turn)

    assert [p["text"] for p in web.posted] == ["_Thinking…_"]


def test_a_failed_error_event_fallback_does_not_repeat_the_detail(adapter):
    """Error details can contain private paths, tokens or URLs."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    original = web.chat_update

    def fail_error_render(**kwargs):
        if kwargs.get("text") == ":warning: token=secret":
            raise RuntimeError("invalid_blocks")
        return original(**kwargs)

    web.chat_update = fail_error_render
    channel.on_event({"type": "error", "detail": "token=secret"}, turn)

    fallbacks = [p for p in web.posted if p["text"] == FINAL_DELIVERY_WARNING]
    assert len(fallbacks) == 1
    assert all("token=secret" not in p["text"] for p in web.posted)


def test_a_failed_empty_answer_flush_posts_a_warning_in_the_original_thread(adapter):
    """An empty final still has to flush the streamed tail visibly."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    original = web.chat_update
    streamed = "partial answer"

    def fail_final_flush(**kwargs):
        if kwargs.get("text") == streamed:
            raise RuntimeError("invalid_blocks")
        return original(**kwargs)

    web.chat_update = fail_final_flush
    channel.on_event({"type": "token", "delta": streamed}, turn)
    channel.on_event({"type": "final", "answer": ""}, turn)

    fallbacks = [p for p in web.posted if p["text"] == FINAL_DELIVERY_WARNING]
    assert len(fallbacks) == 1
    assert fallbacks[0]["thread_ts"] == turn.context.thread_ts
    assert streamed not in fallbacks[0]["text"]


def test_a_failed_stream_flush_is_retried_at_finalization(adapter):
    """A successful retry leaves the completed reply visible, without a warning."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    original = web.chat_update
    streamed = "partial answer"
    attempts = []

    def fail_first(**kwargs):
        attempts.append(kwargs["text"])
        if len(attempts) == 1:
            raise RuntimeError("ratelimited")
        return original(**kwargs)

    web.chat_update = fail_first
    channel.on_event({"type": "token", "delta": streamed}, turn)
    channel.on_event({"type": "final", "answer": ""}, turn)

    assert attempts == [streamed, streamed]
    assert any(u["text"] == streamed for u in web.updated)
    assert not any(p["text"] == FINAL_DELIVERY_WARNING for p in web.posted)


def test_a_failed_empty_answer_fallback_post_raises_instead_of_hiding_the_error(
    adapter,
):
    a, web, channel = adapter
    turn = _target_for(adapter)
    original_update = web.chat_update
    original_post = web.chat_postMessage
    streamed = "partial answer"

    def fail_final_flush(**kwargs):
        if kwargs.get("text") == streamed:
            raise RuntimeError("invalid_blocks")
        return original_update(**kwargs)

    def fail_fallback(**kwargs):
        if kwargs.get("text") == FINAL_DELIVERY_WARNING:
            raise RuntimeError("ratelimited")
        return original_post(**kwargs)

    web.chat_update = fail_final_flush
    web.chat_postMessage = fail_fallback

    channel.on_event({"type": "token", "delta": streamed}, turn)
    with pytest.raises(SlackPostError, match="ratelimited"):
        channel.on_event({"type": "final", "answer": ""}, turn)

    assert [p["text"] for p in web.posted] == ["_Thinking…_"]


def test_a_midstream_edit_failure_still_does_not_post_a_fallback(adapter):
    """Only the final answer gains a warning; partial edits stay tolerant."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    original = web.chat_update
    attempted = []

    def fail_first(**kwargs):
        attempted.append(kwargs["text"])
        if len(attempted) == 1:
            raise RuntimeError("ratelimited")
        return original(**kwargs)

    web.chat_update = fail_first
    channel.on_event({"type": "status", "message": "Working"}, turn)
    channel.on_event({"type": "final", "answer": "done"}, turn)

    assert attempted == ["_Working_", "done"]
    assert not any(p["text"] == FINAL_DELIVERY_WARNING for p in web.posted)
    assert any(u["text"] == "done" for u in web.updated)


def test_an_error_is_rendered_as_a_warning(adapter):
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event({"type": "error", "detail": "Lemonade is not running"}, turn)
    assert any("Lemonade is not running" in u["text"] for u in web.updated)


def test_a_status_does_not_overwrite_text_that_already_streamed(adapter):
    """Replacing a partial answer with 'Working…' is a visible regression."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event({"type": "token", "delta": "some answer"}, turn)
    before = len(web.updated)
    channel.on_event({"type": "status", "message": "Thinking harder"}, turn)
    assert len(web.updated) == before


def test_the_tools_used_are_listed_after_the_answer(adapter):
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event({"type": "tool_call", "tool": "query_documents"}, turn)
    channel.on_event({"type": "final", "answer": "done"}, turn)
    assert any("query_documents" in p["text"] for p in web.posted)


def test_a_long_answer_is_truncated_rather_than_rejected(adapter):
    """Past 4000 characters chat.update rejects the edit and the reply vanishes."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event({"type": "final", "answer": "x" * 9000}, turn)
    body = web.updated[-1]["text"]
    assert len(body) <= ad.SLACK_MESSAGE_LIMIT + 60
    assert "truncated" in body


def test_a_queued_message_tells_the_sender_it_is_waiting(adapter):
    """Silence while a previous turn runs reads as a broken bot."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    a._on_busy(turn, 2)
    assert any("Queued" in u["text"] for u in web.updated)


# ----------------------------------------------------------------------
# Uploading files back
# ----------------------------------------------------------------------


def _upload_adapter(tmp_path, roots=None):
    web = FakeWeb()
    a = SlackAdapter(
        "xoxb-t",
        "xapp-t",
        allowed_users={ALLOWED},
        web_client=web,
        upload_roots=[str(r) for r in (roots or [tmp_path])],
        channel_factory=lambda **kw: FakeChannel(**kw),
    )
    a.start(connect=False)
    return a, web


def _wrote(a, path, *, success=True, tool="write_file", target=None):
    """Replay the event pair a write produces: the call carries the path, the
    result carries only a summary (see test_slack_event_contract.py)."""
    target = target or ReplyTarget(channel="D1", thread_ts="1.0")
    turn = Turn(text="", context=target)
    field = "path" if tool in ("file_write", "file_edit") else "file_path"
    a._on_agent_event(
        {"type": "tool_call", "tool": tool, "args": {field: str(path)}}, turn
    )
    a._on_agent_event(
        {"type": "tool_result", "tool": tool, "data": {"success": success}}, turn
    )
    return target


@pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
def test_a_file_a_write_tool_produced_is_sent_back(tmp_path, tool):
    a, web = _upload_adapter(tmp_path)
    written = tmp_path / "summary.md"
    written.write_text("hello", encoding="utf-8")

    _wrote(a, written, tool=tool)

    assert [u["filename"] for u in web.uploads] == ["summary.md"]


def test_a_failed_write_is_not_uploaded(tmp_path):
    """A stale file at that path is not what the user asked for."""
    a, web = _upload_adapter(tmp_path)
    written = tmp_path / "old.md"
    written.write_text("stale", encoding="utf-8")

    _wrote(a, written, success=False)

    assert web.uploads == []


def test_a_path_a_read_tool_names_is_never_uploaded(tmp_path):
    """Reading a file is not asking for it to leave the machine."""
    a, web = _upload_adapter(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("private", encoding="utf-8")

    _wrote(a, secret, tool="read_file")

    assert web.uploads == []


def test_a_result_with_no_preceding_write_uploads_nothing(tmp_path):
    a, web = _upload_adapter(tmp_path)
    a._on_agent_event(
        {"type": "tool_result", "tool": "write_file", "data": {"success": True}},
        Turn(text="", context=ReplyTarget(channel="D1", thread_ts="1.0")),
    )
    assert web.uploads == []


def test_a_file_outside_the_upload_roots_is_refused(tmp_path):
    """The write was approved; shipping it off the machine was not."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    a, web = _upload_adapter(tmp_path, roots=[allowed])
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("private", encoding="utf-8")

    _wrote(a, elsewhere)

    assert web.uploads == []


def test_a_path_escaping_an_upload_root_with_dotdot_is_refused(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()
    (tmp_path / "outside.txt").write_text("private", encoding="utf-8")
    a, web = _upload_adapter(tmp_path, roots=[root])

    _wrote(a, root / ".." / "outside.txt")

    assert web.uploads == []


def test_the_same_file_is_not_uploaded_twice_in_one_turn(tmp_path):
    a, web = _upload_adapter(tmp_path)
    written = tmp_path / "a.txt"
    written.write_text("x", encoding="utf-8")
    target = ReplyTarget(channel="D1", thread_ts="1.0")

    for _ in range(3):
        _wrote(a, written, target=target)

    assert len(web.uploads) == 1


def test_an_oversized_file_is_skipped(tmp_path, monkeypatch):
    a, web = _upload_adapter(tmp_path)
    written = tmp_path / "big.bin"
    written.write_bytes(b"x" * 128)
    monkeypatch.setattr(ad, "MAX_UPLOAD_BYTES", 16)

    _wrote(a, written)

    assert web.uploads == []


def test_a_missing_file_is_not_uploaded(tmp_path):
    a, web = _upload_adapter(tmp_path)
    _wrote(a, tmp_path / "gone.txt")
    assert web.uploads == []


# ----------------------------------------------------------------------
# Files shared in Slack
# ----------------------------------------------------------------------


SLACK_FILE_URL = "https://files.slack.com/files-pri/T1-F1/download/report.pdf"


class _FakeResponse:
    status_code = 200
    is_redirect = False

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        yield self.body


def _share(adapter_tuple, monkeypatch, tmp_path, name, body=b"%PDF"):
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("requests.get", lambda *a, **kw: _FakeResponse(body))
    a, web, channel = adapter_tuple
    a._handle_event(
        dm_event(
            text="what does this say?",
            files=[{"id": "F1", "name": name, "url_private_download": SLACK_FILE_URL}],
        )
    )
    return channel.turns[-1].text


def test_a_shared_file_is_saved_where_the_agent_can_open_it(
    adapter, monkeypatch, tmp_path
):
    """Indexing in the bridge would land in an index the agent never sees."""
    question = _share(adapter, monkeypatch, tmp_path, "report.pdf")

    saved = tmp_path / "slack" / "inbox" / "F1-report.pdf"
    assert saved.read_bytes() == b"%PDF"
    assert str(saved) in question, "the agent must be told where the file is"


@pytest.mark.parametrize("name", ["../../.ssh/authorized_keys", "..", ".hidden"])
def test_a_hostile_filename_cannot_escape_the_inbox(
    adapter, monkeypatch, tmp_path, name
):
    _share(adapter, monkeypatch, tmp_path, name)

    inbox = tmp_path / "slack" / "inbox"
    saved = [p for p in inbox.iterdir() if p.is_file()]
    assert len(saved) == 1
    assert saved[0].parent == inbox
    assert not saved[0].name.startswith("F1-.")


def test_a_download_over_the_cap_leaves_nothing_behind(adapter, monkeypatch, tmp_path):
    monkeypatch.setattr(ad, "MAX_DOWNLOAD_BYTES", 2)
    question = _share(adapter, monkeypatch, tmp_path, "big.pdf", body=b"0123456789")

    inbox = tmp_path / "slack" / "inbox"
    assert list(inbox.iterdir()) == [], "no partial file may be left in the inbox"
    assert "could not be downloaded" in question


# ----------------------------------------------------------------------
# Workspace pinning
# ----------------------------------------------------------------------


def test_verify_pins_the_workspace_from_auth_test():
    web = FakeWeb(team_id="T_REAL")
    a = SlackAdapter("xoxb-t", "xapp-t", allowed_users={ALLOWED}, web_client=web)
    assert a.team_id is None
    a.verify()
    assert a.team_id == "T_REAL"


def test_verify_refuses_a_token_slack_rejects():
    class Rejecting(FakeWeb):
        def auth_test(self):
            return {"ok": False, "error": "invalid_auth"}

    a = SlackAdapter(
        "xoxb-bad", "xapp-t", allowed_users={ALLOWED}, web_client=Rejecting()
    )
    with pytest.raises(RuntimeError) as excinfo:
        a.verify()
    assert "invalid_auth" in str(excinfo.value)
    assert "gaia slack setup" in str(excinfo.value), "name the remedy"


def test_an_explicit_team_id_is_not_overwritten_by_verify():
    web = FakeWeb(team_id="T_FROM_TOKEN")
    a = SlackAdapter(
        "xoxb-t",
        "xapp-t",
        allowed_users={ALLOWED},
        team_id="T_PINNED",
        web_client=web,
    )
    a.verify()
    assert a.team_id == "T_PINNED"


def test_using_the_adapter_before_start_names_the_fix():
    """Under ``python -O`` an assert would vanish and this would surface as
    'NoneType has no attribute submit' from inside a Slack event handler."""
    a = SlackAdapter("xoxb-t", "xapp-t", allowed_users={ALLOWED}, web_client=FakeWeb())
    with pytest.raises(RuntimeError) as excinfo:
        a._agent()
    assert "gaia slack start" in str(excinfo.value)


# ----------------------------------------------------------------------
# Streaming, questions, and prompts that cannot be answered
# ----------------------------------------------------------------------


def test_streamed_tokens_reach_the_reply(adapter):
    """Canonical token events carry `delta` (test_slack_event_contract.py)."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event({"type": "token", "delta": "Hello"}, turn)
    assert any(u["text"] == "Hello" for u in web.updated)


def test_an_empty_final_keeps_the_text_that_streamed(adapter):
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event({"type": "token", "delta": "Hello"}, turn)
    channel.on_event({"type": "token", "delta": " world"}, turn)
    channel.on_event({"type": "final", "answer": ""}, turn)
    assert web.updated[-1]["text"] == "Hello world"


def test_a_mid_run_question_is_shown_and_the_turn_ends(adapter):
    """Nothing can deliver an answer over stdio; silence until the question
    timed out would read as a hang."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event(
        {
            "type": "needs_input",
            "request_id": "r1",
            "question": "Which folder?",
            "options": [{"value": "docs", "label": "Documents"}],
        },
        turn,
    )
    assert channel.cancels == 1
    text = web.posted[-1]["text"]
    assert "Which folder?" in text and "Documents" in text
    assert "Reply with your answer" in text


def test_a_sensitive_question_is_not_answered_in_slack(adapter):
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event(
        {"type": "needs_input", "question": "API key?", "sensitive": True}, turn
    )
    assert "not in Slack" in web.posted[-1]["text"]


def _timed_adapter(timeout):
    web = FakeWeb()
    made = {}
    a = SlackAdapter(
        "xoxb-t",
        "xapp-t",
        allowed_users={ALLOWED},
        web_client=web,
        confirm_timeout=timeout,
        channel_factory=lambda **kw: made.setdefault("c", FakeChannel(**kw)),
    )
    a.start(connect=False)
    return a, web, made["c"]


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_an_unanswered_prompt_is_denied_so_later_messages_are_not_blocked():
    """The agent waits forever on a prompt, and it is the bridge's only agent."""
    a, web, channel = _timed_adapter(0.05)
    _pending(a)

    assert _wait_for(lambda: web.updated), "the prompt must be settled"
    assert channel.decisions == [(DECISION_DENY, "c1")]
    assert "no answer" in web.updated[-1]["text"]


def test_a_click_after_the_prompt_expired_sends_nothing_more():
    a, web, channel = _timed_adapter(0.05)
    _pending(a)
    assert _wait_for(lambda: channel.decisions)

    a._handle_interactive(_click())

    assert channel.decisions == [(DECISION_DENY, "c1")]


def test_a_prompt_that_cannot_be_posted_is_denied_rather_than_waited_on(adapter):
    a, web, channel = adapter

    def refuse(**kwargs):
        raise RuntimeError("ratelimited")

    web.chat_postMessage = refuse
    _pending(a)

    assert channel.decisions == [(DECISION_DENY, "c1")]


def test_closing_the_adapter_stops_pending_prompt_timers():
    a, web, channel = _timed_adapter(0.1)
    _pending(a)
    a.close()
    time.sleep(0.3)
    assert channel.decisions == []


def test_more_than_one_allowed_member_is_refused():
    """One agent, one conversation: a second member would read the first's
    history and inherit their approvals."""
    with pytest.raises(SlackAllowlistError) as excinfo:
        SlackAdapter("xoxb-t", "xapp-t", allowed_users={"U0AAAAAAA", "U0BBBBBBB"})
    assert "share one history" in str(excinfo.value)


# ----------------------------------------------------------------------
# The bot token only ever goes to Slack
# ----------------------------------------------------------------------


def _recording_get(monkeypatch, response=None):
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return response or _FakeResponse(b"%PDF")

    monkeypatch.setattr("requests.get", fake_get)
    return calls


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/file.pdf",
        "http://files.slack.com/files-pri/T1-F1/x.pdf",
        "https://files.slack.com.evil.example/x.pdf",
        "https://files.slack.com@evil.example/x.pdf",
        "https://notslack.com/x.pdf",
    ],
)
def test_the_bot_token_is_never_sent_outside_slack(adapter, monkeypatch, tmp_path, url):
    """Including a URL that starts with a Slack host but, after the ``@``, is
    really a request to evil.example."""
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path))
    calls = _recording_get(monkeypatch)
    a, _, _ = adapter

    with pytest.raises(ValueError, match="outside Slack"):
        a._download(url, "x.pdf", "F1")

    assert calls == [], "no request may be made to a non-Slack host"


@pytest.mark.parametrize(
    "url",
    [
        SLACK_FILE_URL,
        "https://FILES.SLACK.COM/files-pri/T1-F1/download/report.pdf",
        "https://files.slack.com:443/files-pri/T1-F1/download/report.pdf",
        "https://cdn.slack-edge.com/T1/avatar.png",
        "https://slack.com/files-pri/T1-F1/x.pdf",
    ],
)
def test_a_slack_hosted_url_is_accepted(url):
    """The refusal tests above pass even if the guard rejects everything.

    Matching on ``netloc`` rather than ``hostname`` would drop a URL carrying an
    explicit port while still refusing every hostile host, so only this side
    catches an over-tightened guard.
    """
    assert ad._is_slack_file_url(url)


def test_a_slack_download_sends_the_token_without_following_redirects(
    adapter, monkeypatch, tmp_path
):
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path))
    calls = _recording_get(monkeypatch)
    a, _, _ = adapter

    a._download(SLACK_FILE_URL, "report.pdf", "F1")

    url, kwargs = calls[0]
    assert url == SLACK_FILE_URL
    assert kwargs["headers"]["Authorization"] == "Bearer xoxb-t"
    assert kwargs["allow_redirects"] is False


def test_a_redirected_download_is_refused_and_nothing_is_saved(
    adapter, monkeypatch, tmp_path
):
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path))
    redirect = _FakeResponse(b"")
    redirect.status_code, redirect.is_redirect = 302, True
    _recording_get(monkeypatch, response=redirect)
    a, _, _ = adapter

    with pytest.raises(ValueError, match="redirected"):
        a._download(SLACK_FILE_URL, "report.pdf", "F1")

    inbox = tmp_path / "slack" / "inbox"
    assert not inbox.exists() or list(inbox.iterdir()) == []


def _stages(*pairs):
    return {
        "type": "tool_call",
        "tool": "update_plan",
        "args": {"items": [{"content": c, "status": s} for c, s in pairs]},
    }


def test_the_stage_list_shows_the_current_stage_not_the_tool(adapter):
    """update_plan is how the user follows the work; its name means nothing to them."""
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event(
        _stages(("Find recent coverage", "in_progress"), ("Write the post", "pending")),
        turn,
    )
    channel.on_event({"type": "tool_result", "tool": "update_plan", "data": {}}, turn)
    channel.on_event({"type": "tool_call", "tool": "web_search"}, turn)
    channel.on_event(
        _stages(
            ("Find recent coverage", "completed"),
            ("Write the post <!channel>", "in_progress"),
        ),
        turn,
    )
    texts = [u["text"] for u in web.updated]
    assert "_Stage 1 of 2: Find recent coverage…_" in texts
    assert "_Stage 2 of 2: Write the post &lt;!channel&gt;…_" in texts
    assert not any("update_plan" in t for t in texts)


def test_the_stage_list_is_not_listed_among_the_tools_used(adapter):
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event(_stages(("Search", "in_progress"), ("Compare", "pending")), turn)
    channel.on_event({"type": "tool_call", "tool": "web_search"}, turn)
    channel.on_event({"type": "final", "answer": "done"}, turn)
    footer = [p["text"] for p in web.posted if p["text"].startswith("_Used")]
    assert footer == ["_Used `web_search`_"]


def test_a_stage_list_alone_posts_no_tools_used_line(adapter):
    a, web, channel = adapter
    turn = _target_for(adapter)
    channel.on_event(_stages(("Search", "in_progress"), ("Compare", "pending")), turn)
    channel.on_event({"type": "final", "answer": "done"}, turn)
    assert not any(p["text"].startswith("_Used") for p in web.posted)


# ----------------------------------------------------------------------
# Stopping, and starting over
# ----------------------------------------------------------------------


def _running(adapter_tuple, text="hello", ts="111.000"):
    a, _web, channel = adapter_tuple
    a._handle_event(dm_event(text=text, ts=ts))
    channel.turns[-1].started = True
    return channel.turns[-1]


def _shown(web, turn):
    """The last text of *turn*'s reply."""
    edits = [u["text"] for u in web.updated if u["ts"] == turn.context.reply_ts]
    return edits[-1] if edits else None


@pytest.mark.parametrize("word", ["stop", "Stop!", " cancel "])
def test_stop_ends_the_running_answer_and_is_not_asked(adapter, word):
    a, web, channel = adapter
    turn = _running(adapter)
    channel.on_event({"type": "token", "delta": "The first half"}, turn)

    a._handle_event(dm_event(text=word, ts="222.000"))
    assert channel.cancels == 1
    channel.on_event({"type": "token", "delta": " and the rest"}, turn)
    channel.on_event({"type": "final", "answer": "ending of a cancelled turn"}, turn)

    assert channel.turns == [turn]
    assert _shown(web, turn) == "The first half\n\n_Stopped._"
    assert web.posted[-1]["text"] == "_Stopped._"
    assert web.posted[-1]["thread_ts"] == "222.000"


def test_stop_drops_the_queued_messages_too(adapter):
    a, web, channel = adapter
    running = _running(adapter)
    a._handle_event(dm_event(text="and this", ts="112.000"))
    queued = channel.turns[-1]

    a._handle_event(dm_event(text="stop", ts="222.000"))

    assert queued.withdrawn and not running.withdrawn
    assert channel.cancels == 1
    assert _shown(web, queued) == "_Cancelled — not run._"


def test_stop_with_nothing_running_says_so(adapter):
    a, web, channel = adapter
    turn = _running(adapter)
    channel.on_event({"type": "final", "answer": "done"}, turn)

    a._handle_event(dm_event(text="stop", ts="222.000"))

    assert channel.cancels == 0
    assert web.posted[-1]["text"] == "_Nothing is running._"


def test_stop_drops_a_message_whose_file_is_still_downloading(adapter, monkeypatch):
    a, web, channel = adapter
    downloading, downloaded = threading.Event(), threading.Event()

    def slow_download(_files):
        downloading.set()
        assert downloaded.wait(5)
        return "[file saved]"

    monkeypatch.setattr(a, "_ingest_files", slow_download)
    event = dm_event(text="read this", files=[{"name": "big.pdf"}])
    message = threading.Thread(target=a._handle_event, args=(event,))
    message.start()
    assert downloading.wait(5)

    a._handle_event(dm_event(text="stop", ts="222.000"))
    assert web.posted[-1]["text"] == "_Stopped._"
    downloaded.set()
    message.join(5)

    assert channel.turns == []
    assert web.updated[-1]["text"] == "_Cancelled — not run._"
    a._handle_event(dm_event(text="stop", ts="333.000"))
    assert web.posted[-1]["text"] == "_Nothing is running._"


def test_a_message_that_fails_to_queue_is_not_running(adapter, monkeypatch):
    a, web, channel = adapter

    def refuse(turn):
        raise RuntimeError("closing")

    monkeypatch.setattr(channel, "submit", refuse)
    with pytest.raises(RuntimeError):
        a._handle_event(dm_event())

    a._handle_event(dm_event(text="stop", ts="222.000"))

    assert web.posted[-1]["text"] == "_Nothing is running._"


def test_stop_closes_the_approval_the_turn_was_waiting_on(adapter):
    a, web, channel = adapter
    turn = _running(adapter)
    ask = {"type": "needs_confirmation", "action": "run a shell command"}
    channel.on_event({**ask, "confirm_id": "c1"}, turn)

    a._handle_event(dm_event(text="stop", ts="222.000"))
    a._handle_interactive(_click(value="c1"))
    channel.on_event({**ask, "confirm_id": "c2"}, turn)

    assert {"text": "*Stopped* — run a shell command", "blocks": []}.items() <= (
        web.updated[-1].items()
    )
    assert channel.decisions == [(DECISION_DENY, "c2")]
    assert sum("blocks" in p for p in web.posted) == 1


def test_stop_while_the_agent_restarts_is_still_answered(adapter, monkeypatch):
    a, web, channel = adapter
    turn = _running(adapter)
    _pending(a)

    def restarting(turn=None):
        raise AgentChannelError("The agent is not running right now.")

    monkeypatch.setattr(channel, "cancel", restarting)
    a._handle_event(dm_event(text="stop", ts="222.000"))

    assert turn.context.stopped
    assert web.posted[-1]["text"] == "_Stopped._"
    assert web.updated[-1]["text"] == "*Stopped* — run a shell command"


def test_a_stopped_answer_still_says_the_agent_failed(adapter):
    a, web, channel = adapter
    turn = _running(adapter)
    a._handle_event(dm_event(text="stop", ts="222.000"))

    crash = {"type": "error", "detail": "It forgot this chat.", "from_bridge": True}
    channel.on_event(crash, turn)

    assert _shown(web, turn) == "_Stopped._\n:warning: It forgot this chat."


def test_a_long_stopped_answer_still_says_the_agent_failed(adapter):
    a, web, channel = adapter
    turn = _running(adapter)
    channel.on_event({"type": "token", "delta": "word " * 2000}, turn)
    a._handle_event(dm_event(text="stop", ts="222.000"))

    crash = {"type": "error", "detail": "It forgot this chat.", "from_bridge": True}
    channel.on_event(crash, turn)

    assert _shown(web, turn).endswith("_Stopped._\n:warning: It forgot this chat.")


def test_the_agents_own_error_after_a_stop_is_not_shown(adapter):
    a, web, channel = adapter
    turn = _running(adapter)
    a._handle_event(dm_event(text="stop", ts="222.000"))

    channel.on_event({"type": "error", "detail": "Cancelled before loading"}, turn)

    assert _shown(web, turn) == "_Stopped._"


def test_the_running_answer_is_stopped_before_queued_replies_are_edited(
    adapter, monkeypatch
):
    a, web, channel = adapter
    _running(adapter)
    a._handle_event(dm_event(text="and this", ts="112.000"))
    update = web.chat_update
    cancels_at_edit = []

    def slow(**kwargs):
        cancels_at_edit.append(channel.cancels)
        return update(**kwargs)

    monkeypatch.setattr(web, "chat_update", slow)
    a._handle_event(dm_event(text="stop", ts="222.000"))

    assert cancels_at_edit == [1]


@pytest.mark.parametrize("etype", ["status", "tool_call", "needs_input"])
def test_a_stop_the_agent_missed_is_sent_again(adapter, etype):
    """The agent ignores a stop that arrives before the question does."""
    a, web, channel = adapter
    turn = _running(adapter)
    a._handle_event(dm_event(text="stop", ts="222.000"))
    posts = len(web.posted)

    channel.on_event({"type": etype}, turn)

    assert channel.cancels == 2
    assert len(web.posted) == posts


def test_stop_while_the_approval_is_being_posted_closes_it(adapter, monkeypatch):
    a, web, channel = adapter
    turn = _running(adapter)
    post = web.chat_postMessage
    card = {}

    def stop_before_return(**kwargs):
        response = post(**kwargs)
        if "blocks" in kwargs:
            card.update(response)
            a._handle_event(dm_event(text="stop", ts="222.000"))
        return response

    monkeypatch.setattr(web, "chat_postMessage", stop_before_return)
    ask = {"type": "needs_confirmation", "action": "run a shell command"}
    channel.on_event({**ask, "confirm_id": "c1"}, turn)

    edit = web.updated[-1]
    assert (edit["ts"], edit["blocks"]) == (card["ts"], [])
    assert edit["text"] == "*Stopped* — run a shell command"
    assert channel.decisions == []


def test_an_approval_that_missed_the_stop_does_not_stay_open(adapter):
    """The stop came after the event was read and before the prompt was stored."""
    a, web, channel = adapter
    target = ReplyTarget(channel="D1", thread_ts="111.000", stopped=True)
    a._ask_confirmation(target, {"action": "run it", "confirm_id": "c1"})

    assert web.updated[-1]["blocks"] == []
    a._handle_interactive(_click(value="c1"))
    assert channel.decisions == []


def test_new_chat_clears_the_conversation_and_says_so(adapter):
    a, web, channel = adapter
    a._handle_event(dm_event(text="New chat"))
    turn = channel.turns[-1]
    assert (turn.text, turn.control) == ("", CONTROL_CLEAR_HISTORY)

    channel.on_event({"type": "final", "answer": ""}, turn)

    assert _shown(web, turn) == ad.NEW_CHAT_REPLY


@pytest.mark.parametrize(
    "text", ["stop the music at 5pm", "how do I start over in git?", "don't stop"]
)
def test_a_sentence_with_those_words_is_still_a_question(adapter, text):
    a, _web, channel = adapter
    _running(adapter)
    a._handle_event(dm_event(text=text, ts="222.000"))
    assert channel.turns[-1].text == text
    assert channel.cancels == 0


def test_stop_from_a_stranger_does_nothing(adapter):
    a, _web, channel = adapter
    _running(adapter)
    a._handle_event(dm_event(user=STRANGER, text="stop"))
    assert channel.cancels == 0
