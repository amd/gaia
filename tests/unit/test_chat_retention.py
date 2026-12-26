# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Chat retention: "Delete chats older than N days", off by default."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

from gaia import chat_retention
from gaia.config import GaiaConfig, GaiaConfigError
from gaia.ui.database import ChatDatabase
from gaia.ui.server import create_app

DAY = 86400


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.setenv("GAIA_TUI_HOME", str(tmp_path / "tui"))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    return gaia_home


def _transcript(folder, stem, age_days, *suffixes):
    folder.mkdir(parents=True, exist_ok=True)
    when = time.time() - age_days * DAY
    paths = []
    for suffix in suffixes or (".sqlite3", ".json", ".jsonl"):
        path = folder / f"{stem}{suffix}"
        path.write_bytes(b"private words " * 10)
        os.utime(path, (when, when))
        paths.append(path)
    return paths


# ── The setting ─────────────────────────────────────────────────────────


def test_the_default_keeps_everything():
    assert GaiaConfig().chat_retention_days == 0


@pytest.mark.parametrize("bad", ["-1", "3651", "soon", "1.5"])
def test_gaia_config_refuses_a_retention_nobody_can_choose(bad):
    with pytest.raises(GaiaConfigError):
        GaiaConfig().set("chat_retention_days", bad)


def test_gaia_config_saves_a_retention():
    config = GaiaConfig()
    config.set("chat_retention_days", "30")
    assert config.chat_retention_days == 30


# ── Transcripts: the TUI and the messaging adapters ─────────────────────


def test_old_transcripts_go_and_new_ones_stay(tmp_path):
    old = _transcript(tmp_path, "a" * 32, 40)
    new = _transcript(tmp_path, "b" * 32, 2)
    assert chat_retention.prune_transcripts(30, tmp_path) == 1
    assert not any(p.exists() for p in old)
    assert all(p.exists() for p in new)


def test_one_recent_file_keeps_the_whole_session(tmp_path):
    files = _transcript(tmp_path, "c" * 32, 40)
    os.utime(files[-1], None)
    assert chat_retention.prune_transcripts(30, tmp_path) == 0
    assert all(p.exists() for p in files)


def test_zero_days_keeps_everything(tmp_path):
    files = _transcript(tmp_path, "d" * 32, 4000)
    assert chat_retention.prune_transcripts(0, tmp_path) == 0
    assert all(p.exists() for p in files)


def test_files_that_are_not_transcripts_are_never_touched(tmp_path):
    foreign = _transcript(tmp_path, "notes", 400, ".json", ".sqlite3")
    short = _transcript(tmp_path, "abc", 400, ".sqlite3")
    assert chat_retention.prune_transcripts(1, tmp_path) == 0
    assert all(p.exists() for p in foreign + short)


def test_a_session_an_agent_holds_open_is_kept(tmp_path):
    stem = "e" * 32
    files = _transcript(tmp_path, stem, 40, ".sqlite3", ".lock")
    with open(tmp_path / f"{stem}.lock", "r+b") as held:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert chat_retention.prune_transcripts(30, tmp_path) == 0
        assert all(p.exists() for p in files)
        if sys.platform == "win32":
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
    assert chat_retention.prune_transcripts(30, tmp_path) == 1


def test_shred_overwrites_before_removing(tmp_path, monkeypatch):
    path = tmp_path / "f.sqlite3"
    path.write_bytes(b"secret " * 1000)
    monkeypatch.setattr(type(path), "unlink", lambda self: None)
    chat_retention.shred(path)
    assert path.read_bytes() == b"\0" * 7000


def test_a_transcript_that_cannot_be_removed_is_reported(tmp_path, monkeypatch):
    _transcript(tmp_path, "f" * 32, 40)
    _transcript(tmp_path, "0" * 32, 40)

    def refuse(path):
        if path.name.startswith("f"):
            raise PermissionError("in use")
        path.unlink()

    monkeypatch.setattr(chat_retention, "shred", refuse)
    with pytest.raises(chat_retention.RetentionError, match="f" * 32):
        chat_retention.prune_transcripts(30, tmp_path)
    assert not (tmp_path / ("0" * 32 + ".sqlite3")).exists()


# ── Where the transcripts are ───────────────────────────────────────────


def test_transcripts_are_looked_for_where_the_tui_writes_them(tmp_path, monkeypatch):
    """The TUI (tui/internal/control/paths.go) does not read GAIA_HOME."""
    monkeypatch.delenv("GAIA_TUI_HOME")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    assert chat_retention.history_dir() == tmp_path / ".gaia" / "tui" / "history"

    from gaia.mcp.servers.tui_mcp import control_path

    assert control_path() == tmp_path / ".gaia" / "tui" / "control.json"


# ── Sessions gaiacpp saves ──────────────────────────────────────────────

SAVED = "session-20260102-030405"


def _saved(folder, name=SAVED, age_days=40, **changed):
    """A session file as SessionStore::save (cpp/src/session.cpp) writes it."""
    folder.mkdir(parents=True, exist_ok=True)
    data = {
        "id": name,
        "messages": [{"content": "private words", "role": "user"}],
        "timestamp": "2026-01-02T03:04:05Z",
        "version": 1,
        **changed,
    }
    data = {k: v for k, v in data.items() if v is not None}
    path = folder / f"{name}.json"
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    return _aged(path, age_days)


def _aged(path, days):
    when = time.time() - days * DAY
    os.utime(path, (when, when))
    return path


def test_old_gaiacpp_sessions_go_and_new_ones_stay(home):
    folder = home / "sessions"
    old = [
        _saved(folder),
        _saved(folder, f"{SAVED}-1"),
        _saved(folder, f"{SAVED}-0a1b2c3d", working_directory="/work"),
    ]
    new = _saved(folder, "session-20260203-040506", 2)
    assert chat_retention.prune_history(30) == 3
    assert not any(p.exists() for p in old)
    assert new.exists()


def test_gaiacpp_sessions_are_kept_with_no_limit(home):
    path = _saved(home / "sessions", age_days=4000)
    assert chat_retention.prune_history(0) == 0
    assert path.exists()


def test_a_half_saved_gaiacpp_session_goes_too(tmp_path):
    text = '{\n  "id": "%s",\n  "messages": [\n    {\n      "content": "priv'
    left = tmp_path / f"{SAVED}.json.tmp-123-0"
    left.write_text(text % SAVED)
    other = tmp_path / f"{SAVED}.json.tmp-124-0"
    other.write_text("my own notes")
    _aged(left, 40), _aged(other, 40)
    assert chat_retention.prune_saved_sessions(30, tmp_path) == 1
    assert not left.exists() and other.exists()


@pytest.mark.parametrize(
    "changed",
    [
        {"id": "session-20200101-000000"},
        {"messages": None},
        {"messages": "text"},
        {"version": 2},
        {"timestamp": None},
        {"chat_history": []},
    ],
)
def test_a_file_gaiacpp_did_not_write_is_kept(tmp_path, changed):
    path = _saved(tmp_path)
    data = {**json.loads(path.read_text()), **changed}
    path.write_text(json.dumps({k: v for k, v in data.items() if v is not None}))
    _aged(path, 400)
    assert chat_retention.prune_saved_sessions(1, tmp_path) == 0
    assert path.exists()


@pytest.mark.parametrize(
    "name", ["session_20260102_030405", "my-session", "session-2026", f"{SAVED}-notes"]
)
def test_a_name_gaiacpp_does_not_give_is_kept(tmp_path, name):
    path = _saved(tmp_path, name, 400)
    assert chat_retention.prune_saved_sessions(1, tmp_path) == 0
    assert path.exists()


def test_a_damaged_session_and_a_folder_with_its_name_are_kept(tmp_path):
    broken = tmp_path / f"{SAVED}.json"
    broken.write_text("{ not json")
    folder = tmp_path / f"{SAVED}-1.json"
    folder.mkdir()
    _aged(broken, 400), _aged(folder, 400)
    assert chat_retention.prune_saved_sessions(1, tmp_path) == 0
    assert broken.exists() and folder.is_dir()


def test_a_session_saved_again_during_the_sweep_is_kept(tmp_path, monkeypatch):
    path = _saved(tmp_path)
    check = chat_retention._is_saved_session

    def saved_meanwhile(*args):
        os.utime(path, None)
        return check(*args)

    monkeypatch.setattr(chat_retention, "_is_saved_session", saved_meanwhile)
    assert chat_retention.prune_saved_sessions(30, tmp_path) == 0
    assert path.exists()


def test_links_are_never_followed(tmp_path):
    outside = _saved(tmp_path / "outside")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    link = sessions / outside.name
    try:
        link.symlink_to(outside)
        (tmp_path / "linked").symlink_to(outside.parent, target_is_directory=True)
    except OSError as e:
        pytest.skip(f"this account cannot create symlinks: {e}")
    os.utime(link, (0, 0), follow_symlinks=os.utime not in os.supports_follow_symlinks)
    _aged(outside, 40)
    assert chat_retention.prune_saved_sessions(30, sessions) == 0
    assert chat_retention.prune_saved_sessions(30, tmp_path / "linked") == 0
    assert "private words" in outside.read_text()


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_a_junctioned_sessions_folder_is_not_followed(tmp_path):
    import subprocess

    outside = _saved(tmp_path / "outside")
    link = tmp_path / "sessions"
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(outside.parent)],
        check=True,
        capture_output=True,
    )
    assert chat_retention.prune_saved_sessions(30, link) == 0
    assert outside.exists()


def test_a_hard_linked_copy_keeps_its_words(tmp_path):
    path = _saved(tmp_path / "sessions")
    backup = tmp_path / "backup.json"
    os.link(path, backup)
    assert chat_retention.prune_saved_sessions(30, path.parent) == 1
    assert not path.exists() and "private words" in backup.read_text()


def test_a_transcript_failure_does_not_keep_old_sessions(home, tmp_path, monkeypatch):
    _transcript(tmp_path / "tui" / "history", "f" * 32, 40)
    session = _saved(home / "sessions")

    def refuse(path):
        if path.suffix == ".sqlite3":
            raise PermissionError("in use")
        path.unlink()

    monkeypatch.setattr(chat_retention, "shred", refuse)
    with pytest.raises(chat_retention.RetentionError, match="f" * 32):
        chat_retention.prune_history(30)
    assert not session.exists()


# ── Agent UI chats ──────────────────────────────────────────────────────


def _age(db: ChatDatabase, session_id: str, days: int) -> None:
    db._conn.execute(
        "UPDATE sessions SET updated_at = datetime('now', ?) WHERE id = ?",
        (f"-{days} days", session_id),
    )
    db._conn.commit()


def test_the_chat_database_overwrites_what_it_deletes():
    db = ChatDatabase(":memory:")
    assert db._conn.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_expired_sessions_skip_pinned_and_recent_chats():
    db = ChatDatabase(":memory:")
    old, pinned, _recent = (db.create_session(title=t)["id"] for t in "abc")
    for sid in (old, pinned):
        _age(db, sid, 45)
    db.set_session_pinned(pinned, True)
    assert [s["id"] for s in db.expired_sessions(30)] == [old]


def test_expiry_reads_both_timestamp_formats():
    db = ChatDatabase(":memory:")
    sid = db.create_session(title="iso")["id"]
    db._conn.execute(
        "UPDATE sessions SET updated_at = ? WHERE id = ?",
        ("2020-01-01T10:00:00.000000+00:00", sid),
    )
    assert [s["id"] for s in db.expired_sessions(30)] == [sid]


@pytest.fixture
def client(home):
    return TestClient(create_app(db_path=":memory:"))


def test_settings_round_trip_deletes_old_chats_and_transcripts(client, home, tmp_path):
    db = client.app.state.db
    old = client.post("/api/sessions", json={}).json()["id"]
    kept = client.post("/api/sessions", json={}).json()["id"]
    _age(db, old, 60)
    transcript = _transcript(tmp_path / "tui" / "history", "9" * 32, 60)
    session = _saved(home / "sessions", age_days=60)

    assert client.get("/api/settings/chat-retention").json() == {"days": 0}
    resp = client.put("/api/settings/chat-retention", json={"days": 30})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"days": 30, "deleted": 1}
    assert db.get_session(old) is None and db.get_session(kept) is not None
    assert not any(p.exists() for p in transcript)
    assert not session.exists()
    assert '"chat_retention_days": 30' in (home / "config.json").read_text()
    assert client.get("/api/settings/chat-retention").json() == {"days": 30}


def test_turning_retention_off_deletes_nothing(client):
    db = client.app.state.db
    old = client.post("/api/sessions", json={}).json()["id"]
    _age(db, old, 900)
    assert client.put("/api/settings/chat-retention", json={"days": 0}).json() == {
        "days": 0,
        "deleted": 0,
    }
    assert db.get_session(old) is not None


@pytest.mark.parametrize("bad", [-1, 3651, "x"])
def test_a_bad_retention_is_refused(client, bad):
    assert (
        client.put("/api/settings/chat-retention", json={"days": bad}).status_code
        == 422
    )


def test_a_chat_with_a_turn_running_is_kept(client, monkeypatch):
    db = client.app.state.db
    old = client.post("/api/sessions", json={}).json()["id"]
    _age(db, old, 60)
    monkeypatch.setattr(
        "gaia.ui.routers.retention.run_manager.is_running", lambda sid: sid == old
    )
    assert (
        client.put("/api/settings/chat-retention", json={"days": 30}).json()["deleted"]
        == 0
    )
    assert db.get_session(old) is not None


def test_the_delete_button_still_works(client):
    sid = client.post("/api/sessions", json={}).json()["id"]
    assert client.delete(f"/api/sessions/{sid}").json() == {"deleted": True}
    assert client.delete(f"/api/sessions/{sid}").status_code == 404


def test_a_locked_database_does_not_end_the_background_sweep(home, monkeypatch, caplog):
    """The sweep stopped for good, so chats meant to expire were kept."""
    import sqlite3

    from gaia.ui.routers import retention

    GaiaConfig.save_key("chat_retention_days", 30)
    db = ChatDatabase(":memory:")
    old = db.create_session()["id"]
    _age(db, old, 60)
    expired, calls = db.expired_sessions, []

    def locked_once(days):
        calls.append(days)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return expired(days)

    monkeypatch.setattr(db, "expired_sessions", locked_once)
    monkeypatch.setattr(retention, "SWEEP_INTERVAL_S", 0.01)
    app = create_app(db_path=":memory:")

    async def sweep_until_gone():
        task = asyncio.create_task(retention.sweep_forever(app, db))
        try:
            for _ in range(500):
                if task.done() or db.get_session(old) is None:
                    break
                await asyncio.sleep(0.01)
            assert not task.done(), task.exception()
        finally:
            task.cancel()

    asyncio.run(sweep_until_gone())
    assert db.get_session(old) is None
    assert "database is locked" in caplog.text
