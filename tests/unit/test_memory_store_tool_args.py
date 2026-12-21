# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Stored tool arguments must parse back, however large the call was.

Cutting the serialized JSON at the size cap made every large write_file and
edit_file call unreadable in tool history, losing the file path with it.
"""

import json

from gaia.agents.base.memory_store import (
    MAX_FTS_QUERY_LENGTH,
    MemoryStore,
    _bounded_args_json,
)


def test_small_args_are_stored_verbatim():
    args = {"file_path": "toybox/dates.py", "old": "a", "new": "b"}
    assert json.loads(_bounded_args_json(args)) == args


def test_large_file_content_still_parses_and_keeps_the_path():
    args = {"file_path": "toybox/dates.py", "content": "x" * 100_000}
    stored = _bounded_args_json(args)
    assert len(stored) <= MAX_FTS_QUERY_LENGTH
    parsed = json.loads(stored)
    assert parsed["file_path"] == "toybox/dates.py"
    assert parsed["content"].startswith("x") and parsed["content"].endswith("...")
    assert parsed["_truncated"] is True


def test_edit_with_two_large_strings_still_parses():
    args = {"file_path": "a.py", "old_string": "o" * 5000, "new_string": "n" * 5000}
    parsed = json.loads(_bounded_args_json(args))
    assert parsed["file_path"] == "a.py"
    assert set(parsed) == {"file_path", "old_string", "new_string", "_truncated"}


def test_large_nested_payload_is_shortened_and_keeps_the_path():
    args = {"file_path": "a.py", "edits": [{"old": "o" * 5000, "new": "n" * 5000}]}
    stored = _bounded_args_json(args)
    assert len(stored) <= MAX_FTS_QUERY_LENGTH
    parsed = json.loads(stored)
    assert parsed["file_path"] == "a.py"
    assert parsed["edits"].startswith('[{"old": "ooo')
    assert parsed["_truncated"] is True


def test_args_too_wide_to_shorten_fall_back_to_their_names():
    args = {f"key_{i:03d}": {"nested": i} for i in range(200)}
    stored = _bounded_args_json(args)
    assert len(stored) <= MAX_FTS_QUERY_LENGTH
    parsed = json.loads(stored)
    assert parsed["_truncated"] is True and parsed["keys"][0] == "key_000"


def test_no_args_stores_nothing():
    assert _bounded_args_json({}) is None
    assert _bounded_args_json(None) is None


def test_large_write_round_trips_through_tool_history(tmp_path):
    store = MemoryStore(db_path=tmp_path / "memory.db")
    try:
        store.log_tool_call(
            session_id="s1",
            tool_name="write_file",
            args={"file_path": "toybox/dates.py", "content": "x" * 100_000},
            result_summary="ok",
            success=True,
        )
        (row,) = store.get_tool_history("write_file")
    finally:
        store.close()
    assert row["args"]["file_path"] == "toybox/dates.py"
    assert row["args"]["_truncated"] is True


FAKE_TOKEN = "ghp_FAKE" + "0" * 32
FAKE_PASSWORD = "fakepass123"


def _log_secret_call(store, args):
    store.log_tool_call(
        session_id="s1",
        tool_name="run_shell_command",
        args=args,
        result_summary=f"fetched https://bob:{FAKE_PASSWORD}@example.test with {FAKE_TOKEN}",
        success=False,
        error=f"401 for Authorization: Bearer {FAKE_TOKEN}",
    )


def test_credentials_are_masked_before_the_row_is_written(tmp_path):
    args = {
        "command": f"curl -H 'Authorization: Bearer {FAKE_TOKEN}' "
        f"https://bob:{FAKE_PASSWORD}@example.test/repo",
        "headers": [{"Authorization": f"Bearer {FAKE_TOKEN}"}],
        "timeout": 30,
    }
    store = MemoryStore(db_path=tmp_path / "memory.db")
    try:
        _log_secret_call(store, args)
        raw = store._conn.execute(
            "SELECT args, result_summary, error FROM tool_history"
        ).fetchone()
        (history,) = store.get_tool_history("run_shell_command")
        (failure,) = store.get_tool_errors(tool_name="run_shell_command")
    finally:
        store.close()

    for text in (*raw, json.dumps(history), json.dumps(failure)):
        assert FAKE_TOKEN not in text
        assert FAKE_PASSWORD not in text
    assert history["args"] == {
        "command": "curl -H 'Authorization: Bearer [redacted]' "
        "https://[redacted]@example.test/repo",
        "headers": [{"Authorization": "Bearer [redacted]"}],
        "timeout": 30,
    }
    assert history["error"] == "401 for Authorization: Bearer [redacted]"
    assert failure["error"] == history["error"]


def test_arguments_without_credentials_are_stored_byte_for_byte(tmp_path):
    args = {
        "file_path": "C:\\Users\\me\\notes.md",
        "url": "https://example.test/repo?page=2&sort=asc",
        "remote": "git@example.test:org/repo.git",
        "pattern": "sk-learn|task-sk-1",
        "nested": {"n": [1, 2.5, None, True], "text": "café ✓"},
    }
    store = MemoryStore(db_path=tmp_path / "memory.db")
    try:
        store.log_tool_call(
            session_id="s1",
            tool_name="read_file",
            args=args,
            result_summary="ok",
            success=True,
        )
        (stored,) = store._conn.execute("SELECT args FROM tool_history").fetchone()
    finally:
        store.close()
    assert stored == json.dumps(args)


def test_a_private_key_in_tool_history_is_masked(tmp_path):
    begin = "-----BEGIN OPENSSH PRIVATE" + " KEY-----"
    body = "b3BlbnNzaC1rZXktFAKEKEYBODY"
    store = MemoryStore(db_path=tmp_path / "memory.db")
    try:
        store.log_tool_call(
            session_id="s1",
            tool_name="run_shell_command",
            args={"command": f"printf '{begin}\\n{body}' > id_test"},
            result_summary=f"$ cat id_test\n{begin}\n{body}",
            success=True,
        )
        raw = store._conn.execute(
            "SELECT args, result_summary FROM tool_history"
        ).fetchone()
    finally:
        store.close()

    for text in raw:
        assert body not in text
        assert "[redacted private key]" in text
