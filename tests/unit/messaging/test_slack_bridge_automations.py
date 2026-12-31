# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Automations in Slack: queued for it, delivered by its bridge, run once.

The daemon (or the app) queues; the bridge posts to its one member's DM.
"""

from __future__ import annotations

import logging
import threading
import time

import pytest

from gaia.automations import cli as automation_cli
from gaia.automations import daemon_tick, outbox, runner, store
from gaia.messaging.bridge_lock import BridgeAlreadyRunning
from gaia.messaging.discord import state as discord_state
from gaia.messaging.slack import adapter as slack_adapter
from gaia.messaging.slack import cli, state
from gaia.messaging.slack.adapter import SlackAdapter, SlackPostError, automation_mrkdwn

from .test_discord_adapter import DM as DISCORD_DM
from .test_discord_adapter import make as make_discord
from .test_slack_adapter import ALLOWED, TEAM, FakeChannel, FakeWeb, dm_event

SLACK_DM = "D777"


class Web(FakeWeb):
    """Slack, naming the DM a post to a member id landed in."""

    down = False

    def chat_postMessage(self, **kwargs):
        if self.down:
            raise ConnectionError("no network")
        return {**super().chat_postMessage(**kwargs), "channel": SLACK_DM}


@pytest.fixture(autouse=True)
def no_check_env(monkeypatch):
    # The real one copies gaia.exe on Windows; a check here needs no PATH.
    monkeypatch.setattr(daemon_tick, "_check_env", lambda: None)


@pytest.fixture
def bridge():
    """Builds connected bridges; closes them after the test."""
    made = []

    def build(**kwargs):
        ad = SlackAdapter(
            bot_token="xoxb-t",
            app_token="xapp-t",
            allowed_users={ALLOWED},
            web_client=Web(),
            channel_factory=FakeChannel,
            **kwargs,
        )
        ad.start(connect=False)
        ad.deliver_automations()
        made.append(ad)
        return ad

    yield build
    for ad in made:
        ad.close()


def _linked():
    state.save_config(state.BridgeConfig(ALLOWED, TEAM))


def _discord_paired():
    discord_state.save_config(
        discord_state.BridgeConfig(
            bot_id="900",
            owner_id="111",
            owner_name="me",
            dm_channel_id=DISCORD_DM,
            instance_id="a" * 16,
        )
    )


def _reminder(at, say="Stretch"):
    return store.add(
        store.Automation("", say, store.KIND_REMINDER, say=say, next_at=at)
    )


def _repeating(at, kind=store.KIND_SUMMARY, name="Digest"):
    return store.add(
        store.Automation(
            "", name, kind, prompt="summarize my PRs", every_seconds=600, next_at=at
        )
    )


def _daemon(now=None):
    daemon_tick.AutomationsTick()(time.time() if now is None else now)


def _texts(ad):
    return [m["text"] for m in ad._web.posted]


def _waiting(place):
    return [d for d in outbox.pending() if d.to == place]


# ----------------------------------------------------------------------
# What is queued for Slack
# ----------------------------------------------------------------------


def test_nothing_is_queued_for_slack_until_a_bridge_has_connected(bridge):
    _reminder(time.time() - 1)
    _daemon()
    assert [d.to for d in outbox.pending()] == [outbox.TO_APP]
    bridge()
    _reminder(time.time() - 1, say="Drink")
    _daemon()
    assert [d.text for d in _waiting(outbox.TO_SLACK)] == ["⏰ **Drink**"]


def test_with_slack_and_discord_connected_every_place_gets_a_copy():
    _linked()
    _discord_paired()
    _reminder(time.time() - 1)
    _daemon()
    assert [(d.to, d.text) for d in outbox.pending()] == [
        (outbox.TO_APP, "Stretch"),
        (outbox.TO_DISCORD, "⏰ **Stretch**"),
        (outbox.TO_SLACK, "⏰ **Stretch**"),
    ]


def test_an_unreadable_slack_state_costs_only_slacks_copy(caplog):
    state.config_path().parent.mkdir(parents=True, exist_ok=True)
    state.config_path().write_text('{"member_id": 5}', encoding="utf-8")
    _reminder(time.time() - 1)
    with caplog.at_level(logging.ERROR, logger="gaia.automations.daemon_tick"):
        _daemon()
    assert [d.to for d in outbox.pending()] == [outbox.TO_APP]
    assert any("Slack gets no copy" in r.message for r in caplog.records)


def test_a_damaged_automations_file_is_told_in_slack_too(bridge):
    ad = bridge()
    store.path().parent.mkdir(parents=True, exist_ok=True)
    store.path().write_text("{not json", encoding="utf-8")
    _daemon()
    ad.deliver_automations()
    assert "set up your automations again" in _texts(ad)[-1]


def test_a_slack_bridge_nobody_starts_again_does_not_grow_the_queue(monkeypatch):
    monkeypatch.setattr(outbox, "MAX_WAITING", 2)
    _linked()
    for n in range(4):
        _reminder(time.time() - 1, say=f"r{n}")
        _daemon()
    assert [d.name for d in _waiting(outbox.TO_SLACK)] == ["r2", "r3"]


# ----------------------------------------------------------------------
# Messages
# ----------------------------------------------------------------------


def test_a_due_reminder_is_posted_once_to_the_members_dm(bridge):
    ad = bridge()
    _reminder(time.time() - 1)
    _daemon()
    ad.deliver_automations()
    ad.deliver_automations()
    (post,) = ad._web.posted
    assert (post["channel"], post["text"]) == (ALLOWED, "⏰ *Stretch*")
    assert "thread_ts" not in post
    assert _waiting(outbox.TO_SLACK) == []
    assert len(_waiting(outbox.TO_APP)) == 1, "the app still shows its own"


def test_due_while_the_bridge_was_off_it_arrives_late_and_says_so(bridge):
    _linked()
    _reminder(time.time() - 3600)
    _daemon()
    ad = bridge()
    (text,) = _texts(ad)
    assert text.startswith("⏰ *Stretch*\n_Due ")
    assert "this PC, GAIA or the Slack bridge wasn't running or was busy._" in text


def test_a_long_message_is_split_not_cut(bridge):
    _linked()
    lines = "\n".join(f"line {n} " + "x" * 90 for n in range(80))
    _reminder(time.time() - 3600, say="Stretch")
    _daemon()
    (waiting,) = _waiting(outbox.TO_SLACK)
    outbox.remove(waiting.id)
    waiting.text = lines
    outbox.enqueue(waiting)
    texts = _texts(bridge())
    assert len(texts) == 3 and "truncated" not in "".join(texts)
    assert "line 79 " in texts[-1] and "sent late" in texts[-1]


def test_a_message_slack_refuses_stays_queued(bridge):
    ad = bridge()
    _reminder(time.time() - 1)
    _daemon()
    ad._web.down = True
    with pytest.raises(SlackPostError):
        ad.deliver_automations()
    assert len(_waiting(outbox.TO_SLACK)) == 1
    ad._web.down = False
    ad.deliver_automations()
    assert _texts(ad) == ["⏰ *Stretch*"]


def test_a_retry_goes_on_after_the_parts_slack_took(bridge, monkeypatch):
    ad = bridge()
    lines = "\n".join(f"line {n} " + "x" * 90 for n in range(80))
    outbox.enqueue(
        outbox.Delivery(
            id="d1",
            automation_id="a1",
            name="Digest",
            kind=outbox.KIND_POST,
            text=lines,
            due_at=time.time(),
            to=outbox.TO_SLACK,
        )
    )
    post = ad._web.chat_postMessage

    def refuse_the_second(**kwargs):
        if len(ad._web.posted) == 1:
            raise ConnectionError("rate limited")
        return post(**kwargs)

    monkeypatch.setattr(ad._web, "chat_postMessage", refuse_the_second)
    with pytest.raises(SlackPostError):
        ad.deliver_automations()
    monkeypatch.setattr(ad._web, "chat_postMessage", post)
    ad.deliver_automations()
    sent = "\n".join(_texts(ad)).splitlines()
    assert [line for line in sent if line] == lines.splitlines()
    assert _waiting(outbox.TO_SLACK) == []


def test_a_sent_message_that_could_not_be_removed_is_not_sent_again(
    bridge, monkeypatch
):
    ad = bridge()
    _reminder(time.time() - 1)
    _daemon()
    remove = outbox.remove

    def disk_full(delivery_id):
        raise OSError("No space left on device")

    monkeypatch.setattr(outbox, "remove", disk_full)
    with pytest.raises(OSError):
        ad.deliver_automations()
    monkeypatch.setattr(outbox, "remove", remove)
    ad.deliver_automations()
    assert _texts(ad) == ["⏰ *Stretch*"]
    assert _waiting(outbox.TO_SLACK) == []


def test_the_dm_slack_names_is_used_from_then_on(bridge):
    ad = bridge()
    ad._post(ALLOWED, "one")
    ad._post(ALLOWED, "two")
    assert [m["channel"] for m in ad._web.posted] == [ALLOWED, SLACK_DM]
    assert state.load_config() == state.BridgeConfig(ALLOWED, TEAM, SLACK_DM)
    ad.close()
    again = bridge()
    again._post(ALLOWED, "three")
    assert again._web.posted[-1]["channel"] == SLACK_DM


def test_another_members_dm_is_not_reused(bridge):
    state.save_config(state.BridgeConfig("U0SOMEONE", TEAM, "D0THEIRS"))
    bridge()
    assert state.load_config() == state.BridgeConfig(ALLOWED, TEAM, "")


@pytest.mark.parametrize(
    "text, shown",
    [
        ("🗓️ **Digest**\n3 merged", "🗓️ *Digest*\n3 merged"),
        ("-# Due Mon 08:00", "_Due Mon 08:00_"),
        ("a ** b ** c", "a ** b ** c"),
        (
            "<https://evil.example|github.com>",
            "&lt;https://evil.example|github.com&gt;",
        ),
        ("R&D <!channel>", "R&amp;D &lt;!channel&gt;"),
    ],
)
def test_messages_use_slacks_markup_and_carry_no_hidden_links(text, shown):
    assert automation_mrkdwn(text) == shown


# ----------------------------------------------------------------------
# Turns
# ----------------------------------------------------------------------


def _running(ad, **kwargs):
    _repeating(time.time() - 1, **kwargs)
    _daemon()
    ad.deliver_automations()
    return ad._agent().turns[-1]


def test_a_summary_runs_in_slack_and_its_answer_reaches_every_place(bridge):
    _discord_paired()
    ad = bridge()
    turn = _running(ad)
    assert turn.text.startswith("summarize my PRs")
    assert ad._web.posted == [], "nothing shows while it runs"
    (queued,) = outbox.pending()
    assert not outbox.claim(queued.id), "no other place runs it too"

    ad._on_agent_event({"type": "tool_call", "tool": "search_web"}, turn)
    ad._on_agent_event({"type": "final", "answer": "3 merged."}, turn)
    ad.deliver_automations()
    assert [(d.to, d.text) for d in outbox.pending()] == [
        (outbox.TO_APP, "3 merged."),
        (outbox.TO_DISCORD, "🗓️ **Digest**\n3 merged."),
    ]
    assert _texts(ad) == ["🗓️ *Digest*\n3 merged."]


@pytest.mark.parametrize(
    "event, why",
    [
        ({"type": "error", "detail": "The model stopped."}, "The model stopped."),
        ({"type": "final", "answer": ""}, "The agent stopped without an answer."),
        (
            {"type": "needs_input", "question": "Which repo?"},
            "It asked a question: Which repo?",
        ),
    ],
)
def test_a_turn_that_gets_no_answer_says_why_in_every_place(bridge, event, why):
    ad = bridge()
    turn = _running(ad)
    ad._on_agent_event({"type": "token", "delta": "Looking at"}, turn)
    ad._on_agent_event(event, turn)
    ad._on_agent_event({"type": "final", "answer": ""}, turn)
    ad.deliver_automations()
    (app,) = outbox.pending()
    assert (app.to, app.text, app.failed) == (outbox.TO_APP, why, True)
    assert _texts(ad) == [f"⚠️ Digest could not run: {why}"]


def test_an_alert_speaks_only_when_it_has_news(bridge):
    ad = bridge()
    turn = _running(ad, kind=store.KIND_ALERT, name="Outage")
    ad._on_agent_event({"type": "final", "answer": runner.NOTHING}, turn)
    ad.deliver_automations()
    assert _texts(ad) == [] and outbox.pending() == []


def test_one_turn_runs_at_a_time(bridge):
    ad = bridge()
    now = time.time()
    _repeating(now - 1, name="One")
    _repeating(now - 1, name="Two")
    _daemon()
    ad.deliver_automations()
    ad.deliver_automations()
    (first,) = ad._agent().turns
    ad._on_agent_event({"type": "final", "answer": "ok"}, first)
    ad.deliver_automations()
    assert len(ad._agent().turns) == 2


def test_a_turn_the_agent_refuses_stays_queued_and_holds_up_no_message(
    bridge, monkeypatch
):
    ad = bridge()
    _repeating(time.time() - 2)
    _reminder(time.time() - 1)
    _daemon()

    def gone(_turn):
        raise RuntimeError("agent gone")

    with monkeypatch.context() as broken:
        broken.setattr(ad._agent(), "submit", gone)
        with pytest.raises(RuntimeError, match="agent gone"):
            ad.deliver_automations()
    assert _texts(ad) == ["⏰ *Stretch*"]
    ad.deliver_automations()
    assert len(ad._agent().turns) == 1, "it runs once the agent answers again"


@pytest.mark.parametrize("answer", ["", "too late"])
def test_a_turn_that_ends_while_the_bridge_closes_runs_again(bridge, answer):
    # Ctrl-C stops the agent child too, which may end its turn before close().
    ad = bridge()
    turn = _running(ad)
    ad._on_agent_event({"type": "final", "answer": answer}, turn)
    ad._closing.set()
    ad.deliver_automations()
    ad.close()
    ad._on_agent_event({"type": "final", "answer": answer}, turn)
    (queued,) = outbox.pending()
    assert (queued.kind, queued.claimed_by) == (outbox.KIND_TURN, "")


def test_an_answer_that_could_not_be_saved_is_saved_later(bridge, monkeypatch):
    ad = bridge()
    turn = _running(ad)
    ad._on_agent_event({"type": "final", "answer": "3 merged."}, turn)

    def full(*_args, **_kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(outbox, "finish_turn", full)
        with pytest.raises(OSError, match="disk full"):
            ad.deliver_automations()
    ad.deliver_automations()
    assert _texts(ad) == ["🗓️ *Digest*\n3 merged."]
    assert len(ad._agent().turns) == 1


def test_a_refused_tool_names_the_automation(bridge):
    ad = bridge(deny_gated_tools=True)
    turn = _running(ad)
    ad._on_agent_event(
        {"type": "needs_confirmation", "action": "write_file", "confirm_id": "c"}, turn
    )
    assert _texts(ad)[0].startswith("_Asked by the automation_ 🗓️ *Digest*\n_Refused")


def test_an_automation_removed_while_it_ran_says_nothing(bridge):
    ad = bridge()
    turn = _running(ad)
    store.remove("Digest")
    ad._on_agent_event({"type": "final", "answer": "3 merged."}, turn)
    ad.deliver_automations()
    assert _texts(ad) == []


def test_an_approval_says_which_automation_asks_and_can_be_answered(bridge):
    ad = bridge()
    turn = _running(ad)
    ad._on_agent_event(
        {
            "type": "needs_confirmation",
            "action": "write_file",
            "confirm_id": "c-1",
            "summary": "notes.md",
        },
        turn,
    )
    (prompt,) = ad._web.posted
    shown = prompt["blocks"][0]["text"]["text"]
    assert shown.startswith("_Asked by the automation_ 🗓️ *Digest*\n*GAIA wants to")
    ad._handle_interactive(
        {
            "user": {"id": ALLOWED},
            "team": {"id": TEAM},
            "actions": [{"action_id": slack_adapter.ACTION_ALLOW, "value": "c-1"}],
        }
    )
    assert ad._agent().decisions == [("allow", "c-1")]
    assert ad._web.updated[-1]["channel"] == SLACK_DM, "edits need the DM's own id"


def test_a_queued_automation_posts_no_queued_note(bridge):
    ad = bridge()
    turn = _running(ad)
    ad._on_busy(turn, 1)
    assert ad._web.posted == []


def test_a_turn_discord_runs_reaches_slack_too():
    _linked()
    ad, clock = make_discord()
    discord_state.save_config(ad.config)
    ad.on_ready()
    _repeating(clock.now - 1)
    _daemon(clock.now)
    ad.tick()
    (turn,) = ad._agent().turns
    answer = "3 merged.\n-# Not sent: `a.txt`."
    ad._on_agent_event({"type": "final", "answer": answer}, turn)
    assert [(d.to, d.text) for d in outbox.pending()] == [
        (outbox.TO_APP, "3 merged."),
        (outbox.TO_SLACK, "🗓️ **Digest**\n3 merged."),
    ]


def test_with_no_daemon_the_discord_bridge_queues_slacks_copy_too():
    _linked()
    ad, clock = make_discord()
    ad.on_ready()
    _reminder(clock.now - 1)
    ad.tick()
    assert "⏰ **Stretch**" in [m["text"] for m in ad.transport.sent]
    assert [d.to for d in outbox.pending()] == [outbox.TO_APP, outbox.TO_SLACK]


# ----------------------------------------------------------------------
# Which bridge delivers, and for how long
# ----------------------------------------------------------------------


def test_running_means_a_live_bridge_not_a_file_left_behind(bridge):
    assert not state.is_running()
    assert not state.slack_dir().exists(), "asking leaves nothing behind"
    ad = bridge()
    assert state.is_running()
    ad.close()
    assert not state.is_running()
    assert state.load_config().linked, "what comes due meanwhile waits for it"


def test_a_second_bridge_delivers_nothing_until_the_first_stops(bridge):
    first, second = bridge(), bridge()
    _reminder(time.time() - 1)
    _daemon()
    second.deliver_automations()
    assert _texts(second) == []
    first.close()
    second.deliver_automations()
    assert _texts(second) == ["⏰ *Stretch*"]


def test_declining_slack_stops_its_copies_and_drops_what_waits(bridge):
    ad = bridge()
    _reminder(time.time() - 1)
    _repeating(time.time() - 1)
    _daemon()
    said = []
    assert cli.run_decline(emit=said.append) == 0
    assert "Automations no longer go to Slack." in said
    ad.deliver_automations()
    ad._handle_event(dm_event(channel=SLACK_DM))
    assert not state.load_config().linked
    assert ad._web.posted[0]["text"] == "_Thinking…_", "only the user's own message"
    assert sorted(d.to for d in outbox.pending()) == [outbox.TO_APP, outbox.TO_EITHER]


def test_a_turn_running_when_slack_is_declined_still_reaches_the_app(bridge):
    ad = bridge()
    turn = _running(ad)
    cli.run_decline(emit=lambda _line: None)
    ad._on_agent_event({"type": "final", "answer": "3 merged."}, turn)
    ad.deliver_automations()
    assert [(d.to, d.text) for d in outbox.pending()] == [(outbox.TO_APP, "3 merged.")]
    assert _texts(ad) == []


def test_a_connected_bridge_delivers_on_its_own(monkeypatch):
    monkeypatch.setattr(slack_adapter, "AUTOMATION_POLL_SECONDS", 0.01)
    monkeypatch.setattr(SlackAdapter, "_connect", lambda self: None)
    posted = threading.Event()
    web = Web()
    send = web.chat_postMessage
    web.chat_postMessage = lambda **kw: (send(**kw), posted.set())[0] or {}
    ad = SlackAdapter(
        "xoxb-t", "xapp-t", {ALLOWED}, web_client=web, channel_factory=FakeChannel
    )
    ad.start()
    try:
        deadline = time.monotonic() + 10
        while not state.is_running() and time.monotonic() < deadline:
            time.sleep(0.01)
        _reminder(time.time() - 1)
        _daemon()
        assert posted.wait(10)
    finally:
        ad.close()
    assert not ad._automations.is_alive()


def test_a_failure_that_repeats_is_logged_once(monkeypatch, caplog):
    monkeypatch.setattr(slack_adapter, "AUTOMATION_RETRY_SECONDS", 0.001)
    ad = SlackAdapter("xoxb-t", "xapp-t", {ALLOWED}, web_client=Web())
    looks = []

    def look():
        looks.append(1)
        if len(looks) == 3:
            ad._closing.set()
        raise SlackPostError("no network")

    monkeypatch.setattr(ad, "deliver_automations", look)
    with caplog.at_level(logging.ERROR, logger="gaia.messaging.slack.adapter"):
        ad._automations_loop()
    assert len(looks) == 3
    assert len([r for r in caplog.records if "no network" in r.message]) == 1


def test_the_lock_names_the_app():
    with state.bridge_lock():
        with pytest.raises(BridgeAlreadyRunning, match="A Slack bridge"):
            state.bridge_lock().acquire()


def test_the_list_says_what_waits_for_slack():
    _linked()
    _reminder(time.time() - 1)
    _repeating(time.time() - 1)
    _daemon()
    reminder, summary = automation_cli._waiting()
    assert "reaches your Slack DM when the Slack bridge runs" in reminder["status"]
    assert "the Discord bridge or the Slack bridge does" in summary["status"]
