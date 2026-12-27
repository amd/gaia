# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
GoalStore: Structured store for agent goals and tasks.

Separate from MemoryStore (knowledge base) because goals/tasks are
operational work-queue state — they need relational hierarchy, explicit
state transitions, and must never be rewritten by LLM consolidation.

Single database (~/.gaia/goals.db) with two tables:
- goals: High-level objectives with source, approval, and priority tracking
- tasks: Discrete, completable steps belonging to a goal

Goal state machine:

    [agent_inferred] ──► pending_approval ──► queued ──► in_progress ──► completed
                                          └──► rejected               └──► failed
    [user / scheduled] ─────────────────► queued                     └──► cancelled
                                               └──► cancelled

Task state machine:

    queued ──► in_progress ──► completed
         └──► blocked ──────► in_progress (unblocked)
                          └──► failed
                          └──► cancelled

Thread-safe via threading.Lock.
"""

import json
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Literal, Optional, get_args
from uuid import uuid4

from gaia.utils.sqlite_wal import enable_wal

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Type aliases
# ---------------------------------------------------------------------------

GoalStatus = Literal[
    "pending_approval",  # agent-inferred; awaiting user approve/reject
    "queued",  # approved and waiting to start
    "in_progress",  # agent is actively working on this goal
    "completed",  # all tasks done successfully
    "failed",  # attempted but could not complete
    "rejected",  # user declined the agent-inferred goal
    "cancelled",  # abandoned after being queued or in-progress
]

TaskStatus = Literal[
    "queued",  # waiting to start
    "in_progress",  # currently executing
    "completed",  # done successfully
    "failed",  # could not complete
    "blocked",  # waiting on a dependency or external resource
    "cancelled",  # abandoned before completion
]

GoalSource = Literal[
    "user",  # set explicitly by the user
    "agent_inferred",  # agent observed context and inferred this goal
    "agent_scheduled",  # follow-up created by the agent from a completed goal
]

AgentMode = Literal[
    "manual",  # no autonomous activity — chat only
    "goal_driven",  # execute user-approved goals in background
    "autonomous",  # agent creates and executes its own goals
]

Priority = Literal["low", "medium", "high"]

Action = Literal[
    "file_write",
    "file_read",
    "shell_exec",
    "web_fetch",
    "api_call",
    "other",
]

Risk = Literal["low", "medium", "high", "critical"]

#: What ``set_loop_state(goal_outcome=...)`` may report; "" means not finished.
GOAL_OUTCOMES = frozenset({"", "done", "failed"})

_GOAL_STATUSES = frozenset(get_args(GoalStatus))
_TASK_STATUSES = frozenset(get_args(TaskStatus))


def is_damaged_store_error(exc: BaseException) -> bool:
    """Whether SQLite could not read the goal store file as a database at all.

    "file is not a database" and "database disk image is malformed" are plain
    ``DatabaseError``; a locked file is an ``OperationalError`` and clears once
    the other user lets go, so it is not damage.
    """
    return type(exc) is sqlite3.DatabaseError  # pylint: disable=unidiomatic-typecheck


def _require_status(status: str, allowed: frozenset, kind: str) -> None:
    """Raise when ``status`` is not one the store's state machine knows."""
    if status not in allowed:
        raise ValueError(
            f"unknown {kind} status {status!r}; expected one of {sorted(allowed)}"
        )


class GoalTransitionError(ValueError):
    """A goal transition was asked of a goal in a state it does not apply to."""

    def __init__(
        self, goal_id: str, action: str, current: str, allowed_from: tuple
    ) -> None:
        self.goal_id = goal_id
        self.action = action
        self.current = current
        super().__init__(
            f"cannot {action} goal {goal_id}: it is {current!r}; {action} "
            f"applies only to a goal that is "
            f"{' or '.join(repr(s) for s in allowed_from)}"
        )


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


def _humanize_action(action: str) -> str:
    """``index_workspace`` -> ``Index workspace``; prose actions pass through."""
    if " " in action or "_" not in action:
        return action
    words = action.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


@dataclass
class Proposal:
    """A proactive proposal submitted by on_first_run or on_heartbeat."""

    action: str
    rationale: str
    action_class: Action = "other"
    risk: Risk = "medium"

    def to_dict(self) -> Dict[str, str]:
        return {
            "action": self.action,
            "rationale": self.rationale,
            "action_class": self.action_class,
            "risk": self.risk,
        }


@dataclass
class Task:
    """A discrete, completable step belonging to a goal."""

    id: str
    goal_id: str
    description: str
    status: TaskStatus
    order_index: int
    result: Optional[str]
    created_at: str
    updated_at: str


@dataclass
class Goal:
    """A high-level objective the agent should work toward."""

    id: str
    title: str
    description: str
    status: GoalStatus
    source: GoalSource
    #: Minimum agent mode required to auto-execute this goal.
    mode_required: AgentMode
    #: True once the user (or "always accept" rule) has approved execution.
    approved_for_auto: bool
    priority: Priority
    progress_notes: str
    created_at: str
    updated_at: str
    tasks: List[Task] = field(default_factory=list)
    #: Background runs that ended without the goal finished or failed.
    attempts: int = 0
    #: Epoch seconds before which the goal is not run again; None runs it now.
    retry_at: Optional[float] = None
    #: Background runs in a row that ended asking to check back later.
    check_backs: int = 0


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER NOT NULL,
    migrated_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS goals (
    id                TEXT    PRIMARY KEY,
    title             TEXT    NOT NULL,
    description       TEXT    NOT NULL,
    status            TEXT    NOT NULL DEFAULT 'pending_approval',
    source            TEXT    NOT NULL DEFAULT 'user',
    mode_required     TEXT    NOT NULL DEFAULT 'goal_driven',
    approved_for_auto INTEGER NOT NULL DEFAULT 0,
    priority          TEXT    NOT NULL DEFAULT 'medium',
    progress_notes    TEXT    NOT NULL DEFAULT '',
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL,
    attempts          INTEGER NOT NULL DEFAULT 0,
    retry_at          REAL,
    check_backs       INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_goals_status    ON goals(status);
CREATE INDEX IF NOT EXISTS idx_goals_source    ON goals(source);
CREATE INDEX IF NOT EXISTS idx_goals_approved  ON goals(approved_for_auto, status);
CREATE INDEX IF NOT EXISTS idx_goals_priority  ON goals(priority, status);

CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT    PRIMARY KEY,
    goal_id     TEXT    NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
    description TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'queued',
    order_index INTEGER NOT NULL DEFAULT 0,
    result      TEXT,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_goal_id ON tasks(goal_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status  ON tasks(status);
"""

_SCHEMA_VERSION = 1

#: Columns added after the first schema, each with its ALTER TABLE.
_ADDED_GOAL_COLUMNS = {
    "attempts": "ALTER TABLE goals ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
    "retry_at": "ALTER TABLE goals ADD COLUMN retry_at REAL",
    "check_backs": "ALTER TABLE goals ADD COLUMN check_backs INTEGER NOT NULL DEFAULT 0",
}


# ---------------------------------------------------------------------------
# GoalStore
# ---------------------------------------------------------------------------


_SERVER_WAIT = "Waiting for the model server: "
_LIMIT_WAIT = "Not run: "


def _run_note(progress: str, note: str) -> str:
    """Replace only temporary reasons at the end of the saved progress."""
    # The notes field also holds free text. Match the spending.limit_refusal
    # notice used by existing clients, not arbitrary steps starting "Not run:".
    pending = (_SERVER_WAIT, _LIMIT_WAIT + "This month's cloud chats have cost about $")
    while progress:
        earlier, _, last = progress.rpartition("\n")
        if not last.startswith(pending):
            break
        progress = earlier
    return f"{progress}\n{note}" if progress else note


class GoalStore:
    """Structured store for agent goals and tasks with hierarchy and state tracking.

    Goals are high-level objectives; tasks are discrete ordered steps within a goal.

    This store is intentionally separate from MemoryStore so the LLM cannot
    rewrite work-queue state during consolidation the way it rewrites knowledge.

    Usage::

        store = GoalStore()

        # User sets a goal
        goal = store.create_goal("Refactor auth module", "...", source="user")
        store.add_task(goal.id, "Extract JWT validation class", order_index=0)
        store.add_task(goal.id, "Write unit tests",             order_index=1)
        store.add_task(goal.id, "Update API docs",              order_index=2)

        # Agent loop: get what to work on
        for goal in store.get_actionable_goals():
            task = store.get_next_task(goal.id)
            store.update_task_status(task.id, "in_progress")
            # ... do work ...
            store.update_task_status(task.id, "completed", result="Done.")
            if store.is_goal_complete(goal.id):
                store.update_goal_status(goal.id, "completed")
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        if db_path is None:
            from gaia.config import gaia_home

            db_path = gaia_home() / "goals.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(
                str(self._db_path),
                check_same_thread=False,
                detect_types=sqlite3.PARSE_DECLTYPES,
            )
            self._conn.row_factory = sqlite3.Row
            enable_wal(self._conn)
            self._conn.execute("PRAGMA foreign_keys=ON")
        return self._conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._get_conn()
            conn.executescript(_SCHEMA_SQL)
            have = {r["name"] for r in conn.execute("PRAGMA table_info(goals)")}
            for column, ddl in _ADDED_GOAL_COLUMNS.items():
                if column not in have:
                    conn.execute(ddl)
            conn.commit()
            row = conn.execute(
                "SELECT version FROM schema_version ORDER BY migrated_at DESC LIMIT 1"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO schema_version(version, migrated_at) VALUES (?, ?)",
                    (_SCHEMA_VERSION, _now_iso()),
                )
                conn.commit()

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        return Task(
            id=row["id"],
            goal_id=row["goal_id"],
            description=row["description"],
            status=row["status"],
            order_index=row["order_index"],
            result=row["result"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_goal(self, row: sqlite3.Row, include_tasks: bool = True) -> Goal:
        goal = Goal(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            status=row["status"],
            source=row["source"],
            mode_required=row["mode_required"],
            approved_for_auto=bool(row["approved_for_auto"]),
            priority=row["priority"],
            progress_notes=row["progress_notes"] or "",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            attempts=row["attempts"],
            retry_at=row["retry_at"],
            check_backs=row["check_backs"],
        )
        if include_tasks:
            goal.tasks = self._get_tasks_unlocked(goal.id)
        return goal

    def _get_tasks_unlocked(self, goal_id: str) -> List[Task]:
        """Fetch tasks without acquiring the lock (caller must hold it)."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM tasks WHERE goal_id = ? ORDER BY order_index ASC",
            (goal_id,),
        ).fetchall()
        return [self._row_to_task(r) for r in rows]

    # ------------------------------------------------------------------
    # Goal CRUD
    # ------------------------------------------------------------------

    def create_goal(
        self,
        title: str,
        description: str,
        source: GoalSource = "user",
        mode_required: AgentMode = "goal_driven",
        priority: Priority = "medium",
        approved_for_auto: bool = False,
    ) -> Goal:
        """Create a new goal and return it.

        - ``source="user"`` → status starts as ``queued``, auto-approved.
        - ``source="agent_inferred"`` → status starts as ``pending_approval``,
          not approved until the user explicitly accepts.
        - ``source="agent_scheduled"`` → status starts as ``queued``,
          inherits approval from the parent goal that spawned it.
        """
        goal_id = str(uuid4())
        now = _now_iso()

        if source == "agent_inferred":
            status: GoalStatus = "pending_approval"
            approved_for_auto = False
        else:
            status = "queued"
            if source == "user":
                approved_for_auto = True  # user intent is implicit approval

        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """INSERT INTO goals
                   (id, title, description, status, source, mode_required,
                    approved_for_auto, priority, progress_notes, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)""",
                (
                    goal_id,
                    title,
                    description,
                    status,
                    source,
                    mode_required,
                    int(approved_for_auto),
                    priority,
                    now,
                    now,
                ),
            )
            conn.commit()

        logger.debug(
            "[GoalStore] created goal %s (%r) source=%s status=%s",
            goal_id,
            title,
            source,
            status,
        )
        goal = self.get_goal(goal_id)
        if goal is None:
            raise RuntimeError(f"goal {goal_id} not found immediately after creation")
        return goal

    def get_goal(self, goal_id: str) -> Optional[Goal]:
        """Return a goal by ID, with its tasks, or None if not found."""
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT * FROM goals WHERE id = ?", (goal_id,)
            ).fetchone()
            return self._row_to_goal(row) if row else None

    def list_goals(
        self,
        status: Optional[GoalStatus] = None,
        source: Optional[GoalSource] = None,
        approved_only: bool = False,
        include_tasks: bool = True,
    ) -> List[Goal]:
        """Return goals matching optional filters, ordered by priority then age."""
        clauses: List[str] = []
        params: List = []

        if status:
            clauses.append("status = ?")
            params.append(status)
        if source:
            clauses.append("source = ?")
            params.append(source)
        if approved_only:
            clauses.append("approved_for_auto = 1")

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT * FROM goals {where} "
            "ORDER BY CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, "
            "created_at ASC"
        )

        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_goal(r, include_tasks=include_tasks) for r in rows]

    def update_goal_status(
        self,
        goal_id: str,
        status: GoalStatus,
        progress_notes: Optional[str] = None,
    ) -> Optional[Goal]:
        """Update a goal's status and optionally append progress notes.

        Moving a goal back to ``queued`` from another status starts a fresh
        retry budget: the unfinished-run and check-back counts and any pause
        are cleared, so a re-queued goal gets the full number of tries again.
        A status update that leaves the goal ``queued`` (a progress note, for
        instance) keeps the counts it has.

        Raises:
            ValueError: ``status`` is not a ``GoalStatus``.
        """
        _require_status(status, _GOAL_STATUSES, "goal")
        now = _now_iso()
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT status FROM goals WHERE id=?", (goal_id,)
            ).fetchone()
            if row is None:
                return None
            if status == "queued" and row["status"] != "queued":
                conn.execute(
                    "UPDATE goals SET status=?, attempts=0, check_backs=0, "
                    "retry_at=NULL, progress_notes=COALESCE(?, progress_notes), "
                    "updated_at=? "
                    "WHERE id=?",
                    (status, progress_notes, now, goal_id),
                )
            else:
                conn.execute(
                    "UPDATE goals SET status=?, progress_notes=COALESCE(?, progress_notes), updated_at=? WHERE id=?",
                    (status, progress_notes, now, goal_id),
                )
            conn.commit()
        return self.get_goal(goal_id)

    def _transition_goal(
        self,
        goal_id: str,
        action: str,
        allowed_from: tuple,
        status: GoalStatus,
        approve: bool = False,
        reset_budget: bool = False,
    ) -> Optional[Goal]:
        """Move a goal to ``status`` only from one of ``allowed_from``, atomically.

        A goal already in ``status`` is returned unchanged (with ``approve``,
        it is also marked approved). ``reset_budget`` clears the run and
        check-back counts and any retry pause on the move. Returns None when
        the goal does not exist.

        Raises:
            GoalTransitionError: the goal exists but is in another state.
        """
        now = _now_iso()
        placeholders = ",".join("?" * len(allowed_from))
        approval = ", approved_for_auto=1" if approve else ""
        if reset_budget:
            approval += ", attempts=0, check_backs=0, retry_at=NULL"
        with self._lock:
            conn = self._get_conn()
            cursor = conn.execute(
                f"UPDATE goals SET status=?{approval}, updated_at=? "
                f"WHERE id=? AND status IN ({placeholders})",
                (status, now, goal_id, *allowed_from),
            )
            conn.commit()
            if cursor.rowcount == 0:
                row = conn.execute(
                    "SELECT status, approved_for_auto FROM goals WHERE id=?",
                    (goal_id,),
                ).fetchone()
                if row is None:
                    return None
                if row["status"] != status:
                    raise GoalTransitionError(
                        goal_id, action, row["status"], allowed_from
                    )
                # Repeating the action (a double click) is a no-op, not a conflict.
                if approve and not row["approved_for_auto"]:
                    conn.execute(
                        "UPDATE goals SET approved_for_auto=1, updated_at=? WHERE id=?",
                        (now, goal_id),
                    )
                    conn.commit()
        logger.debug("[GoalStore] %s goal %s -> %s", action, goal_id, status)
        return self.get_goal(goal_id)

    def approve_goal(self, goal_id: str) -> Optional[Goal]:
        """Approve a goal awaiting approval: move to queued and set approved_for_auto.

        Approving a goal that is already queued just marks it approved.
        Returns None when the goal does not exist.

        Raises:
            GoalTransitionError: the goal is in any other state — a rejected,
                cancelled or finished goal is never re-queued.
        """
        return self._transition_goal(
            goal_id, "approve", ("pending_approval",), "queued", approve=True
        )

    def reject_goal(self, goal_id: str) -> Optional[Goal]:
        """Reject a goal awaiting approval.

        Raises:
            GoalTransitionError: the goal is neither ``pending_approval`` nor
                already ``rejected``.
        """
        return self._transition_goal(
            goal_id, "reject", ("pending_approval",), "rejected"
        )

    def cancel_goal(self, goal_id: str) -> Optional[Goal]:
        """Cancel a queued or in-progress goal.

        Raises:
            GoalTransitionError: the goal is neither queued, in progress, nor
                already ``cancelled``.
        """
        return self._transition_goal(
            goal_id, "cancel", ("queued", "in_progress"), "cancelled"
        )

    def retry_goal(self, goal_id: str) -> Optional[Goal]:
        """Queue a failed goal again with a fresh retry budget.

        Retrying a goal that is already queued just returns it, so a double
        click can't reset a goal that has started running again.

        Raises:
            GoalTransitionError: the goal is neither failed nor already queued.
        """
        return self._transition_goal(
            goal_id, "retry", ("failed",), "queued", reset_budget=True
        )

    def delete_goal(self, goal_id: str) -> bool:
        """Hard-delete a goal and all its tasks (CASCADE). Returns True if deleted."""
        with self._lock:
            conn = self._get_conn()
            cursor = conn.execute("DELETE FROM goals WHERE id=?", (goal_id,))
            conn.commit()
        return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Task CRUD
    # ------------------------------------------------------------------

    def add_task(
        self,
        goal_id: str,
        description: str,
        order_index: int = 0,
    ) -> Task:
        """Add a task to an existing goal. New tasks start as ``queued``."""
        task_id = str(uuid4())
        now = _now_iso()
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """INSERT INTO tasks
                   (id, goal_id, description, status, order_index, result, created_at, updated_at)
                   VALUES (?, ?, ?, 'queued', ?, NULL, ?, ?)""",
                (task_id, goal_id, description, order_index, now, now),
            )
            conn.execute("UPDATE goals SET updated_at=? WHERE id=?", (now, goal_id))
            conn.commit()
        task = self.get_task(task_id)
        if task is None:
            raise RuntimeError(f"task {task_id} not found immediately after creation")
        return task

    def get_task(self, task_id: str) -> Optional[Task]:
        """Return a task by ID or None."""
        with self._lock:
            conn = self._get_conn()
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return self._row_to_task(row) if row else None

    def update_task_status(
        self,
        task_id: str,
        status: TaskStatus,
        result: Optional[str] = None,
    ) -> Optional[Task]:
        """Update a task's status and optionally record the outcome.

        Raises:
            ValueError: ``status`` is not a ``TaskStatus``.
        """
        _require_status(status, _TASK_STATUSES, "task")
        now = _now_iso()
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE tasks SET status=?, result=COALESCE(?, result), updated_at=? WHERE id=?",
                (status, result, now, task_id),
            )
            conn.execute(
                "UPDATE goals SET updated_at=? "
                "WHERE id=(SELECT goal_id FROM tasks WHERE id=?)",
                (now, task_id),
            )
            conn.commit()
        return self.get_task(task_id)

    # ------------------------------------------------------------------
    # Agent-loop helpers
    # ------------------------------------------------------------------

    def get_pending_approval(self) -> List[Goal]:
        """Goals waiting for the user to approve or reject."""
        return self.list_goals(status="pending_approval")

    def propose(
        self,
        proposal: "Proposal",
        proposer: str = "agent",
        source: GoalSource = "agent_inferred",
        priority: Priority = "medium",
    ) -> Optional[Goal]:
        """Submit a proactive proposal to GoalStore as pending approval.

        Every proposal lands in ``pending_approval`` and must be explicitly
        approved by the user before execution, regardless of risk tier
        (docs/spec/autonomous-agent-mode.md §6.3/§6.5). ``risk`` is stored as
        signal for the approving user but never gates execution.
        Returns the created Goal; DB errors propagate as ``sqlite3.Error``.
        """
        now = _now_iso()
        goal_id = str(uuid4())

        # Spec §6.3: agent_inferred → pending_approval is the only entry path.
        status = "pending_approval"
        approved = False

        description = f"[{source}] {proposal.rationale}"
        source_label = source

        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """INSERT INTO goals
                   (id, title, description, status, source, mode_required,
                    approved_for_auto, priority, progress_notes, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    goal_id,
                    f"Proposal: {_humanize_action(proposal.action)}",
                    description,
                    status,
                    source_label,
                    "goal_driven",
                    int(approved),
                    priority,
                    json.dumps({**proposal.to_dict(), "proposer": proposer}),
                    now,
                    now,
                ),
            )
            conn.commit()
        logger.debug(
            "[GoalStore] proposal %s → goal %s (status=%s)",
            proposal.action,
            goal_id,
            status,
        )
        return self.get_goal(goal_id)

    def get_actionable_goals(self) -> List[Goal]:
        """Approved goals that are queued or in-progress — ready for the agent loop.

        A goal waiting out the pause after an unfinished run is left out until
        its ``retry_at``. Ordered by priority (high → medium → low) then
        creation time (oldest first).
        """
        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(
                """SELECT * FROM goals
                   WHERE approved_for_auto = 1
                     AND status IN ('queued', 'in_progress')
                     AND (retry_at IS NULL OR retry_at <= ?)
                   ORDER BY
                     CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                     created_at ASC""",
                (time.time(),),
            ).fetchall()
            return [self._row_to_goal(r) for r in rows]

    def record_unfinished_run(
        self, goal_id: str, note: str, *, max_tries: int, first_wait_s: float
    ) -> Optional[Goal]:
        """Count a background run that ended with *goal_id* neither done nor failed.

        The goal waits ``first_wait_s``, doubling after each run, before it is
        run again; the ``max_tries``-th such run fails it with *note* as the
        reason. It also ends a run of check-backs. A goal no longer queued or
        in progress is left alone.
        """
        now = _now_iso()
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT attempts FROM goals WHERE id=? "
                "AND status IN ('queued', 'in_progress')",
                (goal_id,),
            ).fetchone()
            if row is None:
                return None
            tries = row["attempts"] + 1
            if tries >= max_tries:
                conn.execute(
                    "UPDATE goals SET status='failed', attempts=?, check_backs=0, "
                    "retry_at=NULL, progress_notes=?, updated_at=? WHERE id=? "
                    "AND status IN ('queued', 'in_progress')",
                    (
                        tries,
                        f"Stopped after {tries} tries without finishing. The "
                        f"last try said: {note}",
                        now,
                        goal_id,
                    ),
                )
            else:
                wait = first_wait_s * 2 ** (tries - 1)
                conn.execute(
                    "UPDATE goals SET attempts=?, check_backs=0, retry_at=?, "
                    "progress_notes=?, updated_at=? WHERE id=? "
                    "AND status IN ('queued', 'in_progress')",
                    (
                        tries,
                        time.time() + wait,
                        f"Try {tries} of {max_tries} didn't finish; trying again "
                        f"in about {max(1, round(wait / 60))} min. It said: {note}",
                        now,
                        goal_id,
                    ),
                )
            conn.commit()
        return self.get_goal(goal_id)

    def defer_goal(
        self,
        goal_id: str,
        wait_s: int,
        note: str,
        *,
        max_check_backs: Optional[int] = None,
    ) -> Optional[Goal]:
        """Hold a queued goal *wait_s* seconds without counting a try.

        Each hold in a row is counted. With *max_check_backs*, the hold that
        reaches it fails the goal as stalled instead, with *note* as the last
        reason, so a goal that only ever checks back doesn't run forever. A
        goal no longer queued or in progress is left alone.
        """
        now = _now_iso()
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT check_backs FROM goals WHERE id=? "
                "AND status IN ('queued', 'in_progress')",
                (goal_id,),
            ).fetchone()
            if row is None:
                return None
            check_backs = row["check_backs"] + 1
            if max_check_backs is not None and check_backs >= max_check_backs:
                conn.execute(
                    "UPDATE goals SET status='failed', check_backs=?, retry_at=NULL, "
                    "progress_notes=?, updated_at=? WHERE id=? "
                    "AND status IN ('queued', 'in_progress')",
                    (
                        check_backs,
                        f"Stalled: checked back {check_backs} times in a row "
                        f"without finishing. The last check said: {note}",
                        now,
                        goal_id,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE goals SET check_backs=?, retry_at=?, progress_notes=?, "
                    "updated_at=? WHERE id=? AND status IN ('queued', 'in_progress')",
                    (check_backs, time.time() + max(0, wait_s), note, now, goal_id),
                )
            conn.commit()
        return self.get_goal(goal_id)

    def note_goal(self, goal: Goal, note: str) -> None:
        """Record a run's note only if the goal is still active and its notes unchanged.

        Never write the status back from the run's snapshot. A cancellation
        can commit after the worker stops, while the turn is being saved.
        """
        if goal.progress_notes == note:
            return
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE goals SET progress_notes=?, updated_at=? "
                "WHERE id=? AND status IN ('queued', 'in_progress') AND progress_notes=?",
                (note, _now_iso(), goal.id, goal.progress_notes),
            )
            conn.commit()

    def record_spending_limit(self, goal: Goal, reason: str) -> None:
        """Leave the goal eligible as soon as the spending limit allows it."""
        note = _LIMIT_WAIT + " ".join(reason.splitlines())
        self.note_goal(goal, _run_note(goal.progress_notes, note))

    def record_run_error(self, goal: Goal, error: str, *, server_down: bool) -> None:
        """Keep prior progress and replace any temporary wait on each run."""
        if server_down:
            # Keep a single line even when each retry adds a new report ID.
            detail = " ".join(error.splitlines())
            self.note_goal(goal, _run_note(goal.progress_notes, _SERVER_WAIT + detail))
            return

        # The goals API has a separate connection. Keep its latest progress
        # and the decision to end the goal in the same write transaction.
        with self._lock:
            conn = self._get_conn()
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT progress_notes FROM goals WHERE id=? "
                    "AND status IN ('queued', 'in_progress')",
                    (goal.id,),
                ).fetchone()
                if row is None:
                    return
                note = _run_note(
                    row["progress_notes"], f"The background run failed: {error}"
                )
                conn.execute(
                    "UPDATE goals SET status='failed', retry_at=NULL, progress_notes=?, "
                    "updated_at=? WHERE id=?",
                    (note, _now_iso(), goal.id),
                )

    def end_goal(self, goal_id: str, status: GoalStatus, note: str) -> Optional[Goal]:
        """Mark a queued or in-progress goal ``completed`` or ``failed`` with *note*.

        A goal already in another state (cancelled while it ran) is left alone.
        """
        if status not in ("completed", "failed"):
            raise ValueError(
                f"end_goal ends a goal completed or failed, not {status!r}"
            )
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE goals SET status=?, retry_at=NULL, progress_notes=?, "
                "updated_at=? WHERE id=? AND status IN ('queued', 'in_progress')",
                (status, note, _now_iso(), goal_id),
            )
            conn.commit()
        return self.get_goal(goal_id)

    def get_next_task(self, goal_id: str) -> Optional[Task]:
        """Return the lowest-index queued or unblocked task for a goal."""
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                """SELECT * FROM tasks
                   WHERE goal_id=? AND status IN ('queued', 'blocked')
                   ORDER BY order_index ASC LIMIT 1""",
                (goal_id,),
            ).fetchone()
            return self._row_to_task(row) if row else None

    def is_goal_complete(self, goal_id: str) -> bool:
        """True when every task is completed or cancelled (none pending/active)."""
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                """SELECT
                       COUNT(*) AS total,
                       SUM(CASE WHEN status IN ('completed','cancelled') THEN 1 ELSE 0 END) AS done
                   FROM tasks WHERE goal_id=?""",
                (goal_id,),
            ).fetchone()
            if not row or row["total"] == 0:
                return False
            return bool(row["total"] == row["done"])

    # ------------------------------------------------------------------
    # Stats / dashboard
    # ------------------------------------------------------------------

    def get_stats(self) -> dict:
        """Return aggregate status counts for goals and tasks (dashboard use)."""
        with self._lock:
            conn = self._get_conn()
            goal_rows = conn.execute(
                "SELECT status, COUNT(*) as n FROM goals GROUP BY status"
            ).fetchall()
            task_rows = conn.execute(
                "SELECT status, COUNT(*) as n FROM tasks GROUP BY status"
            ).fetchall()
        return {
            "goals": {r["status"]: r["n"] for r in goal_rows},
            "tasks": {r["status"]: r["n"] for r in task_rows},
        }

    def close(self) -> None:
        """Close the database connection."""
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """Return current local time as ISO 8601 string with timezone offset."""
    return datetime.now().astimezone().isoformat()
