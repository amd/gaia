# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp creates memory.db tables exactly as the Python store does.

Both agents open the same file, and whichever opens it first creates it. A
column the C++ schema lacks, or a schema version it stamps that Python
doesn't expect, would break the other agent's next read.
"""

import re
import sqlite3
from pathlib import Path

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
