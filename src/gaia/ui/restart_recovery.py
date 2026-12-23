# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Say what a restart, crash or shutdown cut short, instead of losing it.

A chat turn and a document index both run in a server process's memory. When
that process ends mid-way, the database is left with a question that has no
reply, or a document that reads "indexing" forever. This module records a turn
while it runs (:class:`TurnJournal`) and turns whatever an ended process left
unfinished into something the user can see and act on
(:func:`recover_interrupted_work`).

Nothing is re-run: a half-finished turn may already have run tools, and
running them again is not safe. The user is told and can send again.

Each in-progress row names the process that owns it, so this is safe to run
at any time and from any server sharing the database: work whose process is
still alive is left alone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

from gaia.utils.process_owner import owner_is_gone

from .database import ChatDatabase
from .replaced_turns import forget_replaced_turns
from .sse_handler import clean_reply_text

logger = logging.getLogger(__name__)

# MessageBubble.tsx copies the three turn notices; a test keeps them in step.
INTERRUPTED_TURN_NOTICE = (
    "This answer was interrupted when GAIA closed. Send again to retry."
)
CANCELLED_TURN_NOTICE = (
    "This answer was interrupted before it finished. Send again to retry."
)
ENDED_WITHOUT_REPLY_NOTICE = (
    "This answer ended before GAIA could save a reply. Send again to retry."
)
INTERRUPTED_INDEXING_ERROR = (
    "Indexing was interrupted when GAIA closed. Click Retry to index it again."
)

#: How often a running turn's streamed text is written to the database.
PARTIAL_SAVE_INTERVAL = 0.5
#: How often a running server looks for work another, ended server left behind.
SWEEP_INTERVAL = 30.0


def tools_ran_notice(tools: List[str]) -> str:
    """The line a cut-off reply carries about the tools it had started."""
    names = ", ".join(dict.fromkeys(tools))
    return f"Before it stopped, it had started these tools: {names}."


# MessageBubble.tsx reads this header to set the record apart; keep them in step.
COMMANDS_RAN_HEADER = (
    "Before it stopped, it ran these commands, and what they started may "
    "still be running:"
)
_COMMAND_TOOLS = frozenset({"run_shell_command", "run_command"})
#: How much of each command's output the record keeps: its last lines.
_OUTPUT_LINES = 8
_OUTPUT_CHARS = 800


def _output_tail(output: Dict[str, Any]) -> str:
    text = "\n".join(
        part.rstrip()
        for part in (str(output.get("stdout") or ""), str(output.get("stderr") or ""))
        if part.strip()
    )
    tail = "\n".join(text.splitlines()[-_OUTPUT_LINES:])
    return tail[-_OUTPUT_CHARS:]


def commands_ran_notice(steps: List[Dict[str, Any]]) -> str:
    """The commands a cut-off turn ran and the end of what each printed.

    Kept in the reply so the next turn's model knows what is already under way
    (a job started in the background, the run it printed) instead of starting
    it again. Empty when the turn ran no command.
    """
    entries = []
    for step in steps:
        if step.get("type") != "tool" or step.get("tool") not in _COMMAND_TOOLS:
            continue
        output = step.get("commandOutput")
        if isinstance(output, dict) and str(output.get("command") or "").strip():
            entry = "$ " + str(output["command"]).strip()
            tail = _output_tail(output)
            if tail:
                entry += "\n" + tail
        elif str(step.get("command") or "").strip():
            # Cut off while it ran: nothing printed was kept.
            entry = (
                "$ "
                + str(step["command"]).strip()
                + "\n(still running when GAIA closed)"
            )
        else:
            continue
        entries.append(entry)
    if not entries:
        return ""
    body = "\n\n".join(entries)
    fence = "```"
    while fence in body:
        fence += "`"
    return f"{COMMANDS_RAN_HEADER}\n\n{fence}text\n{body}\n{fence}"


def _steps_mark(steps: List[Dict[str, Any]]) -> tuple:
    """What changes when a step starts, gets its arguments or ends.

    A thought growing word by word doesn't change it, so a long turn's steps
    are not written out again on every save.
    """
    # A tool can finish after a later thought was added, so watch it apart.
    tool = next((s for s in reversed(steps) if s.get("type") == "tool"), None)
    return (
        len(steps),
        steps[-1].get("active"),
        tool
        and (
            tool.get("active"),
            "result" in tool,
            "commandOutput" in tool,
            tool.get("detail"),
        ),
    )


class TurnJournal:
    """What one chat turn has shown the user so far, kept in the database.

    Fed every SSE frame the turn emits. ``chunk`` text accumulates and an
    ``answer`` replaces it, which is what the user saw on screen; each
    ``tool_start`` is noted, since a cut-off turn may have changed things. The
    last error the turn showed is kept too, so a turn that ends on an error
    without saving a reply is closed with that error rather than a generic
    notice.

    *steps*, given, returns the steps the turn has shown so far, as
    ``messages.agent_steps`` holds them; they are kept too, so a cut-off turn
    still shows what it ran.

    It writes to this process's unfinished turn in the session (see
    :meth:`ChatDatabase.begin_turn`); with none, it records nothing.
    """

    def __init__(
        self,
        db: ChatDatabase,
        session_id: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        interval: Optional[float] = None,
        steps: Optional[Callable[[], Optional[List[Dict[str, Any]]]]] = None,
    ):
        self._db = db
        self._steps = steps
        self._saved_steps: Optional[tuple] = None
        self._session_id = session_id
        self._question_id = db.own_turn(session_id)
        self._tools: List[str] = []
        self._saved_tools = 0
        self._clock = clock
        self._interval = PARTIAL_SAVE_INTERVAL if interval is None else interval
        self._text = ""
        self._saved = ""
        self._had_text = False
        self._saved_at = clock()
        self._answered = False
        self.error: Optional[str] = None

    def observe(self, sse_data: str) -> None:
        for line in sse_data.splitlines():
            if not line.startswith("data: "):
                continue
            try:
                event = json.loads(line[len("data: ") :])
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "tool_start" and isinstance(event.get("tool"), str):
                self._tools.append(event["tool"])
                continue
            if kind in ("thinking", "status") and event.get("retracts_answer"):
                self._text = ""
            elif kind == "commentary" and self._steps is not None:
                # Those words became a step; kept there, not in the reply too.
                self._text = ""
            content = event.get("content")
            if not isinstance(content, str):
                continue
            if kind == "chunk":
                self._text += content
            elif kind == "answer":
                self._text = content
                self._answered = True
            elif kind in ("error", "agent_error") and content.strip():
                self.error = content
        # The answer's first words are saved at once: a thinking model's
        # last save often holds none.
        first_text = bool(self._text) and not self._had_text
        self._had_text = self._had_text or bool(self._text)
        if first_text or self._clock() - self._saved_at >= self._interval:
            try:
                self.flush()
            except (sqlite3.Error, RuntimeError) as exc:
                # The reply itself still streams and is saved when it ends.
                logger.warning(
                    "Could not save the streamed text of the turn in session "
                    "%s (%s); if GAIA closes before it ends, the text from the "
                    "last save is kept",
                    self._session_id[:8],
                    exc,
                )

    def flush(self) -> None:
        self._saved_at = self._clock()
        if self._question_id is None:
            return
        steps = self._steps() if self._steps else None
        mark = _steps_mark(steps) if steps else None
        new_steps = mark is not None and mark != self._saved_steps
        if (
            self._text != self._saved
            or len(self._tools) != self._saved_tools
            or new_steps
        ):
            # Saved cleaned, as a finished reply is, so leaked JSON never shows.
            self._db.save_turn_partial(
                self._question_id,
                clean_reply_text(self._text),
                self._tools,
                steps if new_steps else None,
            )
            self._saved = self._text
            self._saved_tools = len(self._tools)
            if new_steps:
                self._saved_steps = mark
        else:
            # Still running: a turn cut off later is dated from here.
            self._db.touch_turn(self._question_id)

    def close(self) -> None:
        """End the turn normally. If it saved no reply, keep what it showed:
        its final answer as is, or else its text and why it ended."""
        self.flush()
        if self._question_id is None:
            return
        if self.error:
            notice = self.error
        elif self._answered and self._text.strip():
            notice = ""
        else:
            notice = ENDED_WITHOUT_REPLY_NOTICE
        self._db.close_turn(self._question_id, notice, tools_notice=tools_ran_notice)


def recover_interrupted_work(db: ChatDatabase) -> Dict[str, int]:
    """Close the turns and indexes whose server process has ended.

    Each interrupted turn gets a reply holding what it had streamed and
    :data:`INTERRUPTED_TURN_NOTICE`; each interrupted document is marked failed
    with :data:`INTERRUPTED_INDEXING_ERROR`, which the document library offers
    Retry for. Returns how many of each were closed.
    """
    turns = 0
    for row in db.turns_in_progress():
        if not owner_is_gone(row["owner"]):
            continue
        closed = db.close_turn(
            row["question_id"],
            INTERRUPTED_TURN_NOTICE,
            owner=row["owner"],
            tools_notice=tools_ran_notice,
            steps_notice=commands_ran_notice,
            # Its process ended some unknown time before this ran.
            dated_last_alive=True,
        )
        if closed is not None:
            # The chat list shows it failed and unread, as a turn that errors does.
            db.finish_session_run(row["session_id"], "failed")
            turns += 1
    if db.restore_stranded_messages():
        logger.warning("Put back messages a resend had set aside without ending")
    forget_replaced_turns(db)
    documents = len(db.fail_unfinished_indexing(INTERRUPTED_INDEXING_ERROR))
    if turns or documents:
        logger.info(
            "Closed work an ended GAIA process left unfinished: %d chat "
            "turn(s), %d document index(es)",
            turns,
            documents,
        )
    return {"turns": turns, "documents": documents}


async def sweep_interrupted_work(db: ChatDatabase, interval: float = SWEEP_INTERVAL):
    """Re-run the recovery while this server runs.

    A server that starts while the previous one is still shutting down sees
    that one's turns as live; they are closed here once it has exited.
    """
    while True:
        await asyncio.sleep(interval)
        try:
            recover_interrupted_work(db)
        except Exception:  # pylint: disable=broad-except
            # Keep sweeping: one bad pass must not end recovery for the session.
            logger.exception(
                "Could not check the chat database for work an ended GAIA "
                "process left unfinished; trying again in %ds",
                interval,
            )
