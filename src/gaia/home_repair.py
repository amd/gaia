# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Damaged files in the GAIA home: recognise them, and set them aside on request.

The chat database and ``config.json`` stop GAIA from starting when they are
damaged; the memory database only takes memory away. The finders here only look.
The repairs run when the person asks (``gaia repair``, or a button in the app),
and they delete nothing: the damaged file stays beside the new one under a dated
name.

A locked database, a full disk or a file GAIA may not read is not damage.
"""

import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from gaia.config import DamagedConfigError, GaiaConfig, GaiaConfigError

logger = logging.getLogger(__name__)

CHATS = "chats"
SETTINGS = "settings"
MEMORY = "memory"

#: Exit code of a command a damaged file stopped (EX_DATAERR).
DAMAGED_EXIT = 65
#: Starts the stderr line the desktop app reads (services/damaged-file.cjs).
DAMAGED_MARKER = "GAIA_DAMAGED_FILE "

#: A chat whose own row was lost, but whose messages were not.
RECOVERED_TITLE = "Recovered chat"

_SQLITE_CORRUPT = 11
_SQLITE_NOTADB = 26
_DAMAGE_TEXT = (
    "malformed",
    "file is not a database",
    "could not decode to utf-8",
)
# SQLITE_BUSY, LOCKED, NOMEM, READONLY, IOERR, FULL, CANTOPEN: the PC's trouble, not the file's.
_ENVIRONMENT_CODES = frozenset({5, 6, 7, 8, 10, 13, 14})
_ENVIRONMENT_TEXT = (
    "locked",
    "out of memory",
    "readonly",
    "disk i/o error",
    "disk is full",
    "unable to open",
)

# What quick_check also reports about a file SQLite reads and writes normally.
_HARMLESS = re.compile(
    r"\*\*\* in database|(NULL|NUMERIC|TEXT|non-\w+) value in |CHECK constraint failed"
    r"|Page \d+:? (is )?never used"
)

_VIRTUAL = re.compile(r"\s*CREATE\s+VIRTUAL\s", re.IGNORECASE)

_WHAT = {CHATS: "chat list", SETTINGS: "settings file", MEMORY: "memory file"}

#: JSON kept in ``messages``; a value that no longer parses is dropped on recovery.
_MESSAGE_JSON = (
    "agent_steps",
    "inference_stats",
    "library_notices",
    "model_messages",
    "page_elements",
    "rag_sources",
    "turn_summary",
)

_DB_COMPANIONS = ("-wal", "-shm", "-journal")
_WORK_PREFIX = ".repair-"

# Rows tried one by one inside a damaged stretch, so a sparse table can't stall a repair.
_MAX_PROBES = 200_000
_MAX_TAIL_PROBES = 20_000


class RepairError(RuntimeError):
    """A repair could not finish; the damaged file is where it was."""


class DamagedMemoryError(RuntimeError):
    """An agent can't open its memory because the file is damaged."""

    def __init__(self, path: object):
        from gaia.llm.surface_hints import MEMORY_REPAIR_HINT

        super().__init__(
            f"GAIA's memory file is damaged: {path}. Nothing was changed. "
            f"{MEMORY_REPAIR_HINT}"
        )


@dataclass(frozen=True)
class DamagedFile:
    """One damaged file: which (``chats``, ``settings`` or ``memory``), where, and how it shows."""

    kind: str
    path: Path
    reason: str

    def message(self) -> str:
        return (
            f"GAIA's {_WHAT[self.kind]} at {self.path} is damaged ({self.reason}). "
            f"Run `gaia repair {self.kind}` to set it aside and start again; the "
            "damaged file is kept. Reinstalling GAIA doesn't fix it."
        )


@dataclass(frozen=True)
class RepairResult:
    """What a repair did. ``kept_at`` is None when the file was not damaged."""

    kind: str
    kept_at: Optional[Path] = None
    recovered: Dict[str, int] = field(default_factory=dict)

    def as_json(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "kept_at": str(self.kept_at) if self.kept_at else None,
            "chats": self.recovered.get("sessions", 0),
            "messages": self.recovered.get("messages", 0),
            "memories": self.recovered.get("knowledge", 0),
        }


# ── Finding damage ──────────────────────────────────────────────────────────


def _matches(exc: BaseException, codes, texts) -> bool:
    if not isinstance(exc, sqlite3.Error):
        return False
    code = getattr(exc, "sqlite_errorcode", None)  # Python 3.11+
    if code is not None and (code & 0xFF) in codes:
        return True
    text = str(exc).lower()
    return any(t in text for t in texts)


def is_sqlite_damage(exc: BaseException) -> bool:
    """Whether *exc* says the database file itself is damaged."""
    return _matches(exc, (_SQLITE_CORRUPT, _SQLITE_NOTADB), _DAMAGE_TEXT)


def _is_environment_error(exc: Optional[BaseException]) -> bool:
    """Whether *exc*, or what caused it, is a lock, a full disk or a permission."""
    while exc is not None:
        if isinstance(exc, OSError) or _matches(
            exc, _ENVIRONMENT_CODES, _ENVIRONMENT_TEXT
        ):
            return True
        exc = exc.__cause__
    return False


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _broken_page(conn: sqlite3.Connection) -> Optional[str]:
    """The first broken page SQLite's own check finds, or None."""
    for (found,) in conn.execute("PRAGMA quick_check"):
        for line in str(found).splitlines():
            if line != "ok" and not _HARMLESS.match(line):
                return line
    return None


def _database_damage(path: Path, read_rows: bool) -> Optional[str]:
    """How the database at *path* is damaged, or None when it reads through.

    Raises:
        sqlite3.Error: It could not be checked, e.g. another program has it locked.
    """
    try:
        with closing(sqlite3.connect(str(path), timeout=5)) as conn:
            broken = _broken_page(conn)
            if broken or not read_rows:
                return broken
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
            for (name,) in tables:
                for _ in conn.execute(f"SELECT * FROM {_quoted(name)}"):
                    pass
    except sqlite3.Error as e:
        if is_sqlite_damage(e):
            return str(e)
        raise
    return None


def chat_database_path() -> Path:
    from gaia.ui.database import default_db_path

    return default_db_path()


def find_damaged_chats(
    path: Optional[Path] = None, *, read_rows: bool = True
) -> Optional[DamagedFile]:
    """The chat database, when it is damaged.

    Without *read_rows* only the file's structure is checked, which takes about
    a second per gigabyte: quick enough for every start.
    """
    return _find_damaged_database(CHATS, path or chat_database_path(), read_rows)


def find_damaged_memory(*, read_rows: bool = True) -> Optional[DamagedFile]:
    """The memory database, when it is damaged. *read_rows* as for the chats."""
    from gaia.agents.base.memory_store import resolve_memory_db_path

    return _find_damaged_database(MEMORY, resolve_memory_db_path(), read_rows)


def _find_damaged_database(
    kind: str, path: Path, read_rows: bool
) -> Optional[DamagedFile]:
    # SQLite reads an empty file as a new database, so it holds nothing to keep.
    if not path.is_file() or path.stat().st_size == 0:
        return None
    try:
        reason = _database_damage(path, read_rows)
    except sqlite3.Error as e:
        # Whatever opens it next reports that; it is not damage.
        logger.warning("Could not check %s for damage: %s", path, e)
        return None
    return DamagedFile(kind, path, reason) if reason else None


def find_damaged_settings() -> Optional[DamagedFile]:
    """``config.json``, when it is damaged."""
    try:
        GaiaConfig.load()
    except DamagedConfigError as e:
        return DamagedFile(SETTINGS, GaiaConfig.config_path(), e.reason)
    except GaiaConfigError as e:
        # Unreadable or holding a value GAIA refuses: whatever needs it reports it.
        logger.debug("Settings can't be used, but the file isn't damaged: %s", e)
    return None


def exit_damaged(damaged: DamagedFile) -> None:
    """End this command with :data:`DAMAGED_EXIT`, naming the damaged file."""
    if not sys.stderr.isatty():
        details = {
            "kind": damaged.kind,
            "path": str(damaged.path),
            "reason": damaged.reason,
        }
        print(DAMAGED_MARKER + json.dumps(details), file=sys.stderr)
    print(f"Error: {damaged.message()}", file=sys.stderr, flush=True)
    sys.exit(DAMAGED_EXIT)


# ── Setting a file aside ────────────────────────────────────────────────────


def _aside_name(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = path.with_name(f"{path.stem}.damaged-{stamp}{path.suffix}")
    n = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}.damaged-{stamp}-{n}{path.suffix}")
        n += 1
    return candidate


def _swap_in(replacement: Path, path: Path, aside: Path) -> None:
    """Put *replacement* at *path*, keeping the old file as *aside*.

    *path* always holds one of the two, so a power cut here can't leave GAIA
    to start on an empty chat list.
    """
    try:
        try:
            os.link(path, aside)
        except OSError:
            # A disk without hard links, such as exFAT.
            shutil.copy2(path, aside)
        os.replace(replacement, path)
    except OSError:
        aside.unlink(missing_ok=True)
        raise


def _set_aside(
    path: Path,
    companions: Tuple[str, ...] = (),
    replacement: Optional[Path] = None,
) -> Path:
    """Move *path* and its *companions* (suffixes) to a dated name; all or none.

    *replacement*, when given, takes its place.
    """
    aside = _aside_name(path)
    moved: List[Tuple[Path, Path]] = []
    # The database goes last: SQLite deletes a WAL it finds beside a missing
    # database, and would replay it into a new one.
    for suffix in (*companions, ""):
        source, target = Path(f"{path}{suffix}"), Path(f"{aside}{suffix}")
        if not source.exists():
            continue
        try:
            if replacement and source == path:
                _swap_in(replacement, path, target)
            else:
                os.rename(source, target)
        except OSError as e:
            for done_from, done_to in reversed(moved):
                os.rename(done_to, done_from)
            raise RepairError(
                f"Could not set {source} aside: {e}. Another program may have it "
                "open. Close other GAIA windows and terminals, then try again."
            ) from e
        moved.append((source, target))
    return aside


def repair_settings() -> RepairResult:
    """Set a damaged ``config.json`` aside, so GAIA starts with default settings."""
    path = GaiaConfig.config_path()
    try:
        # Under the lock, so a file another GAIA has just rewritten is not moved.
        with GaiaConfig._locked(path):
            try:
                text = GaiaConfig._read_text(path)
                if text is not None:
                    GaiaConfig._parse_doc(text, path)
            except DamagedConfigError:
                return RepairResult(SETTINGS, kept_at=_set_aside(path))
            return RepairResult(SETTINGS)
    except GaiaConfigError as e:
        raise RepairError(str(e)) from e


# ── Recovering a database ───────────────────────────────────────────────────


def _rows(conn: sqlite3.Connection, table: str, columns: str) -> Iterator[tuple]:
    """Every row of *table* that can still be read, stepping over damaged pages."""
    query = f"SELECT rowid, {columns} FROM {_quoted(table)} NOT INDEXED WHERE rowid"

    def read(where: str, rowid: int):
        try:
            return conn.execute(f"{query} {where}", (rowid,)).fetchone()
        except sqlite3.Error as e:
            if _is_environment_error(e):
                raise
            return e

    last = -1
    while True:
        try:
            for row in conn.execute(f"{query} > ? ORDER BY rowid", (last,)):
                last = row[0]
                yield row[1:]
            return
        except sqlite3.Error as e:
            if _is_environment_error(e):
                raise
            logger.warning("%s: unreadable after row %d: %s", table, last, e)
            if any(t in str(e) for t in ("not a database", "no such table")):
                return
        step = 1
        after: Any = None
        while step <= 2**40:
            after = read("> ? ORDER BY rowid LIMIT 1", last + step)
            if not isinstance(after, sqlite3.Error):
                break
            step *= 2
        if isinstance(after, sqlite3.Error):
            # Damaged to the end of the table: rows may still sit before that.
            after, step = None, _MAX_TAIL_PROBES
        end = after[0] if after else last + step + 1
        for rowid in range(last + 1, min(end, last + 1 + _MAX_PROBES)):
            row = read("= ?", rowid)
            if isinstance(row, tuple):
                yield row[1:]
        if after is None:
            return
        last = end - 1


def _copy_tables(old: sqlite3.Connection, new: sqlite3.Connection) -> None:
    """Rebuild *old*'s own schema in *new* with every readable row."""
    schema = [
        row
        for row in _rows(old, "sqlite_master", "type, name, sql")
        if row[2] and not str(row[1]).startswith("sqlite_")
    ]
    # Search indexes hold nothing of their own; the store that owns them rebuilds them.
    virtual = [n for _, n, sql in schema if _VIRTUAL.match(sql)]
    schema = [
        row
        for row in schema
        if not any(row[1] == v or row[1].startswith(f"{v}_") for v in virtual)
    ]

    def create(sql: str, name: str) -> bool:
        try:
            new.execute(sql)
            return True
        except sqlite3.Error as e:
            if _is_environment_error(e):
                raise
            logger.warning("Could not rebuild %s: %s", name, e)
            return False

    for kind, table, sql in schema:
        if kind != "table" or not create(sql, table):
            continue
        names = [r[1] for r in new.execute(f"PRAGMA table_info({_quoted(table)})")]
        columns = ", ".join(_quoted(n) for n in names)
        marks = ", ".join("?" * len(names))
        new.executemany(
            f"INSERT OR IGNORE INTO {_quoted(table)} ({columns}) VALUES ({marks})",
            _rows(old, table, columns),
        )
    for kind, name, sql in schema:
        if kind in ("index", "trigger"):
            create(sql, name)


def _json_or_none(value: Any) -> Any:
    try:
        json.loads(value)
    except (TypeError, ValueError):
        return None
    return value


def _keep_ids_unique(conn: sqlite3.Connection, issued: Dict[str, int]) -> None:
    """Never hand out an id the damaged file had."""
    highest = dict(issued)
    for name, seq in conn.execute("SELECT name, seq FROM sqlite_sequence").fetchall():
        highest[name] = max(highest.get(name, 0), seq)
    conn.execute("DELETE FROM sqlite_sequence")
    conn.executemany(
        "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", highest.items()
    )


def _mend(conn: sqlite3.Connection) -> None:
    """Make the recovered rows fit together, keeping messages whose chat was lost."""
    conn.create_function("json_or_none", 1, _json_or_none)
    for column in _MESSAGE_JSON:
        conn.execute(
            f"UPDATE messages SET {column} = json_or_none({column}) "
            f"WHERE {column} IS NOT NULL"
        )
    # Private, since the lost row may have said so.
    conn.execute(
        "INSERT INTO sessions (id, title, title_is_custom, private, created_at, updated_at) "
        "SELECT session_id, ?, 1, 1, MIN(created_at), MAX(created_at) FROM messages "
        "WHERE session_id IS NOT NULL AND session_id NOT IN (SELECT id FROM sessions) "
        "GROUP BY session_id",
        (RECOVERED_TITLE,),
    )
    # Deleting one orphan can orphan another.
    while True:
        orphans = conn.execute("PRAGMA foreign_key_check").fetchall()
        if not orphans:
            break
        for table, rowid, *_ in orphans:
            conn.execute(f"DELETE FROM {_quoted(table)} WHERE rowid = ?", (rowid,))
    conn.commit()


def _copy_database(damaged: Path, target: Path) -> Dict[str, int]:
    """Write every row *damaged* still holds to *target*; the last ids it used."""
    with (
        closing(sqlite3.connect(str(damaged))) as old,
        closing(sqlite3.connect(str(target))) as new,
    ):
        # Lets SQLite open a file shorter than its header says.
        old.execute("PRAGMA writable_schema = ON")
        old.execute("PRAGMA cell_size_check = ON")
        old.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
        _copy_tables(old, new)
        new.commit()
        return {
            name: seq
            for name, seq in _rows(old, "sqlite_sequence", "name, seq")
            if isinstance(name, str) and isinstance(seq, int)
        }


def _count_rows(conn: sqlite3.Connection, *tables: str) -> Dict[str, int]:
    """Rows per table, once SQLite finds the recovered copy sound."""
    broken = _broken_page(conn)
    if broken:
        raise sqlite3.DatabaseError(f"the recovered copy is malformed: {broken}")
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in tables
    }


def _recover_memory(damaged: Path, target: Path) -> Dict[str, int]:
    """Write what *damaged* (a copy) still holds to *target*; rows per table."""
    from gaia.agents.base.memory_store import MemoryStore

    issued = _copy_database(damaged, target)
    store = MemoryStore(target)
    try:
        store.rebuild_fts()
    finally:
        store.close()
    with closing(sqlite3.connect(str(target))) as new:
        _keep_ids_unique(new, issued)
        new.commit()
        return _count_rows(
            new, "knowledge", "conversations", "procedures", "skill_deltas", "forgotten"
        )


def _recover_chats(damaged: Path, target: Path) -> Dict[str, int]:
    """Write what *damaged* (a copy) still holds to *target*; rows per table."""
    from gaia.ui.database import ChatDatabase

    issued = _copy_database(damaged, target)
    # Opening it brings an older schema up to date, as any start does.
    ChatDatabase(str(target)).close()
    with closing(sqlite3.connect(str(target))) as new:
        _mend(new)
        # The usage log still names messages whose rows are gone.
        used = new.execute("SELECT MAX(message_id) FROM usage_turns").fetchone()[0]
        issued["messages"] = max(issued.get("messages", 0), used or 0)
        _keep_ids_unique(new, issued)
        new.commit()
        return _count_rows(new, "sessions", "messages", "documents", "scheduled_tasks")


def repair_chats(path: Optional[Path] = None) -> RepairResult:
    """Set a damaged chat database aside; see :func:`_repair_database`."""
    return _repair_database(CHATS, path or chat_database_path(), _recover_chats)


def repair_memory() -> RepairResult:
    """Set a damaged memory database aside; see :func:`_repair_database`.

    Every process using memory must have closed it first.
    """
    from gaia.agents.base.memory_store import resolve_memory_db_path

    return _repair_database(MEMORY, resolve_memory_db_path(), _recover_memory)


def _repair_database(
    kind: str, path: Path, recover: Callable[[Path, Path], Dict[str, int]]
) -> RepairResult:
    """Set a damaged database aside and put what it still holds in its place.

    With nothing readable, no file is put in its place and the next start makes a
    new one. The old file moves only once the recovered one is complete.

    Raises:
        RepairError: The disk is full or a file is in use; nothing was moved.
    """
    try:
        if not path.is_file() or not _database_damage(path, read_rows=True):
            return RepairResult(kind)
        for left in path.parent.glob(f"{_WORK_PREFIX}*"):
            # Copies from a repair the PC cut short.
            shutil.rmtree(left, ignore_errors=True)
        # Beside the database: private to the user, and on the disk it is moved within.
        with tempfile.TemporaryDirectory(
            prefix=_WORK_PREFIX, dir=path.parent, ignore_cleanup_errors=True
        ) as tmp:
            copy, rebuilt = Path(tmp) / "damaged.db", Path(tmp) / "recovered.db"
            shutil.copyfile(path, copy)
            wal = Path(f"{path}-wal")
            if wal.exists():
                shutil.copyfile(wal, f"{copy}-wal")
            try:
                recovered = recover(copy, rebuilt)
            except (sqlite3.Error, RuntimeError) as e:
                if _is_environment_error(e):
                    raise
                logger.warning("Nothing could be recovered from %s: %s", path, e)
                recovered = {}
            kept_at = _set_aside(
                path,
                _DB_COMPANIONS,
                replacement=rebuilt if any(recovered.values()) else None,
            )
            return RepairResult(kind, kept_at=kept_at, recovered=recovered)
    except RepairError:
        raise
    except (OSError, sqlite3.Error, RuntimeError) as e:
        raise RepairError(
            f"Could not repair {path}: {e}. The damaged file was not deleted. Check "
            "that the disk has free space and close other GAIA windows, then try again."
        ) from e
