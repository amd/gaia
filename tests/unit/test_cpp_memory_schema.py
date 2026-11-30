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


def test_gaiacpp_stamps_the_schema_version_python_writes():
    match = re.search(r"constexpr int kSchemaVersion = (\d+);", _cpp_source())
    assert match, f"no kSchemaVersion in {CPP}"
    assert int(match.group(1)) == memory_store._SCHEMA_VERSION
