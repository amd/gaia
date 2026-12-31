# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Slack Socket Mode adapter — drive the flagship agent from a Slack DM.

Unlike the Telegram adapter, which reaches a bare ``AgentSDK`` with no tool loop,
this one drives the real flagship agent: it can read your files, search your
documents, and run commands. That is the feature, and it is why the guard rails
below are not optional extras.

**The gate that makes this safe is the one that already exists.** The base agent
puts every shell, file-write and code-execution tool behind
``TOOLS_REQUIRING_CONFIRMATION``, which pauses the turn and emits a
``needs_confirmation`` event. This adapter renders that pause as Block Kit
buttons and sends the click back over the bridge's control channel. So a remote
message can *ask* for a dangerous tool; it cannot *run* one unattended.

What remains reachable without a prompt is reading — files under the agent's
``allowed_paths`` (the user's home by default), indexed documents, and the web.
An allowlisted Slack user can therefore read your files. That is stated plainly
in the setup confirmation rather than buried, because it is the real boundary.

Three further rules, each load-bearing:

* **Socket Mode only.** An outbound WebSocket: no inbound port, no public URL,
  no request-signing secret to leak.
* **DM-only, allowlisted, one workspace.** The adapter refuses to start without
  an allowlist, ignores anything that is not a direct message, and drops traffic
  from a workspace other than the one it was set up for.
* **Bypass is unreachable.** The bridge exposes no way to send the agent's
  ``bypass`` control verb, so no Slack message or button can disarm the gate.

While it is connected it also delivers automations to that one member's DM, from
the queue in :mod:`gaia.automations.outbox`. The daemon or the GAIA app fills it.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

from gaia.automations import daemon_tick, outbox
from gaia.automations.files import StateFileError
from gaia.home import gaia_home
from gaia.logger import get_logger
from gaia.messaging.bridge import (
    DECISION_ALLOW,
    DECISION_ALWAYS,
    DECISION_DENY,
    PLAN_TOOL,
    AgentChannel,
    StreamThrottle,
    Turn,
    attachment_path,
    split_reply,
    stage_line,
    wrapped_tool_name,
    written_file_path,
)
from gaia.messaging.bridge_lock import BridgeAlreadyRunning, BridgeLock
from gaia.messaging.slack import state
from gaia.security import SENSITIVE_EXTENSIONS, SENSITIVE_FILE_NAMES, is_scratch_path

log = get_logger(__name__)

#: Audit trail for every authorization decision this adapter makes. Pinned at
#: WARNING so a refusal survives the default log level — a silent refusal is
#: indistinguishable from a broken bot.
audit = get_logger("gaia.messaging.slack.audit")

#: What an unauthorized sender is told. Deliberately says nothing about who IS
#: allowed: a stranger who found the bot learns only that they are not.
UNAUTHORIZED_REPLY = "Sorry — you're not authorized to use this GAIA agent."

#: Posted in the original thread when the final reply could not be edited.
#: It deliberately repeats neither the answer nor the Slack error: those may
#: contain private file contents, tool output or credentials from an error.
FINAL_DELIVERY_WARNING = (
    ":warning: GAIA could not finish its reply here. "
    "Please resend your message and try again."
)

#: Refusal text when no allowlist is configured. One string so the CLI and the
#: exception cannot drift.
NO_ALLOWLIST_ERROR = (
    "Slack adapter refused to start: no allowed-users configured.\n"
    "\n"
    "This bridge drives the full GAIA agent, which can read your files and "
    "ask to run commands. Everyone in the workspace can DM a bot, so an empty "
    "allowlist would offer that to all of them.\n"
    "Pass the Slack member ID permitted to use it (the bridge serves one user):\n"
    "\n"
    "  gaia slack start --allowed-users U024BE7LH\n"
    "\n"
    "Find your own ID in Slack: click your avatar -> Profile -> the ... menu "
    "-> Copy member ID.\n"
    "Docs: https://amd-gaia.ai/docs/guides/slack"
)

#: Largest file uploaded back to Slack. Slack's own ceiling is 1 GB, but a
#: multi-hundred-MB upload from a chat reply is far more likely to be a mistake
#: than an intent, and it would block the turn while it transferred.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

#: Largest inbound file accepted for ingestion, for the same reason.
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024

#: Slack hard-caps a message at 4000 characters; past that ``chat.update``
#: rejects the edit outright and the reply would vanish at the finish line.
SLACK_MESSAGE_LIMIT = 3900

#: Seconds between streamed edits. ``chat.update`` is rate-limited at roughly
#: one call per second per channel.
EDIT_INTERVAL = 1.0

#: Block action ids for the three answers to a confirmation.
ACTION_ALLOW = "gaia_allow"
ACTION_ALWAYS = "gaia_always"
ACTION_DENY = "gaia_deny"

_ACTION_DECISIONS = {
    ACTION_ALLOW: DECISION_ALLOW,
    ACTION_ALWAYS: DECISION_ALWAYS,
    ACTION_DENY: DECISION_DENY,
}


#: Refusal text for more than one allowed member. The bridge drives ONE agent
#: process with one conversation history and one set of "always" grants, so a
#: second member would read the first's history and inherit their approvals.
MULTI_USER_ERROR = (
    "Slack adapter refused to start: more than one allowed user.\n"
    "\n"
    "This bridge drives a single agent with a single conversation, so every "
    "allowed member would share one history — anyone could ask what the "
    "others asked or read — and one set of 'Always allow' approvals.\n"
    "Pass exactly one Slack member ID:\n"
    "\n"
    "  gaia slack start --allowed-users U024BE7LH\n"
    "\n"
    "Docs: https://amd-gaia.ai/docs/guides/slack"
)

#: Seconds an approval prompt waits before it is denied. The agent itself waits
#: forever, and it is the bridge's only agent, so an unanswered prompt would
#: otherwise block every later message.
CONFIRM_TIMEOUT_SECONDS = 600

#: Seconds between looks at the automations queue, and after a look that failed.
AUTOMATION_POLL_SECONDS = 5.0
AUTOMATION_RETRY_SECONDS = 60.0

#: How long a turn that ended with no answer waits to see whether the bridge is
#: closing: Ctrl-C reaches the agent child too, and may stop it first.
CLOSING_GRACE_SECONDS = 0.5

_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

#: Domains a shared file may be fetched from. The bot token rides along as a
#: bearer header, so a URL anywhere else would hand it to that host.
_SLACK_FILE_DOMAINS = ("slack.com", "slack-edge.com")


def _is_slack_file_url(url: str) -> bool:
    """True for an https URL on a Slack-owned host.

    Compares ``hostname``, not ``netloc``, so userinfo and a port are stripped
    before matching: ``files.slack.com@evil.com`` is judged as evil.com, and a
    Slack host with an explicit port is still recognised.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(
        host == d or host.endswith("." + d) for d in _SLACK_FILE_DOMAINS
    )


def inbox_dir() -> Path:
    """Where files shared over Slack are saved for the agent to read."""
    return gaia_home() / "slack" / "inbox"


#: Shown in Slack once the bridge has given up on its agent.
SLACK_RESTART_HINT = (
    "On the PC running GAIA, stop the Slack bridge and start it again. How: "
    "https://amd-gaia.ai/docs/guides/slack"
)


class SlackAllowlistError(ValueError):
    """The adapter was asked to run without an allowlist.

    Subclasses ``ValueError`` so the CLI can catch this specific failure rather
    than any ``ValueError`` raised while connecting.
    """


class SlackDependencyError(RuntimeError):
    """``slack_sdk`` is not installed."""


class SlackPostError(RuntimeError):
    """Slack did not accept a message GAIA tried to post."""


@dataclass
class _Confirmation:
    """Track a prompt from the start of posting until a single decision."""

    channel: str
    label: str
    timer: threading.Timer
    ts: str = ""
    early_click: Optional[tuple[str, str]] = None


@dataclass
class ReplyTarget:
    """Where one turn's output goes, and the live state of that reply."""

    channel: str
    #: Timestamp of the user's message — replies thread under it, so a busy
    #: channel does not interleave two conversations.
    thread_ts: str
    #: Timestamp of the placeholder being edited as tokens arrive.
    reply_ts: str = ""
    throttle: Optional[StreamThrottle] = None
    #: Tool names seen this turn, rendered as a trail under the reply.
    tools: List[str] = field(default_factory=list)
    #: Files already uploaded this turn, so a re-reported path is not sent twice.
    uploaded: Set[str] = field(default_factory=set)
    #: Path the most recent write tool was asked to write, uploaded when its
    #: result arrives.
    pending_upload: str = ""
    last_tool: str = ""
    wrapped_tool: str = ""
    #: The queued automation this turn runs; no thread and no placeholder then.
    automation: Optional[outbox.Delivery] = None


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def automation_mrkdwn(text: str) -> str:
    """An automation's message in Slack's own markup.

    Escaped first: it can quote pages and checks that strangers write, and an
    unescaped ``<url|label>`` or ``<!channel>`` would render as a link or a ping.
    """
    lines = []
    for line in _escape(text).splitlines():
        line = re.sub(r"\*\*(\S(?:.*?\S)?)\*\*", r"*\1*", line)
        lines.append(re.sub(r"^\s*-# (.+)$", r"_\1_", line))
    return "\n".join(lines)


def _truncate(text: str) -> str:
    """Clip a reply to Slack's message ceiling, saying so."""
    if len(text) <= SLACK_MESSAGE_LIMIT:
        return text
    return text[:SLACK_MESSAGE_LIMIT] + "\n\n_…truncated — ask for the rest._"


def confirmation_blocks(
    action: str, summary: str, always_scope: str = "", asked_by: str = ""
) -> List[dict]:
    """Render a pending tool approval as Block Kit.

    ``always_scope`` decides whether "Always allow" appears at all. The agent
    supplies it only when the call has a scope narrow enough to grant standing
    permission to; offering the button without one would grant far more than the
    user believes they are granting. ``asked_by`` names the automation that asks,
    when no message of the user's led here.
    """
    elements = [
        {
            "type": "button",
            "action_id": ACTION_ALLOW,
            "text": {"type": "plain_text", "text": "Allow"},
            "style": "primary",
        }
    ]
    if always_scope:
        elements.append(
            {
                "type": "button",
                "action_id": ACTION_ALWAYS,
                "text": {"type": "plain_text", "text": f"Always allow {always_scope}"},
            }
        )
    elements.append(
        {
            "type": "button",
            "action_id": ACTION_DENY,
            "text": {"type": "plain_text", "text": "Deny"},
            "style": "danger",
        }
    )
    body = f"{asked_by}*GAIA wants to {action}*"
    if summary:
        body += f"\n```{summary}```"
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": body}},
        {"type": "actions", "elements": elements},
    ]


class SlackAdapter:
    """Bridge a Slack workspace to one local flagship agent."""

    def __init__(
        self,
        bot_token: str,
        app_token: str,
        allowed_users: Optional[Set[str]] = None,
        *,
        team_id: Optional[str] = None,
        agent_argv: Optional[Sequence[str]] = None,
        upload_roots: Optional[Sequence[str]] = None,
        deny_gated_tools: bool = False,
        channel_factory: Optional[Callable[..., AgentChannel]] = None,
        web_client: Any = None,
        confirm_timeout: float = CONFIRM_TIMEOUT_SECONDS,
        restart_hint: str = SLACK_RESTART_HINT,
    ) -> None:
        # Refused here rather than in start(): an adapter that should serve
        # nobody must never exist, so no later caller can reach a permissive one.
        if not allowed_users:
            raise SlackAllowlistError(NO_ALLOWLIST_ERROR)
        # A bare string would iterate into single characters and deny everyone,
        # which reads as "the bot is broken" rather than "wrong type".
        if isinstance(allowed_users, (str, bytes)):
            raise TypeError(
                "allowed_users must be a collection of Slack member IDs, got "
                f"{type(allowed_users).__name__}. Pass {{'U024BE7LH'}}, not "
                "'U024BE7LH'."
            )
        if len(allowed_users) > 1:
            raise SlackAllowlistError(MULTI_USER_ERROR)
        self.bot_token = bot_token
        self.app_token = app_token
        self.allowed_users = set(allowed_users)
        self.team_id = team_id
        self.deny_gated_tools = deny_gated_tools
        self.confirm_timeout = confirm_timeout
        self.restart_hint = restart_hint
        # Default to the same scope the agent itself reads from, so a file the
        # user asked the agent to write can be handed back without extra setup.
        self.upload_roots = [
            Path(p).expanduser().resolve() for p in (upload_roots or [str(Path.home())])
        ]
        self._web = web_client
        self._socket: Any = None
        self._agent_argv = list(agent_argv) if agent_argv else None
        self._channel_factory = channel_factory or AgentChannel
        self._channel: Optional[AgentChannel] = None
        self._targets: Dict[str, ReplyTarget] = {}
        self._lock = threading.RLock()
        self._confirmations: Dict[str, _Confirmation] = {}
        self._member_id = next(iter(self.allowed_users))
        #: The bot's DM with the member. Slack posts to a member id, but edits
        #: and uploads need the DM's own id.
        self._dm_channel_id = ""
        #: Held while this bridge is the one that delivers automations.
        self._delivery_lock: Optional[BridgeLock] = None
        #: The automation turn that is running; one at a time.
        self._automation_turn = ""
        #: What it ended with, until that is queued: (turn, text, failed).
        self._automation_result: Optional[tuple[outbox.Delivery, str, bool]] = None
        #: By delivery id: what is left of a message Slack has accepted a part of.
        self._unsent_parts: Dict[str, List[str]] = {}
        self._automation_problem = ""
        self._closing = threading.Event()
        self._wake = threading.Event()
        self._automations: Optional[threading.Thread] = None
        audit.info(
            "Slack adapter configured for %d allowed member id(s)%s",
            len(self.allowed_users),
            f", workspace {team_id}" if team_id else "",
        )

    # ------------------------------------------------------------------
    # Authorization
    # ------------------------------------------------------------------

    def _allowed(self, user_id: Optional[str]) -> bool:
        """Membership only — an empty allowlist admits nobody.

        Defence in depth: ``__init__`` already refuses an empty allowlist, so
        this only matters if one is emptied after construction.
        """
        return bool(user_id) and user_id in self.allowed_users

    def _same_workspace(self, team_id: Optional[str]) -> bool:
        """True when the traffic came from the workspace this was set up for.

        Unpinned (``team_id=None``) accepts any, which is only the case before a
        first successful ``auth.test``. Once pinned, a token that has been
        installed elsewhere is refused rather than served.
        """
        if not self.team_id:
            return True
        return team_id == self.team_id

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _build_web_client(self) -> Any:
        if self._web is not None:
            return self._web
        try:
            from slack_sdk import WebClient
        except ImportError as e:
            raise SlackDependencyError(
                "slack-sdk is required for Slack support. Install it with: "
                'pip install "amd-gaia[slack]" '
                "(see https://amd-gaia.ai/docs/guides/slack)"
            ) from e
        self._web = WebClient(token=self.bot_token)
        return self._web

    def verify(self) -> Dict[str, Any]:
        """Prove the bot token works and learn which workspace it belongs to.

        Called before the socket opens so a bad token fails with Slack's own
        reason rather than as an opaque WebSocket handshake failure.
        """
        web = self._build_web_client()
        response = web.auth_test()
        data = response.data if hasattr(response, "data") else response
        if not data.get("ok", False):
            raise RuntimeError(
                f"Slack rejected the bot token: {data.get('error', 'unknown error')}. "
                f"Re-copy the 'xoxb-' token from OAuth & Permissions, or re-run "
                f"`gaia slack setup`."
            )
        if not self.team_id:
            self.team_id = data.get("team_id")
        return dict(data)

    def start(self, *, connect: bool = True) -> None:
        """Verify the token, start the agent child, and open the socket."""
        self.verify()
        self._channel = self._channel_factory(
            on_event=self._on_agent_event,
            argv=self._agent_argv,
            inbox=inbox_dir(),
            on_busy=self._on_busy,
            restart_hint=self.restart_hint,
        )
        self._channel.start()
        if connect:
            self._connect()
            self._automations = threading.Thread(
                target=self._automations_loop,
                name="gaia-slack-automations",
                daemon=True,
            )
            self._automations.start()

    def _connect(self) -> None:
        try:
            from slack_sdk.socket_mode import SocketModeClient
        except ImportError as e:
            raise SlackDependencyError(
                "slack-sdk is required for Slack support. Install it with: "
                'pip install "amd-gaia[slack]" '
                "(see https://amd-gaia.ai/docs/guides/slack)"
            ) from e
        self._socket = SocketModeClient(
            app_token=self.app_token, web_client=self._build_web_client()
        )
        self._socket.socket_mode_request_listeners.append(self.handle_request)
        self._socket.connect()
        log.info("Slack Socket Mode connected for workspace %s", self.team_id)

    def _agent(self) -> AgentChannel:
        """The agent channel, or an actionable error if start() never ran.

        Not an ``assert``: ``python -O`` strips those, and this would then
        surface as ``NoneType has no attribute submit`` from inside a Slack
        event handler, naming neither the cause nor the fix.
        """
        if self._channel is None:
            raise RuntimeError(
                "The Slack adapter has no agent channel — start() was never "
                "called, or it failed. Restart with `gaia slack start "
                "--allowed-users <id>`."
            )
        return self._channel

    def close(self) -> None:
        """Disconnect and stop the agent child."""
        self._closing.set()
        self._wake.set()
        if self._automations is not None:
            self._automations.join(timeout=5)
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception as e:  # noqa: BLE001 - shutdown must not raise
                log.debug("Slack socket already closed: %s", e)
        with self._lock:
            pending = list(self._confirmations.values())
            self._confirmations.clear()
        for prompt in pending:
            prompt.timer.cancel()
        if self._channel is not None:
            self._channel.close()
        self._stop_delivering()

    # ------------------------------------------------------------------
    # Automations
    # ------------------------------------------------------------------

    def _automations_loop(self) -> None:
        while not self._closing.is_set():
            self._wake.clear()
            try:
                self.deliver_automations()
                self._automation_problem = ""
                pause = AUTOMATION_POLL_SECONDS
            except Exception as e:  # noqa: BLE001 - the next look must still come
                # Said once, not every look; what waits stays queued.
                if str(e) != self._automation_problem:
                    log.error("Automations could not be delivered to Slack: %s", e)
                self._automation_problem = str(e)
                pause = AUTOMATION_RETRY_SECONDS
            if not self._closing.is_set():
                self._wake.wait(pause)

    def _start_delivering(self) -> bool:
        """Become the bridge that delivers; False while another one is.

        Two that both deliver would post everything twice.
        """
        if self._delivery_lock is not None:
            return True
        lock = state.bridge_lock()
        try:
            lock.acquire()
        except BridgeAlreadyRunning:
            return False
        try:
            self._link()
        except Exception:
            lock.release()
            raise
        self._delivery_lock = lock
        return True

    def _link(self) -> None:
        """Record who automations go to, so they are queued for Slack from now on."""
        try:
            known = state.load_config()
        except StateFileError as e:
            log.warning("Rewriting the Slack bridge's settings: %s", e)
            known = state.BridgeConfig()
        same = (known.member_id, known.team_id) == (self._member_id, self.team_id)
        if same and not self._dm_channel_id:
            self._dm_channel_id = known.dm_channel_id
        state.save_config(
            state.BridgeConfig(self._member_id, self.team_id or "", self._dm_channel_id)
        )

    def _learn_dm(self, channel: Optional[str]) -> None:
        if not channel or not channel.startswith("D") or channel == self._dm_channel_id:
            return
        self._dm_channel_id = channel
        if self._delivery_lock is None or not daemon_tick.slack_linked():
            return  # Saved when this bridge starts delivering, if it ever does.
        try:
            self._link()
        except (StateFileError, OSError) as e:
            log.warning("Could not save the Slack DM's id: %s", e)

    def _stop_delivering(self) -> None:
        with self._lock:
            unfinished, self._automation_turn = self._automation_turn, ""
            self._automation_result = None
        try:
            if unfinished:
                outbox.unclaim(unfinished)  # It runs again, here or in the app.
        except (StateFileError, OSError) as e:
            log.error("Could not give back a running automation: %s", e)
        if self._delivery_lock is not None:
            self._delivery_lock.release()
            self._delivery_lock = None

    def deliver_automations(self) -> None:
        """Queue a finished turn's answer, post what waits, start the next turn.

        Raises:
            RuntimeError: Something could not be sent or started; it stays queued.
        """
        if not self._start_delivering():
            return
        self._save_result()
        if not daemon_tick.slack_linked():
            return  # Declined while this bridge runs.
        problem: Optional[RuntimeError] = None
        for delivery in outbox.pending(outbox.TO_SLACK):
            if self._closing.is_set():
                return
            try:
                if delivery.kind == outbox.KIND_TURN:
                    self._start_automation(delivery)
                else:
                    self._post_automation(delivery)
            except RuntimeError as e:
                problem = e  # The rest may still get through.
        if problem is not None:
            raise problem

    def _post_automation(self, delivery: outbox.Delivery) -> None:
        parts = self._unsent_parts.get(delivery.id)
        if parts is None:
            note = outbox.late_note(
                delivery, time.time(), "this PC, GAIA or the Slack bridge"
            )
            text = f"{delivery.text}\n{note}" if note else delivery.text
            # Split, not cut: another place may have run it, so the agent here
            # could not be asked for the rest.
            parts = split_reply(automation_mrkdwn(text), SLACK_MESSAGE_LIMIT)
        while parts:
            self._post(self._member_id, parts[0])
            parts = parts[1:]
            # A retry goes on from here instead of posting the first part again.
            self._unsent_parts[delivery.id] = parts
        outbox.remove(delivery.id)
        self._unsent_parts.pop(delivery.id, None)

    def _start_automation(self, delivery: outbox.Delivery) -> None:
        """Run one queued turn. It stays queued, claimed, until it is answered."""
        with self._lock:
            if self._automation_turn or not outbox.claim(delivery.id):
                return
            self._automation_turn = delivery.id
        try:
            # Read back: claiming recorded when it started.
            turn = next((d for d in outbox.pending() if d.id == delivery.id), None)
            if turn is None:  # Its automation was removed or paused just now.
                self._automation_turn = ""
                return
            target = ReplyTarget(self._member_id, thread_ts="", automation=turn)
            self._agent().submit(
                Turn(text=turn.text, context=target, sender=self._member_id)
            )
        except Exception:
            self._automation_turn = ""
            outbox.unclaim(delivery.id)
            raise

    def _finish_automation(
        self, turn: outbox.Delivery, text: str, *, failed: bool
    ) -> None:
        """Hand what the turn ended with to the automations loop."""
        with self._lock:
            if self._automation_turn != turn.id or self._automation_result:
                return  # Given back while closing, or already ended.
            self._automation_result = (turn, text, failed)
        self._wake.set()

    def _save_result(self) -> None:
        """Queue a finished turn's answer for every place, this DM included.

        Until that is saved the turn stays claimed, so a failed write is tried
        again on the next look, and closing gives the turn back to run again.
        """
        result = self._automation_result
        if result is None:
            return
        turn, text, failed = result
        if self._closing.wait(CLOSING_GRACE_SECONDS if failed else 0):
            return
        bridges = daemon_tick.connected_bridges()
        outbox.answer_turn(turn, text, bridges=bridges, failed=failed)
        with self._lock:
            self._automation_turn, self._automation_result = "", None

    @staticmethod
    def _asked_by(target: ReplyTarget) -> str:
        """Which automation asks, when no message of the user's led here."""
        if target.automation is None:
            return ""
        heading = automation_mrkdwn(target.automation.heading)
        return f"_Asked by the automation_ {heading}\n"

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    def handle_request(self, client: Any, req: Any) -> None:
        """Dispatch one Socket Mode request.

        Every request is acknowledged first: Slack retries anything unacked
        within three seconds, and a turn takes far longer than that, so a late
        ack turns one question into three.
        """
        self._ack(client, req)
        try:
            if req.type == "events_api":
                self._handle_event(req.payload or {})
            elif req.type == "interactive":
                self._handle_interactive(req.payload or {})
        except Exception:
            # A raised handler kills the socket's listener thread and the bot
            # goes quiet with no indication why.
            log.exception("Slack request handler failed for type %r", req.type)

    @staticmethod
    def _ack(client: Any, req: Any) -> None:
        try:
            from slack_sdk.socket_mode.response import SocketModeResponse

            client.send_socket_mode_response(
                SocketModeResponse(envelope_id=req.envelope_id)
            )
        except ImportError:
            log.debug("slack_sdk missing while acking — test context")
        except Exception as e:  # noqa: BLE001 - a failed ack must not drop the event
            log.warning("Could not acknowledge Slack request: %s", e)

    def _handle_event(self, payload: Dict[str, Any]) -> None:
        event = payload.get("event") or {}
        if event.get("type") != "message":
            return
        # A bot's own replies come back as events; answering them is an infinite
        # loop with a local LLM at the bottom of it.
        if event.get("bot_id") or event.get("subtype") in {
            "bot_message",
            "message_changed",
            "message_deleted",
        }:
            return
        # DM-only. Anyone in a channel can address a bot in it, so channels are
        # a separate security decision, not a configuration one.
        if event.get("channel_type") != "im":
            audit.warning(
                "Ignored a Slack message in channel_type=%r — this bridge "
                "answers direct messages only",
                event.get("channel_type"),
            )
            return

        team = payload.get("team_id") or event.get("team")
        if not self._same_workspace(team):
            audit.warning(
                "Refused a Slack message from workspace %r — this bridge is "
                "bound to %r",
                team,
                self.team_id,
            )
            return

        user = event.get("user")
        channel = event.get("channel")
        ts = event.get("ts", "")
        if not self._allowed(user):
            audit.warning(
                "Refused a Slack message from unauthorized member %s — this "
                "bridge serves one member. If that is you, restart it with "
                "--allowed-users %s",
                user,
                user,
            )
            self._post(channel, UNAUTHORIZED_REPLY, thread_ts=ts)
            return

        audit.info("Authorized Slack member %s in %s", user, channel)
        self._learn_dm(channel)
        text = (event.get("text") or "").strip()
        note = self._ingest_files(event.get("files") or [])
        question = f"{text} {note}".strip()
        if not question:
            self._post(
                channel,
                "I got an empty message — send me a question.",
                thread_ts=ts,
            )
            return

        target = ReplyTarget(channel=channel, thread_ts=ts)
        try:
            target.reply_ts = self._post(channel, "_Thinking…_", thread_ts=ts)
        except SlackPostError as e:
            # Its answer could not be shown either, so the turn is not started.
            self._post(
                channel,
                f":warning: GAIA could not start a reply, so it did not run "
                f"your message. Send it again. ({e})",
                thread_ts=ts,
            )
            raise
        target.throttle = StreamThrottle(
            flush=lambda body: self._update(target, body),
            interval=EDIT_INTERVAL,
        )
        self._agent().submit(Turn(text=question, context=target, sender=user or ""))

    def _ingest_files(self, files: Sequence[Dict[str, Any]]) -> str:
        """Save shared files where the agent can read them, and say where.

        Indexing here would put the document in THIS process's RAG index, which
        the agent child never sees — so the agent would be told a file was
        indexed that it cannot find. The agent indexes or opens it itself.
        """
        notes: List[str] = []
        for meta in files:
            name = str(meta.get("name") or meta.get("id") or "file")
            size = meta.get("size") or 0
            if size and size > MAX_DOWNLOAD_BYTES:
                notes.append(f"[{name} skipped — larger than 100 MB]")
                continue
            url = meta.get("url_private_download") or meta.get("url_private")
            if not url:
                notes.append(f"[{name} skipped — Slack gave no download URL]")
                continue
            try:
                path = self._download(url, name, str(meta.get("id") or ""))
            except Exception as e:  # noqa: BLE001 - one bad file must not kill the turn
                log.warning("Could not download Slack file %s: %s", name, e)
                notes.append(f"[{name} could not be downloaded]")
                continue
            notes.append(
                f"[the user shared {name}, saved at {path} — open or index it "
                "before answering questions about it]"
            )
        return " ".join(notes)

    def _download(self, url: str, name: str, file_id: str = "") -> Path:
        """Fetch a private Slack file into the inbox using the bot token."""
        import requests

        if not _is_slack_file_url(url):
            raise ValueError(
                f"Slack gave a file URL outside Slack's own domains ({url!r}); "
                "refusing to send the bot token to it."
            )

        # Slack's filename is user-controlled: keep only a safe basename so a
        # name like "../../.ssh/config" cannot write outside the inbox.
        safe = _UNSAFE_NAME.sub("_", Path(name).name).lstrip(".") or "file"
        prefix = _UNSAFE_NAME.sub("_", file_id) or uuid.uuid4().hex[:8]
        folder = inbox_dir()
        folder.mkdir(parents=True, exist_ok=True)
        final = folder / f"{prefix}-{safe}"
        partial = folder / f".partial-{uuid.uuid4().hex}"

        response = requests.get(
            url,
            headers={"Authorization": f"Bearer {self.bot_token}"},
            timeout=60,
            stream=True,
            # A redirect is refused, not followed: following one is how a token
            # checked against one host ends up sent to another.
            allow_redirects=False,
        )
        if response.is_redirect or 300 <= response.status_code < 400:
            raise ValueError(
                f"Slack redirected the download of {name} instead of serving it; "
                "refusing to follow, since the bot token would go with it."
            )
        response.raise_for_status()
        written = 0
        try:
            with open(partial, "wb") as fh:
                for chunk in response.iter_content(chunk_size=65536):
                    written += len(chunk)
                    if written > MAX_DOWNLOAD_BYTES:
                        raise ValueError(
                            f"{name} exceeded the {MAX_DOWNLOAD_BYTES} byte download cap"
                        )
                    fh.write(chunk)
            partial.replace(final)
        finally:
            partial.unlink(missing_ok=True)
        return final

    def _handle_interactive(self, payload: Dict[str, Any]) -> None:
        """Answer a tool confirmation from a Block Kit button click."""
        user = (payload.get("user") or {}).get("id")
        team = (payload.get("team") or {}).get("id")
        if not self._same_workspace(team):
            audit.warning("Refused a Slack button click from workspace %r", team)
            return
        if not self._allowed(user):
            # The buttons are visible to anyone who can see the DM, and a shared
            # channel or a workspace admin viewing it must not be able to
            # approve a command on the owner's machine.
            audit.warning("Refused a tool approval from unauthorized member %s", user)
            return
        for action in payload.get("actions") or []:
            action_id = action.get("action_id")
            decision = _ACTION_DECISIONS.get(action_id)
            if decision is None:
                continue
            confirm_id = action.get("value") or ""
            with self._lock:
                prompt = self._confirmations.get(confirm_id)
                if prompt is None:
                    log.info(
                        "Ignored a click for confirmation %r: not pending", confirm_id
                    )
                    continue
                if not prompt.ts:
                    # Slack can deliver a click before chat.postMessage returns.
                    # Only the first authorized click counts, after a successful post.
                    if prompt.early_click is None:
                        prompt.early_click = (user, decision)
                    continue
                del self._confirmations[confirm_id]
            self._answer_confirmation(confirm_id, prompt, user, decision)

    def _answer_confirmation(
        self, confirm_id: str, prompt: _Confirmation, user: str, decision: str
    ) -> None:
        prompt.timer.cancel()
        audit.warning(
            "Slack member %s answered %r for confirmation %s",
            user,
            decision,
            confirm_id,
        )
        self._agent().decide(decision, confirm_id)
        verb = {
            DECISION_ALLOW: "Allowed",
            DECISION_ALWAYS: "Always allowed",
            DECISION_DENY: "Denied",
        }[decision]
        self._edit(
            prompt.channel,
            prompt.ts,
            f"*{verb}* — {prompt.label}  (by <@{user}>)",
            blocks=[],
        )

    def _expire_confirmation(self, confirm_id: str) -> None:
        """Deny a prompt nobody answered, so the agent can move on."""
        with self._lock:
            prompt = self._confirmations.pop(confirm_id, None)
        if prompt is None:
            return
        audit.warning(
            "Denied %r: no answer within %ss", prompt.label, int(self.confirm_timeout)
        )
        self._agent().decide(DECISION_DENY, confirm_id)
        self._edit(
            prompt.channel,
            prompt.ts,
            f"*Denied — no answer within {int(self.confirm_timeout // 60)} "
            f"minutes* — {prompt.label}",
            blocks=[],
        )

    def _on_busy(self, turn: Turn, ahead: int) -> None:
        """Tell the sender their message is queued behind a running turn."""
        target = turn.context
        if not isinstance(target, ReplyTarget) or target.automation is not None:
            return
        self._update(
            target,
            f"_Queued — finishing {ahead} earlier message"
            f"{'s' if ahead != 1 else ''} first…_",
        )

    # ------------------------------------------------------------------
    # Outbound — rendering agent events
    # ------------------------------------------------------------------

    def _on_agent_event(self, event: Dict[str, Any], turn: Turn) -> None:
        target = turn.context
        if not isinstance(target, ReplyTarget):
            log.warning("Dropped an agent event with no Slack reply target")
            return
        etype = event.get("type")
        if target.automation is not None and etype in ("token", "final", "error"):
            # Nothing shows while it runs: it may end in silence, and only a new
            # message, not an edit, notifies the phone.
            if etype == "token":
                return
            answer = str(event.get("answer") or "").strip()
            why = str(event.get("detail") or "The agent stopped without an answer.")
            self._finish_automation(target.automation, answer or why, failed=not answer)
        elif etype == "token":
            if target.throttle is not None:
                target.throttle.add(str(event.get("delta") or ""))
        elif etype == "status":
            # Only shown while nothing has streamed yet; once tokens arrive,
            # replacing the answer with a status line is a regression.
            if target.throttle is not None and not target.throttle.text:
                self._update(target, f"_{event.get('message') or 'Working…'}_")
        elif etype == "tool_call" and event.get("tool") == PLAN_TOOL:
            self._note_stage(target, event.get("args"))
        elif etype == "tool_call":
            tool = str(event.get("tool") or "a tool")
            self._remember_written_file(target, tool, event.get("args"))
            self._note_tool(target, target.wrapped_tool or tool)
        elif etype == "tool_result" and event.get("tool") == PLAN_TOOL:
            pass
        elif etype == "tool_result":
            self._maybe_upload(target, event)
        elif etype == "needs_confirmation":
            self._ask_confirmation(target, event)
        elif etype == "needs_input":
            self._refuse_question(target, event)
        elif etype == "reasoning":
            # Only sent to a client that asks for it; Slack posts the answer, not the thinking.
            pass
        elif etype == "final":
            self._finish(target, str(event.get("answer") or ""))
        elif etype == "error":
            self._finish(
                target,
                f":warning: {event.get('detail') or 'The agent failed.'}",
            )

    def _note_tool(self, target: ReplyTarget, tool: str) -> None:
        """Show what the agent is doing while it is doing it."""
        if tool not in target.tools:
            target.tools.append(tool)
        if target.throttle is not None and not target.throttle.text:
            self._update(target, f"_Using `{tool}`…_")

    def _note_stage(self, target: ReplyTarget, args: Any) -> None:
        """Show the stage being worked on; the stage list is not a tool the user used."""
        line = stage_line(args)
        if line and target.throttle is not None and not target.throttle.text:
            # Model-written, so a "<!channel>" in it must not ping anyone.
            self._update(target, f"_{_escape(line)}…_")

    def _ask_confirmation(self, target: ReplyTarget, event: Dict[str, Any]) -> None:
        """Post the approval buttons — or refuse outright when locked down."""
        action = str(event.get("action") or "run a tool")
        summary = str(event.get("summary") or "")
        confirm_id = str(event.get("confirm_id") or "")
        if self.deny_gated_tools:
            audit.warning(
                "Auto-denied %r: this bridge runs with --deny-gated-tools", action
            )
            self._agent().decide(DECISION_DENY, confirm_id or None)
            self._post(
                target.channel,
                f"{self._asked_by(target)}_Refused *{action}* — this Slack bridge is running read-only "
                f"(`--deny-gated-tools`)._",
                thread_ts=target.thread_ts,
            )
            return
        if not confirm_id:
            audit.warning("Denied %r: the approval request carried no id", action)
            self._agent().decide(DECISION_DENY, None)
            return
        blocks = confirmation_blocks(
            action,
            summary,
            str(event.get("always_scope") or ""),
            self._asked_by(target),
        )
        for block in blocks:
            if block.get("type") != "actions":
                continue
            for element in block.get("elements", []):
                # The decision has to name WHICH prompt it answers, or a late
                # click resolves whatever confirmation replaced the one it was
                # typed for.
                element["value"] = confirm_id
        timer = threading.Timer(
            self.confirm_timeout, self._expire_confirmation, args=(confirm_id,)
        )
        timer.daemon = True
        prompt = _Confirmation(target.channel, action, timer)
        with self._lock:
            if confirm_id in self._confirmations:
                log.warning("Ignoring duplicate pending confirmation %r", confirm_id)
                return
            self._confirmations[confirm_id] = prompt
        try:
            ts = self._post(
                target.channel,
                f"GAIA wants to {action}",
                thread_ts=target.thread_ts,
                blocks=blocks,
            )
        except SlackPostError as e:
            # Never authorize a tool if the prompt failed to post.
            with self._lock:
                if self._confirmations.get(confirm_id) is not prompt:
                    return  # Closed while posting.
                del self._confirmations[confirm_id]
            audit.warning(
                "Denied %r: the approval prompt failed to post: %s", action, e
            )
            self._agent().decide(DECISION_DENY, confirm_id)
            return
        with self._lock:
            if self._confirmations.get(confirm_id) is not prompt:
                return  # Closed while posting.
            prompt.ts = ts
            if prompt.early_click is None:
                timer.start()
                return
            del self._confirmations[confirm_id]
        self._answer_confirmation(confirm_id, prompt, *prompt.early_click)

    def _refuse_question(self, target: ReplyTarget, event: Dict[str, Any]) -> None:
        """Show a mid-run question and end the turn.

        The agent's stdio wire has no way to deliver an answer, so waiting would
        leave the turn parked for the question's whole timeout with nothing in
        Slack. Cancelling keeps the conversation, so a reply continues it.
        """
        question = str(event.get("question") or "GAIA needs more information.")
        if target.automation is not None:
            # Said as why it stopped, so every place hears it, not only this one.
            self._finish_automation(
                target.automation, f"It asked a question: {question}", failed=True
            )
            self._agent().cancel()
            return
        lines = [f"*GAIA asked:* {question}"]
        for option in event.get("options") or []:
            if isinstance(option, dict):
                lines.append(f"• {option.get('label') or option.get('value')}")
        if event.get("sensitive"):
            lines.append(
                "_It asked for something sensitive — answer on the computer "
                "running GAIA, not in Slack._"
            )
        else:
            lines.append("_Reply with your answer and GAIA will continue from there._")
        try:
            self._post(target.channel, "\n".join(lines), thread_ts=target.thread_ts)
        finally:
            self._agent().cancel()

    def _remember_written_file(self, target: ReplyTarget, tool: str, args: Any) -> None:
        """Note the path a file-writing tool was asked to write."""
        target.last_tool = tool
        target.wrapped_tool = wrapped_tool_name(tool, args)
        target.pending_upload = written_file_path(tool, args) or ""

    def _maybe_upload(self, target: ReplyTarget, event: Dict[str, Any]) -> None:
        """Send a successful write or approved media output once, within upload limits."""
        raw = attachment_path(
            target.last_tool,
            target.pending_upload,
            event,
            wrapped_tool=target.wrapped_tool,
        )
        target.pending_upload = target.last_tool = target.wrapped_tool = ""
        if not raw:
            return
        try:
            path = Path(raw).expanduser().resolve()
        except (OSError, ValueError, RuntimeError):
            return
        key = str(path)
        if key in target.uploaded or not path.is_file():
            return
        if not any(path == root or root in path.parents for root in self.upload_roots):
            audit.warning(
                "Refused to upload %s — outside the allowed upload roots %s",
                path,
                ", ".join(str(r) for r in self.upload_roots),
            )
            return
        if (
            is_scratch_path(path)
            or path.name.lower() in {n.lower() for n in SENSITIVE_FILE_NAMES}
            or path.suffix.lower() in SENSITIVE_EXTENSIONS
        ):
            audit.warning("Refused to upload sensitive or temporary file %s", path)
            return
        if path.stat().st_size > MAX_UPLOAD_BYTES:
            log.info("Skipped uploading %s — larger than the 25 MB cap", path)
            return
        target.uploaded.add(key)
        try:
            self._upload(target, path)
        except Exception as e:  # noqa: BLE001 - a failed upload must not kill the turn
            log.warning("Could not upload %s to Slack: %s", path, e)

    def _upload(self, target: ReplyTarget, path: Path) -> None:
        """Upload one file. ``files_upload_v2`` — ``files.upload`` is retired."""
        web = self._build_web_client()
        web.files_upload_v2(
            channel=self._dm_id(target.channel),
            thread_ts=target.thread_ts or None,
            file=str(path),
            filename=path.name,
            initial_comment=f"Here's `{path.name}`.",
        )
        log.info("Uploaded %s to Slack channel %s", path.name, target.channel)

    def _finish(self, target: ReplyTarget, answer: str) -> None:
        """Write the final answer, replacing whatever was streaming."""
        if target.throttle is not None and answer:
            # The final answer is authoritative — the streamed text can be a
            # partial render of the same content.
            delivered = self._update(target, answer)
        elif target.throttle is not None:
            delivered = target.throttle.finish()
        else:
            delivered = True
        if not delivered:
            log.warning(
                "Could not finish the Slack reply in channel %s, reply %s",
                target.channel,
                target.reply_ts,
            )
            self._post(
                target.channel,
                FINAL_DELIVERY_WARNING,
                thread_ts=target.thread_ts,
            )
        trail = ", ".join(f"`{t}`" for t in target.tools)
        if trail:
            self._post(
                target.channel,
                f"_Used {trail}_",
                thread_ts=target.thread_ts,
            )

    # ------------------------------------------------------------------
    # Slack primitives
    # ------------------------------------------------------------------

    def _dm_id(self, channel: str) -> str:
        """*channel*, or the DM's own id where it names the member."""
        return (channel == self._member_id and self._dm_channel_id) or channel

    def _post(
        self,
        channel: str,
        text: str,
        *,
        thread_ts: str = "",
        blocks: Optional[List[dict]] = None,
    ) -> str:
        """Post a message and return its timestamp.

        Raises:
            SlackPostError: Slack refused the post or returned no timestamp.
        """
        web = self._build_web_client()
        # No previews: Slack fetching a URL in a reply would send it out.
        kwargs: Dict[str, Any] = {
            "channel": self._dm_id(channel),
            "text": _truncate(text),
            "unfurl_links": False,
            "unfurl_media": False,
        }
        if thread_ts:
            kwargs["thread_ts"] = thread_ts
        if blocks is not None:
            kwargs["blocks"] = blocks
        try:
            response = web.chat_postMessage(**kwargs)
        except Exception as e:  # noqa: BLE001 - re-raised with the channel below
            raise SlackPostError(
                f"Slack refused a post to channel {channel}: {e}. Check the bot "
                "is still installed and has the chat:write scope."
            ) from e
        data = response.data if hasattr(response, "data") else response
        if channel == self._member_id:
            self._learn_dm(data.get("channel"))
        ts = str(data.get("ts") or "")
        if not ts:
            raise SlackPostError(
                f"Slack accepted a post to channel {channel} but returned no "
                "message timestamp, so the reply cannot be updated."
            )
        return ts

    def _edit(
        self,
        channel: str,
        ts: str,
        text: str,
        blocks: Optional[List[dict]] = None,
    ) -> bool:
        """Update a message, returning False instead of raising on failure.

        Mid-stream callers ignore the result, so their failure tolerance is
        unchanged. The final-answer path uses it to tell the user what happened.
        """
        web = self._build_web_client()
        kwargs: Dict[str, Any] = {
            "channel": self._dm_id(channel),
            "ts": ts,
            "text": _truncate(text),
        }
        if blocks is not None:
            kwargs["blocks"] = blocks
        try:
            web.chat_update(**kwargs)
        except Exception as e:  # noqa: BLE001 - rate limits must not kill the turn
            log.debug("Could not edit Slack message %s: %s", ts, e)
            return False
        return True

    def _update(self, target: ReplyTarget, text: str) -> bool:
        """Edit the turn's reply in place, posting one if there is none yet."""
        if not target.reply_ts:
            target.reply_ts = self._post(
                target.channel, text, thread_ts=target.thread_ts
            )
            return True
        return self._edit(target.channel, target.reply_ts, text)
