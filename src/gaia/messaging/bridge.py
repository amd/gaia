# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Transport-agnostic half of a messaging bridge to the flagship agent.

Slack and Discord drive a verified gaiacpp child over JSON lines. The
bridge serializes turns, routes approvals, and recovers from a dead child.
Explicit custom commands must speak the same wire. Remote users cannot
enable permission bypass through this bridge.
"""

from __future__ import annotations

import json
import math
import queue
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Set

from gaia.logger import get_logger
from gaia.stream_timeout import stream_timeout_from_env

log = get_logger(__name__)

#: Tools whose ``tool_call`` args name the file they write. The canonical
#: ``tool_result`` carries only a summary, so the path is taken from the call.
WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_markdown_file",
        "write_python_file",
        "edit_python_file",
        # gaiacpp's names for them.
        "file_write",
        "file_edit",
    }
)


def written_file_path(tool: str, args: Any) -> Optional[str]:
    """The path a file-writing tool call names ("" when it names none); None for any other call."""
    if tool not in WRITE_TOOLS or not isinstance(args, dict):
        return None
    # Approval to export an entire indexed document is for a local copy.
    if tool == "file_write" and "from_document" in args:
        return ""
    # Prefer the field the invoked tool uses if the call contains both spellings.
    raw = (
        args.get("path")
        if tool in ("file_write", "file_edit")
        else args.get("file_path") or args.get("path")
    )
    return raw if isinstance(raw, str) else ""


def wrapped_tool_name(tool: str, args: Any) -> str:
    """Only the name of the tool inside a call, never a file from its arguments."""
    if tool != "call_tool" or not isinstance(args, dict):
        return ""
    name = args.get("name")
    # A tool label may appear in the chat. Use a plain name or keep the wrapper label.
    if not isinstance(name, str) or not 1 <= len(name) <= 256 or not name.isascii():
        return ""
    if any(not (char.isalnum() or char in "_.-") for char in name):
        return ""
    return name.lower()


def attachment_path(
    tool: str,
    pending: str,
    event: Dict[str, Any],
    *,
    wrapped_tool: str = "",
    legacy_discord: bool = False,
) -> str:
    """Pair a result with its call. Never take a document or script path as generated audio."""
    data = event.get("data")
    if not tool or event.get("tool", tool) != tool or tool_failed(data, tool):
        return ""
    if not isinstance(data, dict) or data.get("truncated") or data.get("error"):
        return ""
    if tool in WRITE_TOOLS:
        return "" if data.get("local_only") else pending
    if data.get("status") != "success" or data.get("copy_not_saved"):
        return ""
    if event.get("chat_attachment") is True and event.get("tool") == tool:
        # Match on the wire name first. Only a marked media result may use
        # the inner name to choose the output field. Writes stay separate.
        if tool == "call_tool":
            tool = wrapped_tool
        if tool == "take_screenshot":
            raw = data.get("path")
        elif tool == "generate_image":
            raw = data.get("image_path")
        elif tool in (
            "generate_music",
            "generate_sound_effect",
            "text_to_speech",
            "dictate_document",
        ):
            raw = data.get("saved_to") or data.get("audio_path")
        else:
            return ""
    elif legacy_discord and "tool" not in event:
        # Older Discord events omitted the tool name on results.
        key = {
            "take_screenshot": "file_path",
            "generate_image": "image_path",
            "generate_music": "audio_path",
            "generate_sound_effect": "audio_path",
        }.get(tool)
        raw = data.get(key) if key else None
    else:
        return ""
    return raw if isinstance(raw, str) else ""


def tool_failed(data: Any, tool: str = "") -> bool:
    """Whether a tool result reports a failure, in either agent's shape.

    gaiacpp's file tools report one as ``{"error": ...}`` alone; read as a
    success, a refused edit would send the untouched file to the chat.
    """
    if tool in ("file_write", "file_edit"):
        # Only upload on an explicit success. A truncated result may hide a refusal.
        return (
            not isinstance(data, dict)
            or data.get("success") is not True
            or bool(data.get("error"))
        )
    if not isinstance(data, dict):
        return False
    if data.get("success") is False or data.get("status") in (
        "error",
        "denied",
        "failed",
    ):
        return True
    return bool(data.get("error")) and data.get("success") is not True


#: The agent's stage list: 2 to 5 stages it ticks off as it works. A progress
#: line shows the stage being worked on, never the tool. Contract with
#: ``gaia.agents.tools.plan_tools.PLAN_TOOL``.
PLAN_TOOL = "update_plan"


def stage_line(args: Any) -> Optional[str]:
    """The line for an ``update_plan`` call: ``Stage 2 of 3: Compare the sources``.

    None when the list can't be read (the agent refuses it and the model sends
    it again) or every stage is done, so the line already shown stays.
    """
    items = args.get("items") if isinstance(args, dict) else None
    if not isinstance(items, list) or not items:
        return None
    stages = []
    for item in items:
        content = item.get("content") if isinstance(item, dict) else None
        if not isinstance(content, str) or not content.strip():
            return None
        stages.append((" ".join(content.split()), item.get("status")))
    for wanted in ("in_progress", "pending"):
        for i, (content, status) in enumerate(stages, 1):
            if status == wanted:
                return f"Stage {i} of {len(stages)}: {content}"
    return None


#: Tells the agent which front-end it serves; without it the agent answers as
#: the terminal app. Contract with ``gaiapy.stdio.SURFACE_ENV``.
SURFACE_ENV = "GAIA_AGENT_SURFACE"

#: A chat app on the user's phone: neither the desktop app nor the terminal app.
MESSAGING_SURFACE = "messaging"

#: Discriminator marking a stdin line as control rather than a query.
#: Contract with ``gaiapy.stdio.CONTROL_KEY``.
CONTROL_KEY = "gaia_control"

#: Wrapper for a query whose text contains newlines — stdin is read a line at a
#: time, so an unwrapped multi-line question becomes several unrelated turns.
#: Contract with ``gaiapy.stdio.QUERY_KEY``.
QUERY_KEY = "gaia_query"

#: Control verb answering the confirmation currently pending.
CONTROL_TOOL_DECISION = "tool_decision"

#: Control verb stopping the running turn while keeping the agent, its history
#: and its grants. Contract with ``gaiapy.stdio.CONTROL_CANCEL``.
CONTROL_CANCEL = "cancel"
#: Starts a fresh conversation. Contract with
#: ``gaiapy.stdio.CONTROL_CLEAR_HISTORY``.
CONTROL_CLEAR_HISTORY = "clear_history"

#: A message that is only one of these stops the work instead of queuing.
STOP_WORDS = frozenset(
    {"stop", "cancel", "abort", "nevermind", "never mind", "stop it", "halt"}
)
#: A message that is only one of these starts a fresh conversation.
NEW_CHAT_WORDS = frozenset(
    {"new chat", "new conversation", "start over", "start fresh", "reset chat"}
)

DECISION_ALLOW = "allow"
DECISION_DENY = "deny"
DECISION_ALWAYS = "always"

#: Every decision the agent accepts. Anything else fails closed to a deny — the
#: agent does the same on its side, so a typo cannot become consent.
VALID_DECISIONS = frozenset({DECISION_ALLOW, DECISION_DENY, DECISION_ALWAYS})

#: The two events that END a turn. Exactly one arrives per turn.
TERMINAL_EVENTS = frozenset({"final", "error"})

#: The event that pauses a turn until a decision arrives.
NEEDS_CONFIRMATION = "needs_confirmation"

#: How many times one channel restarts a wedged agent within
#: ``RESTART_WINDOW_SECONDS`` before it gives up.
MAX_AGENT_RESTARTS = 3
RESTART_WINDOW_SECONDS = 24 * 3600.0

#: Added to the next answer of anyone whose conversation a restart wiped.
RESTART_NOTICE = (
    "(The agent was restarted after it stopped responding, so it no longer "
    "remembers your earlier messages.)"
)

#: Said when a channel has given up on its agent; adapters pass their own.
DEFAULT_RESTART_HINT = "Restart the messaging bridge to serve messages again."

#: Said about a message that arrives while the bridge is closing.
SHUTTING_DOWN = "GAIA is shutting down here and cannot take new messages."

#: How long a stopped turn's child gets to acknowledge the stop before it is
#: treated as wedged and shut down.
DEFAULT_CANCEL_GRACE_SECONDS = 30.0

#: How often the writer checks a running turn for progress.
_IDLE_POLL_SECONDS = 0.5


def only_words(text: str) -> str:
    """*text* lowered and trimmed, for matching a message that is one phrase."""
    return " ".join(text.lower().strip(" .!?").split())


def resolve_agent_argv() -> List[str]:
    """Verify the native engine on every launch, including after a restart."""
    from gaia.config import GaiaConfigError
    from gaia.daemon.sidecars import fetch, native_launch
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.harnesses import HarnessUnavailableError

    try:
        program = fetch.pinned_flagship() or fetch.chosen_flagship()
        if program != fetch.NATIVE_FLAGSHIP:
            raise AgentChannelError(f"Messaging requires gaiacpp, not {program}.")
        binary = fetch.verified_native_flagship()
        if binary is None:
            looked = ", ".join(str(p) for p in fetch.native_flagship_candidates())
            raise AgentChannelError(
                f"gaiacpp is missing (looked in: {looked}). Download it in "
                "Settings or point GAIA_GAIACPP_PATH at your build."
            )
        flags, left_on = native_launch.settings_flags(binary)
    except (SidecarError, HarnessUnavailableError, GaiaConfigError, ValueError) as e:
        raise AgentChannelError(f"The GAIA agent could not be started: {e}") from e
    if left_on:
        raise AgentChannelError(
            f"Update gaiacpp before starting messaging. This version cannot "
            f"turn off {', '.join(left_on)}."
        )
    return [str(binary), "--stdio", *flags]


def _gaiacpp_env() -> Dict[str, str]:
    """Use the same external model server credentials as the daemon."""
    from gaia.daemon.sidecars import native_launch
    from gaia.llm.lemonade_choice import LemonadeChoiceError

    try:
        # Messaging has no desktop approvals. Only pass the workspace data,
        # local decoder and workspace isolation helpers to this surface.
        helpers = native_launch.helper_env()
        return {
            **{
                k: helpers[k]
                for k in (
                    "GAIA_DATA_PYTHON",
                    "GAIA_MEDIA_PYTHON",
                    "GAIA_WORKSPACE_PYTHON",
                )
                if k in helpers
            },
            **native_launch.external_key_env(),
        }
    except LemonadeChoiceError as e:
        raise AgentChannelError(f"The GAIA agent could not be started: {e}") from e


def _start_model_server() -> None:
    """Start GAIA's model server: gaiacpp connects to it but, unlike the Python agent, never starts it."""
    from gaia.print_mode import PrintModeError, _start_server

    try:
        _start_server(None, None, preload=False)
    except PrintModeError as e:
        # The server may come up later; until then gaiacpp answers each message with why.
        log.error("The model server is not ready for the messaging agent: %s", e)


def _format_duration(seconds: float) -> str:
    whole = int(seconds)
    for unit, size in (("hour", 3600), ("minute", 60)):
        if whole >= size and whole % size == 0:
            count = whole // size
            return f"{count} {unit}{'s' if count != 1 else ''}"
    return f"{whole} second{'s' if whole != 1 else ''}"


def turn_idle_message(seconds: float) -> str:
    """What a messaging user is told when a turn is stopped for no progress."""
    return (
        f"This turn ran for {_format_duration(seconds)} without progress, so "
        "GAIA stopped it."
    )


def _fitting_prefix(text: str, room: int, length: Callable[[str], int]) -> int:
    """How many characters of *text* fit in *room*, as *length* measures them."""
    used = 0
    for i, char in enumerate(text):
        used += length(char)
        if used > room:
            return i
    return len(text)


def split_reply(text: str, limit: int, length: Callable[[str], int] = len) -> List[str]:
    """Split *text* at line boundaries into messages of at most *limit*.

    A message that ends inside a code fence closes it, and the next reopens it,
    so the second half of a code block does not render as prose. *length* is how
    the platform counts a message.
    """
    if length(text) <= limit:
        return [text]
    # Reserve space for the opener, newline and closing line. Tiny custom
    # limits use plain chunks so there is always room to make progress.
    reserve = min(40, limit // 2) if limit >= 16 else 0
    room = limit - reserve
    pieces: List[str] = []
    for line in text.splitlines(keepends=True):
        while length(line) > room:
            # Cut at a space when there is one, so a link is not split in two.
            fits = _fitting_prefix(line, room, length)
            if not fits:
                raise ValueError("Message limit cannot fit a single character")
            cut = line.rfind(" ", fits // 2, fits) + 1 or fits
            pieces.append(line[:cut])
            line = line[cut:]
        pieces.append(line)
    chunks: List[str] = []
    current = ""
    fence: Optional[str] = None
    for piece in pieces:
        if current and length(current) + length(piece) > room:
            if fence is not None:
                current += "```" if current.endswith("\n") else "\n```"
            if current.strip():
                chunks.append(current)
            current = f"{fence}\n" if fence is not None else ""
        current += piece
        stripped = piece.strip()
        if reserve and stripped.startswith("```"):
            if fence is not None:
                fence = None
            else:
                opener = stripped[:20]
                fence = opener if length(opener + "\n\n```") <= reserve else "```"
    if current.strip():
        chunks.append(current)
    return chunks or [""]


class AgentChannelError(RuntimeError):
    """The agent child could not be started, or died and cannot be used."""


@dataclass
class Turn:
    """One question and whatever the adapter needs to answer it.

    ``context`` is opaque here on purpose: Slack puts a channel id and a message
    timestamp in it, Signal would put a recipient. The bridge only carries it
    back to the adapter's callbacks.
    """

    text: str
    context: Any = None
    #: Who asked, for the audit line. Never used for authorization — the
    #: adapter has already decided that before a Turn exists.
    sender: str = ""
    #: Set under the channel's lock once the turn leaves the queue; after that
    #: :meth:`AgentChannel.amend` can no longer change it.
    started: bool = False
    #: Set by :meth:`AgentChannel.withdraw`; the queue skips it unrun.
    withdrawn: bool = False
    #: A control verb sent in this turn's place in the queue, with no question.
    control: str = ""


@dataclass
class _TurnState:
    """Bookkeeping for the turn currently in flight."""

    turn: Turn
    last_progress: float = 0.0
    saw_terminal: bool = False
    pending_confirm_ids: List[str] = field(default_factory=list)
    #: Quiet by design, with deadlines of their own, so not idle.
    tool_running: bool = False
    awaiting_decision: bool = False
    #: When the idle watchdog stopped this turn, if it did.
    stopped_at: Optional[float] = None


class StreamThrottle:
    """Rate-limit edits of a streamed reply.

    Every messaging platform caps how often one message may be edited (Slack's
    ``chat.update`` is near one call per second per channel). Sending an edit per
    token gets the adapter rate-limited and the user a reply that arrives later
    than if it had not streamed at all.

    Accumulated text is flushed at most once per ``interval`` seconds, and
    :meth:`finish` always flushes whatever is left — the last token must never be
    the one the throttle swallowed.
    """

    def __init__(
        self,
        flush: Callable[[str], Optional[bool]],
        interval: float = 1.0,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self._flush = flush
        self._interval = interval
        self._now = now
        self._text = ""
        self._flushed = ""
        self._last = 0.0
        self._last_flush_ok = True

    @property
    def text(self) -> str:
        """Everything accumulated so far, flushed or not."""
        return self._text

    def add(self, chunk: str) -> None:
        """Accumulate a token, flushing if the interval has elapsed."""
        self._text += chunk
        now = self._now()
        if now - self._last >= self._interval:
            self._emit(now)

    def finish(self) -> bool:
        """Flush whatever the interval held back and report if it failed.

        ``add`` ignores the result: a mid-stream edit failure stays tolerant.
        A body whose last edit failed gets one more try here, when the turn is
        finishing and a rate-limit window may have passed. Only callers that
        need the final result, such as an adapter sending a fallback warning,
        use the return value.
        """
        return self._emit(self._now())

    def _emit(self, now: float) -> bool:
        # An unchanged body is not worth an API call, and on Slack an edit that
        # changes nothing still counts against the channel's rate limit. An
        # edit that failed is worth one more try at finalization, when a
        # rate-limit window may have passed.
        if self._text == self._flushed and self._last_flush_ok:
            self._last = now
            return True
        ok = self._flush(self._text)
        self._flushed = self._text
        self._last = now
        self._last_flush_ok = ok is not False
        return self._last_flush_ok


def _prune_old_transcripts() -> None:
    """Delete transcripts past ``chat_retention_days`` before a new one starts."""
    from gaia import chat_retention
    from gaia.config import GaiaConfigError

    try:
        chat_retention.prune_history(chat_retention.retention_days())
    except (chat_retention.RetentionError, GaiaConfigError, OSError) as e:
        # Old transcripts staying a little longer must not stop the chat.
        log.error("Chat retention: %s", e)


class AgentChannel:
    """One long-lived agent child, driven one turn at a time.

    The child is a single agent that processes one query at a time, so
    turns are serialized here rather than raced: a message that arrives mid-turn
    is queued, and the adapter is told so it can say as much.

    Threads, and why there are three:

    * the **writer** pulls one turn off the queue, writes it, and waits for that
      turn's terminal event before pulling the next;
    * the **reader** owns stdout and dispatches every event;
    * the **caller's** thread posts decisions, which must land *while* a turn is
      in flight — that is the only moment an approval is worth anything.

    A turn that makes no progress for ``idle_limit`` seconds is stopped, so one
    wedged child cannot hold every later message. The child is sent a cancel.
    If it ends the turn within ``cancel_grace`` seconds, the user is told to
    send "continue". If not, the child is replaced and the user is told the
    conversation was reset; so is everyone else who had talked to it, on their
    next answer. A child that exits is replaced when the next message arrives.
    After ``max_restarts`` replacements within ``restart_window`` seconds the
    channel stops answering, and every message says how to restart it.
    """

    def __init__(
        self,
        *,
        on_event: Callable[[Dict[str, Any], Turn], None],
        argv: Optional[Sequence[str]] = None,
        env: Optional[Dict[str, str]] = None,
        spawn: Optional[Callable[..., Any]] = None,
        on_busy: Optional[Callable[[Turn, int], None]] = None,
        idle_limit: Optional[float] = None,
        cancel_grace: float = DEFAULT_CANCEL_GRACE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        poll_seconds: float = _IDLE_POLL_SECONDS,
        max_restarts: int = MAX_AGENT_RESTARTS,
        restart_window: float = RESTART_WINDOW_SECONDS,
        restart_hint: str = DEFAULT_RESTART_HINT,
        model: Optional[str] = None,
        inbox: Optional[Path] = None,
    ) -> None:
        if idle_limit is None:
            idle_limit = float(stream_timeout_from_env())
        for name, value in (
            ("idle_limit", idle_limit),
            ("cancel_grace", cancel_grace),
            ("poll_seconds", poll_seconds),
            ("restart_window", restart_window),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(
                    f"{name} must be a finite number > 0 seconds, got {value}"
                )
        self._idle_limit = idle_limit
        self._max_restarts = max_restarts
        self._restart_window = restart_window
        self._restart_times: Deque[float] = deque()
        self._restart_hint = restart_hint
        self._cancel_grace = cancel_grace
        self._clock = clock
        self._poll_seconds = poll_seconds
        # A bare launcher alias must never send us to an unverified PATH copy.
        self._argv = list(argv) if argv else None
        if self._argv and self._argv[0] in ("gaia-agent", "gaiapy", "gaiacpp"):
            self._native_args = self._argv[1:]
            self._argv = None
        else:
            self._native_args = []
        self._model = model
        self._inbox = inbox
        self._env = env
        self._on_event = on_event
        self._on_busy = on_busy
        # Injectable so tests drive a fake child instead of spawning a real
        # agent, which costs ~42s to build before it answers anything.
        self._spawn = spawn or self._default_spawn
        self._proc: Any = None
        #: A child being shut down for a restart; its reader must not end the turn.
        self._retiring: Any = None
        #: The child that exited on its own; the next turn replaces it.
        self._exited: Any = None
        self._queue: "queue.Queue[Optional[Turn]]" = queue.Queue()
        self._active: Optional[_TurnState] = None
        # Guards _active and _proc together, so an event is always matched to
        # the turn that was current for the child that produced it.
        self._active_lock = threading.RLock()
        self._turn_done = threading.Event()
        self._write_lock = threading.Lock()
        self._reader: Optional[threading.Thread] = None
        self._writer: Optional[threading.Thread] = None
        self._closing = threading.Event()
        #: Submitted turns that have not finished, oldest first.
        self._pending: Deque[Turn] = deque()
        #: Set once the channel has given up on its agent: why no turn can run.
        self._dead: Optional[str] = None
        #: Senders the current child has answered, and those whose conversation
        #: a restart wiped and who have not been told yet.
        self._senders: Set[str] = set()
        self._reset_unannounced: Set[str] = set()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _default_spawn(self) -> Any:
        from gaia.env import child_env

        env = child_env() if self._env is None else dict(self._env)
        for key in (
            "GAIA_SLACK_BOT_TOKEN",
            "GAIA_SLACK_APP_TOKEN",
            "GAIA_DISCORD_BOT_TOKEN",
        ):
            env.pop(key, None)
        if self._argv is not None:
            argv = list(self._argv)
        else:
            argv = resolve_agent_argv() + self._native_args
            if self._inbox is not None:
                try:
                    self._inbox.mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    raise AgentChannelError(
                        f"Cannot open the messaging inbox: {e}"
                    ) from e
                argv += ["--allow-dir", str(self._inbox)]
            for key in (
                "GAIA_AUTO_APPROVE_TOOLS",
                "GAIA_HISTORY_FILE",
                "GAIA_SESSION_KIND",
                "GAIA_BROWSER_PYTHON",
                "GAIA_SKILL_PYTHON",
                "GAIA_MAIL_PYTHON",
                "GAIA_ENGINEERING_PYTHON",
            ):
                env.pop(key, None)
            env.update(_gaiacpp_env())
            _start_model_server()
        if self._model:
            argv += ["--model", self._model]
        try:
            return subprocess.Popen(  # noqa: S603 - argv is ours, never user text
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={**env, SURFACE_ENV: MESSAGING_SURFACE},
                text=True,
                bufsize=1,
                encoding="utf-8",
            )
        except FileNotFoundError as e:
            raise AgentChannelError(
                f"The agent binary '{argv[0]}' is not on PATH, so no "
                f"message can be answered. Open the GAIA app and let setup "
                f"finish; it installs the agent. "
                f"Docs: https://amd-gaia.ai/docs/guides/install"
            ) from e
        except OSError as e:
            raise AgentChannelError(
                f"Could not start the agent binary '{argv[0]}': {e}. "
                f"Check that it is executable, then retry."
            ) from e

    def start(self) -> None:
        """Spawn the child and begin serving turns."""
        if self._proc is not None:
            raise AgentChannelError(
                "This AgentChannel is already started. Build a second channel "
                "rather than starting one twice."
            )
        _prune_old_transcripts()
        self._proc = self._spawn()
        self._start_reader(self._proc)
        self._writer = threading.Thread(
            target=self._write_loop, name="gaia-bridge-writer", daemon=True
        )
        self._writer.start()
        log.info("Agent channel started")

    def close(self) -> None:
        """Stop serving turns and terminate the child."""
        if self._closing.is_set():
            return
        self._closing.set()
        self._queue.put(None)
        with self._active_lock:
            # Whichever child is current, including one a restart just made.
            proc = self._proc
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except (OSError, ValueError) as e:
                log.debug("Agent stdin already closed: %s", e)
            try:
                proc.terminate()
            except (OSError, AttributeError) as e:
                log.debug("Agent child already gone: %s", e)
        # Unblock a writer parked on a turn that will never terminate.
        self._turn_done.set()

    # ------------------------------------------------------------------
    # Submitting work
    # ------------------------------------------------------------------

    def submit(self, turn: Turn) -> int:
        """Queue a turn. Returns how many turns are ahead of it (0 = starting now).

        A non-zero return is the adapter's cue to tell the user their message is
        waiting rather than lost — silence while a previous turn runs reads as a
        broken bot.
        """
        if self._closing.is_set():
            raise AgentChannelError(SHUTTING_DOWN)
        if self._proc is None:
            raise AgentChannelError(
                "The agent channel was never started — call start() before "
                "submitting a turn."
            )
        with self._active_lock:
            ahead = sum(not t.withdrawn for t in self._pending)
            self._pending.append(turn)
            self._queue.put(turn)
        if ahead and self._on_busy is not None:
            self._on_busy(turn, ahead)
        return ahead

    def amend(self, turn: Turn, text: str) -> bool:
        """Replace the text of *turn* while it still waits in the queue.

        Returns False once it has started, when the caller must submit a new
        turn instead.
        """
        with self._active_lock:
            if turn.started or turn.withdrawn:
                return False
            turn.text = text
            return True

    def withdraw(self, turn: Turn) -> bool:
        """Take *turn* out of the queue unrun. False once it has started."""
        with self._active_lock:
            if turn.started:
                return False
            turn.withdrawn = True
            return True

    @property
    def busy(self) -> bool:
        """A turn is running now."""
        with self._active_lock:
            return self._active is not None

    def decide(self, decision: str, confirm_id: Optional[str] = None) -> None:
        """Answer the confirmation currently pending.

        An unrecognized decision is sent as a deny rather than dropped: a
        decision that never arrives leaves the turn parked until it times out,
        which is a worse outcome than a clear refusal. The agent fails closed the
        same way on its side.
        """
        if decision not in VALID_DECISIONS:
            log.warning(
                "Unknown tool decision %r from the messaging surface — "
                "denying. Valid decisions: %s",
                decision,
                ", ".join(sorted(VALID_DECISIONS)),
            )
            decision = DECISION_DENY
        message: Dict[str, Any] = {
            CONTROL_KEY: CONTROL_TOOL_DECISION,
            "decision": decision,
        }
        if confirm_id:
            message["confirm_id"] = confirm_id
        self._write_line(json.dumps(message))

    def cancel(self, turn: Optional[Turn] = None) -> None:
        """Stop the running turn. The agent, its history and its grants survive.

        With *turn*, nothing is sent unless that turn is the one running, so a
        late stop cannot end the question after it.
        """
        line = json.dumps({CONTROL_KEY: CONTROL_CANCEL})
        if turn is None:
            self._write_line(line)
            return
        # Held across the write: the next question cannot start in between.
        with self._active_lock:
            if self._active is not None and self._active.turn is turn:
                self._write_line(line)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _write_line(self, line: str) -> None:
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.stdin is None:
                raise AgentChannelError(
                    "The agent is not running right now. Send a message and "
                    "GAIA starts it again."
                )
            try:
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
            except (OSError, ValueError) as e:
                log.warning("Could not write to the agent child: %s", e)
                raise AgentChannelError(
                    "The agent has stopped, so this did not reach it. Send your "
                    "message again and GAIA starts it again."
                ) from e

    def _write_loop(self) -> None:
        while not self._closing.is_set():
            turn = self._queue.get()
            if turn is None:
                return
            with self._active_lock:
                skip = turn.withdrawn
                turn.started = not skip
            if skip:
                self._finish_turn()
                continue
            problem = self._dead or self._replace_exited_child()
            if self._closing.is_set():
                self._finish_turn()
                return
            if turn.control:
                # The agent answers a control with nothing, so the turn ends here.
                try:
                    if problem is not None:
                        raise AgentChannelError(problem)
                    self._write_line(json.dumps({CONTROL_KEY: turn.control}))
                    event: Dict[str, Any] = {"type": "final", "answer": ""}
                except AgentChannelError as e:
                    event = {"type": "error", "detail": str(e)}
                try:
                    self._on_event(event, turn)
                except Exception:
                    # A renderer that raises must not end the writer thread.
                    log.exception("Messaging adapter raised while rendering a control")
                self._finish_turn()
                continue
            self._turn_done.clear()
            state = _TurnState(turn=turn, last_progress=self._clock())
            if problem is not None:
                # Never made active, so nothing the killed child flushed late
                # can land in this turn's reply.
                self._render_terminal_error(state, problem)
                self._finish_turn()
                continue
            error = self._send_query(state)
            if error is not None:
                self._render_terminal_error(state, error)
                self._finish_turn()
                continue
            # The reader sets this on the turn's one terminal event.
            self._await_turn(state)
            self._finish_turn()

    def _send_query(self, state: _TurnState) -> Optional[str]:
        """Make ``state`` the running turn and write its question.

        A child found dead before it read the question is replaced and asked
        once more. Returns why nothing was sent, or None.
        """
        turn = state.turn
        # Always wrapped: a bare line carrying a newline would be read as
        # several unrelated questions, and the agent would answer only
        # the first while insisting it had seen everything.
        line = json.dumps({QUERY_KEY: turn.text})
        resent = False
        while True:
            with self._active_lock:
                self._active = state
                new_sender = turn.sender not in self._senders
                self._senders.add(turn.sender)
            try:
                self._write_line(line)
                return None
            except AgentChannelError as e:
                error = str(e)
            with self._active_lock:
                if state.saw_terminal:
                    return None  # the reader saw the exit first and said so
                self._active = None
                self._exited = self._proc
                if new_sender:
                    self._senders.discard(turn.sender)
            if resent or self._closing.is_set():
                return error
            problem = self._replace_exited_child()
            if problem is not None:
                return problem
            resent = True

    def _await_turn(self, state: _TurnState) -> None:
        """Wait for ``state``'s terminal event, stopping it if it goes idle."""
        while not self._turn_done.wait(self._poll_seconds):
            if self._closing.is_set():
                return
            now = self._clock()
            with self._active_lock:
                if state.saw_terminal:
                    continue  # its answer is being rendered
                if state.stopped_at is None:
                    if state.tool_running or state.awaiting_decision:
                        state.last_progress = now
                    idle = now - state.last_progress
                    if idle < self._idle_limit:
                        continue
                    state.stopped_at = now
                    wedged = False
                else:
                    wedged = now - state.stopped_at >= self._cancel_grace
                    if not wedged:
                        continue
                    self._retiring = self._proc
            if wedged:
                self._replace_wedged_child(state)
                return
            log.warning("Agent turn made no progress for %.0fs; stopping it", idle)
            try:
                self.cancel()
            except AgentChannelError as e:
                # The reader sees the same dead pipe and ends the turn.
                log.warning("Could not send the stop to the agent: %s", e)

    def _start_reader(self, proc: Any) -> None:
        self._reader = threading.Thread(
            target=self._read_loop, args=(proc,), name="gaia-bridge-reader", daemon=True
        )
        self._reader.start()

    @staticmethod
    def _stop_child(proc: Any) -> None:
        """Terminate ``proc`` and wait for it, killing it if it lingers."""
        try:
            proc.terminate()
        except (OSError, AttributeError) as e:
            log.debug("Agent child already gone: %s", e)
        wait = getattr(proc, "wait", None)
        if wait is None:
            return
        try:
            wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                wait(timeout=5)
            except subprocess.TimeoutExpired:
                log.error(
                    "Agent child pid %s survived a kill; it may need ending by hand",
                    getattr(proc, "pid", "?"),
                )

    def _restart_budget_left(self) -> bool:
        now = self._clock()
        while (
            self._restart_times and now - self._restart_times[0] > self._restart_window
        ):
            self._restart_times.popleft()
        return len(self._restart_times) < self._max_restarts

    def _replace_wedged_child(self, state: _TurnState) -> None:
        """Replace a child that ignored a stop, a bounded number of times."""
        log.error(
            "Agent child did not end a stopped turn within %.0fs; shutting it down",
            self._cancel_grace,
        )
        problem = self._replace_child(told=state.turn.sender)
        if self._closing.is_set():
            return
        self._render_terminal_error(
            state,
            problem
            or f"{turn_idle_message(self._idle_limit)} The agent did not respond to "
            "the stop, so it was restarted and no longer remembers this "
            "conversation. Send your message again.",
        )

    def _replace_exited_child(self) -> Optional[str]:
        """Replace the child if it exited on its own. Returns why it could not."""
        with self._active_lock:
            if self._exited is None or self._exited is not self._proc:
                return None
            self._retiring = self._proc
        return self._replace_child()

    def _replace_child(self, told: Optional[str] = None) -> Optional[str]:
        """Shut down ``_retiring`` and start another, within the restart budget.

        Everyone it had talked to except ``told`` hears of the restart on their
        next answer. Returns why no new child is running, or None.
        """
        self._stop_child(self._retiring)
        if self._closing.is_set():
            return SHUTTING_DOWN
        if not self._restart_budget_left():
            self._dead = (
                f"The agent stopped responding {len(self._restart_times) + 1} "
                "times and was shut down, so this message was not answered. "
                f"{self._restart_hint}"
            )
            log.error(
                "Agent restarted %d times within %.0fs; refusing messages until "
                "the bridge is restarted",
                len(self._restart_times),
                self._restart_window,
            )
            return self._dead
        try:
            fresh = self._spawn()
        except AgentChannelError as e:
            log.error("Could not restart the agent child: %s", e)
            with self._active_lock:
                self._exited = self._proc  # the next message tries again
            return f"The agent could not be restarted: {e}"
        with self._active_lock, self._write_lock:
            if self._closing.is_set():
                orphan, fresh = fresh, None  # closed while it started
            else:
                self._proc = fresh
                self._restart_times.append(self._clock())
                self._reset_unannounced |= self._senders - {told}
                self._senders = set()
        if fresh is None:
            self._stop_child(orphan)
            return SHUTTING_DOWN
        self._start_reader(fresh)
        log.error(
            "Restarted the agent child (%d in the last %.0fs); its conversation "
            "starts over",
            len(self._restart_times),
            self._restart_window,
        )
        return None

    def _finish_turn(self) -> None:
        with self._active_lock:
            self._active = None
            # The writer takes turns in the order they were submitted.
            self._pending.popleft()

    def _read_loop(self, proc: Any) -> None:
        stdout = getattr(proc, "stdout", None)
        if stdout is None:
            return
        try:
            # readline-until-empty rather than `for raw in stdout`: a pipe's
            # file iterator read-ahead can hold a line back until the buffer
            # fills, which on a streaming turn shows up as the reply arriving
            # all at once instead of token by token.
            for raw in iter(stdout.readline, ""):
                line = raw.strip()
                if not line:
                    continue
                # Matched to its turn under the lock the child swap takes, so
                # a replaced child's late line never reaches the next turn.
                with self._active_lock:
                    if proc is not self._proc or proc is self._retiring:
                        return
                    state = self._active
                self._handle_line(line, state)
        except (OSError, ValueError) as e:
            log.debug("Agent stdout closed: %s", e)
        with self._active_lock:
            if proc is not self._proc or proc is self._retiring:
                return  # replaced; the restart path ends the turn
            self._exited = proc
            state = self._active
            if state is None or self._closing.is_set():
                return
            # Claimed here, so the writer cannot resend a turn that is ending.
            if not self._claim_terminal(state):
                return
            self._senders.discard(state.turn.sender)
        # The child will never send this turn its terminal event, so synthesize
        # one — a turn that just goes quiet is the failure mode the daemon relay
        # exists to prevent.
        log.error("The agent child exited in the middle of a turn")
        self._show_error(
            state,
            "The agent stopped responding mid-answer, so the reply is incomplete "
            "and it no longer remembers this conversation. Send your message "
            "again. If it keeps happening, check ~/.gaia/logs on the PC.",
        )
        self._turn_done.set()

    def _handle_line(self, line: str, state: Optional[_TurnState]) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            # The agent writes JSON lines only; anything else is a stray print
            # from a dependency, and dropping it silently would hide a crash
            # banner. Log it and keep the stream in sync.
            log.warning("Ignored a non-JSON line from the agent: %.200s", line)
            return
        if not isinstance(event, dict):
            log.warning("Ignored a non-object event from the agent: %.200s", line)
            return

        if state is None:
            # Events only flow between a query and its terminal event, so one
            # arriving outside a turn means the streams desynchronised.
            log.warning(
                "Dropped an agent event of type %r that arrived with no turn "
                "running",
                event.get("type"),
            )
            return

        etype = event.get("type")
        with self._active_lock:
            if state.saw_terminal:
                # Already ended for the user; only the child's own end of the
                # turn still matters.
                if etype in TERMINAL_EVENTS:
                    self._turn_done.set()
                return
            if state.stopped_at is not None:
                # Stopped for no progress: the child's late output is not shown.
                # Its end of the turn (the stop acknowledged) is answered with
                # the stop message, since the child kept its conversation.
                if etype not in TERMINAL_EVENTS:
                    return
                state.saw_terminal = True
                event = {
                    "type": "error",
                    "detail": f"{turn_idle_message(self._idle_limit)} Send "
                    '"continue" to pick up where it left off.',
                }
            else:
                state.last_progress = self._clock()
                if etype == "tool_call":
                    state.tool_running = True
                elif etype == "tool_result":
                    state.tool_running = False
                state.awaiting_decision = etype == NEEDS_CONFIRMATION
                if etype in TERMINAL_EVENTS:
                    # Claimed before rendering, so a stop racing this answer
                    # cannot render over it.
                    state.saw_terminal = True
            if (
                event.get("type") == "final"
                and state.turn.sender in self._reset_unannounced
            ):
                self._reset_unannounced.discard(state.turn.sender)
                event = dict(event)
                event["answer"] = (
                    f"{RESTART_NOTICE}\n\n{event.get('answer') or ''}".rstrip()
                )
        if etype == NEEDS_CONFIRMATION:
            confirm_id = event.get("confirm_id")
            if confirm_id:
                state.pending_confirm_ids.append(str(confirm_id))

        try:
            self._on_event(event, state.turn)
        except Exception:
            # A renderer that raises must not wedge the reader thread — the turn
            # would then never terminate and the channel would stop serving.
            log.exception("Messaging adapter raised while rendering an event")

        if etype in TERMINAL_EVENTS:
            self._turn_done.set()

    def _claim_terminal(self, state: _TurnState) -> bool:
        """Take the right to end ``state`` for the user. False if already ended."""
        with self._active_lock:
            if state.saw_terminal:
                return False
            state.saw_terminal = True
            return True

    def _render_terminal_error(self, state: _TurnState, detail: str) -> None:
        """End ``state`` for the user with ``detail``, unless it already ended."""
        if self._claim_terminal(state):
            self._show_error(state, detail)

    def _show_error(self, state: _TurnState, detail: str) -> None:
        try:
            # "from_bridge" marks a crash or restart, which is told even after a stop.
            self._on_event(
                {"type": "error", "detail": detail, "from_bridge": True}, state.turn
            )
        except Exception:
            log.exception("Messaging adapter raised while rendering a crash")
