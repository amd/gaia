# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Database manager for GAIA Agent UI.

Manages sessions, messages, documents, and their relationships using SQLite.
"""

import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from gaia.config import GaiaConfig, gaia_home, unsafe_gaia_home_reason
from gaia.home import make_private_dir, make_private_sqlite, runtime_home
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
from gaia.utils.process_owner import current_owner, owner_is_gone
from gaia.utils.sqlite_wal import enable_wal

from .chat_icons import icon_from_title, icon_of
from .chat_search import fold, snippet
from .document_preparation import (
    DocumentPreparations,
    DocumentWaitError,
    PreparationGrant,
    UploadSnapshot,
)
from .turn_insights import timed_performance, with_timed_speeds

#: Starts the ``file_hash`` of a row whose file is waiting to be read.
WAITING_HASH_PREFIX = "waiting:"


def waiting_hash(filepath: str) -> str:
    """The unique placeholder key of a waiting row: its path, not yet its content."""
    return WAITING_HASH_PREFIX + hashlib.sha256(filepath.encode("utf-8")).hexdigest()


def is_waiting_hash(file_hash: Optional[str]) -> bool:
    """Whether *file_hash* is a waiting row's placeholder rather than a content hash."""
    return bool(file_hash) and file_hash.startswith(WAITING_HASH_PREFIX)


logger = logging.getLogger(__name__)


def default_db_path() -> Path:
    """Return the default chat database path under the resolved GAIA home."""
    return gaia_home() / "chat" / "gaia_chat.db"


DEFAULT_DB_PATH = default_db_path

# Floor for new sessions, also the SQL schema DEFAULT. Not what a new session
# necessarily gets: resolved_default_model() checks the user's configured
# default_model first.
SESSION_DEFAULT_MODEL = DEFAULT_MODEL_NAME


def resolved_default_model() -> str:
    """The model a new session gets when the caller doesn't specify one.

    ~/.gaia/config.json's default_model wins when set, otherwise
    SESSION_DEFAULT_MODEL. Also used by routers/sessions.py's device-switch
    rewrite guard, which treats a configured default the same as the floor.
    """
    return GaiaConfig.load().resolve_model(None, SESSION_DEFAULT_MODEL)


# Auto-generated placeholder titles the auto-retitler may replace (#2165).
# Anything else is treated as explicitly chosen and pinned via title_is_custom.
SESSION_KINDS = ("chat", "eval", "scheduled")
#: Kinds the sidebar hides until "Show background runs" is on.
AUTOMATED_SESSION_KINDS = ("eval", "scheduled")


def session_kind_for_title(title: str | None) -> str:
    """Eval and scheduler chats are named by their runner; a person's never are."""
    t = (title or "").lstrip()
    if t.startswith("Eval:"):
        return "eval"
    if t.startswith("Schedule:"):
        return "scheduled"
    return "chat"


PLACEHOLDER_TITLES = {
    "",
    "new chat",
    "new task",
    "untitled",
    "untitled session",
    "chat",
}

#: What a chat is called when its title would name a fact marked sensitive.
HIDDEN_TITLE = "New Chat"


_USAGE_COLUMNS = (
    "message_id",
    "created_at",
    "session_id",
    "model",
    "local",
    "place",
    "tokens_in",
    "tokens_cached",
    "tokens_out",
    "prompt_tokens",
    "first_token_seconds",
    "prefill_tps",
    "generation_tps",
    "wall_seconds",
    "model_seconds",
    "tool_seconds",
    "own_seconds",
    "load_seconds",
    "usd",
    "cost_kind",
)
_USAGE_INSERT = (
    f"INSERT OR REPLACE INTO usage_turns ({', '.join(_USAGE_COLUMNS)}) "
    f"VALUES ({', '.join('?' * len(_USAGE_COLUMNS))})"
)
_USAGE_FILLED_KEY = "usage_log_filled_at"
_SQLITE_INT_MAX = 2**63 - 1


def _measured(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def usage_row(
    message_id: int,
    session_id: str,
    created_at: Optional[str],
    inference_stats: Any,
) -> Optional[tuple]:
    """An answer's row for the usage log, or None when it has no usable record."""
    if not isinstance(inference_stats, dict) or not created_at:
        return None
    perf = inference_stats.get("performance")
    if not isinstance(perf, dict) or non_finite_field(perf):
        return None
    cost = perf.get("cost") if isinstance(perf.get("cost"), dict) else {}
    from gaia.ui.spending import NO_REPLY_COST_KIND

    if cost.get("kind") == NO_REPLY_COST_KIND:
        # No reply came back, so nothing was billed: the monthly total skips it too.
        return None
    time_split = perf.get("time") if isinstance(perf.get("time"), dict) else {}
    loads = [
        _measured(entry.get("seconds"))
        for entry in perf.get("loads") or []
        if isinstance(entry, dict)
    ]
    load_total = sum(v for v in loads if v is not None)

    def whole(key: str) -> Optional[int]:
        value = _measured(perf.get(key))
        if value is None:
            return None
        if value > _SQLITE_INT_MAX:
            # Saving the answer matters more; the panel counts it as unreported.
            logger.warning(
                "Usage log: message %s reported %s=%s, past what SQLite stores",
                message_id,
                key,
                value,
            )
            return None
        return int(value)

    return (
        message_id,
        created_at,
        session_id,
        perf.get("model"),
        1 if cost.get("kind") == "local" else 0,
        inference_stats.get("place"),
        whole("tokens_in"),
        whole("tokens_cached"),
        whole("tokens_out"),
        whole("last_prompt_tokens"),
        _measured(perf.get("first_token_seconds")),
        _measured(perf.get("prefill_tokens_per_second")),
        _measured(perf.get("generation_tokens_per_second")),
        _measured(time_split.get("wall_seconds")),
        _measured(time_split.get("model_seconds")),
        _measured(time_split.get("tool_seconds")),
        _measured(time_split.get("own_seconds")),
        load_total if loads else None,
        _measured(cost.get("usd")),
        cost.get("kind"),
    )


def non_finite_field(value: Any, path: str = "") -> Optional[str]:
    """The dotted path of the first Infinity or NaN inside *value*, else None."""
    if isinstance(value, float) and not math.isfinite(value):
        return path or "value"
    if isinstance(value, dict):
        items = ((f"{path}.{k}" if path else str(k), v) for k, v in value.items())
    elif isinstance(value, list):
        items = ((f"{path}[{i}]", v) for i, v in enumerate(value))
    else:
        return None
    for child_path, child in items:
        found = non_finite_field(child, child_path)
        if found:
            return found
    return None


def is_placeholder_title(title: str | None) -> bool:
    """True when the title is an auto-generated default, not a user choice."""
    return (title or "").strip().lower() in PLACEHOLDER_TITLES


def _path_key(filepath: str) -> str:
    """A case-insensitive form of *filepath*, for comparing stored paths."""
    return str(Path(filepath)).replace("\\", "/").casefold()


# Sentinel used by update_document_status to distinguish "caller passed None to clear
# last_error" from "caller did not pass last_error at all" (leaving it unchanged).
_UNSET = object()

#: How long the record of a delivery nobody needs to see again is kept.
_DELIVERY_RECORD_SECONDS = 30 * 86400

# Cap stored indexing error messages -- they are surfaced verbatim in a UI
# tooltip and a raw traceback/exception string can be very large (#1749 review).
_MAX_LAST_ERROR_LEN = 500

SCHEMA_SQL = f"""
-- Global document library
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    filepath TEXT NOT NULL,
    file_hash TEXT UNIQUE NOT NULL,
    file_size INTEGER DEFAULT 0,
    chunk_count INTEGER DEFAULT 0,
    indexed_at TEXT DEFAULT (datetime('now')),
    last_accessed_at TEXT,
    last_error TEXT,
    error_kind TEXT
);

-- Sessions (conversations)
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT 'New Chat',
    -- 1 = explicitly set by the user/API caller; auto-retitler must not touch (#2165)
    title_is_custom INTEGER NOT NULL DEFAULT 0,
    -- See chat_icons.py. icon is GAIA's own pick (NULL = read from the title);
    -- the user's pick is kept apart, so nothing automatic can change it.
    icon TEXT,
    chosen_icon TEXT,
    chosen_hue TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')),
    -- The chat model this chat is set to use; usage_turns.model is the one
    -- that answered each turn.
    model TEXT NOT NULL DEFAULT '{SESSION_DEFAULT_MODEL}',
    system_prompt TEXT,
    device TEXT DEFAULT 'gpu',
    -- Mailbox FILTER (#1596): NULL = every connected mailbox; the legacy
    -- ALTER migration below still backfills pre-Phase-2 rows to 'google'.
    mail_provider TEXT
);

-- What one chat may reach, set from the session panel (#5276).
-- folders: added by the user; withheld: removed, refused even under a wider grant.
CREATE TABLE IF NOT EXISTS session_environment (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    folders TEXT NOT NULL DEFAULT '[]',
    withheld TEXT NOT NULL DEFAULT '[]',
    internet_off INTEGER NOT NULL DEFAULT 0
);

-- Many-to-many: which docs are attached to which session
CREATE TABLE IF NOT EXISTS session_documents (
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
    attached_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (session_id, document_id)
);

-- Files attached in a chat's composer that went into the library. The upload
-- stays readable while a document with its content is attached to the chat.
CREATE TABLE IF NOT EXISTS session_uploads (
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    upload_path TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    PRIMARY KEY (session_id, upload_path)
);

-- Messages
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT CHECK(role IN ('user', 'assistant', 'system', 'autonomous')) NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    rag_sources TEXT,
    agent_steps TEXT,
    tokens_prompt INTEGER,
    tokens_completion INTEGER
);

-- A chat turn that has started and not yet saved its reply, one row per
-- question. Saving the reply deletes the row in the same transaction, so a row
-- whose owner has exited belongs to a turn that process never finished.
CREATE TABLE IF NOT EXISTS unfinished_turns (
    question_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    -- The server process running the turn (process_owner.current_owner).
    owner TEXT NOT NULL,
    started_at TEXT NOT NULL,
    partial_content TEXT NOT NULL DEFAULT '',
    -- JSON list of the tools the turn had started, in order.
    tools_run TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT,
    -- JSON list of the steps the turn had shown, as messages.agent_steps holds them.
    steps TEXT
);
CREATE INDEX IF NOT EXISTS idx_unfinished_turns_owner
    ON unfinished_turns(session_id, owner);

-- What a resent question takes the place of, out of the chat while it runs.
-- They return if it ends without a finished answer. With answered = 1 they are
-- gone for good and wait only for their copy in Memory to be deleted.
CREATE TABLE IF NOT EXISTS replaced_messages (
    message_id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL,
    -- The whole messages row, as JSON.
    saved_row TEXT NOT NULL,
    -- When the message's turn ended, which is when Memory stored it.
    turn_ended_at TEXT,
    answered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_replaced_messages_question
    ON replaced_messages(question_id);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    id               TEXT PRIMARY KEY,
    name             TEXT UNIQUE NOT NULL,
    interval_seconds INTEGER NOT NULL,
    prompt           TEXT NOT NULL,
    status           TEXT DEFAULT 'active',
    created_at       TEXT,
    last_run_at      TEXT,
    next_run_at      TEXT,
    last_result      TEXT,
    run_count        INTEGER DEFAULT 0,
    error_count      INTEGER DEFAULT 0,
    session_id       TEXT,
    schedule_config  TEXT,
    last_error       TEXT
);

CREATE TABLE IF NOT EXISTS schedule_results (
    id          TEXT PRIMARY KEY,
    task_id     TEXT NOT NULL REFERENCES scheduled_tasks(id) ON DELETE CASCADE,
    executed_at TEXT NOT NULL,
    result      TEXT,
    error       TEXT
);

-- What GAIA's automations told the user in the app. Also the record that one was
-- delivered, so a restart between saving it and clearing the queue can't repeat it.
CREATE TABLE IF NOT EXISTS automation_deliveries (
    id            TEXT PRIMARY KEY,
    automation_id TEXT NOT NULL,
    name          TEXT NOT NULL,
    kind          TEXT NOT NULL,
    text          TEXT NOT NULL,
    due_at        REAL NOT NULL,
    delivered_at  REAL NOT NULL,
    late          INTEGER NOT NULL DEFAULT 0,
    failed        INTEGER NOT NULL DEFAULT 0,
    -- The chat its message is in; NULL when it is in the notification center.
    session_id    TEXT,
    announced     INTEGER NOT NULL DEFAULT 0,
    read          INTEGER NOT NULL DEFAULT 0,
    dismissed     INTEGER NOT NULL DEFAULT 0
);

-- One row per cloud chat turn; usd is NULL when the model has no known price.
CREATE TABLE IF NOT EXISTS cloud_spend (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT DEFAULT (datetime('now')),
    month         TEXT NOT NULL,
    model         TEXT NOT NULL,
    provider      TEXT NOT NULL,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    usd           REAL
);

-- One row per measured answer, for the Usage panel. Keyed by the answer, and
-- kept when its chat is deleted, so the panel's history doesn't shrink.
CREATE TABLE IF NOT EXISTS usage_turns (
    message_id          INTEGER PRIMARY KEY,
    created_at          TEXT NOT NULL,
    session_id          TEXT NOT NULL,
    model               TEXT,
    local               INTEGER NOT NULL,
    place               TEXT,
    tokens_in           INTEGER,
    tokens_cached       INTEGER,
    tokens_out          INTEGER,
    prompt_tokens       INTEGER,
    first_token_seconds REAL,
    prefill_tps         REAL,
    generation_tps      REAL,
    wall_seconds        REAL,
    model_seconds       REAL,
    tool_seconds        REAL,
    own_seconds         REAL,
    load_seconds        REAL,
    usd                 REAL,
    cost_kind           TEXT
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_cloud_spend_month ON cloud_spend(month);
CREATE INDEX IF NOT EXISTS idx_usage_turns_created ON usage_turns(created_at);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(file_hash);
CREATE INDEX IF NOT EXISTS idx_session_docs ON session_documents(session_id);
CREATE INDEX IF NOT EXISTS idx_schedule_results_task
    ON schedule_results(task_id, executed_at DESC);
"""

_CHAT_SCHEMA_OBJECTS = frozenset(
    {
        "automation_deliveries",
        "cloud_spend",
        "documents",
        "idx_cloud_spend_month",
        "idx_documents_hash",
        "idx_messages_session",
        "idx_messages_unfolded",
        "idx_replaced_messages_question",
        "idx_schedule_results_task",
        "idx_session_docs",
        "idx_unfinished_turns_owner",
        "idx_usage_turns_created",
        "messages",
        "messages_search_stale",
        "replaced_messages",
        "schedule_results",
        "scheduled_tasks",
        "session_documents",
        "session_environment",
        "session_uploads",
        "sessions",
        "settings",
        "unfinished_turns",
        "usage_turns",
    }
)

_CHAT_SCHEMA_COLUMNS = {
    "documents": {
        "error_kind",
        "file_mtime",
        "indexing_owner",
        "indexing_status",
        "last_error",
    },
    "messages": {
        "agent_program",
        "agent_steps",
        "automation",
        "failed",
        "failure",
        "inference_stats",
        "library_notices",
        "model_messages",
        "no_answer",
        "page_elements",
        "retry_of",
        "retryable",
        "search_text",
        "stopped",
        "turn_summary",
    },
    "scheduled_tasks": {"last_error"},
    "unfinished_turns": {"steps"},
    "sessions": {
        "agent_type",
        "device",
        "icon",
        "chosen_icon",
        "chosen_hue",
        "kind",
        "mail_provider",
        "pinned",
        "private",
        "title_is_custom",
        "unread",
        "last_run_status",
    },
}


def _without_empty_tries(
    rows: List[Dict[str, Any]], question: str
) -> List[Dict[str, Any]]:
    """*rows* less the earlier tries of *question* that got no answer.

    Such a try is a question and a reply that only says why it failed. One that
    ran a tool stays: the reply is the record of what it did.
    """
    dropped = set()
    for asked, reply in zip(rows, rows[1:]):
        if (
            asked["role"] == "user"
            and reply["role"] == "assistant"
            and reply["no_answer"]
            and (asked["retry_of"] is not None or asked["content"] == question)
            and not any(
                step.get("type") in ("tool", "policy_alert")
                for step in json.loads(reply["agent_steps"] or "[]")
            )
        ):
            dropped |= {asked["id"], reply["id"]}
    return [row for row in rows if row["id"] not in dropped]


class ChatDatabase:
    """SQLite database for Agent UI sessions, messages, and documents."""

    document_preparations: DocumentPreparations | None = None

    def __init__(self, db_path: str | None = None):
        """Initialize database connection.

        Args:
            db_path: Path to SQLite database file. Defaults to ~/.gaia/chat/gaia_chat.db.
                     Use ":memory:" for in-memory database (testing).
        """
        if db_path is None:
            db_path = str(default_db_path())

        self._db_path = db_path
        self._lock = threading.RLock()

        if db_path != ":memory:":
            make_private_dir(Path(db_path).parent)
            make_private_sqlite(db_path)

        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        # A deleted chat's text is overwritten, not left in free pages.
        self._conn.execute("PRAGMA secure_delete = ON")
        enable_wal(self._conn)
        self._schema_migration_active = False
        self._init_schema()
        self._migrate_legacy_agent_mode()
        logger.info("Chat database initialized: %s", db_path)

    def _schema_is_current(self) -> bool:
        """True when every current schema object and migrated column exists."""
        names = {
            row[0]
            for row in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            )
        }
        if not _CHAT_SCHEMA_OBJECTS <= names:
            return False
        message_schema = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'messages'"
        ).fetchone()[0]
        if "'autonomous'" not in message_schema:
            return False
        for table, expected_columns in _CHAT_SCHEMA_COLUMNS.items():
            columns = {
                row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")
            }
            if not expected_columns <= columns:
                return False
        return True

    def _init_schema(self):
        """Create or upgrade the database under one cross-process write lock."""
        if self._schema_is_current():
            return
        try:
            # Schema creation and all legacy migrations must share one lock.
            # Otherwise two fresh openers can both observe the old schema and
            # race on the first ALTER TABLE.
            self._conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA_SQL)
            self._schema_migration_active = True
            self._migrate()
            self._migrate_autonomous_role()
            self._backfill_usage()
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        finally:
            self._schema_migration_active = False

    def _migrate_autonomous_role(self) -> None:
        """Allow background turns while preserving the existing message table."""
        schema = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'messages'"
        ).fetchone()[0]
        old_roles = "'user', 'assistant', 'system'"
        if "'autonomous'" in schema:
            return
        if old_roles not in schema:
            raise RuntimeError(
                "Cannot migrate messages role constraint; inspect the chat database schema."
            )
        indexes = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name = 'messages' "
            "AND type IN ('index', 'trigger') AND sql IS NOT NULL"
        ).fetchall()
        sequence = self._conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'messages'"
        ).fetchone()
        migrated = schema.replace(old_roles, old_roles + ", 'autonomous'")
        migrated = migrated.replace(
            "CREATE TABLE messages", "CREATE TABLE messages_history_migration", 1
        )
        stale = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'messages_history_migration'"
        ).fetchone()
        if stale:
            # ``messages`` still has the old schema, so it holds every row.
            logger.warning(
                "Dropping leftover messages_history_migration table before "
                "re-running the messages role migration"
            )

        def migrate_messages_table() -> None:
            self._conn.execute("DROP TABLE IF EXISTS messages_history_migration")
            self._conn.execute(migrated)
            self._conn.execute(
                "INSERT INTO messages_history_migration SELECT * FROM messages"
            )
            self._conn.execute("DROP TABLE messages")
            self._conn.execute(
                "ALTER TABLE messages_history_migration RENAME TO messages"
            )
            for index in indexes:
                self._conn.execute(index[0])
            if sequence is not None:
                self._conn.execute(
                    "UPDATE sqlite_sequence SET seq = ? WHERE name = 'messages'",
                    (sequence[0],),
                )

        if getattr(self, "_schema_migration_active", False):
            migrate_messages_table()
        else:
            with self._transaction():
                self._conn.execute("BEGIN")
                migrate_messages_table()
        logger.info("Migrated messages table: enabled autonomous history")

    def _migrate_legacy_agent_mode(self) -> None:
        """Rewrite a stored agent_mode 'autonomous' to 'goal_driven', once.

        'autonomous' never had its own behaviour (#2005) and is refused on
        write, so 'goal_driven' is what such a database already ran as.
        """
        # Read first: reopening a current database must take no write lock.
        legacy = self._conn.execute(
            "SELECT 1 FROM settings WHERE key = 'agent_mode' AND value = 'autonomous'"
        ).fetchone()
        if legacy is None:
            return
        with self._transaction():
            changed = self._conn.execute(
                "UPDATE settings SET value = 'goal_driven' "
                "WHERE key = 'agent_mode' AND value = 'autonomous'"
            ).rowcount
        if changed:
            logger.warning(
                "Migrated stored agent_mode 'autonomous' to 'goal_driven': "
                "'autonomous' is not implemented "
                "(https://github.com/amd/gaia/issues/2005) and always ran as "
                "'goal_driven'."
            )

    def _ensure_settings_table(self):
        """Create the settings key-value table if it doesn't exist."""
        self._conn.execute("""CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )""")
        if not getattr(self, "_schema_migration_active", False):
            self._conn.commit()

    def _add_column(
        self,
        table: str,
        column: str,
        ddl: str,
        backfill: str | None = None,
        params: tuple = (),
    ) -> None:
        """Add *column* to *table* unless present; a failure stops startup."""
        cols = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
        if column in cols:
            return

        def add_column() -> None:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            if backfill:
                self._conn.execute(backfill, params)

        try:
            if getattr(self, "_schema_migration_active", False):
                add_column()
            else:
                with self._transaction():
                    # Explicit BEGIN so the ALTER and its backfill commit together.
                    self._conn.execute("BEGIN")
                    add_column()
        except sqlite3.Error as e:
            raise RuntimeError(
                f"Could not upgrade the chat database at {self._db_path}: adding "
                f"{table}.{column} failed ({e}). Close other GAIA windows using it "
                "and restart; if it keeps failing, move the file aside to start fresh."
            ) from e
        logger.info("Migrated %s table: added %s column", table, column)

    def _migrate(self):
        """Apply incremental schema migrations for existing databases."""
        self._ensure_settings_table()
        self._add_column("messages", "model_messages", "TEXT")
        self._add_column("messages", "agent_steps", "TEXT")
        self._add_column("messages", "inference_stats", "TEXT")
        self._add_column("messages", "turn_summary", "TEXT")
        # JSON list of the elements the user picked in the browser pane.
        self._add_column("messages", "page_elements", "TEXT")
        self._add_column("messages", "library_notices", "TEXT")
        # 1 when the user's Stop ended this reply, so a reload still says so.
        self._add_column("messages", "stopped", "INTEGER NOT NULL DEFAULT 0")
        self._add_column("messages", "agent_program", "TEXT")
        # 1 when a model failure ended this reply's turn; old rows read as not failed.
        self._add_column("messages", "failed", "INTEGER NOT NULL DEFAULT 0")
        # The named cause of that failure (``model_server_down``), so a reload offers its fix.
        self._add_column("messages", "failure", "TEXT")
        # Whether asking again could succeed (1/0), or NULL when unknown: a reload
        # hides Try again only on a recorded no, so older rows keep offering it.
        self._add_column("messages", "retryable", "INTEGER")
        # On a resent question that got no finished answer: the question it stands for.
        self._add_column("messages", "retry_of", "INTEGER")
        # 1 when this reply holds only the reason its question got no answer.
        self._add_column("messages", "no_answer", "INTEGER NOT NULL DEFAULT 0")
        # A new table is created with it; only a table from before needs it added.
        if self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' "
            "AND name = 'unfinished_turns'"
        ).fetchone():
            self._add_column("unfinished_turns", "steps", "TEXT")
        self._add_column("documents", "indexing_status", "TEXT DEFAULT 'complete'")
        self._add_column("documents", "file_mtime", "REAL")
        self._add_column("documents", "last_error", "TEXT")
        # Why a failure is permanent (corrupted, encrypted, empty, empty_file,
        # unsupported_workbook, workbook_too_large); NULL otherwise.
        self._add_column("documents", "error_kind", "TEXT")
        # The server indexing it, so a restart can tell a dead index from a live one.
        self._add_column("documents", "indexing_owner", "TEXT")
        # Per-session incognito mode and agent selection.
        self._add_column("sessions", "private", "INTEGER NOT NULL DEFAULT 0")
        self._add_column(
            "sessions",
            "agent_type",
            "TEXT DEFAULT 'chat'",
            "UPDATE sessions SET agent_type = 'chat' WHERE agent_type IS NULL",
        )
        self._add_column(
            "sessions",
            "device",
            "TEXT DEFAULT 'gpu'",
            "UPDATE sessions SET device = 'gpu' WHERE device IS NULL",
        )
        # Legacy rows predate the "every mailbox" filter (#1596) and stay on Gmail.
        self._add_column(
            "sessions",
            "mail_provider",
            "TEXT DEFAULT 'google'",
            "UPDATE sessions SET mail_provider = 'google' WHERE mail_provider IS NULL",
        )
        # Existing titles may be user-set; never auto-rename them (#2165).
        placeholders = ", ".join("?" for _ in PLACEHOLDER_TITLES)
        self._add_column(
            "sessions",
            "title_is_custom",
            "INTEGER NOT NULL DEFAULT 0",
            "UPDATE sessions SET title_is_custom = 1 "
            f"WHERE LOWER(TRIM(COALESCE(title, ''))) NOT IN ({placeholders})",
            tuple(PLACEHOLDER_TITLES),
        )
        # No backfill: a chat without an icon reads one from its title when listed.
        self._add_column("sessions", "icon", "TEXT")
        self._add_column("sessions", "chosen_icon", "TEXT")
        self._add_column("sessions", "chosen_hue", "TEXT")

        # The chat list as a queue (#5221): pin, unread, how the last turn
        # ended, and whether a person or the eval/scheduler started the chat.
        self._add_column("sessions", "pinned", "INTEGER NOT NULL DEFAULT 0")
        self._add_column("sessions", "unread", "INTEGER NOT NULL DEFAULT 0")
        self._add_column("sessions", "last_run_status", "TEXT")
        # The last run's error text, or NULL when it succeeded.
        self._add_column("scheduled_tasks", "last_error", "TEXT")
        self._add_column(
            "sessions",
            "kind",
            "TEXT NOT NULL DEFAULT 'chat'",
            "UPDATE sessions SET kind = CASE "
            "WHEN title LIKE 'Eval:%' THEN 'eval' "
            "WHEN title LIKE 'Schedule:%' THEN 'scheduled' "
            "ELSE 'chat' END",
        )

        # Chat search: content folded for case and accents, filled lazily by
        # search_sessions. Any writer that edits content marks it stale.
        self._add_column("messages", "search_text", "TEXT")
        # JSON {name, kind, due_at, late}: this message came from an automation.
        self._add_column("messages", "automation", "TEXT")

        def create_search_objects() -> None:
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_unfolded "
                "ON messages(id) WHERE search_text IS NULL"
            )
            self._conn.execute(
                "CREATE TRIGGER IF NOT EXISTS messages_search_stale "
                "AFTER UPDATE OF content ON messages "
                "WHEN NEW.search_text IS OLD.search_text "
                "BEGIN UPDATE messages SET search_text = NULL WHERE id = NEW.id; END"
            )

        if getattr(self, "_schema_migration_active", False):
            create_search_objects()
        else:
            with self._transaction():
                create_search_objects()

    @property
    def db_path(self) -> str:
        """The SQLite file this database opened, or ``:memory:``."""
        return self._db_path

    def close(self):
        """Close database connection."""
        # Wait for a query on another thread; closing under it crashes SQLite.
        with self._lock:
            if self._conn:
                if self.document_preparations:
                    self.document_preparations.stop(closing=True)
                self._conn.close()
                self._conn = None

    def configure_document_preparation(
        self,
        *,
        agent_id: str,
        harness: str,
        capabilities: dict,
        ready: Callable[[PreparationGrant], None],
    ) -> None:
        """Opt in only after attaching to the authenticated, local flagship."""
        with self._lock:
            if self.document_preparations:
                self.document_preparations.stop()
                self.document_preparations = None
            if (
                agent_id == "gaia"
                and harness == "gaiacpp"
                and capabilities.get("document_preparation_v1") is True
                and self.shares_document_library()
            ):
                self.document_preparations = DocumentPreparations(
                    self._document_write,
                    ready,
                    capabilities.get("document_preparation_host", ""),
                )

    def shares_document_library(self) -> bool:
        """Only the fixed database in the same local runtime profile as the sidecar."""
        path = Path(self._db_path)
        try:
            return (
                path == default_db_path()
                and path.parents[1] == runtime_home()
                and path.resolve(strict=True) == path
                and path.stat().st_nlink == 1
                and not unsafe_gaia_home_reason(path.parents[1], Path.home().resolve())
            )
        except OSError:
            logger.warning("Could not verify this library for native preparation.")
            return False

    def pending_uploads(self, session_id: str) -> dict[str, UploadSnapshot]:
        """The checked copies this app is indexing for an eligible chat."""
        with self._lock:
            owner = self.document_preparations
            if not owner or not owner.enabled or not owner.pending:
                return {}
            rows = self._conn.execute(
                """SELECT c.document_id, c.revision, c.lease
                   FROM native_document_copies c
                   JOIN documents d ON d.id = c.document_id AND d.filepath = c.filepath
                   JOIN session_documents a ON a.document_id = d.id
                   JOIN sessions s ON s.id = a.session_id
                   LEFT JOIN session_environment e ON e.session_id = s.id
                   WHERE c.pending_id = d.id AND c.expires_at IS NULL
                     AND d.indexing_status = 'indexing'
                     AND s.id = ? AND s.agent_type = 'gaia' AND s.kind = 'chat'
                     AND s.private = 0 AND (e.session_id IS NULL OR e.withheld = '[]')""",
                (session_id,),
            ).fetchall()
            return {
                doc_id: upload
                for doc_id, revision, lease in rows
                if (upload := owner.pending.get(revision)) and upload.lease == lease
            }

    def attached_preparation_revision(
        self, session_id: str, document_id: str, filepath: str, host: str
    ) -> int | None:
        """Read the active revision for this chat and reader, including a peer's upload."""
        with self._lock:
            row = self._conn.execute(
                """SELECT s.revision, substr(g.lease, 1, 32) = ?
                   FROM native_document_sessions_v1 s
                   JOIN native_document_grants_v1 g ON g.revision = s.revision
                   WHERE s.session_id = ? AND s.document_id = ? AND s.filepath = ?""",
                (host, session_id, document_id, filepath),
            ).fetchone()
            if row is None:
                return None
            if not row[1]:
                raise DocumentWaitError(
                    "The document reader changed. Reindex the file in Documents, then ask again."
                )
            return row[0]

    def current_preparation(
        self, grant: PreparationGrant, *, session_id: str | None = None
    ) -> bool:
        """A fresh, read-only check. Never hold this lock across a sidecar call."""
        with self._lock:
            return (
                self._conn.execute(
                    """SELECT 1 FROM native_document_grants_v1 g
                       WHERE document_id = ? AND revision = ? AND lease = ?
                         AND (? IS NULL OR EXISTS (
                             SELECT 1 FROM native_document_sessions_v1 s
                             WHERE s.session_id = ? AND s.revision = g.revision
                         ))""",
                    (
                        grant.document_id,
                        grant.revision,
                        grant.lease,
                        session_id,
                        session_id,
                    ),
                ).fetchone()
                is not None
            )

    def take_preparation_timeout(self, grant: PreparationGrant) -> bool:
        """Acknowledge one deadline, even if another upload already swept the file."""
        with self._document_write() as conn:
            return bool(
                conn.execute(
                    """UPDATE native_document_copies SET document_id = NULL, expires_at = 0
                       WHERE document_id = ? AND revision = ? AND lease = ?
                         AND expires_at <= CAST(strftime('%s','now') AS INTEGER)""",
                    (grant.document_id, grant.revision, grant.lease),
                ).rowcount
            )

    @contextmanager
    def _document_write(self):
        """Take the SQLite writer lock before a read that determines a document write."""
        with self._transaction():
            self._conn.execute("BEGIN IMMEDIATE")
            yield self._conn

    @contextmanager
    def _transaction(self):
        """Execute operations atomically with thread safety."""
        with self._lock:
            if self._conn is None:
                raise RuntimeError("Database connection is closed")
            try:
                yield
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ── Usage log ───────────────────────────────────────────────────────

    def _record_usage(
        self, message_id: int, session_id: str, inference_stats: Dict | None
    ) -> None:
        """Log a measured answer for the Usage panel, inside the write's transaction.

        A private chat keeps no record, so it is left out. An answer with no
        performance record (a model call that never reported) is left out too:
        the panel counts what was measured, never a guess.
        """
        private = self._conn.execute(
            "SELECT private FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if private is not None and private[0]:
            return
        created = self._conn.execute(
            "SELECT created_at FROM messages WHERE id = ?", (message_id,)
        ).fetchone()
        row = usage_row(
            message_id, session_id, created[0] if created else None, inference_stats
        )
        if row is not None:
            self._conn.execute(_USAGE_INSERT, row)

    def _backfill_usage(self) -> None:
        """Fill the usage log once from answers saved before it existed."""
        # Marked once done, so a cleared history stays cleared after a restart.
        if self._conn.execute(
            "SELECT 1 FROM settings WHERE key = ?", (_USAGE_FILLED_KEY,)
        ).fetchone():
            return
        self._conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            (_USAGE_FILLED_KEY, self._now()),
        )
        if self._conn.execute("SELECT 1 FROM usage_turns LIMIT 1").fetchone():
            return
        # A cursor of its own, read in batches, so a large history isn't held in memory.
        cursor = self._conn.cursor()
        cursor.execute(
            "SELECT m.id, m.session_id, m.created_at, m.inference_stats "
            "FROM messages m JOIN sessions s ON s.id = m.session_id "
            "WHERE m.role = 'assistant' AND m.inference_stats IS NOT NULL "
            "AND COALESCE(s.private, 0) = 0"
        )
        added = 0
        rows = (
            row for batch in iter(lambda: cursor.fetchmany(500), []) for row in batch
        )
        for msg_id, session_id, created_at, stats_json in rows:
            try:
                stats = json.loads(stats_json)
            except (TypeError, json.JSONDecodeError):
                logger.warning(
                    "Usage log: skipping message %s, whose inference_stats is not JSON",
                    msg_id,
                )
                continue
            row = usage_row(msg_id, session_id, created_at, stats)
            if row is not None:
                self._conn.execute(_USAGE_INSERT, row)
                added += 1
        if added:
            logger.info("Usage log: filled %d answers saved before it existed", added)

    def usage_turns_since(self, since: str) -> List[Dict[str, Any]]:
        """Logged answers at or after *since* (UTC ISO), oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM usage_turns WHERE created_at >= ? "
                "ORDER BY created_at ASC, message_id ASC",
                (since,),
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_usage(self) -> int:
        """Forget the usage log. Chats and their answers are not touched."""
        with self._transaction():
            cursor = self._conn.execute("DELETE FROM usage_turns")
        return cursor.rowcount

    def _now(self) -> str:
        """Current UTC timestamp as ISO string."""
        return datetime.now(timezone.utc).isoformat()

    # ── Sessions ────────────────────────────────────────────────────────

    def create_session(
        self,
        title: str | None = None,
        model: str | None = None,
        system_prompt: str | None = None,
        document_ids: List[str] | None = None,
        private: bool = False,
        agent_type: str | None = None,
        device: str | None = None,
        mail_provider: str | None = None,
        kind: str | None = None,
    ) -> Optional[Dict[str, Any]]:
        """Create a new chat session.

        ``kind`` defaults from the title (``Eval:`` / ``Schedule:`` prefixes),
        since the eval driver creates chats through the plain API.
        """
        session_id = str(uuid.uuid4())
        now = self._now()
        # An explicit caller-supplied model wins; otherwise resolve against
        # the user's configured default_model.
        model = model or resolved_default_model()
        # A non-placeholder title at creation is an explicit caller choice —
        # pin it so the auto-retitler never overwrites it (#2165).
        title_is_custom = 0 if is_placeholder_title(title) else 1
        title = title or "New Chat"
        # The flagship, not `chat`: callers that don't pass an agent_type (API
        # clients, the scheduler) would otherwise land on a hidden agent the
        # picker no longer offers.
        agent_type = agent_type or "gaia"
        device = device or "gpu"
        kind = kind or session_kind_for_title(title)
        if kind not in SESSION_KINDS:
            raise ValueError(
                f"Unknown session kind {kind!r}; expected one of {SESSION_KINDS}"
            )
        # mail_provider is a FILTER (#1596): no pick stays NULL ("every
        # connected mailbox") — never silently coerce to google.

        with self._transaction():
            self._conn.execute(
                """INSERT INTO sessions (id, title, title_is_custom, created_at, updated_at, model, system_prompt, private, agent_type, device, mail_provider, kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id,
                    title,
                    title_is_custom,
                    now,
                    now,
                    model,
                    system_prompt,
                    1 if private else 0,
                    agent_type,
                    device,
                    mail_provider,
                    kind,
                ),
            )

            # Attach documents if provided
            if document_ids:
                for doc_id in document_ids:
                    self._conn.execute(
                        """INSERT OR IGNORE INTO session_documents
                           (session_id, document_id, attached_at)
                           VALUES (?, ?, ?)""",
                        (session_id, doc_id, now),
                    )

        return self.get_session(session_id)

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get session by ID with message count and document IDs."""
        with self._lock:
            row = self._conn.execute(
                """SELECT s.*,
                          (SELECT COUNT(*) FROM messages WHERE session_id = s.id AND role != 'autonomous') as message_count
                   FROM sessions s WHERE s.id = ?""",
                (session_id,),
            ).fetchone()

            if not row:
                return None

            session = dict(row)

            # Get attached document IDs
            doc_rows = self._conn.execute(
                "SELECT document_id FROM session_documents WHERE session_id = ?",
                (session_id,),
            ).fetchall()
            session["document_ids"] = [r["document_id"] for r in doc_rows]

            return session

    def list_sessions(self, limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
        """List sessions ordered by most recently updated."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT s.*,
                          (SELECT COUNT(*) FROM messages WHERE session_id = s.id AND role != 'autonomous') as message_count
                   FROM sessions s
                   ORDER BY s.updated_at DESC, s.rowid DESC
                   LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()

            sessions = []
            for row in rows:
                session = dict(row)
                doc_rows = self._conn.execute(
                    "SELECT document_id FROM session_documents WHERE session_id = ?",
                    (session["id"],),
                ).fetchall()
                session["document_ids"] = [r["document_id"] for r in doc_rows]
                sessions.append(session)

            return sessions

    def search_sessions(
        self, query: str, limit: int = 20, include_automated: bool = False
    ) -> tuple[List[Dict[str, Any]], bool]:
        """Chats whose title or messages contain *query*, newest first.

        Matching ignores case and accents. Each result carries a snippet
        around its first hit: the earliest message, else the title. Eval and
        scheduled chats count only with *include_automated*, so they never
        push a chat the sidebar shows past *limit*.

        Returns:
            The results, and whether more chats matched than *limit*.
        """
        needle = fold(query.strip())
        if not needle:
            return [], False
        # One batch per transaction, so a large first backfill lets other
        # writers in between batches.
        while True:
            with self._transaction():
                unfolded = self._conn.execute(
                    "SELECT id, content FROM messages "
                    "WHERE search_text IS NULL LIMIT 2000"
                ).fetchall()
                self._conn.executemany(
                    "UPDATE messages SET search_text = ? WHERE id = ?",
                    [(fold(r["content"] or ""), r["id"]) for r in unfolded],
                )
            if not unfolded:
                break
        automated = "" if include_automated else " WHERE kind NOT IN (?, ?)"
        with self._transaction():
            sessions = self._conn.execute(
                f"SELECT id, title FROM sessions{automated} ORDER BY updated_at DESC, rowid DESC",
                () if include_automated else AUTOMATED_SESSION_KINDS,
            ).fetchall()
            first_hit = {
                r["session_id"]: r["first_id"]
                for r in self._conn.execute(
                    "SELECT session_id, MIN(id) AS first_id FROM messages "
                    "WHERE role IN ('user', 'assistant') "
                    "AND instr(search_text, ?) > 0 GROUP BY session_id",
                    (needle,),
                )
            }
            matched = [
                s
                for s in sessions
                if s["id"] in first_hit or needle in fold(s["title"])
            ]
            truncated = len(matched) > limit
            matched = matched[:limit]
            hit_ids = [first_hit[s["id"]] for s in matched if s["id"] in first_hit]
            content = {}
            if hit_ids:
                marks = ", ".join("?" for _ in hit_ids)
                content = {
                    r["id"]: r["content"]
                    for r in self._conn.execute(
                        f"SELECT id, content FROM messages WHERE id IN ({marks})",
                        hit_ids,
                    )
                }

        results: List[Dict[str, Any]] = []
        for s in matched:
            if s["id"] in first_hit:
                field, text = "message", content[first_hit[s["id"]]]
            else:
                field, text = "title", s["title"]
            results.append(
                {
                    "session_id": s["id"],
                    "title": s["title"],
                    "field": field,
                    "snippet": snippet(text, needle),
                }
            )
        return results, truncated

    def set_session_pinned(self, session_id: str, pinned: bool) -> bool:
        """Pin or unpin a chat. Leaves ``updated_at`` alone so it keeps its place."""
        with self._transaction():
            cur = self._conn.execute(
                "UPDATE sessions SET pinned = ? WHERE id = ?",
                (1 if pinned else 0, session_id),
            )
        return cur.rowcount > 0

    def mark_session_read(self, session_id: str) -> bool:
        """Clear a chat's unread flag (the user opened it)."""
        with self._transaction():
            cur = self._conn.execute(
                "UPDATE sessions SET unread = 0 WHERE id = ?", (session_id,)
            )
        return cur.rowcount > 0

    def finish_session_run(self, session_id: str, status: str) -> bool:
        """Record how a turn ended (``done``/``failed``/``stopped``) and mark it unread."""
        if status not in ("done", "failed", "stopped"):
            raise ValueError(f"Unknown run status {status!r}")
        with self._transaction():
            cur = self._conn.execute(
                "UPDATE sessions SET last_run_status = ?, unread = 1 WHERE id = ?",
                (status, session_id),
            )
        return cur.rowcount > 0

    def count_sessions(self) -> int:
        """Count total sessions."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) as cnt FROM sessions").fetchone()
            return int(row["cnt"])

    def update_session(
        self,
        session_id: str,
        title: str | None = None,
        system_prompt: str | None = None,
        document_ids: list | None = None,
        private: bool | None = None,
        agent_type: str | None = None,
        device: str | None = None,
        model: str | None = None,
        mail_provider: str | None = None,
        title_is_custom: bool | None = None,
        icon: str | None = None,
        icon_hue: str | None = None,
    ) -> Optional[Dict[str, Any]]:
        """Update session title, system prompt, agent_type, device, model, mail_provider, private flag, and/or document_ids.

        ``title_is_custom`` pins/unpins the title against auto-retitling
        (#2165); omit it (None) to leave the pin unchanged — the backend
        auto-titler relies on that so its own updates never pin.

        ``icon`` with ``icon_hue`` (None = the icon's own hue) is the user's
        pick; ``icon="auto"`` goes back to GAIA's. A rename keeps GAIA's icon
        unless the new title names another.
        """
        updates: list[str] = []
        params: list[Any] = []

        if title is not None:
            updates.append("title = ?")
            params.append(title)
        if title_is_custom is not None:
            updates.append("title_is_custom = ?")
            params.append(1 if title_is_custom else 0)
        if icon is not None:
            updates.append("chosen_icon = ?, chosen_hue = ?")
            params.extend([None, None] if icon == "auto" else [icon, icon_hue])
        if model is not None:
            updates.append("model = ?")
            params.append(model)
        if system_prompt is not None:
            updates.append("system_prompt = ?")
            params.append(system_prompt)
        if private is not None:
            updates.append("private = ?")
            params.append(1 if private else 0)
        if agent_type is not None:
            updates.append("agent_type = ?")
            params.append(agent_type)
        if device is not None:
            updates.append("device = ?")
            params.append(device)
        if mail_provider is not None:
            updates.append("mail_provider = ?")
            params.append(mail_provider)

        # A rename or title pin isn't activity: the chat keeps its place in the list.
        changes_more_than_title = any(
            v is not None
            for v in (
                model,
                system_prompt,
                private,
                agent_type,
                device,
                mail_provider,
                document_ids,
            )
        )
        if changes_more_than_title:
            updates.append("updated_at = ?")
            params.append(self._now())
        params.append(session_id)

        with self._transaction():
            if title is not None:
                self._refresh_auto_icon(session_id, title)
            if updates:
                self._conn.execute(
                    f"UPDATE sessions SET {', '.join(updates)} WHERE id = ?",
                    params,
                )
            if private:
                # A chat made private keeps no usage record, as one started private.
                self._conn.execute(
                    "DELETE FROM usage_turns WHERE session_id = ?", (session_id,)
                )
            # Update session-document attachments via the join table.
            # Replace the full set: delete all existing links then re-insert
            # so the final state exactly matches the supplied list.
            if document_ids is not None:
                self._conn.execute(
                    "DELETE FROM session_documents WHERE session_id = ?",
                    (session_id,),
                )
                now = self._now()
                for doc_id in document_ids:
                    self._conn.execute(
                        """INSERT OR IGNORE INTO session_documents
                           (session_id, document_id, attached_at)
                           VALUES (?, ?, ?)""",
                        (session_id, doc_id, now),
                    )

        return self.get_session(session_id)

    def _refresh_auto_icon(self, session_id: str, title: str) -> None:
        """Before a rename to *title*: keep GAIA's icon for the chat or replace it.

        Runs inside the caller's transaction.
        """
        row = self._conn.execute(
            "SELECT id, title, icon FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None or title == row["title"]:
            return
        # A chat that is unnamed again has nothing to draw.
        icon = (
            None
            if is_placeholder_title(title)
            else icon_from_title(title) or icon_of(dict(row)).name
        )
        self._conn.execute(
            "UPDATE sessions SET icon = ? WHERE id = ?", (icon, session_id)
        )

    def set_auto_icon(self, session_id: str, icon: str) -> None:
        """Set GAIA's icon for the chat; one the user picked still shows."""
        with self._transaction():
            self._conn.execute(
                "UPDATE sessions SET icon = ? WHERE id = ?", (icon, session_id)
            )

    def set_provisional_title(self, session_id: str, title: str) -> bool:
        """Name a chat that still has a placeholder title; True when renamed.

        ``title_is_custom`` stays off, so the auto-titler can still replace it.
        A title the user or an API caller chose is never touched.
        """
        with self._transaction():
            row = self._conn.execute(
                "SELECT title, title_is_custom FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if row is None or row[1] or not is_placeholder_title(row[0]):
                return False
            self._conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (title, self._now(), session_id),
            )
        return True

    def replace_auto_title(
        self, session_id: str, expected: str, title: str, icon: str | None = None
    ) -> bool:
        """Swap an auto title for *title* only if it is still *expected*.

        *icon* is saved with it; None leaves the chat to read one from the
        new title.

        True when renamed. A rename that lands first (a new title or a pin)
        makes this a no-op, in one statement, so it can never be overwritten.
        """
        with self._transaction():
            cursor = self._conn.execute(
                """UPDATE sessions SET title = ?, updated_at = ?, icon = ?
                   WHERE id = ? AND title = ? AND title_is_custom = 0""",
                (title, self._now(), icon, session_id, expected),
            )
            return cursor.rowcount > 0

    def hide_private_titles(self, names_private: Callable[[str, str], bool]) -> int:
        """Rename each chat whose auto title names a private fact; how many.

        *names_private* gets ``(title, created_at)``. Such a chat goes back to
        ``HIDDEN_TITLE`` and drops its icon, which could hint at the fact. A title
        the user typed is never touched, and ``updated_at`` stays, so the chat
        keeps its place in the list.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, title, created_at FROM sessions WHERE title_is_custom = 0"
            ).fetchall()
        named = [
            (sid, title)
            for sid, title, created in rows
            if not is_placeholder_title(title) and names_private(title, created)
        ]
        hidden = 0
        with self._transaction():
            for sid, title in named:
                hidden += self._conn.execute(
                    "UPDATE sessions SET title = ?, icon = NULL "
                    "WHERE id = ? AND title = ? AND title_is_custom = 0",
                    (HIDDEN_TITLE, sid, title),
                ).rowcount
        return hidden

    def delete_session(self, session_id: str) -> bool:
        """Delete a session and its messages."""
        with self._transaction():
            cursor = self._conn.execute(
                "DELETE FROM sessions WHERE id = ?", (session_id,)
            )
            deleted = cursor.rowcount > 0
        if deleted:
            self._truncate_wal()
        return deleted

    def _truncate_wal(self) -> None:
        """Drop the write-ahead log, which still holds the deleted rows' old pages."""
        if self._db_path == ":memory:":
            return
        with self._lock:
            busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if busy:
            # Another connection is reading; the log is cleared at its next checkpoint.
            logger.warning(
                "Deleted chat data may stay in %s-wal until GAIA's next checkpoint: "
                "another connection kept the log from being cleared.",
                self._db_path,
            )

    def expired_sessions(self, days: int) -> List[Dict[str, Any]]:
        """Unpinned chats with no activity in the last *days* days, oldest first."""
        with self._lock:
            ids = [
                row[0]
                for row in self._conn.execute(
                    "SELECT id FROM sessions WHERE COALESCE(pinned, 0) = 0 "
                    "AND julianday(updated_at) < julianday('now', ?) "
                    "ORDER BY julianday(updated_at)",
                    (f"-{int(days)} days",),
                )
            ]
        return [s for s in (self.get_session(i) for i in ids) if s is not None]

    def scrub_deleted(self) -> None:
        """Clear the write-ahead log, so deleted chats cannot be read from disk."""
        with self._lock:
            busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if busy:
            raise sqlite3.OperationalError(
                f"Chats were deleted from {self._db_path}, but another connection "
                "kept its write-ahead log from being cleared, so their text may "
                "remain there until GAIA restarts."
            )

    # ── Messages ────────────────────────────────────────────────────────

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        rag_sources: List[Dict] | None = None,
        agent_steps: List[Dict] | None = None,
        tokens_prompt: int | None = None,
        tokens_completion: int | None = None,
        inference_stats: Dict | None = None,
        model_messages: List[Dict] | None = None,
        turn_summary: Dict | None = None,
        library_notices: List[str] | None = None,
        ends_turn: bool = False,
        stopped: bool = False,
        failed: bool = False,
        agent_program: str | None = None,
        failure: str | None = None,
        retryable: bool | None = None,
        answered: bool = True,
        no_answer: bool = False,
    ) -> int:
        """Add a message to a session. Returns message ID.

        ``ends_turn`` marks it as the reply of this process's running turn in
        the session, whose unfinished-turn row is deleted with it. If that
        turn resent a question, *answered* says whether this reply takes the
        place of the old turns or they come back. *no_answer* marks a reply
        that holds only the reason there is none.
        """
        sources_json = json.dumps(rag_sources) if rag_sources else None
        steps_json = json.dumps(agent_steps) if agent_steps else None
        stats_json = json.dumps(inference_stats) if inference_stats else None
        model_json = json.dumps(model_messages) if model_messages is not None else None
        summary_json = json.dumps(turn_summary) if turn_summary else None
        notices_json = json.dumps(library_notices) if library_notices else None

        with self._transaction():
            cursor = self._conn.execute(
                """INSERT INTO messages
                   (session_id, role, content, created_at, rag_sources,
                    agent_steps, tokens_prompt, tokens_completion, inference_stats, model_messages,
                    turn_summary, library_notices, stopped, failed, agent_program, failure,
                    retryable, no_answer)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id,
                    role,
                    content,
                    self._now(),
                    sources_json,
                    steps_json,
                    tokens_prompt,
                    tokens_completion,
                    stats_json,
                    model_json,
                    summary_json,
                    notices_json,
                    int(stopped),
                    int(failed),
                    agent_program,
                    failure if failed else None,
                    int(retryable) if failed and retryable is not None else None,
                    int(no_answer),
                ),
            )

            # Update session timestamp
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (self._now(), session_id),
            )
            msg_id = cursor.lastrowid
            self._record_usage(msg_id, session_id, inference_stats)
            if ends_turn:
                self._end_own_turn(session_id, answered)

        return msg_id or 0

    def upsert_message(
        self,
        session_id: str,
        msg_id: int | None,
        role: str,
        content: str,
        rag_sources: List[Dict] | None = None,
        agent_steps: List[Dict] | None = None,
        tokens_prompt: int | None = None,
        tokens_completion: int | None = None,
        inference_stats: Dict | None = None,
        model_messages: List[Dict] | None = None,
        turn_summary: Dict | None = None,
        library_notices: List[str] | None = None,
        ends_turn: bool = False,
        stopped: bool = False,
        failed: bool = False,
        agent_program: str | None = None,
        failure: str | None = None,
        retryable: bool | None = None,
        answered: bool = True,
        no_answer: bool = False,
    ) -> int:
        """Atomically replace a message with a fresh row. Returns the new ID.

        When ``msg_id`` is not None the old row is deleted and the new row is
        inserted in the SAME transaction, so a crash or exception can never leave
        the session without the message (the failure mode of a separate
        ``delete_message`` + ``add_message``). A new id is minted rather than
        reusing ``msg_id`` to keep the delete-then-insert id semantics.

        ``ends_turn`` marks it as the reply of this process's running turn,
        and ``answered`` and ``no_answer`` say how it ended, as in
        :meth:`add_message`.
        """
        sources_json = json.dumps(rag_sources) if rag_sources else None
        steps_json = json.dumps(agent_steps) if agent_steps else None
        stats_json = json.dumps(inference_stats) if inference_stats else None
        model_json = json.dumps(model_messages) if model_messages is not None else None
        summary_json = json.dumps(turn_summary) if turn_summary else None
        notices_json = json.dumps(library_notices) if library_notices else None

        with self._transaction():
            if msg_id is not None:
                self._conn.execute(
                    "DELETE FROM messages WHERE id = ? AND session_id = ?",
                    (msg_id, session_id),
                )

            cursor = self._conn.execute(
                """INSERT INTO messages
                   (session_id, role, content, created_at, rag_sources,
                    agent_steps, tokens_prompt, tokens_completion, inference_stats, model_messages,
                    turn_summary, library_notices, stopped, failed, agent_program, failure,
                    retryable, no_answer)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id,
                    role,
                    content,
                    self._now(),
                    sources_json,
                    steps_json,
                    tokens_prompt,
                    tokens_completion,
                    stats_json,
                    model_json,
                    summary_json,
                    notices_json,
                    int(stopped),
                    int(failed),
                    agent_program,
                    failure if failed else None,
                    int(retryable) if failed and retryable is not None else None,
                    int(no_answer),
                ),
            )

            # Update session timestamp
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (self._now(), session_id),
            )
            new_id = cursor.lastrowid
            if msg_id is not None:
                self._conn.execute(
                    "DELETE FROM usage_turns WHERE message_id = ?", (msg_id,)
                )
            self._record_usage(new_id, session_id, inference_stats)
            if ends_turn:
                self._end_own_turn(session_id, answered)

        return new_id or 0

    def get_messages(
        self, session_id: str, limit: int = 100, offset: int = 0
    ) -> List[Dict[str, Any]]:
        """Get messages for a session, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM messages
                   WHERE session_id = ? AND role != 'autonomous'
                   ORDER BY created_at ASC, id ASC
                   LIMIT ? OFFSET ?""",
                (session_id, limit, offset),
            ).fetchall()

        return self._decode_messages(rows)

    @staticmethod
    def _decode_messages(rows) -> List[Dict[str, Any]]:
        messages = []
        for row in rows:
            msg = dict(row)
            msg.pop("model_messages", None)
            if msg.get("rag_sources"):
                try:
                    msg["rag_sources"] = json.loads(msg["rag_sources"])
                except (json.JSONDecodeError, TypeError):
                    msg["rag_sources"] = None
            if msg.get("agent_steps"):
                try:
                    msg["agent_steps"] = json.loads(msg["agent_steps"])
                except (json.JSONDecodeError, TypeError):
                    msg["agent_steps"] = None
            if msg.get("inference_stats"):
                try:
                    msg["inference_stats"] = with_timed_speeds(
                        json.loads(msg["inference_stats"])
                    )
                except (json.JSONDecodeError, TypeError):
                    msg["inference_stats"] = None
            if msg.get("page_elements"):
                try:
                    msg["page_elements"] = json.loads(msg["page_elements"])
                except (json.JSONDecodeError, TypeError) as exc:
                    logger.warning(
                        "Message %s has unreadable picked elements: %s",
                        msg.get("id"),
                        exc,
                    )
                    msg["page_elements"] = None
            if msg.get("library_notices"):
                try:
                    msg["library_notices"] = json.loads(msg["library_notices"])
                except (json.JSONDecodeError, TypeError):
                    msg["library_notices"] = None
            if msg.get("turn_summary"):
                try:
                    msg["turn_summary"] = json.loads(msg["turn_summary"])
                except (json.JSONDecodeError, TypeError) as exc:
                    logger.warning(
                        "Message %s has an unreadable turn summary: %s",
                        msg.get("id"),
                        exc,
                    )
                    msg["turn_summary"] = None
            if msg.get("automation"):
                try:
                    msg["automation"] = json.loads(msg["automation"])
                except (json.JSONDecodeError, TypeError) as exc:
                    logger.warning(
                        "Message %s has unreadable automation details: %s",
                        msg.get("id"),
                        exc,
                    )
                    msg["automation"] = None
            messages.append(msg)

        return messages

    def get_turn_summaries(self, session_id: str) -> List[Dict[str, Any]]:
        """Every answer's id, time and turn summary, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, created_at, turn_summary FROM messages "
                "WHERE session_id = ? AND role = 'assistant' "
                "AND turn_summary IS NOT NULL ORDER BY created_at ASC, id ASC",
                (session_id,),
            ).fetchall()
        out = []
        for row in rows:
            try:
                summary = json.loads(row["turn_summary"])
            except ValueError as e:
                raise RuntimeError(
                    f"Message {row['id']} in chat {session_id} has an unreadable "
                    f"turn summary ({e})."
                ) from e
            out.append(
                {"id": row["id"], "created_at": row["created_at"], "summary": summary}
            )
        return out

    def answer_costs(
        self, session_id: Optional[str] = None, since_day: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Each answer's saved cost, oldest first, for one chat or from *since_day* on.

        *since_day* is a ``YYYY-MM-DD`` prefix compared as text, so it must sit at
        or before the day wanted; callers trim the rows to the exact instant.
        """
        where = ["role = 'assistant'", "turn_summary IS NOT NULL"]
        args: List[Any] = []
        if session_id is not None:
            where.append("session_id = ?")
            args.append(session_id)
        if since_day is not None:
            where.append("created_at >= ?")
            args.append(since_day)
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, session_id, created_at, turn_summary FROM messages "
                f"WHERE {' AND '.join(where)} ORDER BY created_at ASC, id ASC",
                args,
            ).fetchall()
        out = []
        for row in rows:
            try:
                summary = json.loads(row["turn_summary"])
            except ValueError as e:
                raise RuntimeError(
                    f"Message {row['id']} in chat {row['session_id']} has an "
                    f"unreadable turn summary ({e}); inspect the messages table "
                    "in the chat database."
                ) from e
            cost = summary.get("cost") if isinstance(summary, dict) else None
            model = summary.get("model") if isinstance(summary, dict) else None
            out.append(
                {
                    "message_id": row["id"],
                    "session_id": row["session_id"],
                    "created_at": row["created_at"],
                    "cost": cost if isinstance(cost, dict) else {"kind": "unknown"},
                    "model": model.get("name") if isinstance(model, dict) else None,
                    "remote": (
                        bool(model.get("remote")) if isinstance(model, dict) else None
                    ),
                }
            )
        return out

    def get_message_times(self, session_id: str) -> Dict[int, str]:
        """Message id -> when it was written, for every message in the chat."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, created_at FROM messages WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return {row["id"]: row["created_at"] for row in rows}

    def get_context_messages(self, session_id: str) -> List[Dict[str, Any]]:
        """Read model history separately from paginated UI activity metadata."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, content, model_messages, automation FROM messages "
                "WHERE session_id = ? ORDER BY created_at ASC, id ASC",
                (session_id,),
            ).fetchall()
        messages = []
        for row in rows:
            message = dict(row)
            if message["model_messages"] is not None:
                try:
                    message["model_messages"] = json.loads(message["model_messages"])
                except (TypeError, json.JSONDecodeError) as exc:
                    raise ValueError(
                        f"Cannot restore model history for session {session_id}; "
                        "inspect the messages table in the chat database."
                    ) from exc
            messages.append(message)
        return messages

    def latest_message_id(
        self, session_id: str, role: Optional[str] = None
    ) -> Optional[int]:
        """The id of the newest message (of *role*, if given), or None when none.

        An automation's message is not part of the conversation, so not counted.
        """
        role_clause = " AND role = ?" if role else ""
        params = (session_id, role) if role else (session_id,)
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM messages WHERE session_id = ? AND automation IS NULL"
                + role_clause
                + " ORDER BY created_at DESC, id DESC LIMIT 1",
                params,
            ).fetchone()
        return row["id"] if row else None

    def get_message_record(
        self, session_id: str, message_id: int
    ) -> Optional[Dict[str, Any]]:
        """One message with its model messages and stats decoded."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id, role, content, model_messages, inference_stats "
                "FROM messages WHERE session_id = ? AND id = ?",
                (session_id, message_id),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        for key in ("model_messages", "inference_stats"):
            if record[key] is not None:
                try:
                    record[key] = json.loads(record[key])
                except (TypeError, json.JSONDecodeError) as exc:
                    raise ValueError(
                        f"Cannot read {key} of message {message_id} in session "
                        f"{session_id}; inspect the messages table in the chat "
                        "database."
                    ) from exc
        return record

    def turn_performance(self, session_id: str) -> List[Dict[str, Any]]:
        """Each answered turn's recorded performance, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, created_at, inference_stats FROM messages "
                "WHERE session_id = ? AND role = 'assistant' "
                "AND inference_stats IS NOT NULL ORDER BY created_at ASC, id ASC",
                (session_id,),
            ).fetchall()
        turns = []
        for row in rows:
            try:
                stats = json.loads(row["inference_stats"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f"Cannot read inference_stats of message {row['id']} in session "
                    f"{session_id}; inspect the messages table in the chat database."
                ) from exc
            performance = stats.get("performance") if isinstance(stats, dict) else None
            if isinstance(performance, dict):
                # Rows saved before totals were checked can hold Infinity/NaN.
                bad = non_finite_field(performance)
                if bad:
                    logger.warning(
                        "Skipping turn performance of message %s in chat %s: "
                        "%s is not finite",
                        row["id"],
                        session_id,
                        bad,
                    )
                    continue
                turns.append(
                    {
                        "message_id": row["id"],
                        "created_at": row["created_at"],
                        **timed_performance(performance),
                    }
                )
        return turns

    def replace_answer(
        self,
        session_id: str,
        message_id: int,
        content: str,
        model_messages: List[Dict] | None,
        inference_stats: Dict | None,
    ) -> bool:
        """Swap an assistant message's answer in place, keeping its id and steps."""
        model_json = json.dumps(model_messages) if model_messages is not None else None
        stats_json = json.dumps(inference_stats) if inference_stats else None
        with self._transaction():
            cursor = self._conn.execute(
                "UPDATE messages SET content = ?, model_messages = ?, "
                "inference_stats = ?, no_answer = 0 "
                "WHERE session_id = ? AND id = ? AND role = 'assistant'",
                (content, model_json, stats_json, session_id, message_id),
            )
            if cursor.rowcount > 0:
                self._conn.execute(
                    "DELETE FROM usage_turns WHERE message_id = ?", (message_id,)
                )
                self._record_usage(message_id, session_id, inference_stats)
        return cursor.rowcount > 0

    def get_conversation_messages(
        self, session_id: str, message_id: int, and_below: bool = False
    ) -> List[Dict[str, Any]]:
        """``id``, ``role``, ``content`` and ``turn_ended_at`` of the user and
        assistant messages a delete would remove: *message_id*, and with
        *and_below* every later one too.

        ``turn_ended_at`` is when the turn's answer was saved, which is when
        memory stores both of its turns: the reply's time for a question, the
        message's own for an answer. A question with no reply has none.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, role, content, created_at FROM messages "
                "WHERE session_id = ? AND id >= ? "
                "AND role IN ('user', 'assistant') ORDER BY id",
                (session_id, message_id),
            ).fetchall()
        rows = [dict(r) for r in rows]
        if not rows or rows[0]["id"] != message_id:
            return []
        picked = rows if and_below else rows[:1]
        out = []
        for i, row in enumerate(picked):
            if row["role"] == "assistant":
                ended = row["created_at"]
            else:
                after = rows[i + 1] if i + 1 < len(rows) else None
                ended = (
                    after["created_at"]
                    if after and after["role"] == "assistant"
                    else None
                )
            out.append(
                {
                    "id": row["id"],
                    "role": row["role"],
                    "content": row["content"],
                    "turn_ended_at": ended,
                }
            )
        return out

    def delete_message(self, session_id: str, message_id: int) -> bool:
        """Delete a single message by ID.

        Args:
            session_id: Session the message belongs to (for safety).
            message_id: ID of the message to delete.

        Returns:
            True if a message was deleted, False if not found.
        """
        with self._transaction():
            self._conn.execute(
                "UPDATE messages SET model_messages = NULL "
                "WHERE id = (SELECT id FROM messages WHERE session_id = ? AND id > ? "
                "AND role IN ('user', 'assistant') ORDER BY id LIMIT 1) "
                "AND role = 'assistant' AND EXISTS "
                "(SELECT 1 FROM messages WHERE id = ? AND session_id = ? AND role = 'user')",
                (session_id, message_id, message_id, session_id),
            )
            cursor = self._conn.execute(
                "DELETE FROM messages WHERE id = ? AND session_id = ?",
                (message_id, session_id),
            )
            deleted = cursor.rowcount > 0

        if deleted:
            logger.info("Deleted message %d from session %s", message_id, session_id)

        return deleted

    def delete_messages_from(self, session_id: str, message_id: int) -> int:
        """Delete a message and all subsequent messages in the session, except
        what automations delivered: asking again must not erase a reminder.

        Used for the "resend" flow: removes the target message and everything
        after it so the user can re-submit from that point.

        Args:
            session_id: Session the messages belong to.
            message_id: ID of the first message to delete. All messages with
                        id >= this value in the same session are removed.

        Returns:
            Number of messages deleted.
        """
        with self._transaction():
            cursor = self._conn.execute(
                "DELETE FROM messages WHERE session_id = ? AND id >= ? "
                "AND automation IS NULL",
                (session_id, message_id),
            )
            count = cursor.rowcount

        if count:
            logger.info(
                "Deleted %d message(s) from session %s starting at id %d",
                count,
                session_id,
                message_id,
            )

        return count

    def count_messages(self, session_id: str) -> int:
        """Count messages in a session."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) as cnt FROM messages WHERE session_id = ? AND role != 'autonomous'",
                (session_id,),
            ).fetchone()
            return int(row["cnt"])

    # ── Unfinished turns ────────────────────────────────────────────────

    def begin_turn(
        self,
        session_id: str,
        question: str,
        page_elements: List[Dict] | None = None,
        replace_from: int | None = None,
    ) -> int:
        """Save the user's *question* and mark its reply as started, together.

        The row is this process's: only this process saves into or closes it,
        and another server closes it only once this process has exited.
        ``page_elements`` are the elements the user picked in the browser pane.
        *replace_from* is an earlier question this one resends: that message
        and everything after it leave the chat until this turn ends, and come
        back unless it ends with a finished answer.
        Returns the question's message id.
        """
        now = self._now()
        picked_json = json.dumps(page_elements) if page_elements else None
        with self._transaction():
            # A resend a full disk kept from saving never ended: this turn's
            # answer must not count as its own and drop what it set aside.
            for turn in self._conn.execute(
                "SELECT question_id FROM unfinished_turns "
                "WHERE session_id = ? AND owner = ?",
                (session_id, current_owner()),
            ).fetchall():
                self._settle_replaced(turn["question_id"], False)
            cursor = self._conn.execute(
                "INSERT INTO messages (session_id, role, content, created_at, page_elements) "
                "VALUES (?, 'user', ?, ?, ?)",
                (session_id, question, now, picked_json),
            )
            question_id = cursor.lastrowid
            if replace_from is not None:
                self._set_aside(session_id, replace_from, question_id)
            self._conn.execute(
                """INSERT INTO unfinished_turns
                   (question_id, session_id, owner, started_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (question_id, session_id, current_owner(), now, now),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id)
            )
        return question_id

    def _end_own_turn(self, session_id: str, answered: bool) -> None:
        # Inside the caller's transaction. A session runs one turn at a time
        # per process, so this is the turn the reply belongs to.
        ended = self._conn.execute(
            "SELECT question_id FROM unfinished_turns "
            "WHERE session_id = ? AND owner = ?",
            (session_id, current_owner()),
        ).fetchall()
        self._conn.execute(
            "DELETE FROM unfinished_turns WHERE session_id = ? AND owner = ?",
            (session_id, current_owner()),
        )
        for row in ended:
            self._settle_replaced(row["question_id"], answered)

    def _set_aside(self, session_id: str, message_id: int, question_id: int) -> None:
        # Inside the caller's transaction. What automations delivered stays:
        # asking again must not take a reminder away.
        ended_at = {
            m["id"]: m["turn_ended_at"]
            for m in self.get_conversation_messages(session_id, message_id, True)
        }
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE session_id = ? AND id >= ? AND id < ? "
            "AND automation IS NULL",
            (session_id, message_id, question_id),
        ).fetchall()
        if not rows or rows[0]["id"] != message_id or rows[0]["role"] != "user":
            raise LookupError(
                f"Message {message_id} is not a question in chat {session_id}"
            )
        self._conn.executemany(
            "INSERT INTO replaced_messages "
            "(message_id, session_id, question_id, saved_row, turn_ended_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (
                    row["id"],
                    session_id,
                    question_id,
                    json.dumps(dict(row)),
                    ended_at.get(row["id"]),
                )
                for row in rows
            ],
        )
        self._conn.executemany(
            "DELETE FROM messages WHERE id = ?", [(row["id"],) for row in rows]
        )
        self._conn.execute(
            "UPDATE messages SET retry_of = ? WHERE id = ?", (message_id, question_id)
        )

    def _settle_replaced(self, question_id: int, answered: bool) -> None:
        # Inside the caller's transaction: drop what the question replaced, or
        # put it back.
        saved = self._conn.execute(
            "SELECT saved_row FROM replaced_messages "
            "WHERE question_id = ? AND answered = 0 ORDER BY message_id",
            (question_id,),
        ).fetchall()
        if not saved:
            return
        rows = [json.loads(row["saved_row"]) for row in saved]
        question = self._conn.execute(
            "SELECT content, retry_of FROM messages WHERE id = ?", (question_id,)
        ).fetchone()
        back = [] if answered else rows
        if back and question:
            back = _without_empty_tries(rows, question["content"])
        for row in back:
            columns = ", ".join(row)
            marks = ", ".join("?" * len(row))
            self._conn.execute(
                f"INSERT INTO messages ({columns}) VALUES ({marks})",
                tuple(row.values()),
            )
        kept = {row["id"] for row in back}
        self._conn.executemany(
            "DELETE FROM replaced_messages WHERE message_id = ?", [(i,) for i in kept]
        )
        self._conn.execute(
            "UPDATE replaced_messages SET answered = 1 WHERE question_id = ?",
            (question_id,),
        )
        if question and question["retry_of"] not in kept:
            self._conn.execute(
                "UPDATE messages SET retry_of = NULL WHERE id = ?", (question_id,)
            )

    def restore_stranded_messages(self) -> int:
        """Put back what a resend set aside if its turn is no longer recorded.

        Returns how many resends were settled.
        """
        with self._transaction():
            stranded = self._conn.execute(
                "SELECT DISTINCT question_id FROM replaced_messages "
                "WHERE answered = 0 AND question_id NOT IN "
                "(SELECT question_id FROM unfinished_turns)"
            ).fetchall()
            for row in stranded:
                self._settle_replaced(row["question_id"], False)
        return len(stranded)

    def replaced_for_good(self) -> List[Dict[str, Any]]:
        """Replaced messages whose copy in Memory is still to be deleted:
        ``message_id``, ``session_id``, ``role``, ``content``, ``turn_ended_at``.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT message_id, session_id, saved_row, turn_ended_at "
                "FROM replaced_messages WHERE answered = 1 ORDER BY message_id"
            ).fetchall()
        out = []
        for row in rows:
            message = json.loads(row["saved_row"])
            out.append(
                {
                    "message_id": row["message_id"],
                    "session_id": row["session_id"],
                    "role": message["role"],
                    "content": message["content"],
                    "turn_ended_at": row["turn_ended_at"],
                }
            )
        return out

    def forget_replaced(self, message_ids: List[int]) -> None:
        """Delete replaced messages once Memory no longer holds them."""
        with self._transaction():
            self._conn.executemany(
                "DELETE FROM replaced_messages WHERE message_id = ? AND answered = 1",
                [(i,) for i in message_ids],
            )

    def own_turn(self, session_id: str) -> Optional[int]:
        """The question id of this process's unfinished turn in the session."""
        with self._lock:
            row = self._conn.execute(
                "SELECT question_id FROM unfinished_turns "
                "WHERE session_id = ? AND owner = ?",
                (session_id, current_owner()),
            ).fetchone()
        return row["question_id"] if row else None

    def save_turn_partial(
        self,
        question_id: int,
        content: str,
        tools_run: List[str],
        steps: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Keep the reply streamed so far, the tools it started and, given, its steps."""
        with self._transaction():
            if steps is not None:
                self._conn.execute(
                    "UPDATE unfinished_turns SET steps = ? "
                    "WHERE question_id = ? AND owner = ?",
                    (json.dumps(steps), question_id, current_owner()),
                )
            self._conn.execute(
                "UPDATE unfinished_turns SET partial_content = ?, tools_run = ?, "
                "updated_at = ? WHERE question_id = ? AND owner = ?",
                (
                    content,
                    json.dumps(tools_run),
                    self._now(),
                    question_id,
                    current_owner(),
                ),
            )

    def touch_turn(self, question_id: int) -> None:
        """Note that this process's turn is still running, with nothing new to keep."""
        with self._transaction():
            self._conn.execute(
                "UPDATE unfinished_turns SET updated_at = ? "
                "WHERE question_id = ? AND owner = ?",
                (self._now(), question_id, current_owner()),
            )

    def discard_turn(self, question_id: int) -> None:
        """Forget this process's turn, whose outcome the caller reported."""
        with self._transaction():
            self._conn.execute(
                "DELETE FROM unfinished_turns WHERE question_id = ? AND owner = ?",
                (question_id, current_owner()),
            )
            self._settle_replaced(question_id, False)

    def turns_in_progress(self) -> List[Dict[str, Any]]:
        """Unfinished turns: ``question_id``, ``session_id`` and ``owner``."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT question_id, session_id, owner FROM unfinished_turns"
            ).fetchall()
        return [dict(row) for row in rows]

    def close_turn(
        self,
        question_id: int,
        notice: str,
        owner: Optional[str] = None,
        tools_notice: Optional[Callable[[List[str]], str]] = None,
        dated_last_alive: bool = False,
        steps_notice: Optional[Callable[[List[Dict[str, Any]]], str]] = None,
    ) -> Optional[int]:
        """Save *notice* as the reply of an unfinished turn, and end it.

        *dated_last_alive* dates the reply when the turn last recorded
        anything rather than now, for a turn whose process ended some unknown
        time ago.

        *owner* is the process the turn must belong to, this one by default,
        so one server never closes another's live turn. Whatever the turn had
        streamed is kept above the notice; an empty notice keeps it alone.
        *tools_notice*, given the tools the turn had started, adds a line
        saying they ran. The steps the turn had shown are kept on the reply,
        and *steps_notice*, given them, adds a record of what they ran.
        Returns the id of the reply written, or None when
        there was no such turn (it saved its own reply, or its question was
        deleted).
        """
        owner = owner or current_owner()
        with self._transaction():
            row = self._conn.execute(
                "SELECT session_id, partial_content, tools_run, steps, "
                "started_at, updated_at FROM unfinished_turns "
                "WHERE question_id = ? AND owner = ?",
                (question_id, owner),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute(
                "DELETE FROM unfinished_turns WHERE question_id = ? AND owner = ?",
                (question_id, owner),
            )
            tools = json.loads(row["tools_run"] or "[]")
            steps = json.loads(row["steps"] or "[]")
            for step in steps:
                # Nothing runs on: a step still going when the turn was cut stops here.
                step["active"] = False
            parts = [
                (row["partial_content"] or "").strip(),
                steps_notice(steps) if steps and steps_notice else "",
                tools_notice(tools) if tools and tools_notice else "",
                notice,
            ]
            content = "\n\n".join(part for part in parts if part)
            if not content:
                raise ValueError(
                    f"close_turn for question {question_id} has neither "
                    "streamed text nor a notice to save as its reply"
                )
            now = self._now()
            replied_at = now
            if dated_last_alive:
                replied_at = row["updated_at"] or row["started_at"]
            cursor = self._conn.execute(
                "INSERT INTO messages (session_id, role, content, created_at, "
                "agent_steps, no_answer) VALUES (?, 'assistant', ?, ?, ?, ?)",
                (
                    row["session_id"],
                    content,
                    replied_at,
                    json.dumps(steps) if steps else None,
                    int(not parts[0] and not tools),
                ),
            )
            closed_id = cursor.lastrowid
            self._settle_replaced(question_id, False)
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, row["session_id"]),
            )
            return closed_id

    # ── Documents ───────────────────────────────────────────────────────

    def add_document(
        self,
        filename: str,
        filepath: str,
        file_hash: str,
        file_size: int = 0,
        chunk_count: int = 0,
        file_mtime: Optional[float] = None,
        *,
        snapshot: UploadSnapshot | None = None,
    ) -> Optional[Dict[str, Any]]:
        """Add a document to the library. Returns existing doc if hash matches.

        A second app can attach the same content while the first indexes it.
        Read and update the row in one writer transaction so an attachment
        cannot restore a stale indexing status or chunk count. When supplied,
        reserve the snapshot's task before releasing that same transaction.
        """
        doc_id = str(uuid.uuid4())
        now = self._now()

        with self._document_write():
            # Check if document with same hash already exists
            existing = self._conn.execute(
                "SELECT * FROM documents WHERE file_hash = ?", (file_hash,)
            ).fetchone()

            if existing:
                doc = dict(existing)
                # Update last_accessed_at and chunk_count (if newly indexed
                # count is higher, e.g. fixing a previous 0-chunk bug)
                new_chunk_count = max(chunk_count, doc.get("chunk_count", 0))
                # The file moved: follow it instead of keeping a dead path.
                if (
                    filepath != doc["filepath"]
                    and not Path(doc["filepath"] or "").is_file()
                    and Path(filepath).is_file()
                ):
                    doc["filename"], doc["filepath"] = filename, filepath
                    if doc["indexing_status"] == "missing":
                        doc["indexing_status"] = "complete"
                elif filepath != doc["filepath"]:
                    # An attachment can match by content while the library
                    # still owns the original file's path and timestamp.
                    file_mtime = doc["file_mtime"]
                self._conn.execute(
                    """UPDATE documents
                       SET last_accessed_at = ?, chunk_count = ?, file_mtime = ?,
                           filename = ?, filepath = ?, indexing_status = ?
                       WHERE id = ?""",
                    (
                        now,
                        new_chunk_count,
                        file_mtime,
                        doc["filename"],
                        doc["filepath"],
                        doc["indexing_status"],
                        doc["id"],
                    ),
                )
                if snapshot:
                    snapshot.reserve_task(self._conn, doc["id"])
                doc["chunk_count"] = new_chunk_count
                return self._enrich_document(doc)

            # The same file with new content: its row moves to the new content.
            same_file = self._conn.execute(
                "SELECT id FROM documents WHERE filepath = ? ORDER BY indexed_at DESC",
                (filepath,),
            ).fetchone()
            if same_file:
                self._conn.execute(
                    """UPDATE documents
                       SET filename = ?, file_hash = ?, file_size = ?,
                           chunk_count = ?, file_mtime = ?, indexed_at = ?,
                           last_accessed_at = ?, indexing_status = 'complete',
                           last_error = NULL, error_kind = NULL
                       WHERE id = ?""",
                    (
                        filename,
                        file_hash,
                        file_size,
                        chunk_count,
                        file_mtime,
                        now,
                        now,
                        same_file["id"],
                    ),
                )
                doc_id = same_file["id"]
            else:
                self._conn.execute(
                    """INSERT INTO documents
                       (id, filename, filepath, file_hash, file_size, chunk_count,
                        indexed_at, last_accessed_at, file_mtime)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        doc_id,
                        filename,
                        filepath,
                        file_hash,
                        file_size,
                        chunk_count,
                        now,
                        now,
                        file_mtime,
                    ),
                )
            if snapshot:
                snapshot.reserve_task(self._conn, doc_id)
            return self.get_document(doc_id)

    def add_waiting_documents(self, files: List[tuple]) -> Dict[str, str]:
        """Give each ``(filename, filepath, file_size)`` with no library row a ``pending`` one.

        Owned by this process, so however it ends, ``fail_unfinished_indexing``
        marks the rows interrupted. Their content is not hashed yet: the key
        is :func:`waiting_hash` of the path, replaced once the file indexes.
        A waiting row an earlier, ended job left for the path is taken over
        instead of a second one made. Returns ``{filepath: id}`` for the rows.
        """
        now = self._now()
        owner = current_owner()
        made: Dict[str, str] = {}
        with self._transaction():
            for filename, filepath, file_size in files:
                held = self._conn.execute(
                    "SELECT id, file_hash, indexing_status, indexing_owner "
                    "FROM documents WHERE filepath = ?",
                    (filepath,),
                ).fetchall()
                if held:
                    left = [
                        row
                        for row in held
                        if is_waiting_hash(row["file_hash"])
                        and (
                            row["indexing_status"] not in ("pending", "indexing")
                            or owner_is_gone(row["indexing_owner"])
                        )
                    ]
                    if len(left) == len(held):
                        self._conn.execute(
                            "UPDATE documents SET indexing_status = 'pending', "
                            "indexing_owner = ?, last_error = NULL, error_kind = NULL, "
                            "last_accessed_at = ? WHERE id = ?",
                            (owner, now, left[0]["id"]),
                        )
                        made[filepath] = left[0]["id"]
                    continue
                doc_id = str(uuid.uuid4())
                self._conn.execute(
                    """INSERT INTO documents
                       (id, filename, filepath, file_hash, file_size, chunk_count,
                        indexed_at, last_accessed_at, indexing_status, indexing_owner)
                       VALUES (?, ?, ?, ?, ?, 0, ?, ?, 'pending', ?)""",
                    (
                        doc_id,
                        filename,
                        filepath,
                        waiting_hash(filepath),
                        file_size,
                        now,
                        now,
                        owner,
                    ),
                )
                made[filepath] = doc_id
        return made

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """Get document by ID."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM documents WHERE id = ?", (doc_id,)
            ).fetchone()

            if not row:
                return None

            return self._enrich_document(dict(row))

    def get_document_by_hash(self, file_hash: str) -> Optional[Dict[str, Any]]:
        """Get document by its SHA-256 content hash.

        Used by the blob upload endpoint to short-circuit re-indexing when
        the same file content has already been uploaded.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM documents WHERE file_hash = ?", (file_hash,)
            ).fetchone()

            if not row:
                return None

            return self._enrich_document(dict(row))

    def path_held_by_other_content(self, filepath: str, file_hash: str) -> bool:
        """Whether a library row for different content still names *filepath*.

        Compared case-insensitively: on Windows and macOS two names that differ
        only in case are one file.
        """
        wanted = _path_key(filepath)
        with self._lock:
            rows = self._conn.execute(
                "SELECT filepath FROM documents WHERE file_hash != ?", (file_hash,)
            ).fetchall()
        return any(_path_key(row["filepath"] or "") == wanted for row in rows)

    def _enrich_document(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        """Add sessions_using count to document dict.

        NOTE: Caller must hold self._lock.
        """
        row = self._conn.execute(
            "SELECT COUNT(*) as cnt FROM session_documents WHERE document_id = ?",
            (doc["id"],),
        ).fetchone()
        doc["sessions_using"] = row["cnt"]
        return doc

    def list_documents(self) -> List[Dict[str, Any]]:
        """List all documents in the library."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM documents ORDER BY indexed_at DESC"
            ).fetchall()

            docs = []
            for row in rows:
                docs.append(self._enrich_document(dict(row)))
            return docs

    def delete_document(self, doc_id: str) -> bool:
        """Delete a document from the library."""
        with self._transaction():
            cursor = self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            deleted = cursor.rowcount > 0
        if deleted:
            self._truncate_wal()
        return deleted

    # ── Session-Document Attachments ────────────────────────────────────

    def attach_document(self, session_id: str, document_id: str) -> bool:
        """Attach a document to a session."""
        try:
            with self._transaction():
                self._conn.execute(
                    """INSERT OR IGNORE INTO session_documents
                       (session_id, document_id, attached_at)
                       VALUES (?, ?, ?)""",
                    (session_id, document_id, self._now()),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def detach_document(self, session_id: str, document_id: str) -> bool:
        """Detach a document from a session."""
        with self._transaction():
            cursor = self._conn.execute(
                """DELETE FROM session_documents
                   WHERE session_id = ? AND document_id = ?""",
                (session_id, document_id),
            )
            detached = cursor.rowcount > 0
        return detached

    def record_session_upload(
        self, session_id: str, upload_path: str, file_hash: str
    ) -> None:
        """Note that the chat's upload *upload_path* went into the library."""
        with self._transaction():
            self._conn.execute(
                """INSERT OR IGNORE INTO session_uploads
                   (session_id, upload_path, file_hash) VALUES (?, ?, ?)""",
                (session_id, upload_path, file_hash),
            )

    def session_upload_paths(self, session_id: str) -> Set[str]:
        """The chat's uploads already put in the library, attached or not."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT upload_path FROM session_uploads WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return {row["upload_path"] for row in rows}

    def session_upload_hashes(self, session_id: str) -> Set[str]:
        """Content hashes of the chat's uploads that went into the library."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT file_hash FROM session_uploads WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        return {row["file_hash"] for row in rows}

    def unreferenced_hashes(self, hashes: Set[str]) -> Set[str]:
        """Those of *hashes* no library document or chat upload still has."""
        left = set()
        with self._lock:
            for file_hash in hashes:
                held = self._conn.execute(
                    "SELECT 1 FROM documents WHERE file_hash = ? UNION ALL "
                    "SELECT 1 FROM session_uploads WHERE file_hash = ? LIMIT 1",
                    (file_hash, file_hash),
                ).fetchone()
                if held is None:
                    left.add(file_hash)
        return left

    def removed_session_uploads(self, session_id: str) -> Set[str]:
        """The chat's uploads whose document the user took off the chat.

        Matched by content: the library keeps one row per content, which may be
        a document added before the upload.
        """
        with self._lock:
            rows = self._conn.execute(
                """SELECT su.upload_path FROM session_uploads su
                   WHERE su.session_id = ? AND NOT EXISTS (
                       SELECT 1 FROM session_documents sd
                       JOIN documents d ON d.id = sd.document_id
                       WHERE sd.session_id = su.session_id
                         AND d.file_hash = su.file_hash)""",
                (session_id,),
            ).fetchall()
        return {row["upload_path"] for row in rows}

    def get_session_environment(self, session_id: str) -> Dict[str, Any]:
        """The chat's added and removed folders and its internet switch."""
        with self._lock:
            row = self._conn.execute(
                "SELECT folders, withheld, internet_off FROM session_environment "
                "WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return {"folders": [], "withheld": [], "internet_off": False}
        try:
            folders, withheld = json.loads(row["folders"]), json.loads(row["withheld"])
        except ValueError as e:
            raise RuntimeError(
                f"The saved folders for chat {session_id} are unreadable ({e}). "
                "Remove and re-add them in the session panel."
            ) from e
        return {
            "folders": folders,
            "withheld": withheld,
            "internet_off": bool(row["internet_off"]),
        }

    def set_session_environment(
        self,
        session_id: str,
        *,
        folders: List[str],
        withheld: List[str],
        internet_off: bool,
    ) -> None:
        """Replace the chat's environment settings."""
        with self._transaction():
            self._conn.execute(
                """INSERT INTO session_environment
                       (session_id, folders, withheld, internet_off)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET
                       folders = excluded.folders,
                       withheld = excluded.withheld,
                       internet_off = excluded.internet_off""",
                (
                    session_id,
                    json.dumps(folders),
                    json.dumps(withheld),
                    1 if internet_off else 0,
                ),
            )

    def get_session_documents(self, session_id: str) -> List[Dict[str, Any]]:
        """Get all documents attached to a session."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT d.* FROM documents d
                   INNER JOIN session_documents sd ON d.id = sd.document_id
                   WHERE sd.session_id = ?
                   ORDER BY sd.attached_at DESC""",
                (session_id,),
            ).fetchall()
            return [self._enrich_document(dict(row)) for row in rows]

    # ── Document Status ────────────────────────────────────────────

    def begin_document_reindex(
        self,
        doc_id: str,
        previous_hash: str,
        snapshot: UploadSnapshot,
        expected: PreparationGrant | None = None,
    ) -> bool:
        """Replace the old grant and claim this attempt in a single transaction."""
        with self._document_write() as conn:
            if expected and (
                expected.document_id != doc_id or not self.current_preparation(expected)
            ):
                return False
            updated = conn.execute(
                """UPDATE documents SET indexing_status = 'indexing',
                       indexing_owner = ?, chunk_count = 0, last_error = NULL,
                       error_kind = NULL, last_accessed_at = ?
                   WHERE id = ? AND filepath = ? AND file_hash = ?
                     AND indexing_status NOT IN ('indexing', 'pending')""",
                (
                    current_owner(),
                    self._now(),
                    doc_id,
                    str(snapshot.original),
                    previous_hash,
                ),
            )
            if not updated.rowcount:
                return False
            snapshot.begin_reindex(conn, doc_id)
            return True

    def update_document_status(
        self,
        doc_id: str,
        status: str,
        chunk_count: int | None = None,
        last_error: str | None = _UNSET,
        error_kind: str | None = None,
        *,
        snapshot: UploadSnapshot | None = None,
    ) -> bool:
        """Update a document's indexing status and optionally its chunk count.

        Args:
            doc_id: Document ID.
            status: New status ('pending', 'indexing', 'complete', 'failed', 'cancelled').
            chunk_count: If provided, also update the chunk count.
            last_error: Controls the stored error message.
                        Omit (default) to leave the existing value unchanged.
                        Pass None to clear the column (SQL NULL).
                        Pass a string to store that error message.
            error_kind: Stored with ``last_error`` whenever that is written, so
                        a stale kind never outlives the error it described.
            snapshot: The checked path upload, if a native consumer opted in.

        Returns:
            True if the document was found and updated.
        """
        with self._transaction():
            if snapshot:
                self._conn.execute("BEGIN IMMEDIATE")
                if not snapshot.claim_status(self._conn, doc_id):
                    return False
            parts = ["indexing_status = ?", "indexing_owner = ?"]
            params: list = [
                status,
                current_owner() if status in ("pending", "indexing") else None,
            ]
            if chunk_count is not None:
                parts.append("chunk_count = ?")
                params.append(chunk_count)
            # Successful indexing always clears any prior error message.
            # For other statuses, only write last_error when explicitly passed.
            if status == "complete":
                if snapshot and snapshot.reindex:
                    parts.extend(
                        (
                            "file_hash = ?",
                            "file_size = ?",
                            "file_mtime = ?",
                            "indexed_at = ?",
                        )
                    )
                    params.extend(
                        (
                            snapshot.digest,
                            snapshot.info.st_size,
                            snapshot.info.st_mtime,
                            self._now(),
                        )
                    )
                parts.append("last_error = ?")
                params.append(None)
                parts.append("error_kind = ?")
                params.append(None)
            elif last_error is not _UNSET:
                parts.append("error_kind = ?")
                params.append(error_kind if last_error is not None else None)
                parts.append("last_error = ?")
                if (
                    isinstance(last_error, str)
                    and len(last_error) > _MAX_LAST_ERROR_LEN
                ):
                    last_error = last_error[: _MAX_LAST_ERROR_LEN - 1] + "…"
                params.append(last_error)
            parts.append("last_accessed_at = ?")
            params.append(self._now())
            params.append(doc_id)
            cursor = self._conn.execute(
                f"UPDATE documents SET {', '.join(parts)} WHERE id = ?",
                params,
            )
            if snapshot and cursor.rowcount and status in ("indexing", "complete"):
                snapshot.bind(self._conn, doc_id, status)
            return cursor.rowcount > 0

    def fail_unfinished_indexing(self, error: str) -> List[str]:
        """Mark documents left pending or indexing by a process that has ended
        as failed with *error*. Returns their ids."""
        with self._transaction():
            rows = self._conn.execute(
                "SELECT id, indexing_owner FROM documents "
                "WHERE indexing_status IN ('pending', 'indexing')"
            ).fetchall()
            ids = [row["id"] for row in rows if owner_is_gone(row["indexing_owner"])]
            self._conn.executemany(
                "UPDATE documents SET indexing_status = 'failed', last_error = ?, "
                "error_kind = NULL, last_accessed_at = ? WHERE id = ?",
                [(error, self._now(), doc_id) for doc_id in ids],
            )
        return ids

    def reindex_document(
        self,
        doc_id: str,
        file_hash: str,
        file_mtime: float,
        chunk_count: int = 0,
        file_size: int = 0,
    ) -> bool:
        """Update a document after re-indexing due to file change.

        Updates the hash, mtime, chunk count, file size, and resets
        indexed_at to the current time.

        Args:
            doc_id: Document ID.
            file_hash: New SHA-256 hash of the file contents.
            file_mtime: New file modification time (Unix epoch float).
            chunk_count: New chunk count from re-indexing.
            file_size: New file size in bytes.

        Returns:
            True if the document was found and updated.
        """
        with self._transaction():
            cursor = self._conn.execute(
                """UPDATE documents
                   SET file_hash = ?, file_mtime = ?, chunk_count = ?,
                       file_size = ?, indexed_at = ?, indexing_status = 'complete',
                       last_accessed_at = ?
                   WHERE id = ?""",
                (
                    file_hash,
                    file_mtime,
                    chunk_count,
                    file_size,
                    self._now(),
                    self._now(),
                    doc_id,
                ),
            )
            return cursor.rowcount > 0

    def update_document_mtime(self, doc_id: str, file_mtime: float) -> bool:
        """Update only the stored file mtime (when content unchanged).

        Used when the file's mtime changed but the hash is identical
        (e.g., the file was touched without content modification).

        Args:
            doc_id: Document ID.
            file_mtime: New file modification time (Unix epoch float).

        Returns:
            True if the document was found and updated.
        """
        with self._transaction():
            cursor = self._conn.execute(
                "UPDATE documents SET file_mtime = ? WHERE id = ?",
                (file_mtime, doc_id),
            )
            return cursor.rowcount > 0

    def update_document_path(self, doc_id: str, filepath: str) -> bool:
        """Point a library row at its file's new location.

        Args:
            doc_id: Document ID.
            filepath: Where the file now is.

        Returns:
            True if the document was found and updated.
        """
        with self._transaction():
            cursor = self._conn.execute(
                "UPDATE documents SET filepath = ? WHERE id = ?",
                (filepath, doc_id),
            )
            return cursor.rowcount > 0

    def recent_inference_stats(self, limit: int = 500) -> List[Dict]:
        """Inference stats of the newest assistant messages that recorded any."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT inference_stats FROM messages WHERE role = 'assistant' "
                "AND inference_stats IS NOT NULL ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for row in rows:
            try:
                stats = json.loads(row["inference_stats"])
            except ValueError:
                logger.warning("Skipping a message with unreadable inference_stats")
                continue
            if isinstance(stats, dict):
                out.append(with_timed_speeds(stats))
        return out

    # ── Cloud spending ────────────────────────────────────────────────

    def add_cloud_spend(
        self,
        month: str,
        model: str,
        provider: str,
        input_tokens: Optional[int],
        output_tokens: Optional[int],
        usd: Optional[float],
    ) -> None:
        """Record one cloud chat turn; *usd* None when its price is unknown."""
        with self._transaction():
            self._conn.execute(
                "INSERT INTO cloud_spend (month, model, provider, input_tokens, "
                "output_tokens, usd) VALUES (?, ?, ?, ?, ?, ?)",
                (month, model, provider, input_tokens, output_tokens, usd),
            )

    def cloud_answer_providers(self) -> List[str]:
        """The cloud providers that answered a turn on this PC."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT provider FROM cloud_spend"
            ).fetchall()
        return [r["provider"] for r in rows]

    def cloud_spend_since(self, since: datetime) -> List[Dict]:
        """Every cloud turn recorded at or after the aware instant *since*."""
        # Rows are SQLite's UTC "YYYY-MM-DD HH:MM:SS", so the bound is written alike.
        bound = since.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            rows = self._conn.execute(
                "SELECT model, provider, input_tokens, output_tokens, usd "
                "FROM cloud_spend WHERE created_at >= ? ORDER BY id",
                (bound,),
            ).fetchall()
        return [dict(r) for r in rows]

    def cloud_spend_for_month(self, month: str) -> List[Dict]:
        """Every cloud turn recorded in *month* (``YYYY-MM``)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT model, provider, input_tokens, output_tokens, usd "
                "FROM cloud_spend WHERE month = ? ORDER BY id",
                (month,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Settings ──────────────────────────────────────────────────────

    def get_setting(self, key: str, default: str | None = None) -> Optional[str]:
        """Get a setting value by key."""
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def replace_session_model(self, old: str, new: str) -> None:
        """Point every chat that runs on *old* at *new*."""
        with self._transaction():
            self._conn.execute(
                "UPDATE sessions SET model = ? WHERE model = ?", (new, old)
            )

    def set_setting(self, key: str, value: Optional[str]) -> None:
        """Set a setting value. Pass None to delete the key."""
        with self._transaction():
            if value is None:
                self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                self._conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

    # ── Automation deliveries ───────────────────────────────────────────

    def deliver_automation(
        self,
        delivery_id: str,
        *,
        automation_id: str,
        name: str,
        kind: str,
        text: str,
        due_at: float,
        late: bool,
        failed: bool,
        session_id: str,
    ) -> bool:
        """Show the user what an automation says, once per *delivery_id*.

        It becomes a message in chat *session_id* while that chat exists, and a
        notification otherwise. False when it was already delivered.
        """
        with self._transaction():
            if self._conn.execute(
                "SELECT 1 FROM automation_deliveries WHERE id = ?", (delivery_id,)
            ).fetchone():
                return False
            chat = self._conn.execute(
                "SELECT id FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            now = self._now()
            if chat is not None:
                self._conn.execute(
                    "INSERT INTO messages (session_id, role, content, created_at, "
                    "failed, automation) VALUES (?, 'system', ?, ?, ?, ?)",
                    (
                        session_id,
                        text,
                        now,
                        int(failed),
                        json.dumps(
                            {"name": name, "kind": kind, "due_at": due_at, "late": late}
                        ),
                    ),
                )
                self._conn.execute(
                    "UPDATE sessions SET updated_at = ?, unread = 1 WHERE id = ?",
                    (now, session_id),
                )
            self._conn.execute(
                "INSERT INTO automation_deliveries (id, automation_id, name, kind, "
                "text, due_at, delivered_at, late, failed, session_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    delivery_id,
                    automation_id,
                    name,
                    kind,
                    text,
                    due_at,
                    time.time(),
                    int(late),
                    int(failed),
                    chat["id"] if chat is not None else None,
                ),
            )
            self._conn.execute(
                "DELETE FROM automation_deliveries WHERE delivered_at < ? "
                "AND (dismissed = 1 OR session_id IS NOT NULL)",
                (time.time() - _DELIVERY_RECORD_SECONDS,),
            )
        return True

    def automation_deliveries(self) -> List[Dict[str, Any]]:
        """What the app still has to show or count, oldest first: notifications
        not dismissed, and chat messages not announced or not opened yet."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT d.* FROM automation_deliveries d "
                "LEFT JOIN sessions s ON s.id = d.session_id "
                "WHERE (d.session_id IS NULL AND d.dismissed = 0) "
                "OR (s.id IS NOT NULL AND (d.announced = 0 OR s.unread = 1)) "
                "ORDER BY d.delivered_at, d.rowid"
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_automation_delivery(self, delivery_id: str, mark: str) -> bool:
        """Set *mark* (``announced``, ``read`` or ``dismissed``). True only the
        first time, so two windows never announce one twice."""
        if mark not in ("announced", "read", "dismissed"):
            raise ValueError(f"Unknown delivery mark {mark!r}")
        with self._transaction():
            cur = self._conn.execute(
                f"UPDATE automation_deliveries SET {mark} = 1 "
                f"WHERE id = ? AND {mark} = 0",
                (delivery_id,),
            )
        return cur.rowcount > 0

    def last_automation_failure(self, automation_id: str) -> Optional[str]:
        """What an automation's latest delivery said, if it was a failure."""
        with self._lock:
            row = self._conn.execute(
                "SELECT text, failed FROM automation_deliveries "
                "WHERE automation_id = ? ORDER BY delivered_at DESC, rowid DESC LIMIT 1",
                (automation_id,),
            ).fetchone()
        return row["text"] if row is not None and row["failed"] else None

    # ── Scheduled tasks ─────────────────────────────────────────────────

    def create_scheduled_task(self, row: Dict[str, Any]) -> None:
        """Insert a scheduled task row.

        Args:
            row: Mapping with keys id, name, interval_seconds, prompt, status,
                created_at, next_run_at, run_count, error_count, session_id,
                schedule_config.

        Raises:
            sqlite3.IntegrityError: if a task with the same name exists.
        """
        with self._transaction():
            self._conn.execute(
                """INSERT INTO scheduled_tasks
                   (id, name, interval_seconds, prompt, status, created_at,
                    next_run_at, run_count, error_count, session_id, schedule_config)
                   VALUES (:id, :name, :interval_seconds, :prompt, :status,
                           :created_at, :next_run_at, :run_count, :error_count,
                           :session_id, :schedule_config)""",
                row,
            )

    def update_scheduled_task(
        self,
        task_id: str,
        *,
        status: str,
        last_run_at: str | None = None,
        next_run_at: str | None = None,
        last_result: str | None = None,
        run_count: int = 0,
        error_count: int = 0,
        session_id: str | None = None,
        schedule_config: str | None = None,
        last_error: str | None = None,
    ) -> None:
        """Update the mutable fields of a scheduled task row."""
        with self._transaction():
            self._conn.execute(
                """UPDATE scheduled_tasks
                   SET status = ?, last_run_at = ?, next_run_at = ?, last_result = ?,
                       run_count = ?, error_count = ?, session_id = ?, schedule_config = ?,
                       last_error = ?
                   WHERE id = ?""",
                (
                    status,
                    last_run_at,
                    next_run_at,
                    last_result,
                    run_count,
                    error_count,
                    session_id,
                    schedule_config,
                    last_error,
                    task_id,
                ),
            )

    def edit_scheduled_task(
        self,
        task_id: str,
        *,
        prompt: str,
        interval_seconds: int,
        schedule_config: str,
        next_run_at: str | None,
    ) -> None:
        """Change what a scheduled task asks and when it runs.

        Raises:
            KeyError: if no task has *task_id*.
        """
        with self._transaction():
            cursor = self._conn.execute(
                """UPDATE scheduled_tasks
                   SET prompt = ?, interval_seconds = ?, schedule_config = ?,
                       next_run_at = ?
                   WHERE id = ?""",
                (prompt, interval_seconds, schedule_config, next_run_at, task_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Scheduled task '{task_id}' not found")

    def claim_scheduled_run(
        self, task_id: str, expected_next_run_at: str | None, next_run_at: str
    ) -> bool:
        """Take the run due at *expected_next_run_at*, moving the task on to
        *next_run_at*. False when another server sharing this database
        already took it (the stored time no longer matches), or paused or
        cancelled the task."""
        with self._transaction():
            cursor = self._conn.execute(
                "UPDATE scheduled_tasks SET next_run_at = ? "
                "WHERE id = ? AND next_run_at IS ? AND status = 'active'",
                (next_run_at, task_id, expected_next_run_at),
            )
            return cursor.rowcount == 1

    def scheduled_task_state(self, task_id: str) -> Dict[str, Any]:
        """The task's stored ``status``, ``next_run_at``, ``prompt``,
        ``interval_seconds`` and ``schedule_config``, as another server may
        have set them."""
        with self._lock:
            row = self._conn.execute(
                "SELECT status, next_run_at, prompt, interval_seconds, "
                "schedule_config FROM scheduled_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"No scheduled task {task_id!r} in the chat database")
        return dict(row)

    def delete_scheduled_task(self, task_id: str) -> None:
        """Delete a scheduled task and its results."""
        with self._transaction():
            self._conn.execute(
                "DELETE FROM schedule_results WHERE task_id = ?", (task_id,)
            )
            self._conn.execute("DELETE FROM scheduled_tasks WHERE id = ?", (task_id,))

    def list_scheduled_tasks(self) -> List[Dict[str, Any]]:
        """Load all scheduled task rows."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM scheduled_tasks").fetchall()
            return [dict(r) for r in rows]

    def store_schedule_result(
        self,
        result_id: str,
        task_id: str,
        executed_at: str,
        result: str | None,
        error: str | None,
    ) -> None:
        """Store one schedule execution result."""
        with self._transaction():
            self._conn.execute(
                """INSERT INTO schedule_results (id, task_id, executed_at, result, error)
                   VALUES (?, ?, ?, ?, ?)""",
                (result_id, task_id, executed_at, result, error),
            )

    def get_schedule_results(
        self, task_id: str, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """Get past execution results for a task, newest first."""
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM schedule_results WHERE task_id = ?
                   ORDER BY executed_at DESC LIMIT ?""",
                (task_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Stats ───────────────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        """Get overall database statistics."""
        with self._lock:
            sessions = self._conn.execute(
                "SELECT COUNT(*) as cnt FROM sessions"
            ).fetchone()["cnt"]
            messages = self._conn.execute(
                "SELECT COUNT(*) as cnt FROM messages"
            ).fetchone()["cnt"]
            documents = self._conn.execute(
                "SELECT COUNT(*) as cnt FROM documents"
            ).fetchone()["cnt"]
            total_chunks = self._conn.execute(
                "SELECT COALESCE(SUM(chunk_count), 0) as total FROM documents"
            ).fetchone()["total"]
            total_size = self._conn.execute(
                "SELECT COALESCE(SUM(file_size), 0) as total FROM documents"
            ).fetchone()["total"]

            return {
                "sessions": sessions,
                "messages": messages,
                "documents": documents,
                "total_chunks": total_chunks,
                "total_size_bytes": total_size,
            }
