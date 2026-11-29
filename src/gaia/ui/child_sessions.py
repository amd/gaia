# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Sessions started by another session's agent, in the Agent UI.

A child is an ordinary chat with ``parent_session_id`` set. Its turns run
through the same run manager and model line as a typed turn; nobody is
streaming them, and the user attaches by opening the chat. When a child's
turn ends its answer is a report for the parent: handed to a waiting
``wait_for_sessions``, or delivered as a turn in an idle parent.

See docs/plans/multi-session-tasks.mdx.
"""

import asyncio
import concurrent.futures
import sqlite3
from typing import Any, Dict, List, Optional

from gaia.agents.tools.session_tools import (
    MAX_CHILD_SESSIONS,
    MAX_LISTED_CHATS,
    NOUN_CHAT,
    STATE_DONE,
    STATE_FAILED,
    STATE_STOPPED,
    STATE_WAITING,
    STATE_WORKING,
    SessionHostError,
    brief_message,
    followup_message,
    report_block,
)
from gaia.logger import get_logger

from . import followups
from . import permissions as session_permissions
from . import session_environment
from .database import ChatDatabase
from .models import ChatRequest
from .run_manager import run_manager
from .turn_queue import turn_queue

logger = get_logger(__name__)

#: Turns one parent is woken for in a row with nothing typed by the user.
MAX_WAKES_WITHOUT_USER = 8
#: How long a tool call waits for the server's loop to act on it.
_LOOP_CALL_TIMEOUT_S = 60.0

_LAST_RUN_STATES = {
    "done": STATE_DONE,
    "failed": STATE_FAILED,
    "stopped": STATE_STOPPED,
}


class ChildSessions:
    """Starts, lists and steers child sessions, and returns their reports."""

    def __init__(self) -> None:
        self._db: Optional[ChatDatabase] = None
        self._session_locks: Optional[dict] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # Children whose latest turn the user typed: its report never wakes the parent.
        self._user_driven: set = set()
        # Messages for a child whose running turn could not take them.
        self._queued: Dict[str, List[str]] = {}
        self._wakes: Dict[str, int] = {}
        self._waking: set = set()

    def configure(
        self, db: ChatDatabase, session_locks: dict, loop: asyncio.AbstractEventLoop
    ) -> None:
        self._db, self._session_locks, self._loop = db, session_locks, loop

    def shut_down(self, db: ChatDatabase) -> None:
        """The server that owns *db* is stopping: stop serving it."""
        if self._db is db:
            self._db = self._session_locks = self._loop = None

    @property
    def configured(self) -> bool:
        return self._db is not None

    @property
    def db(self) -> ChatDatabase:
        if self._db is None:
            raise RuntimeError(
                "child_sessions.configure() has not run: the Agent UI server "
                "sets it up at startup, so this was called outside a server."
            )
        return self._db

    def call_from_thread(self, coro) -> Any:
        """Run *coro* on the server's loop from an agent thread and return its result."""
        if self._loop is None:
            coro.close()
            raise RuntimeError("child_sessions.configure() has not run.")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=_LOOP_CALL_TIMEOUT_S)
        except concurrent.futures.TimeoutError as exc:
            future.cancel()
            raise SessionHostError(
                "The Agent UI server did not answer within "
                f"{_LOOP_CALL_TIMEOUT_S:g} seconds, so the request was dropped. "
                "Try again."
            ) from exc

    # ── Reading ───────────────────────────────────────────────────────

    def state(self, session: dict) -> str:
        """A session's state, from its run and how its last turn ended."""
        sid = session["id"]
        run = run_manager.get(sid)
        if run is not None:
            handler = run.handler
            if handler is not None and handler.waiting_on():
                return STATE_WAITING
            return STATE_WORKING
        if self._queued.get(sid):
            return STATE_WORKING
        return _LAST_RUN_STATES.get(session.get("last_run_status"), STATE_STOPPED)

    def row(self, session: dict) -> Dict[str, Any]:
        env = self.db.get_session_environment(session["id"])
        return {
            "id": session["id"],
            "title": session["title"],
            "state": self.state(session),
            "report_pending": bool(session.get("report_pending")),
            "working_folder": env["folders"][0] if env["folders"] else None,
        }

    def chats(self, current_id: str) -> List[Dict[str, Any]]:
        """The user's chats for an agent filing them, newest first."""
        return [
            {
                "id": s["id"],
                "title": s["title"],
                "group": s.get("group_name") or None,
                "pinned": bool(s.get("pinned")),
                "state": self.state(s),
                "current": s["id"] == current_id,
                "started_by": s.get("parent_session_id") or None,
            }
            for s in self.db.list_filable_chats(current_id, MAX_LISTED_CHATS)
        ]

    def listed_chat(self, current_id: str, chat_id: str) -> None:
        """Refuse a chat :meth:`chats` would never list, e.g. a private one."""
        if not self.db.is_filable_chat(current_id, chat_id):
            raise SessionHostError(f"No listed chat has the id {chat_id!r}.")

    def children(self, parent_id: str) -> List[Dict[str, Any]]:
        return [self.row(s) for s in self.db.list_child_sessions(parent_id)]

    def child_of(self, parent_id: str, session_id: str) -> dict:
        session = self.db.get_session(session_id)
        if session is None or session.get("parent_session_id") != parent_id:
            raise SessionHostError(f"{session_id} is not a session you started.")
        return session

    def report(self, session_id: str, *, mark_read: bool = True) -> Dict[str, Any]:
        """A session's report: every answer its parent has not read, else its last."""
        session = self.db.get_session(session_id)
        if session is None:
            raise SessionHostError(f"Session {session_id} no longer exists.")
        answers = self.db.read_report(session_id, mark_read=mark_read)
        return {
            "id": session_id,
            "title": session["title"],
            "state": self.state(session),
            "report": "\n\n".join(a for a in answers if a),
        }

    def take_reports(
        self, parent_id: str, *, asked_for: bool = True
    ) -> List[Dict[str, Any]]:
        """Unread reports of the parent's children whose turns have ended.

        Not *asked_for* (a wake nobody called for) leaves out a child whose
        latest turn the user typed: that answer was for the user.
        """
        reports = []
        for session in self.db.list_child_sessions(parent_id):
            if not session.get("report_pending"):
                continue
            if not asked_for and session["id"] in self._user_driven:
                continue
            if self.state(session) in (STATE_WORKING, STATE_WAITING):
                continue
            reports.append(self.report(session["id"]))
        return reports

    # ── Starting and steering (server loop) ───────────────────────────

    async def start_child(
        self, parent_id: str, title: str, brief: str, working_folder: Optional[str]
    ) -> Dict[str, Any]:
        """Create a child of *parent_id* and start its first turn on *brief*."""
        db = self.db
        parent = db.get_session(parent_id)
        if parent is None:
            raise SessionHostError(f"Session {parent_id} no longer exists.")
        if parent.get("parent_session_id"):
            raise SessionHostError(
                "A session that was started by another session cannot start "
                "sessions of its own."
            )
        if len(db.list_child_sessions(parent_id)) >= MAX_CHILD_SESSIONS:
            raise SessionHostError(
                f"This session already started {MAX_CHILD_SESSIONS} sessions, "
                "the most one session may have."
            )
        env = db.get_session_environment(parent_id)
        folders = list(env["folders"])
        if working_folder:
            folders.insert(0, self._folder_inside_parent(env, working_folder))
        # Read before the chat exists, so a failure leaves no chat behind.
        mode = session_permissions.for_session(parent_id).mode
        child = db.create_session(
            title=title,
            model=parent["model"],
            system_prompt=parent.get("system_prompt"),
            private=bool(parent.get("private")),
            agent_type=parent.get("agent_type"),
            device=parent.get("device"),
            mail_provider=parent.get("mail_provider"),
            kind=parent.get("kind"),
            parent_session_id=parent_id,
        )
        try:
            session_permissions.seed_new_session(child["id"], mode)
            db.set_session_environment(
                child["id"],
                folders=_unique(folders),
                withheld=list(env["withheld"]),
                internet_off=env["internet_off"],
            )
            await self.start_turn(
                child["id"],
                brief_message(brief, parent["title"], NOUN_CHAT),
                by_parent=True,
            )
        except BaseException:
            # A session is made whole or not at all.
            session_permissions.forget_session(child["id"])
            db.delete_session(child["id"])
            raise
        logger.info("Session %s started child %s", parent_id[:8], child["id"][:8])
        return self.row(db.get_session(child["id"]))

    def _folder_inside_parent(self, env: dict, folder: str) -> str:
        """*folder* resolved, when the parent itself may use it."""
        try:
            target = str(session_environment.check_folder(folder))
        except session_environment.EnvironmentChangeError as exc:
            raise SessionHostError(str(exc)) from exc
        from ._chat_helpers import _session_working_directory

        scope = list(env["folders"]) or [_session_working_directory()]
        if any(session_environment.within(target, w) for w in env["withheld"]):
            raise SessionHostError(
                f"{target} was removed from this chat, so a session it starts "
                "can't work there."
            )
        if not any(session_environment.within(target, root) for root in scope):
            raise SessionHostError(
                f"{target} is outside the folders this chat may use "
                f"({', '.join(scope)}). A started session can only work inside "
                "them; ask the user to add the folder to this chat first."
            )
        return target

    async def start_turn(
        self, session_id: str, message: str, *, by_parent: bool
    ) -> None:
        """Run *message* as a turn in *session_id* with nobody streaming it."""
        from ._chat_helpers import (
            _run_chat_lifecycle,
            _spawn_background,
            stuck_producer,
            turn_takes_the_line,
        )
        from .routers.chat import _release_after

        db = self.db
        session = db.get_session(session_id)
        if session is None:
            raise SessionHostError(f"Session {session_id} no longer exists.")
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        if (
            stuck_producer(session_id) is not None
            or lock.locked()
            or run_manager.is_running(session_id)
        ):
            raise SessionHostError(
                f'Session "{session["title"]}" is busy with another turn.'
            )
        await lock.acquire()
        try:
            agent_type = session.get("agent_type") or "gaia"
            if turn_takes_the_line(db, session, agent_type):
                from .agent_loop import agent_loop

                agent_loop.yield_to_user()
            db.begin_turn(session_id, message, None)
            request = ChatRequest(
                session_id=session_id,
                message=message,
                stream=True,
                agent_type=agent_type,
            )
            run = run_manager.start(
                session_id, lambda r: _run_chat_lifecycle(r, db, session, request)
            )
        except BaseException:
            lock.release()
            raise
        if by_parent:
            self._user_driven.discard(session_id)

        def _release(_task) -> None:
            stuck = stuck_producer(session_id)
            if stuck is not None:
                # The stopped turn's thread still drives this chat's agent.
                _spawn_background(_release_after(stuck, lock))
            else:
                lock.release()

        run.task.add_done_callback(_release)

    async def send(self, parent_id: str, session_id: str, message: str) -> str:
        """Hand *message* from the parent to its child; see ``SessionHost.send``."""
        session = self.child_of(parent_id, session_id)
        parent = self.db.get_session(parent_id) or {}
        text = followup_message(message, parent.get("title") or "", NOUN_CHAT)
        if run_manager.is_running(session_id):
            delivered = await asyncio.to_thread(followups.deliver, session_id, text)
            if delivered:
                self._user_driven.discard(session_id)
                return "running_turn"
            # Still in line, or its agent takes no follow-ups: next turn.
            self._queued.setdefault(session_id, []).append(text)
            if not run_manager.is_running(session_id):
                # Its turn ended while the message was on its way.
                await self._start_queued(session_id)
            return "after_current_turn"
        await self.start_turn(session["id"], text, by_parent=True)
        return "new_turn"

    def stop(self, session_id: str) -> bool:
        """Stop a session's running or queued turn, as ``/api/chat/cancel`` does."""
        from ._chat_helpers import _active_sse_handlers

        self._queued.pop(session_id, None)
        handler = _active_sse_handlers.get(session_id)
        if handler is not None:
            handler.cancelled.set()
            turn_queue.cancel(session_id)
            handler.close_active_relay_response()
            return True
        return turn_queue.cancel(session_id)

    # ── Hooks ─────────────────────────────────────────────────────────

    def note_user_turn(self, session_id: str) -> None:
        """The user typed into *session_id*."""
        self._wakes.pop(session_id, None)
        self._user_driven.add(session_id)

    def forget(self, session_id: str) -> None:
        """Drop a deleted session's bookkeeping."""
        self._wakes.pop(session_id, None)
        self._queued.pop(session_id, None)
        self._user_driven.discard(session_id)

    def on_run_finished(self, db: ChatDatabase, session_id: str) -> None:
        """A turn in *session_id* has ended (server loop, inside the run's task).

        *db* is the turn's own database: a turn of another server instance in
        this process is not this service's to follow. Called from the turn's
        ``finally``: it must not replace the turn's own error, so a database
        failure here is logged and the report is lost.
        """
        if self._db is None or db is not self._db:
            return
        try:
            session = self._db.get_session(session_id)
            if session is None:
                return
            parent_id = session.get("parent_session_id")
            if parent_id:
                self._db.add_pending_report(session_id)
        except sqlite3.Error as exc:
            logger.error(
                "Could not record that session %s's turn ended, so its report "
                "will not reach the session that started it: %s",
                session_id[:8],
                exc,
            )
            return
        from ._chat_helpers import _spawn_background

        # After the run's task is gone, so the session reads as free.
        _spawn_background(self._settle(session_id, parent_id))

    async def _settle(self, session_id: str, parent_id: Optional[str]) -> None:
        try:
            if await self._start_queued(session_id):
                return
            await self._wake(parent_id or session_id)
        except Exception:  # pylint: disable=broad-except
            # A background task: nothing above it could report this.
            logger.exception(
                "Could not deliver the reports of session %s's children",
                (parent_id or session_id)[:8],
            )

    async def _start_queued(self, session_id: str) -> bool:
        """Run the session's next queued message once it is free; True if one started.

        The message leaves the queue only once its turn has started.
        """
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            pass
        queued = self._queued.get(session_id)
        if not queued or run_manager.is_running(session_id):
            return False
        if self.db.get_session(session_id) is None:
            self._queued.pop(session_id, None)
            return False
        text = queued[0]
        await self.start_turn(session_id, text, by_parent=True)
        if queued and queued[0] is text:
            queued.pop(0)
        return True

    async def _wake(self, parent_id: str) -> None:
        """Deliver ended children's reports as a turn in an idle parent."""
        db = self.db
        if parent_id in self._waking:
            return
        self._waking.add(parent_id)
        try:
            lock = self._session_locks.setdefault(parent_id, asyncio.Lock())
            # Wait out a turn the parent is in, then judge what is true now.
            async with lock:
                pass
            if db.get_session(parent_id) is None or run_manager.is_running(parent_id):
                return
            children = db.list_child_sessions(parent_id)
            if any(self.state(c) in (STATE_WORKING, STATE_WAITING) for c in children):
                return
            if not any(
                c.get("report_pending") and c["id"] not in self._user_driven
                for c in children
            ):
                return
            if self._wakes.get(parent_id, 0) >= MAX_WAKES_WITHOUT_USER:
                logger.info(
                    "Session %s was woken %d times with nothing from the user; "
                    "its children's reports wait to be read",
                    parent_id[:8],
                    MAX_WAKES_WITHOUT_USER,
                )
                return
            reports = self.take_reports(parent_id, asked_for=False)
            try:
                await self.start_turn(
                    parent_id, report_block(reports, NOUN_CHAT), by_parent=False
                )
            except BaseException:
                for child in children:
                    db.set_pending_reports(child["id"], child["report_pending"])
                raise
            self._wakes[parent_id] = self._wakes.get(parent_id, 0) + 1
        finally:
            self._waking.discard(parent_id)


def _unique(paths: List[str]) -> List[str]:
    seen, out = set(), []
    for path in paths:
        if path not in seen:
            seen.add(path)
            out.append(path)
    return out


child_sessions = ChildSessions()


class UiSessionHost:
    """``SessionHost`` for one Agent UI chat; called from its agent's thread."""

    #: The Agent UI calls a session a chat everywhere the user reads.
    noun = NOUN_CHAT

    def __init__(self, parent_id: str, service: ChildSessions = child_sessions):
        self._parent_id = parent_id
        self._service = service

    def start(self, title: str, brief: str, working_folder: Optional[str]) -> Dict:
        return self._service.call_from_thread(
            self._service.start_child(self._parent_id, title, brief, working_folder)
        )

    def list(self) -> List[Dict]:
        return self._service.children(self._parent_id)

    def send(self, session_id: str, message: str) -> str:
        return self._service.call_from_thread(
            self._service.send(self._parent_id, session_id, message)
        )

    def report(self, session_id: str) -> Dict:
        self._service.child_of(self._parent_id, session_id)
        return self._service.report(session_id)

    def take_reports(self) -> List[Dict]:
        return self._service.take_reports(self._parent_id)

    def rename(self, session_id: str, title: str) -> None:
        self._service.child_of(self._parent_id, session_id)
        self._service.db.update_session(session_id, title=title, title_is_custom=True)

    def stop(self, session_id: str) -> bool:
        self._service.child_of(self._parent_id, session_id)

        async def _stop() -> bool:
            return self._service.stop(session_id)

        return self._service.call_from_thread(_stop())

    def pump(self, agent: Any) -> None:
        """Nothing to serve: a child's prompts are answered in its own chat."""

    def chats(self) -> List[Dict]:
        return self._service.chats(self._parent_id)

    def set_group(self, chat_id: str, group: Optional[str]) -> None:
        self._service.listed_chat(self._parent_id, chat_id)
        self._service.db.set_session_group(chat_id, group)

    def set_pinned(self, chat_id: str, pinned: bool) -> None:
        self._service.listed_chat(self._parent_id, chat_id)
        self._service.db.set_session_pinned(chat_id, pinned)

    def rename_chat(self, chat_id: str, title: str) -> None:
        self._service.listed_chat(self._parent_id, chat_id)
        self._service.db.update_session(chat_id, title=title, title_is_custom=True)


def host_for(session_id: Optional[str]) -> Optional[UiSessionHost]:
    """The session host a chat's agent gets; None for a chat that may start none."""
    if not session_id or not child_sessions.configured:
        return None
    session = child_sessions.db.get_session(session_id)
    if session is None or session.get("parent_session_id"):
        return None
    return UiSessionHost(session_id)
