# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Sessions started by the TUI's agent: each one is its own agent process.

The stdio agent is one process per chat, so a started session is another
``gaia-agent`` process with its own history, index and lock files beside the
parent's. It is driven over the same stdin/stdout lines the TUI uses, and
exits when its turn ends, so an idle one can be opened like any past session.

See docs/plans/multi-session-tasks.mdx.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from gaiapy import session_index

from gaia.agents.tools.session_tools import (
    LIVE_STATES,
    MAX_LISTED_CHATS,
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

logger = get_logger(__name__)

#: How long a stopped or orphaned child gets to exit before it is killed.
EXIT_GRACE_SECONDS = 10.0

_INDEX_STATES = {
    session_index.STATUS_RUNNING: STATE_WORKING,
    session_index.STATUS_WAITING: STATE_WAITING,
    session_index.STATUS_DONE: STATE_DONE,
    session_index.STATUS_FAILED: STATE_FAILED,
}


def agent_command() -> List[str]:
    """The command that starts this same agent on stdio."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "gaiapy.stdio"]


@dataclass
class _Child:
    """One started session this process is running or has run."""

    session_id: str
    title: str
    working_folder: str
    proc: Optional[subprocess.Popen] = None
    state: str = STATE_WORKING
    #: The answer that ended its latest turn.
    report: str = ""
    #: Answers of ended turns the parent has not read yet.
    unread: List[str] = field(default_factory=list)
    stopping: bool = False
    #: The ``needs_confirmation`` event the child is parked on, if any.
    prompt: Optional[Dict[str, Any]] = None
    #: Messages waiting for the running turn to end.
    outbox: List[str] = field(default_factory=list)


class ProcessSessionHost:
    """``SessionHost`` that runs each started session as an agent process.

    *launch_args* returns the flags a child inherits (model, provider, logging),
    read when it starts so it gets the model the parent is on then.
    *permissions* is the parent's live permission state: a child starts in
    the mode the parent is in at that moment, never a higher one.
    """

    def __init__(
        self,
        *,
        history_dir: Path,
        parent_id: str,
        launch_args: Callable[[], List[str]],
        permissions: Any,
        cwd: Optional[str] = None,
        command: Optional[List[str]] = None,
        log_file: Optional[Path] = None,
    ) -> None:
        self._dir = Path(history_dir)
        self._parent_id = parent_id
        self._launch_args = launch_args
        self._permissions = permissions
        self._cwd = os.path.realpath(cwd or os.getcwd())
        self._command = list(command or agent_command())
        self._log_file = log_file
        self._lock = threading.RLock()
        self._children: Dict[str, _Child] = {}

    def _parent_title(self) -> str:
        meta = session_index.read_meta(self._dir, self._parent_id)
        return str((meta or {}).get("title") or "")

    # ── SessionHost ───────────────────────────────────────────────────

    def start(self, title: str, brief: str, working_folder: Optional[str]) -> Dict:
        folder = self._folder_inside_parent(working_folder)
        child = _Child(uuid.uuid4().hex, title, folder)
        with self._lock:
            self._children[child.session_id] = child
            try:
                session_index.create_listing(
                    self._dir,
                    child.session_id,
                    session_index.KIND_CHAT,
                    self._parent_id,
                    title,
                    folder,
                )
                self._spawn(child, brief_message(brief, self._parent_title()))
            except BaseException:
                del self._children[child.session_id]
                (self._dir / f"{child.session_id}.json").unlink(missing_ok=True)
                raise
        return self._row(child)

    def list(self) -> List[Dict]:
        with self._lock:
            rows = {c.session_id: self._row(c) for c in self._children.values()}
        # Sessions a previous run of this chat started are still its children.
        created = {}
        for meta in self._saved_children():
            created[meta["id"]] = meta.get("created_at", 0)
            if meta["id"] not in rows:
                rows[meta["id"]] = _saved_row(meta)
        return sorted(rows.values(), key=lambda r: created.get(r["id"], float("inf")))

    def send(self, session_id: str, message: str) -> str:
        text = followup_message(message, self._parent_title())
        with self._lock:
            child = self._children.get(session_id)
            if child is not None and child.state in LIVE_STATES:
                child.outbox.append(text)
                return "after_current_turn"
            if child is None:
                meta = self._saved_child(session_id)
                # The folder it was started in, checked again: it may be gone.
                folder = self._folder_inside_parent(meta.get("folder") or None)
                # Idle, not working: no process of this host is running it.
                child = _Child(
                    session_id, meta["title"], folder, state=_saved_row(meta)["state"]
                )
                self._children[session_id] = child
        # Outside the lock: its last process may take seconds to exit.
        self._wait_gone(child)
        with self._lock:
            if child.state in LIVE_STATES:
                child.outbox.append(text)
                return "after_current_turn"
            child.stopping = False
            self._spawn(child, text)
        return "new_turn"

    def report(self, session_id: str) -> Dict:
        with self._lock:
            child = self._children.get(session_id)
            if child is not None:
                text = self._unread_text(child)
                return {**self._row(child), "report": text}
        meta = self._saved_child(session_id)
        return {**_saved_row(meta), "report": self._saved_report(session_id)}

    def take_reports(self) -> List[Dict]:
        reports = []
        with self._lock:
            for child in self._children.values():
                if child.unread and child.state not in LIVE_STATES:
                    text = self._unread_text(child)
                    reports.append({**self._row(child), "report": text})
        return reports

    def rename(self, session_id: str, title: str) -> None:
        self._saved_child(session_id)
        session_index.rename_session(self._dir, session_id, title)
        with self._lock:
            if session_id in self._children:
                self._children[session_id].title = title

    def chats(self) -> List[Dict]:
        """Every chat listed beside this one, newest first; eval and scheduled runs left out."""
        metas = [
            meta
            for meta in session_index.read_all(self._dir)
            if meta.get("kind") == session_index.KIND_CHAT
            or meta["id"] == self._parent_id
        ]
        metas.sort(key=lambda m: m.get("updated_at", 0), reverse=True)
        with self._lock:
            live = {c.session_id: c.state for c in self._children.values()}
        return [
            {
                "id": meta["id"],
                "title": meta.get("title") or "",
                "group": meta.get("group") or None,
                "pinned": bool(meta.get("pinned")),
                "state": live.get(meta["id"])
                or _INDEX_STATES.get(meta.get("status"), STATE_STOPPED),
                "current": meta["id"] == self._parent_id,
                "started_by": meta.get("parent") or None,
            }
            for meta in metas[:MAX_LISTED_CHATS]
        ]

    def _listed_chat(self, chat_id: str) -> None:
        meta = session_index.read_meta(self._dir, chat_id)
        if meta is None or not (
            meta.get("kind") == session_index.KIND_CHAT or chat_id == self._parent_id
        ):
            raise SessionHostError(f"No listed session has the id {chat_id!r}.")

    def set_group(self, chat_id: str, group: Optional[str]) -> None:
        self._listed_chat(chat_id)
        session_index.file_session(self._dir, chat_id, group=group or "")

    def set_pinned(self, chat_id: str, pinned: bool) -> None:
        self._listed_chat(chat_id)
        session_index.file_session(self._dir, chat_id, pinned=pinned)

    def rename_chat(self, chat_id: str, title: str) -> None:
        self._listed_chat(chat_id)
        session_index.rename_session(self._dir, chat_id, title)

    def stop(self, session_id: str) -> bool:
        with self._lock:
            child = self._children.get(session_id)
            if child is None:
                self._saved_child(session_id)
                return False
            if child.state not in LIVE_STATES or child.proc is None:
                return False
            child.outbox.clear()
            child.stopping = True
            self._write(child, {"gaia_control": "cancel"})
        return True

    def pump(self, agent: Any) -> None:
        """Show one child's permission prompt in the parent's chat and answer it."""
        with self._lock:
            waiting = [c for c in self._children.values() if c.prompt is not None]
        for child in waiting:
            prompt = child.prompt
            # The parent's own console asks, so the user answers where they are.
            # The parent's full access was never given to this session, so it
            # must not answer for it: the user is asked either way.
            with self._permissions.asking_a_person(agent.console):
                allowed = agent.console.confirm_tool_execution(
                    str(prompt.get("action") or "tool"),
                    {
                        "session": child.title,
                        "request": str(prompt.get("summary") or ""),
                    },
                )
            with self._lock:
                if child.prompt is not prompt:
                    continue
                child.prompt = None
                if child.state == STATE_WAITING:
                    child.state = STATE_WORKING
                self._write(
                    child,
                    {
                        "gaia_control": "tool_decision",
                        "decision": "allow" if allowed else "deny",
                        "confirm_id": prompt.get("confirm_id"),
                    },
                )

    # ── Reports for an idle parent ────────────────────────────────────

    def with_pending_reports(self, query: str) -> str:
        """*query* with the reports that arrived since the parent's last turn in front."""
        reports = self.take_reports()
        if not reports:
            return query
        return f"{report_block(reports)}\n\n[The user's message]\n{query}"

    def close(self) -> None:
        """The parent is exiting: its running children go with it."""
        with self._lock:
            children = list(self._children.values())
        for child in children:
            proc = child.proc
            if proc is None or proc.poll() is not None:
                continue
            try:
                proc.stdin.close()
            except OSError as exc:
                logger.debug("Session %s: closing its stdin: %s", child.session_id, exc)
            try:
                proc.wait(timeout=EXIT_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                logger.warning(
                    "Session %s did not exit with its parent; ending it",
                    child.session_id,
                )
                proc.kill()

    # ── Internals ─────────────────────────────────────────────────────

    @staticmethod
    def _unread_text(child: _Child) -> str:
        """Every answer the parent has not read, else the latest; marks them read."""
        text = "\n\n".join(a for a in child.unread if a) or child.report
        child.unread.clear()
        return text

    def _row(self, child: _Child) -> Dict[str, Any]:
        return {
            "id": child.session_id,
            "title": child.title,
            "state": child.state,
            "report_pending": bool(child.unread),
            "working_folder": child.working_folder,
        }

    def _folder_inside_parent(self, folder: Optional[str]) -> str:
        if not folder:
            return self._cwd
        target = os.path.realpath(os.path.expanduser(folder))
        if not os.path.isdir(target):
            raise SessionHostError(f"{target} is not a folder on this PC.")
        if not _inside(target, self._cwd):
            raise SessionHostError(
                f"{target} is outside the folder this session works in "
                f"({self._cwd}). A started session can only work inside it."
            )
        return target

    def _saved_children(self) -> List[Dict[str, Any]]:
        return [
            meta
            for meta in session_index.read_all(self._dir)
            if meta.get("parent") == self._parent_id
        ]

    def _saved_child(self, session_id: str) -> Dict[str, Any]:
        with self._lock:
            child = self._children.get(session_id)
        if child is not None:
            return {"id": session_id, "title": child.title}
        for meta in self._saved_children():
            if meta["id"] == session_id:
                return meta
        raise SessionHostError(f"{session_id} is not a session you started.")

    def _saved_report(self, session_id: str) -> str:
        path = self._dir / f"{session_id}.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return ""
        for line in reversed(lines):
            if line.strip():
                turn = json.loads(line)
                return str(turn.get("answer") or turn.get("error") or "")
        return ""

    def _spawn(self, child: _Child, first_query: str) -> None:
        argv = [
            *self._command,
            *self._launch_args(),
            "--history-file",
            str(self._dir / f"{child.session_id}.sqlite3"),
            "--session-kind",
            session_index.KIND_CHAT,
            "--parent-session",
            self._parent_id,
            "--session-title",
            child.title,
        ]
        # The parent's mode right now: a child never starts above it.
        if self._permissions.full_access:
            argv.append("--full-access")
        elif self._permissions.accept_edits:
            argv.append("--accept-edits")
        stderr = (
            open(self._log_file, "ab")
            if self._log_file is not None
            else subprocess.DEVNULL
        )
        try:
            child.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr,
                cwd=child.working_folder,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as exc:
            raise SessionHostError(
                f"Could not start the session's agent ({argv[0]}): {exc}."
            ) from exc
        finally:
            if self._log_file is not None:
                stderr.close()
        child.state = STATE_WORKING
        child.prompt = None
        # Watching before the first write: an agent that exits at once is
        # then seen as failed, never left reading as working.
        threading.Thread(
            target=self._read,
            args=(child, child.proc),
            daemon=True,
            name=f"session-{child.session_id[:8]}",
        ).start()
        try:
            self._write(child, {"gaia_query": first_query})
        except SessionHostError:
            child.proc.kill()
            raise

    def _write(self, child: _Child, message: Dict[str, Any]) -> None:
        proc = child.proc
        try:
            proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise SessionHostError(
                f'Session "{child.title}" is no longer running, so it could '
                f"not be told ({exc})."
            ) from exc

    def _wait_gone(self, child: _Child) -> None:
        proc = child.proc
        if proc is None:
            return
        try:
            proc.wait(timeout=EXIT_GRACE_SECONDS)
        except subprocess.TimeoutExpired as exc:
            raise SessionHostError(
                f'Session "{child.title}" is still closing its last turn. '
                "Send the message again in a moment."
            ) from exc

    def _read(self, child: _Child, proc: subprocess.Popen) -> None:
        """Follow one child process's events until it exits."""
        ended = False
        try:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    logger.warning(
                        "Session %s wrote a line that is not an event: %.200s",
                        child.session_id,
                        line.rstrip(),
                    )
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("type")
                with self._lock:
                    if kind == "needs_confirmation":
                        child.prompt = event
                        child.state = STATE_WAITING
                    elif kind in ("final", "error"):
                        # A queued message starts another turn in this process.
                        ended = not self._turn_ended(child, kind, event)
        finally:
            proc.wait()
            with self._lock:
                if child.proc is proc and not ended:
                    child.prompt = None
                    child.state = STATE_STOPPED if child.stopping else STATE_FAILED
                    child.report = (
                        "It was stopped before it answered."
                        if child.stopping
                        else "Its agent exited before it answered "
                        f"(exit code {proc.returncode})."
                    )
                    child.unread.append(child.report)

    def _turn_ended(self, child: _Child, kind: str, event: Dict[str, Any]) -> bool:
        """Record the turn's end; True when a queued message started the next one."""
        child.prompt = None
        if kind == "final":
            child.report = str(event.get("answer") or "")
            child.state = STATE_STOPPED if child.stopping else STATE_DONE
        else:
            child.report = str(event.get("detail") or "")
            child.state = STATE_STOPPED if child.stopping else STATE_FAILED
        child.unread.append(child.report)
        proc = child.proc
        if child.outbox and not child.stopping:
            try:
                self._write(child, {"gaia_query": child.outbox.pop(0)})
            except SessionHostError as exc:
                # No caller on this thread: the report carries the failure.
                logger.error(
                    "Session %s lost a queued message: %s", child.session_id, exc
                )
                child.state = STATE_FAILED
                child.report += f"\n\n(A later message could not be delivered: {exc})"
                return False
            child.state = STATE_WORKING
            return True
        # Nothing more to run: closing stdin lets it exit and free its lock.
        try:
            proc.stdin.close()
        except OSError as exc:
            logger.debug("Session %s: closing its stdin: %s", child.session_id, exc)
        return False


def _inside(target: str, root: str) -> bool:
    """Whether *target* is *root* or under it, the way this OS compares paths."""
    target, root = os.path.normcase(target), os.path.normcase(root)
    try:
        return os.path.commonpath([target, root]) == root
    except ValueError:
        # Different drives have no common path.
        return False


def _saved_row(meta: Dict[str, Any]) -> Dict[str, Any]:
    state = _INDEX_STATES.get(meta.get("status"), STATE_FAILED)
    if state in LIVE_STATES:
        # Its process is not one of ours, so that turn died with its parent.
        state = STATE_STOPPED
    return {
        "id": meta["id"],
        "title": meta.get("title") or "",
        "state": state,
        "report_pending": False,
        "working_folder": meta.get("folder") or None,
    }
