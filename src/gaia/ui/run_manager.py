# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Per-session background chat-run registry for the GAIA Agent UI.

A chat turn used to live and die with the SSE HTTP connection: when the
user clicked **New Task** (or switched sessions) mid-stream, the browser
aborted the SSE, the server cancelled the streaming generator, and the
in-flight answer was discarded with no record it had ever been running
(issue #1580 follow-up).

``RunManager`` makes each turn a first-class ``Run`` that owns its own
lifecycle independent of any HTTP connection:

* The agent producer + response persistence run inside a detached
  ``asyncio`` task, so a client disconnect no longer cancels or loses the
  run — it finishes server-side and persists to the DB.
* Every SSE event the run emits is appended to a replay ``buffer`` and
  fanned out to any number of live subscriber queues. A browser can
  *attach* to an in-flight run (on revisit) and receive the full history
  followed by live events.
* ``active_sessions()`` is the source of truth the sidebar polls to show
  which sessions are still running.

Threading note: ``Run.emit`` / ``subscribe`` / ``finish`` only mutate the
buffer and subscriber list, and are only ever called from coroutines on
the server event loop (the lifecycle task and the subscriber generators).
They never ``await`` between reading and writing that state, so no extra
locking is needed — the single-threaded event loop guarantees atomicity.
The agent itself runs in a separate producer thread that communicates via
the handler's thread-safe ``queue.Queue``; that boundary is unchanged.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from typing import Awaitable, Callable, Dict, List, Optional, Set

from gaia.agents.base.live_output import COMMAND_OUTPUT_PHASE
from gaia.ui.run_activity import RunActivity

logger = logging.getLogger(__name__)

# Sentinel pushed to a subscriber queue when the run is complete so the
# subscriber generator knows to stop awaiting and close cleanly.
DONE = object()

# Most a run keeps for re-attaching clients. Chunks merge and keepalives are
# dropped, so a normal reply stays far below this; past it the oldest
# progress is trimmed and the client is told.
MAX_REPLAY_BYTES = 8 * 1024 * 1024

# Chromium holds SSE frames under ~512 bytes until its buffer fills.
_FLUSH_BYTES = 512

_TRIMMED_NOTE = (
    'data: {"type": "status", "status": "info", "message": "Earlier progress '
    "of this reply is not shown here; the full answer is saved when it "
    'finishes."}\n\n'
)


def _padded(frame: str) -> str:
    if len(frame) >= _FLUSH_BYTES:
        return frame
    return frame + ": " + "x" * (_FLUSH_BYTES - len(frame) - 4) + "\n\n"


def _parse(frame: str) -> Optional[dict]:
    try:
        event = json.loads(frame[len("data: ") :])
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


# Streamed text events the client concatenates while consecutive.
_MERGEABLE_TYPES = ("chunk", "thinking")

# Events that set state for the whole turn, so a trim must never drop them.
_TURN_STATE_TYPES = ("followup_unavailable",)
# Events only a live viewer needs, so a re-attaching one never replays them.
_LIVE_ONLY_TYPES = ("speed",)


def _mergeable_type(event: Optional[dict]) -> Optional[str]:
    if (
        event is not None
        and event.get("type") in _MERGEABLE_TYPES
        and set(event) == {"type", "content"}
    ):
        return event["type"]
    return None


def _draft_of(event: Optional[dict]) -> Optional[str]:
    """The tool a ``draft`` event belongs to; each one carries the whole text so far."""
    if event is not None and event.get("type") == "draft":
        return str(event.get("tool", ""))
    return None


def _progress_tick(event: Optional[dict]) -> bool:
    """The stream loop's periodic "Model is processing... (Ns)" status."""
    return (
        event is not None
        and event.get("type") == "status"
        and event.get("status") == "working"
        and "phase" not in event
        and str(event.get("message", "")).startswith("Model is processing")
    )


class Run:
    """A single in-flight (or just-finished) chat turn for one session."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        # The run's SSEOutputHandler, set by the lifecycle once constructed.
        # Held so an external cancel can signal the producer to bail.
        self.handler = None
        # What a re-attaching subscriber replays: every ``data:`` frame so
        # far, unpadded (see ``_record``). The chunk or thinking text still
        # streaming is kept as parts and joined only when replayed or closed.
        self.buffer: List[str] = []
        self._buffer_bytes = 0
        self._open_type: Optional[str] = None
        self._open_chunk: deque = deque()
        self._open_chunk_bytes = 0
        self._last_event: Optional[dict] = None
        # ((tool, target), frame) of the draft frame a newer draft replaces.
        self._draft_at: Optional[tuple] = None
        # The latest ``context_usage`` frame: each one is the whole meter.
        self._context_frame: Optional[str] = None
        self._trimmed = False
        # ``_TURN_STATE_TYPES`` frames, replayed ahead of the buffer and never trimmed.
        self._turn_state: List[str] = []
        # Resolved confirm_ids so re-attaching clients don't replay answered prompts.
        self._resolved_confirms: Set[str] = set()
        # Live subscriber queues. emit() fans out to each; finish() closes them.
        self.subscribers: List[asyncio.Queue] = []
        self.done = asyncio.Event()
        self.task: Optional[asyncio.Task] = None
        # The turn's place on the model (``turn_queue.TurnSlot``), once in line.
        self.slot = None
        # The steps the turn has shown (``agent_steps`` shape), kept if it is cut off.
        self.steps: Optional[list] = None
        # What the turn is doing right now, for the chat list.
        self.activity = RunActivity()

    # ── Producer side (called from the lifecycle task) ────────────────
    def emit(self, data: str) -> None:
        """Record an SSE event and fan it out to all live subscribers."""
        if not self._record(data):
            return
        for q in self.subscribers:
            q.put_nowait(data)

    def resolve_permission(
        self, confirm_id: Optional[str], approved: Optional[bool] = None
    ) -> None:
        """Drop a resolved permission prompt from replay and inform live subscribers."""
        payload: Dict[str, object] = {"type": "permission_resolved"}
        if confirm_id:
            payload["confirm_id"] = str(confirm_id)
        if approved is not None:
            payload["approved"] = bool(approved)
        self.emit(f"data: {json.dumps(payload)}\n\n")

    def _drop_permission_request(self, confirm_id: Optional[str]) -> None:
        kept: List[str] = []
        for frame in self.buffer:
            ev = _parse(frame)
            if (
                ev is not None
                and ev.get("type") == "permission_request"
                and (not confirm_id or ev.get("confirm_id") == confirm_id)
            ):
                self._buffer_bytes -= len(frame)
                continue
            kept.append(frame)
        self.buffer = kept

    def _record(self, data: str) -> bool:
        """Keep what a re-attaching client needs to rebuild the reply, and no more.

        Keepalives and padding are dropped, consecutive plain chunks (or
        thinking tokens) become one frame, and the periodic "Model is
        processing" tick and a tool call's draft each replace the one just
        before it, as the client shows them. Past ``MAX_REPLAY_BYTES`` the
        oldest frames go, behind a note that says so.
        """
        line = data.split("\n", 1)[0]
        if not line.startswith("data: "):
            return True
        event = _parse(line)
        if event is not None:
            self.activity.observe(event)
        if event is not None and (
            event.get("type") in _LIVE_ONLY_TYPES
            or event.get("phase") == COMMAND_OUTPUT_PHASE
        ):
            # A meter, or a command's latest lines: the next arrives within a
            # second, and recording it would split the answer text around it.
            return True
        if event is not None and event.get("type") == "permission_resolved":
            confirm_id = event.get("confirm_id")
            key = str(confirm_id) if confirm_id else None
            if key and key in self._resolved_confirms:
                return False
            if key:
                self._resolved_confirms.add(key)
            self._drop_permission_request(key)
            return True
        if event is not None and event.get("type") == "permission_request":
            confirm_id = event.get("confirm_id")
            if confirm_id and str(confirm_id) in self._resolved_confirms:
                return False
        if event is not None and event.get("type") in _TURN_STATE_TYPES:
            self._turn_state.append(line + "\n\n")
            return True
        merge_type = _mergeable_type(event)
        if merge_type:
            if merge_type != self._open_type:
                self._close_chunk()
                self._open_type = merge_type
            text = event.get("content") or ""
            self._open_chunk.append(text)
            # Sized as it will be sent: JSON escapes non-ASCII text.
            self._open_chunk_bytes += len(json.dumps(text)) - 2
        else:
            self._close_chunk()
            if (
                self.buffer
                and _progress_tick(event)
                and _progress_tick(self._last_event)
            ):
                self._buffer_bytes -= len(self.buffer.pop())
            self._last_event = event
            if self._replace_draft(event, line + "\n\n"):
                return True
            if event is not None and event.get("type") == "context_usage":
                self._drop_frame(self._context_frame)
                self._context_frame = line + "\n\n"
                self._append(self._context_frame)
            else:
                self._append(line + "\n\n")
        if self._buffer_bytes + self._open_chunk_bytes > MAX_REPLAY_BYTES:
            self._trim()
        return True

    def _append(self, frame: str) -> None:
        self.buffer.append(frame)
        self._buffer_bytes += len(frame)

    def _drop_frame(self, frame: Optional[str]) -> None:
        """Remove *frame* (this very object) if the buffer still holds it."""
        if frame is None:
            return
        for i in range(len(self.buffer) - 1, -1, -1):
            if self.buffer[i] is frame:
                self._buffer_bytes -= len(self.buffer.pop(i))
                return

    def _replace_draft(self, event: Optional[dict], frame: str) -> bool:
        """Keep one frame per tool-call draft: each carries the whole text so far.

        Status ticks arrive between a call's drafts and trimming moves frames,
        so the earlier draft is found by looking for it, newest frame first.
        """
        tool = _draft_of(event)
        if tool is None:
            if event is not None and str(event.get("type", "")).startswith("tool_"):
                self._draft_at = None
            return False
        key = (tool, event.get("target"))
        index = None
        if self._draft_at is not None and self._draft_at[0] == key:
            previous = self._draft_at[1]
            index = next(
                (
                    i
                    for i in range(len(self.buffer) - 1, -1, -1)
                    if self.buffer[i] is previous
                ),
                None,
            )
        if index is None:
            self._append(frame)
        else:
            self._buffer_bytes += len(frame) - len(self.buffer[index])
            self.buffer[index] = frame
        self._draft_at = (key, frame)
        if self._buffer_bytes + self._open_chunk_bytes > MAX_REPLAY_BYTES:
            self._trim()
        return True

    def _chunk_frame(self) -> str:
        content = "".join(self._open_chunk)
        event = {"type": self._open_type, "content": content}
        return f"data: {json.dumps(event)}\n\n"

    def _close_chunk(self) -> None:
        if not self._open_chunk:
            return
        self._append(self._chunk_frame())
        self._last_event = {"type": self._open_type}
        self._open_chunk = deque()
        self._open_chunk_bytes = 0
        self._open_type = None

    def _replay_frames(self) -> List[str]:
        frames = self._turn_state + self.buffer
        if self._open_chunk:
            frames.append(self._chunk_frame())
        return frames

    def _trim(self) -> None:
        if not self._trimmed:
            logger.warning(
                "Run %s: replay buffer passed %d bytes; trimming the oldest "
                "progress a re-attaching client would see",
                self.session_id[:8],
                MAX_REPLAY_BYTES,
            )
            self._trimmed = True
            self.buffer.insert(min(1, len(self.buffer)), _TRIMMED_NOTE)
            self._buffer_bytes += len(_TRIMMED_NOTE)
        # Keep the first frame, the note and the newest frame; drop from
        # just after the note.
        while (
            self._buffer_bytes + self._open_chunk_bytes > MAX_REPLAY_BYTES
            and len(self.buffer) > 3
        ):
            self._buffer_bytes -= len(self.buffer.pop(2))
        # One reply text bigger than the cap: keep its end.
        while (
            self._buffer_bytes + self._open_chunk_bytes > MAX_REPLAY_BYTES
            and len(self._open_chunk) > 1
        ):
            self._open_chunk_bytes -= len(json.dumps(self._open_chunk.popleft())) - 2

    def finish(self) -> None:
        """Mark the run complete and close out every live subscriber."""
        self.done.set()
        for q in self.subscribers:
            q.put_nowait(DONE)
        self.subscribers.clear()

    # ── Consumer side (called from subscriber generators) ─────────────
    def subscribe(self) -> asyncio.Queue:
        """Register a subscriber.

        Returns a queue preloaded with the full replay buffer. If the run
        has already finished, a ``DONE`` sentinel is appended so the caller
        drains the history then stops; otherwise the queue stays registered
        to receive live events.
        """
        q: asyncio.Queue = asyncio.Queue()
        for item in self._replay_frames():
            q.put_nowait(_padded(item))
        if self.done.is_set():
            q.put_nowait(DONE)
        else:
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        """Drop a subscriber (e.g. its client disconnected).

        The run keeps going regardless — this only stops fanning events to
        the departed client.
        """
        try:
            self.subscribers.remove(q)
        except ValueError:
            pass


class RunManager:
    """Registry of active chat runs, keyed by session id."""

    def __init__(self):
        self._runs: Dict[str, Run] = {}
        self._when_idle: Optional[Callable[[], None]] = None
        self._refresh: Optional[asyncio.Task] = None

    async def refresh_when_idle(self, stop_agent: Callable[[], None]) -> None:
        """Apply the latest saved launch settings once all current replies finish."""
        if self.active_sessions():
            self._when_idle = stop_agent
            return
        if self._refresh is None or self._refresh.done():
            self._refresh = asyncio.create_task(asyncio.to_thread(stop_agent))
        await asyncio.shield(self._refresh)

    def is_running(self, session_id: str) -> bool:
        return session_id in self._runs

    def get(self, session_id: str) -> Optional[Run]:
        return self._runs.get(session_id)

    def active_sessions(self) -> List[str]:
        """Session ids with a currently-running turn (sidebar source of truth)."""
        return list(self._runs.keys())

    def start(
        self,
        session_id: str,
        make_lifecycle: Callable[[Run], Awaitable[None]],
    ) -> Run:
        """Create a run and launch its detached lifecycle task.

        ``make_lifecycle`` receives the ``Run`` and returns the coroutine
        that drives the producer and emits events via ``run.emit``. The
        coroutine runs to completion regardless of whether any client is
        still attached.

        Raises:
            RuntimeError: if a run is already active for this session. The
                caller (chat router) must guard with ``is_running`` first and
                return 409 — overlapping turns on one session would corrupt
                the cached agent's conversation state.
        """
        if session_id in self._runs:
            raise RuntimeError(
                f"A run is already active for session {session_id[:8]}; "
                "refusing to start an overlapping turn."
            )
        run = Run(session_id)
        self._runs[session_id] = run

        async def _drive() -> None:
            try:
                # A turn queued while the daemon stops must not reacquire the
                # retiring agent. The settings caller handles any stop error.
                if self._refresh is not None and not self._refresh.done():
                    await asyncio.wait({self._refresh})
                await make_lifecycle(run)
            except asyncio.CancelledError:
                logger.info("Run cancelled for session %s", session_id[:8])
                raise
            except Exception:  # pylint: disable=broad-except
                # The lifecycle owns its own user-facing error emission; this
                # is the backstop so a bug there can't wedge the registry.
                logger.exception(
                    "Unhandled error in run lifecycle for session %s",
                    session_id[:8],
                )
            finally:
                run.finish()
                self._runs.pop(session_id, None)
                if not self._runs and self._when_idle is not None:
                    stop, self._when_idle = self._when_idle, None
                    try:
                        await self.refresh_when_idle(stop)
                    except Exception:
                        # The settings request already returned while we were
                        # busy. No retry here should interrupt a new answer.
                        logger.exception(
                            "Could not refresh the idle agent after a settings change"
                        )

        run.task = asyncio.create_task(_drive())
        return run

    def cancel(self, session_id: str) -> bool:
        """Request cancellation of an active run (explicit Stop button).

        Sets the handler's cancelled flag; the producer observes it at its
        next step boundary and tears down. An email-relay turn parked in a
        socket read can't see the flag, so its response is closed too, as
        ``POST /api/chat/cancel`` does. Returns False if no run is active
        for the session.
        """
        run = self._runs.get(session_id)
        if run is None:
            return False
        if run.handler is not None:
            run.handler.cancelled.set()
            run.handler.close_active_relay_response()
        else:
            from gaia.ui.turn_queue import turn_queue

            turn_queue.cancel(session_id)
        return True


# Process-wide singleton used by the chat router and chat helpers.
run_manager = RunManager()
