# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp creates memory.db tables exactly as the Python store does.

Both agents open the same file, and whichever opens it first creates it. A
column the C++ schema lacks, or a schema version it stamps that Python
doesn't expect, would break the other agent's next read.
"""

import re
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from gaia.agents.base import memory_store
from gaia.agents.base.memory_store import MemoryStore

CPP = Path(__file__).resolve().parents[2] / "cpp" / "src" / "memory_store.cpp"


def _cpp_source() -> str:
    return CPP.read_text(encoding="utf-8")


def _cpp_schema() -> str:
    match = re.search(r'kSharedSchema = R"sql\((.*?)\)sql"', _cpp_source(), re.S)
    assert match, f"no kSharedSchema raw string in {CPP}"
    return match.group(1)


def _shape(conn: sqlite3.Connection) -> dict:
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger') "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%fts_%' ORDER BY name"
        )
    ]
    return {
        name: [
            (r[1], r[2].upper(), r[3], r[5])
            for r in conn.execute(f"PRAGMA table_info('{name}')")
        ]
        for name in tables
    }


def test_every_table_gaiacpp_creates_matches_the_python_one(tmp_path):
    cpp = sqlite3.connect(tmp_path / "cpp.db")
    cpp.executescript(_cpp_schema())
    python = MemoryStore(db_path=tmp_path / "py.db")
    py = sqlite3.connect(tmp_path / "py.db")
    try:
        cpp_shape, py_shape = _shape(cpp), _shape(py)
        assert cpp_shape, "the C++ schema created no tables"
        for name, columns in cpp_shape.items():
            assert name in py_shape, f"gaiacpp creates {name}, Python has no such table"
            assert columns == py_shape[name], f"{name} differs from the Python store"
    finally:
        cpp.close()
        py.close()
        python.close()


def _indexes(conn: sqlite3.Connection) -> dict:
    return {
        name: " ".join(sql.split())
        for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
        )
    }


def test_every_index_gaiacpp_creates_matches_the_python_one(tmp_path):
    cpp = sqlite3.connect(tmp_path / "cpp.db")
    cpp.executescript(_cpp_schema())
    python = MemoryStore(db_path=tmp_path / "py.db")
    py = sqlite3.connect(tmp_path / "py.db")
    try:
        cpp_indexes, py_indexes = _indexes(cpp), _indexes(py)
        assert cpp_indexes, "the C++ schema created no indexes"
        for name, sql in cpp_indexes.items():
            assert (
                name in py_indexes
            ), f"gaiacpp creates {name}, Python has no such index"
            assert sql == py_indexes[name], f"{name} differs from the Python store"
    finally:
        cpp.close()
        py.close()
        python.close()


def test_python_opens_a_memory_file_gaiacpp_created_first(tmp_path):
    """A user on Fast and light first, then Full-featured: the file has only gaiacpp's tables."""
    db = tmp_path / "memory.db"
    cpp = sqlite3.connect(db)
    cpp.executescript(_cpp_schema())
    stamp = "2026-11-29T10:00:00.000000-08:00"
    with cpp:
        cpp.execute(
            "INSERT INTO schema_version VALUES (?, ?)",
            (memory_store._SCHEMA_VERSION, stamp),
        )
        # As gaiacpp's insertKnowledge and storeTurn write a fact and a turn.
        cur = cpp.execute(
            "INSERT INTO knowledge (id, category, content, domain, source, confidence, "
            "use_count, context, sensitive, entity, created_at, updated_at, last_used, due_at) "
            "VALUES ('cpp-1', 'fact', 'My dog is named Biscuit', NULL, 'tool', 0.7, 0, "
            "'global', 0, NULL, ?, ?, ?, NULL)",
            (stamp, stamp, stamp),
        )
        cpp.execute(
            "INSERT INTO knowledge_fts (rowid, content, domain, category) "
            "VALUES (?, 'My dog is named Biscuit', '', 'fact')",
            (cur.lastrowid,),
        )
        cpp.execute(
            "INSERT INTO conversations (session_id, role, content, context, timestamp) "
            "VALUES ('chat-1', 'user', 'Plan the Zion trip', 'global', ?)",
            (stamp,),
        )
    cpp.close()

    store = MemoryStore(db_path=db)
    try:
        hits = store.search("dog Biscuit")
        assert [h["id"] for h in hits] == ["cpp-1"]
        assert store.search_conversations("Zion")[0]["session_id"] == "chat-1"
        store.log_tool_call("chat-1", "read_file", {"path": "a.txt"}, "ok", True)
    finally:
        store.close()
    check = sqlite3.connect(db)
    try:
        rows = check.execute("SELECT tool_name, executed FROM tool_history").fetchall()
    finally:
        check.close()
    assert rows == [("read_file", 1)], "Python added the tables gaiacpp leaves out"


def test_gaiacpp_stamps_the_schema_version_python_writes():
    match = re.search(r"constexpr int kSchemaVersion = (\d+);", _cpp_source())
    assert match, f"no kSchemaVersion in {CPP}"
    assert int(match.group(1)) == memory_store._SCHEMA_VERSION


def test_gaiacpp_and_python_call_the_same_words_common():
    source = _cpp_source()

    def words(name):
        match = re.search(rf'{name} = R"\((.*?)\)"', source, re.S)
        assert match, f"no {name} in {CPP}"
        return set(match.group(1).split())

    # Both kinds of relationship are common words, but only a person or
    # a single pet can be the subject of a short answer about a name.
    people, pets = words("kPeople"), words("kPets")
    assert words("kPlainWords") == memory_store._FRAME_WORDS
    assert people.isdisjoint(pets)
    assert people | pets == memory_store._RELATION_WORDS


def _cpp_added_columns() -> list:
    match = re.search(r"kAddedColumns\[\] = \{(.*?)\n\};", _cpp_source(), re.S)
    assert match, f"no kAddedColumns in {CPP}"
    return re.findall(r'\{"(\w+)", "(\w+)", "([^"]+)"\}', match.group(1))


#: What each schema version added, newest first: (version, statements undoing it).
_UNDO = [
    (11, ["ALTER TABLE forgotten DROP COLUMN origin_session"]),
    (10, ["ALTER TABLE conversations DROP COLUMN asked_at"]),
    (9, ["DROP INDEX idx_knowledge_fact", "ALTER TABLE knowledge DROP COLUMN fact_id"]),
    (8, ["ALTER TABLE tool_history DROP COLUMN executed"]),
    (7, ["ALTER TABLE knowledge DROP COLUMN decayed_at"]),
    (6, ["DROP TABLE forgotten", "DROP TABLE deleted_sessions"]),
    (5, ["DROP TABLE synthesis_marks"]),
    (4, ["DROP TABLE skill_deltas"]),
    (3, ["DROP TABLE procedures"]),
]


def _old_store(db: Path, version: int) -> None:
    """A memory file at schema *version*, with a fact, a turn and a denied call."""
    store = MemoryStore(db_path=db)
    store.store(category="fact", content="The kayak is in Astoria", source="tool")
    store.store_turn("old-chat", "user", "Plan the Astoria trip")
    store.log_tool_call(
        "old-chat", "write_file", {}, "{'status': 'denied'}", False, error="denied"
    )
    store.close()
    con = sqlite3.connect(db)
    for added_in, statements in _UNDO:
        if added_in > version:
            for sql in statements:
                con.execute(sql)
    con.execute("UPDATE schema_version SET version = ?", (version,))
    con.commit()
    con.close()


def _open_as_gaiacpp(db: Path) -> None:
    """What gaiacpp's ensureSchema does to a file that already has a stamp."""
    con = sqlite3.connect(db)
    con.executescript(_cpp_schema())
    for table, name, kind in _cpp_added_columns():
        if name not in [r[1] for r in con.execute(f"PRAGMA table_info('{table}')")]:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    con.commit()
    con.close()


def test_gaiacpp_adds_every_column_an_older_file_lacks(tmp_path):
    _old_store(tmp_path / "old.db", 2)
    _open_as_gaiacpp(tmp_path / "old.db")
    python = MemoryStore(db_path=tmp_path / "py.db")
    old = sqlite3.connect(tmp_path / "old.db")
    py = sqlite3.connect(tmp_path / "py.db")
    try:
        old_shape, py_shape = _shape(old), _shape(py)
        for name, columns in old_shape.items():
            assert sorted(columns) == sorted(
                py_shape[name]
            ), f"gaiacpp leaves {name} in an older file unlike the Python store's"
    finally:
        old.close()
        py.close()
        python.close()


@pytest.mark.parametrize("native_first", [False, True])
def test_v9_preserves_end_times_for_deleting_long_turns(tmp_path, native_first):
    db = tmp_path / "memory.db"
    _old_store(db, 9)
    if native_first:
        _open_as_gaiacpp(db)
    store = MemoryStore(db_path=db)
    try:
        con = store._conn
        assert con.execute("SELECT asked_at FROM conversations").fetchall() == [(None,)]
        assert store.search_conversations("Astoria")[0]["session_id"] == "old-chat"
        ended = "2026-03-01T10:03:00+00:00"
        later = "2026-03-01T10:03:08+00:00"
        with con:
            con.executemany(
                "INSERT INTO conversations (session_id, role, content, timestamp, asked_at) "
                "VALUES ('slow', 'user', 'find the astrolabe', ?, ?)",
                [
                    (ended, "2026-03-01T10:00:00+00:00"),
                    (later, "2026-03-01T10:03:05+00:00"),
                ],
            )
        turn = ("user", ["find the astrolabe"], datetime.fromisoformat(ended))
        assert store.delete_turns("slow", [turn]) == 1
        remaining = store.search_conversations("astrolabe")
        assert [r["timestamp"] for r in remaining] == [later]
    finally:
        store.close()


@pytest.mark.parametrize("native_first", [False, True])
def test_old_forgets_gain_no_invented_chat(tmp_path, native_first):
    db = tmp_path / "memory.db"
    _old_store(db, 10)
    con = sqlite3.connect(db)
    try:
        with con:
            con.execute(
                "INSERT INTO forgotten (content, forgotten_at) "
                "VALUES ('My locker code word is marigold', '2026-03-01T10:03:00+00:00')"
            )
    finally:
        con.close()
    if native_first:
        _open_as_gaiacpp(db)
    store = MemoryStore(db_path=db)
    try:
        assert store._conn.execute(
            "SELECT content, origin_session FROM forgotten"
        ).fetchall() == [("My locker code word is marigold", None)]
        assert store._conn.execute("SELECT version FROM schema_version").fetchone() == (
            memory_store._SCHEMA_VERSION,
        )
    finally:
        store.close()


@pytest.mark.parametrize(
    "version", [2, 4, 5, 6, 7, 8, 9, 10, memory_store._SCHEMA_VERSION]
)
def test_python_still_upgrades_an_older_file_gaiacpp_used(tmp_path, version):
    db = tmp_path / "memory.db"
    _old_store(db, version)
    _open_as_gaiacpp(db)
    con = sqlite3.connect(db)
    with con:
        con.execute(
            "INSERT INTO tool_history (session_id, tool_name, success, executed, timestamp) "
            "VALUES ('cpp-chat', 'bash_execute', 1, 1, '2026-12-01T10:00:00-08:00')"
        )
    con.close()

    store = MemoryStore(db_path=db)
    try:
        assert [h["content"] for h in store.search("kayak")] == [
            "The kayak is in Astoria"
        ]
        assert store.search_conversations("Astoria")[0]["session_id"] == "old-chat"
    finally:
        store.close()
    con = sqlite3.connect(db)
    try:
        stamp = con.execute("SELECT version FROM schema_version").fetchall()
        calls = con.execute(
            "SELECT tool_name, success, executed FROM tool_history ORDER BY id"
        ).fetchall()
    finally:
        con.close()
    assert stamp == [(memory_store._SCHEMA_VERSION,)]
    denied = 0 if version < 8 else 1  # the v8 step marks an old denial as not run
    assert calls == [("write_file", 0, denied), ("bash_execute", 1, 1)]
