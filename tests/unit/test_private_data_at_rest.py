# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""GAIA's data on disk: owner-only modes, deleted text gone, no leaky temp files."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from gaia import home as gaia_home_mod
from gaia.home import (
    harden_gaia_home,
    make_private_dir,
    make_private_file,
    make_private_sqlite,
)

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows profiles are private by ACL; modes unused"
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _write(path: Path, mode: int, text: str = "private words") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return path


def _symlink_or_skip(target: Path, link: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"cannot create a symlink here: {e}")


# ---------------------------------------------------------------------------
# Owner-only files and folders
# ---------------------------------------------------------------------------


@posix_only
class TestOwnerOnly:
    def test_new_dir_is_0700_and_its_parents_keep_their_mode(self, tmp_path):
        os.chmod(tmp_path, 0o755)
        target = make_private_dir(tmp_path / "a" / "b")
        assert _mode(target) == 0o700
        assert _mode(tmp_path) == 0o755

    def test_new_file_is_0600(self, tmp_path):
        assert _mode(make_private_file(tmp_path / "x.db")) == 0o600

    def test_existing_0644_file_is_tightened_not_truncated(self, tmp_path):
        old = _write(tmp_path / "x.db", 0o644)
        make_private_file(old)
        assert _mode(old) == 0o600
        assert old.read_text(encoding="utf-8") == "private words"

    def test_a_link_target_is_never_changed(self, tmp_path):
        outside = _write(tmp_path / "outside.txt", 0o644)
        link = tmp_path / "home" / "x.db"
        link.parent.mkdir()
        link.symlink_to(outside)
        make_private_file(link)
        assert _mode(outside) == 0o644

    def test_sqlite_sidecars_of_an_old_install_are_tightened(self, tmp_path):
        db = _write(tmp_path / "memory.db", 0o644)
        wal = _write(tmp_path / "memory.db-wal", 0o644)
        make_private_sqlite(db)
        assert _mode(db) == 0o600
        assert _mode(wal) == 0o600
        assert not (tmp_path / "memory.db-shm").exists()

    def test_startup_tightens_an_older_install(self, tmp_path, monkeypatch):
        home = tmp_path / "gaia"
        monkeypatch.setenv("GAIA_HOME", str(home))
        monkeypatch.setattr(Path, "home", lambda: tmp_path / "user")
        (home / "chat" / "documents").mkdir(parents=True)
        for folder in (home, home / "chat", home / "chat" / "documents"):
            os.chmod(folder, 0o755)
        db = _write(home / "chat" / "gaia_chat.db", 0o644)
        doc = _write(home / "chat" / "documents" / "report.pdf", 0o644)
        memory = _write(home / "memory.db", 0o644)
        log = _write(home / "gaia.log", 0o644)
        rotated = _write(home / "gaia.log.1", 0o644)
        outside = _write(tmp_path / "elsewhere" / "notes.txt", 0o644)
        (home / "chat" / "escape.txt").symlink_to(outside)

        changed = harden_gaia_home()

        assert _mode(home) == 0o700
        for folder in (home / "chat", home / "chat" / "documents"):
            assert _mode(folder) == 0o700
        for path in (db, doc, memory, log, rotated):
            assert _mode(path) == 0o600, path
        assert _mode(outside) == 0o644, "a link inside the home must not be followed"
        assert home in changed
        assert harden_gaia_home() == [], "a second run changes nothing"

    def test_a_home_owned_by_another_account_is_left_alone(self, tmp_path, monkeypatch):
        home = tmp_path / "shared"
        home.mkdir()
        os.chmod(home, 0o755)
        monkeypatch.setenv("GAIA_HOME", str(home))
        monkeypatch.setattr(Path, "home", lambda: tmp_path / "user")
        someone_else = os.getuid() + 1
        monkeypatch.setattr(gaia_home_mod.os, "getuid", lambda: someone_else)
        assert harden_gaia_home() == []
        assert _mode(home) == 0o755

    def test_the_log_file_is_created_0600(self, tmp_path):
        from gaia.log_rotation import SharedRotatingFileHandler

        handler = SharedRotatingFileHandler(str(tmp_path / "gaia.log"))
        try:
            handler.emit(
                __import__("logging").LogRecord("t", 20, __file__, 1, "hi", None, None)
            )
        finally:
            handler.close()
        assert _mode(tmp_path / "gaia.log") == 0o600

    def test_chat_and_memory_databases_are_created_0600(self, tmp_path):
        from gaia.agents.base.memory_store import MemoryStore
        from gaia.ui.database import ChatDatabase

        chat = ChatDatabase(str(tmp_path / "chat" / "gaia_chat.db"))
        chat.close()
        memory = MemoryStore(tmp_path / "memory.db")
        memory.close()
        assert _mode(tmp_path / "chat") == 0o700
        assert _mode(tmp_path / "chat" / "gaia_chat.db") == 0o600
        assert _mode(tmp_path / "memory.db") == 0o600


def test_windows_modes_are_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(gaia_home_mod, "_posix", lambda: False)
    calls = []
    monkeypatch.setattr(gaia_home_mod.os, "chmod", lambda *a: calls.append(a))
    make_private_dir(tmp_path / "d")
    make_private_file(tmp_path / "f")
    assert harden_gaia_home() == []
    assert calls == []
    assert (tmp_path / "f").exists()


def test_a_journal_deleted_while_tightening_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(gaia_home_mod, "_posix", lambda: True)
    db = tmp_path / "chat.db"
    journal = Path(f"{db}-journal")
    journal.write_text("j")
    real_lstat = os.lstat

    def lstat_after_sqlite_removed_it(path, *a, **kw):
        if Path(path) == journal:
            journal.unlink(missing_ok=True)
        return real_lstat(path, *a, **kw)

    monkeypatch.setattr(gaia_home_mod.os, "lstat", lstat_after_sqlite_removed_it)
    monkeypatch.setattr(gaia_home_mod.os, "chmod", lambda *a: None)
    assert make_private_sqlite(db) == db


def test_hardening_skips_a_home_that_cannot_be_resolved(tmp_path, monkeypatch):
    monkeypatch.setattr(gaia_home_mod, "_posix", lambda: True)
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)

    def _no_home(cls):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", classmethod(_no_home))
    assert harden_gaia_home() == []


# ---------------------------------------------------------------------------
# Deleted text is gone from the database file
# ---------------------------------------------------------------------------


def _file_bytes(db: Path) -> bytes:
    data = db.read_bytes()
    wal = Path(f"{db}-wal")
    return data + (wal.read_bytes() if wal.exists() else b"")


def test_a_deleted_chat_is_not_left_in_the_database_file(tmp_path):
    from gaia.ui.database import ChatDatabase

    secret = "quartz-heron-ledger-7731"
    db_path = tmp_path / "gaia_chat.db"
    db = ChatDatabase(str(db_path))
    assert db._conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
    session = db.create_session(title="private")
    db.add_message(session["id"], "user", f"my locker code is {secret}")
    db.add_message(session["id"], "assistant", f"Noted: {secret}")
    keep = db.create_session(title="kept")
    db.add_message(keep["id"], "user", "keep this one")
    assert secret.encode() in _file_bytes(db_path)

    assert db.delete_session(session["id"])

    assert secret.encode() not in _file_bytes(db_path)
    assert b"keep this one" in _file_bytes(db_path)
    db.close()


def test_memory_turns_on_secure_delete(tmp_path):
    from gaia.agents.base.memory_store import MemoryStore

    store = MemoryStore(tmp_path / "memory.db")
    try:
        assert store._conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# RAG cache of a deleted document
# ---------------------------------------------------------------------------


def _seed_rag_cache(folder: Path, content: bytes, models) -> dict:
    from gaia.rag.sdk import _vectors_file_name

    digest = hashlib.sha256(content).hexdigest()
    stem = f"{'a' * 16}_{digest[:32]}"
    chunks = [content.decode()]
    files = {
        "chunks": folder / f"{stem}_0123abcd.json",
        "sig": folder / f"{stem}_0123abcd.json.sig",
        "other_path": folder / f"{'b' * 16}_{digest[:32]}.json",
        "markdown": folder / f"{stem}_extracted.md",
    }
    folder.mkdir(parents=True, exist_ok=True)
    for key, path in files.items():
        body = (
            json.dumps({"chunks": chunks}) if path.suffix == ".json" else "cached text"
        )
        path.write_text(body, encoding="utf-8")
    for i, model in enumerate(models):
        files[f"vectors{i}"] = folder / _vectors_file_name(model, chunks)
        files[f"vectors{i}"].write_bytes(b"\x93NUMPY")
    return {"hash": digest, "files": files}


def test_forgetting_a_document_drops_its_text_chunks_and_vectors(tmp_path):
    from gaia.rag.sdk import forget_cached_document

    cache = tmp_path / "rag"
    models = ["embed-a", "embed-b"]
    gone = _seed_rag_cache(cache, b"salary review notes", models)
    kept = _seed_rag_cache(cache, b"public roadmap", models)
    unrelated = cache / "hmac.key"
    unrelated.write_bytes(b"k")

    removed = forget_cached_document(gone["hash"], models, cache_dir=str(cache))

    assert sorted(removed) == sorted(gone["files"].values())
    assert all(not p.exists() for p in gone["files"].values())
    assert all(p.exists() for p in kept["files"].values())
    assert unrelated.exists()


@pytest.mark.parametrize("bad", ["", "../../etc", "a" * 63, "A" * 64, ".*" * 32])
def test_forgetting_refuses_a_hash_that_is_not_a_digest(tmp_path, bad):
    from gaia.rag.sdk import forget_cached_document

    (tmp_path / "x_extracted.md").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError):
        forget_cached_document(bad, [], cache_dir=str(tmp_path))
    assert (tmp_path / "x_extracted.md").exists()


def test_forgetting_removes_a_planted_link_not_its_target(tmp_path):
    from gaia.rag.sdk import forget_cached_document

    digest = hashlib.sha256(b"doc").hexdigest()
    outside = tmp_path / "outside.md"
    outside.write_text("not GAIA's", encoding="utf-8")
    cache = tmp_path / "rag"
    cache.mkdir()
    link = cache / f"{'c' * 16}_{digest[:32]}_extracted.md"
    _symlink_or_skip(outside, link)
    forget_cached_document(digest, [], cache_dir=str(cache))
    assert not os.path.lexists(link)
    assert outside.exists()


def test_a_deleted_chat_drops_only_uploads_nothing_else_holds(tmp_path):
    from gaia.ui.database import ChatDatabase

    db = ChatDatabase(":memory:")
    a = db.create_session(title="a")
    b = db.create_session(title="b")
    db.record_session_upload(a["id"], "/u/only-a.pdf", "1" * 64)
    db.record_session_upload(a["id"], "/u/shared.pdf", "2" * 64)
    db.record_session_upload(b["id"], "/u/shared.pdf", "2" * 64)
    db.add_document("lib.pdf", "/u/lib.pdf", "3" * 64, 10)
    db.record_session_upload(a["id"], "/u/lib.pdf", "3" * 64)

    hashes = db.session_upload_hashes(a["id"])
    assert db.delete_session(a["id"])
    assert db.unreferenced_hashes(hashes) == {"1" * 64}
    db.close()


# ---------------------------------------------------------------------------
# Temp paths and the Telegram token
# ---------------------------------------------------------------------------


def test_screenshots_go_to_a_private_random_folder(monkeypatch, tmp_path):
    from gaia.mcp.servers import agent_ui_mcp

    monkeypatch.setattr(agent_ui_mcp.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(agent_ui_mcp.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(agent_ui_mcp, "_screenshot_dir", None)
    # Another account got there first with the old fixed name.
    planted = tmp_path / "gaia_screenshots"
    planted.mkdir()

    first = Path(agent_ui_mcp._private_screenshot_dir())
    assert first.parent == tmp_path and first != planted
    assert first.name.startswith("gaia_screenshots_")
    assert Path(agent_ui_mcp._private_screenshot_dir()) == first
    if sys.platform != "win32":
        assert _mode(first) == 0o700


def _telegram_args(**kw):
    base = {"token": None, "token_stdin": False}
    base.update(kw)
    return argparse.Namespace(**base)


def test_telegram_token_from_the_environment(monkeypatch, capsys):
    from gaia.cli import _resolve_telegram_token

    monkeypatch.setenv("GAIA_TELEGRAM_TOKEN", "  123:abc  ")
    assert _resolve_telegram_token(_telegram_args()) == "123:abc"
    assert capsys.readouterr().err == ""


def test_telegram_token_from_stdin(monkeypatch):
    from gaia.cli import _resolve_telegram_token

    monkeypatch.delenv("GAIA_TELEGRAM_TOKEN", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("456:def\nignored\n"))
    assert _resolve_telegram_token(_telegram_args(token_stdin=True)) == "456:def"


def test_telegram_token_on_the_command_line_still_works_but_warns(monkeypatch, capsys):
    from gaia.cli import _resolve_telegram_token

    monkeypatch.delenv("GAIA_TELEGRAM_TOKEN", raising=False)
    assert _resolve_telegram_token(_telegram_args(token="789:ghi")) == "789:ghi"
    assert "process list" in capsys.readouterr().err


@pytest.mark.parametrize("stdin", ["", "\n", "   \n"])
def test_telegram_without_a_token_exits_with_the_remedy(monkeypatch, capsys, stdin):
    from gaia.cli import _resolve_telegram_token

    monkeypatch.delenv("GAIA_TELEGRAM_TOKEN", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    for args in (_telegram_args(), _telegram_args(token_stdin=True)):
        with pytest.raises(SystemExit) as exc:
            _resolve_telegram_token(args)
        assert exc.value.code == 2
    assert "GAIA_TELEGRAM_TOKEN" in capsys.readouterr().err


def test_telegram_start_no_longer_requires_token_on_argv():
    import gaia.cli as cli
    from gaia.cli import main as _main  # noqa: F401  (parser builds on import)

    parser = cli._build_parser() if hasattr(cli, "_build_parser") else None
    if parser is None:
        pytest.skip("parser builder not exposed")
    args = parser.parse_args(["telegram", "start", "--token-stdin"])
    assert args.token_stdin and args.token is None


# ---------------------------------------------------------------------------
# Code index: credentials and links out of the repository
# ---------------------------------------------------------------------------


def _code_index_sdk(repo: Path):
    sdk_mod = pytest.importorskip("gaia.code_index.sdk")
    try:
        return sdk_mod.CodeIndexSDK(
            sdk_mod.CodeIndexConfig(repo_path=str(repo), cache_dir=str(repo / ".c"))
        )
    except ImportError as e:
        pytest.skip(f"code_index not available: {e}")


@pytest.mark.parametrize(
    "name",
    ["credentials.json", "secrets.json", "service_account.json", "Credentials.JSON"],
)
def test_code_index_skips_credential_files(tmp_path, name):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / name).write_text('{"private_key": "k"}', encoding="utf-8")
    (repo / "package.json").write_text("{}", encoding="utf-8")
    sdk = _code_index_sdk(repo)

    files, _ = sdk._discover_files()

    assert sorted(Path(f).name for f in files) == ["app.py", "package.json"]
    assert sdk._read_file_safe(str(repo / name)) is None


def test_code_index_skips_a_link_out_of_the_repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "home" / "notes.py"
    outside.parent.mkdir()
    outside.write_text("API_KEY = 'secret'\n", encoding="utf-8")
    _symlink_or_skip(outside, repo / "notes.py")
    (repo / "real.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "inner.py").symlink_to(repo / "real.py")
    sdk = _code_index_sdk(repo)

    files, _ = sdk._discover_files()

    assert sorted(Path(f).name for f in files) == ["inner.py", "real.py"]
    assert sdk._read_file_safe(str(repo / "notes.py")) is None
    assert sdk._read_file_safe(str(repo / "inner.py")) == "x = 1\n"


def test_code_index_skips_a_link_whose_target_is_a_credential(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "secrets.json").write_text("{}", encoding="utf-8")
    _symlink_or_skip(repo / "secrets.json", repo / "config.py")
    sdk = _code_index_sdk(repo)
    assert sdk._read_file_safe(str(repo / "config.py")) is None
