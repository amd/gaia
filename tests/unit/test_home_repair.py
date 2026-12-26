# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Damaged chat databases and settings files: found, named, set aside, recovered."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from gaia import home_repair as hr
from gaia.agents.base.memory_store import MemoryStore
from gaia.ui.database import ChatDatabase

PAGE = 4096


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / ".gaia"
    root.mkdir()
    monkeypatch.setenv("GAIA_HOME", str(root))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", root / "config.json")
    return root


@pytest.fixture
def chats(home):
    """A chat database of 40 chats with 10 messages each."""
    path = home / "chat" / "gaia_chat.db"
    db = ChatDatabase(str(path))
    for c in range(40):
        session = db.create_session(title=f"Chat {c}")
        for m in range(10):
            role = "assistant" if m % 2 else "user"
            db.add_message(session["id"], role, f"chat {c} message {m} " + "x" * 300)
    db.close()
    return path


def truncate(path: Path, keep: float) -> bytes:
    data = path.read_bytes()
    path.write_bytes(data[: int(len(data) * keep)])
    return path.read_bytes()


def table_pages(path: Path, table: str) -> list:
    """The leaf pages holding *table*'s rows, found by a planted row's text."""
    return leaf_pages(path, {"messages": b" message ", "sessions": b"Chat "}[table])


def leaf_pages(path: Path, marker: bytes) -> list:
    data = path.read_bytes()
    return [
        n
        for n in range(1, len(data) // PAGE)
        if data[n * PAGE] == 0x0D and marker in data[n * PAGE : (n + 1) * PAGE]
    ]


def overwrite(path: Path, pages, fill: bytes = b"\xff") -> bytes:
    data = bytearray(path.read_bytes())
    for n in pages:
        data[n * PAGE : (n + 1) * PAGE] = fill * PAGE
    path.write_bytes(bytes(data))
    return bytes(data)


def counts(path: Path):
    with closing(sqlite3.connect(str(path))) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        return tuple(
            conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("sessions", "messages")
        )


@pytest.fixture
def known_damaged(chats, monkeypatch):
    """The finder's answer without its opening, so checkpointing, the database."""
    monkeypatch.setattr(hr, "_database_damage", lambda path, read_rows: "malformed")


# ── What counts as damage ───────────────────────────────────────────────────


@pytest.mark.parametrize("keep", [0.02, 0.3, 0.9])
def test_a_truncated_database_is_damaged(chats, keep):
    truncate(chats, keep)
    found = hr.find_damaged_chats()
    assert found and found.kind == "chats" and found.path == chats


def test_overwritten_and_zeroed_files_are_damaged(chats):
    overwrite(chats, table_pages(chats, "messages")[2:4])
    assert hr.find_damaged_chats()
    chats.write_bytes(b"\0" * 8192)
    assert hr.find_damaged_chats()


def test_one_bad_message_page_is_found_by_the_quick_check_at_start(chats):
    overwrite(chats, table_pages(chats, "messages")[5:6])
    assert hr.find_damaged_chats(read_rows=False)


def test_a_row_breaking_a_constraint_is_not_damage(chats):
    with closing(sqlite3.connect(str(chats))) as conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("UPDATE messages SET role = 'tool' WHERE id = 1")
        conn.commit()
    with closing(sqlite3.connect(str(chats))) as conn:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] != "ok"
    assert hr.find_damaged_chats() is None


def test_a_healthy_missing_or_empty_database_is_not_damaged(chats, home):
    assert hr.find_damaged_chats() is None
    assert hr.repair_chats().kept_at is None
    chats.write_bytes(b"")
    assert hr.find_damaged_chats() is None
    chats.unlink()
    assert hr.find_damaged_chats() is None
    assert not chats.exists()


def test_a_locked_database_is_not_damaged(chats, monkeypatch):
    real = sqlite3.connect
    monkeypatch.setattr(
        hr.sqlite3, "connect", lambda p, **kw: real(p, **{**kw, "timeout": 0})
    )
    with closing(real(str(chats), isolation_level=None)) as other:
        other.execute("PRAGMA journal_mode = DELETE")
        other.execute("BEGIN EXCLUSIVE")
        assert hr.find_damaged_chats() is None


@pytest.mark.parametrize(
    "message",
    [
        "database is locked",
        "database or disk is full",
        "disk I/O error",
        "unable to open database file",
        "attempt to write a readonly database",
    ],
)
def test_the_pcs_trouble_is_not_the_files(message):
    exc = sqlite3.OperationalError(message)
    assert not hr.is_sqlite_damage(exc)
    assert hr._is_environment_error(exc)
    wrapped = RuntimeError("Could not upgrade the chat database")
    wrapped.__cause__ = exc
    assert hr._is_environment_error(wrapped)


# ── Recovering chats ────────────────────────────────────────────────────────


def test_damaged_message_pages_lose_only_their_own_messages(chats, home):
    pages = table_pages(chats, "messages")
    bad = [pages[3], pages[4], pages[-2]]
    before = overwrite(chats, bad)

    result = hr.repair_chats()

    sessions, messages = counts(chats)
    assert sessions == 40
    assert messages == result.recovered["messages"]
    # Seven or so messages fit a page, and three pages were lost.
    assert 400 - 3 * 15 <= messages < 400
    assert result.kept_at.name.startswith("gaia_chat.damaged-")
    assert result.kept_at.read_bytes() == before
    db = ChatDatabase(str(chats))
    assert len(db.list_sessions(limit=100)) == 40
    db.close()


def test_a_truncated_database_gives_back_what_is_left(chats):
    before = truncate(chats, 0.6)
    result = hr.repair_chats()
    sessions, messages = counts(chats)
    assert sessions > 0 and 0 < messages < 400
    assert result.kept_at.read_bytes() == before


def test_messages_of_a_lost_chat_come_back_in_a_private_one(chats):
    overwrite(chats, table_pages(chats, "sessions"))
    hr.repair_chats()
    assert counts(chats)[1] == 400
    with closing(sqlite3.connect(str(chats))) as conn:
        lost = conn.execute(
            "SELECT COUNT(*), MIN(private) FROM sessions WHERE title = ?",
            (hr.RECOVERED_TITLE,),
        ).fetchone()
    assert lost[0] > 0 and lost[1] == 1


def test_nothing_readable_leaves_a_fresh_start(chats):
    chats.write_bytes(b"\0" * 8192)
    result = hr.repair_chats()
    assert not any(result.recovered.values())
    assert result.kept_at.read_bytes() == b"\0" * 8192
    assert not chats.exists()
    db = ChatDatabase(str(chats))
    assert db.list_sessions() == []
    db.close()


def test_the_wal_is_read_and_kept_with_the_damaged_file(chats, known_damaged):
    """Chats still in the write-ahead log when the PC lost power come back too."""
    writer = sqlite3.connect(str(chats))
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute(
        "INSERT INTO sessions (id, title) VALUES ('late', 'Only in the WAL')"
    )
    writer.commit()
    held = {s: Path(f"{chats}{s}").read_bytes() for s in ("", "-wal", "-shm")}
    writer.close()
    for suffix, data in held.items():
        Path(f"{chats}{suffix}").write_bytes(data)
    overwrite(chats, table_pages(chats, "messages")[3:4])
    result = hr.repair_chats()
    assert Path(f"{result.kept_at}-wal").read_bytes() == held["-wal"]
    assert not Path(f"{chats}-wal").exists()
    with closing(sqlite3.connect(str(chats))) as conn:
        assert conn.execute("SELECT title FROM sessions WHERE id='late'").fetchone()


def test_a_database_in_use_is_not_reported_as_sound(chats, monkeypatch):
    def locked(conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(hr, "_broken_page", locked)
    with pytest.raises(hr.RepairError, match="locked.*close other GAIA windows"):
        hr.repair_chats()


def test_a_full_disk_moves_nothing(chats, monkeypatch):
    before = truncate(chats, 0.6)

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hr.shutil, "copyfile", full)
    with pytest.raises(hr.RepairError, match="No space left"):
        hr.repair_chats()
    assert chats.read_bytes() == before
    assert [p.name for p in chats.parent.iterdir() if "damaged" in p.name] == []


def test_a_file_that_wont_move_puts_the_others_back(chats, known_damaged, monkeypatch):
    truncate(chats, 0.6)

    def in_use(source, target):
        raise PermissionError(13, "in use")

    Path(f"{chats}-shm").write_bytes(b"kept")
    monkeypatch.setattr(hr.os, "replace", in_use)
    with pytest.raises(hr.RepairError, match="Close other GAIA windows"):
        hr.repair_chats()
    assert Path(f"{chats}-shm").read_bytes() == b"kept"
    assert chats.exists()
    assert not list(chats.parent.glob("*.damaged-*"))


def test_a_repair_cut_short_still_shows_the_damage_and_can_run_again(
    chats, monkeypatch
):
    before = truncate(chats, 0.6)

    class PowerCut(BaseException):
        pass

    def cut(source, target):
        raise PowerCut

    with monkeypatch.context() as m:
        m.setattr(hr.os, "replace", cut)
        m.setattr(hr.tempfile.TemporaryDirectory, "__exit__", lambda *a: None)
        with pytest.raises(PowerCut):
            hr.repair_chats()
    assert chats.read_bytes() == before
    assert hr.find_damaged_chats()

    result = hr.repair_chats()
    assert result.recovered["sessions"] > 0
    assert not list(chats.parent.glob(".repair-*"))


def test_a_disk_without_hard_links_keeps_a_copy(chats, monkeypatch):
    before = truncate(chats, 0.6)

    def unsupported(source, target):
        raise OSError("not supported")

    monkeypatch.setattr(hr.os, "link", unsupported)
    result = hr.repair_chats()
    assert result.kept_at.read_bytes() == before
    assert counts(chats)[0] > 0


def test_messages_between_two_damaged_stretches_come_back(chats):
    pages = table_pages(chats, "messages")
    overwrite(chats, pages[5:-6] + pages[-3:])
    hr.repair_chats()
    with closing(sqlite3.connect(str(chats))) as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM messages ORDER BY id")]
    gaps = sum(b - a > 1 for a, b in zip(ids, ids[1:]))
    assert gaps == 1, ids


def test_new_messages_never_reuse_a_lost_ones_id(chats):
    overwrite(chats, table_pages(chats, "messages")[-3:])
    hr.repair_chats()
    db = ChatDatabase(str(chats))
    try:
        session = db.create_session(title="After")
        assert db.add_message(session["id"], "user", "hello") > 400
    finally:
        db.close()


# ── Memory ──────────────────────────────────────────────────────────────────


@pytest.fixture
def memory(home, monkeypatch):
    """A memory database of 200 facts and 200 conversation turns."""
    monkeypatch.delenv("GAIA_MEMORY_DB", raising=False)
    path = home / "memory.db"
    store = MemoryStore(path)
    for n in range(200):
        store.store(category="fact", content=f"Fact {n}: item{n} " + f"w{n} " * 60)
        store.store_turn("session", "user", f"turn {n} " + f"t{n} " * 60)
    store.close()
    return path


def test_damaged_memory_keeps_what_can_be_read_and_can_be_searched(memory):
    assert hr.find_damaged_memory() is None
    before = overwrite(memory, leaf_pages(memory, b"Fact ")[4:6])
    assert hr.find_damaged_memory(read_rows=False).kind == "memory"

    result = hr.repair_memory()

    assert result.kept_at.name.startswith("memory.damaged-")
    assert result.kept_at.read_bytes() == before
    kept = result.as_json()["memories"]
    assert 100 < kept < 200
    store = MemoryStore(memory)
    try:
        assert store.search("item199")
        store.store(category="fact", content="A brand new fact about otters")
        assert store.search("otters")
    finally:
        store.close()
    assert hr.find_damaged_memory() is None


def test_repair_keeps_learned_request_vectors_when_a_fact_page_is_damaged(memory):
    request = b"source vector"
    store = MemoryStore(memory)
    try:
        skill = store.put_skill(
            "example",
            "Trigger",
            "Steps",
            embedding=b"trigger vector",
            goal_embeddings=[request],
        )
    finally:
        store.close()
    overwrite(memory, leaf_pages(memory, b"Fact ")[4:6])

    hr.repair_memory()

    store = MemoryStore(memory)
    try:
        assert list(store.iter_procedure_goals()) == [
            {"id": skill, "embedding": request}
        ]
    finally:
        store.close()


def test_unreadable_memory_starts_empty_and_is_kept(memory):
    memory.write_bytes(b"not a database" * 1000)
    result = hr.repair_memory()
    assert result.as_json()["memories"] == 0 and result.kept_at.exists()
    assert not memory.exists()


def test_healthy_memory_is_left_alone(memory):
    before = memory.read_bytes()
    assert hr.repair_memory().kept_at is None
    assert memory.read_bytes() == before


# ── Settings ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw", [b'{"default_model": "Qw', b"", b"\0\0\0", b"\xff\xfe", b"[]"]
)
def test_damaged_settings_are_named_kept_and_replaced_by_defaults(home, raw):
    config = home / "config.json"
    config.write_bytes(raw)
    assert hr.find_damaged_settings().path == config

    result = hr.repair_settings()

    assert result.kept_at.name.startswith("config.damaged-")
    assert result.kept_at.read_bytes() == raw
    assert not config.exists()
    assert hr.find_damaged_settings() is None


def test_healthy_or_missing_settings_are_left_alone(home):
    assert hr.repair_settings().kept_at is None
    config = home / "config.json"
    config.write_text('{"default_model": "m"}', encoding="utf-8")
    assert hr.repair_settings().kept_at is None
    assert config.exists()


# ── The commands the desktop app runs ───────────────────────────────────────


def gaia(home: Path, *args: str):
    env = {
        **os.environ,
        "GAIA_HOME": str(home),
        "USERPROFILE": str(home.parent),
        "HOME": str(home.parent),
        "PYTHONPATH": str(Path(hr.__file__).parents[1]),
        "LEMONADE_BASE_URL": "http://127.0.0.1:59999/api/v1",
    }
    env.pop("GAIA_CONFIG_FILE", None)
    return subprocess.run(
        [sys.executable, "-m", "gaia.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def marked(proc) -> dict:
    lines = [
        line[len(hr.DAMAGED_MARKER) :]
        for line in proc.stderr.splitlines()
        if line.startswith(hr.DAMAGED_MARKER)
    ]
    assert len(lines) == 1, proc.stderr
    return json.loads(lines[0])


def test_the_app_start_names_a_damaged_chat_list_and_repair_fixes_it(chats, home):
    truncate(chats, 0.6)
    start = gaia(home, "chat", "--ui", "--ui-port", "0")
    assert start.returncode == hr.DAMAGED_EXIT, start.stderr
    assert marked(start)["kind"] == "chats"
    assert Path(marked(start)["path"]) == chats

    fixed = gaia(home, "repair", "chats", "--json")
    assert fixed.returncode == 0, fixed.stderr
    result = json.loads(fixed.stdout.splitlines()[-1])
    assert result["chats"] > 0 and Path(result["kept_at"]).exists()


@pytest.mark.parametrize(
    "command", [("chat", "--ui", "--ui-port", "0"), ("init", "--agent-only")]
)
def test_damaged_settings_stop_the_start_and_the_agent_update_by_name(home, command):
    (home / "config.json").write_text('{"default_model": "Qw', encoding="utf-8")
    proc = gaia(home, *command)
    assert proc.returncode == hr.DAMAGED_EXIT, proc.stderr
    assert marked(proc)["kind"] == "settings"
    assert (home / "config.json").exists()


def test_the_desktop_app_reads_the_same_exit_code_and_marker():
    service = (
        Path(hr.__file__).parent / "apps/webui/services/damaged-file.cjs"
    ).read_text(encoding="utf-8")
    assert f"const DAMAGED_EXIT = {hr.DAMAGED_EXIT};" in service
    assert f'const DAMAGED_MARKER = "{hr.DAMAGED_MARKER}";' in service


def test_an_agent_names_damaged_memory_and_the_repair_command(memory, monkeypatch):
    monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)
    from gaia.agents.base.memory import MemoryMixin

    memory.write_bytes(memory.read_bytes()[:4096] + os.urandom(200_000))
    with pytest.raises(hr.DamagedMemoryError) as refused:
        MemoryMixin().init_memory()
    said = str(refused.value)
    assert str(memory) in said and "`gaia repair memory`" in said
    assert "malformed" not in said
