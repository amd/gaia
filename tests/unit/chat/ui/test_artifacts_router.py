# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The document pane's endpoints: only a chat's own documents, saved without
overwriting anyone, and never inside a running turn."""

import asyncio
import io
import json
import os
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from gaia.agents.base import file_snapshots as fs
from gaia.ui import artifacts, session_environment
from gaia.ui.routers import artifacts as artifacts_router
from gaia.ui.server import create_app
from gaia.ui.turn_summary import TurnLedger


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    docs = tmp_path / "docs"
    docs.mkdir()
    monkeypatch.setenv("GAIA_DOCUMENT_ROOTS", str(docs))
    return docs


@pytest.fixture
def client(home):
    return TestClient(create_app(db_path=":memory:"), client=("127.0.0.1", 50000))


@pytest.fixture
def session_id(client):
    return client.post("/api/sessions", json={}).json()["id"]


def _wrote(client, session_id, path, text="# Plan\n\nFirst draft.\n", raw=None):
    """Record *path* as a file one of the chat's answers wrote."""
    if raw is None:
        path.write_text(text, encoding="utf-8", newline="")
    else:
        path.write_bytes(raw)
    summary = {
        "pages": [],
        "documents": [],
        "files": [{"path": str(path), "name": path.name, "openable": True, "mtime": 0}],
        "sites": [],
        "outputs": [],
        "live_data": {"attempted": 0, "failed": 0},
        "cost": {"kind": "local"},
    }
    db = client.app.state.db
    db.add_message(session_id, "user", "write it")
    return db.add_message(session_id, "assistant", "done", turn_summary=summary)


def _url(session_id, tail=""):
    return f"/api/sessions/{session_id}/artifacts{tail}"


def _read(client, session_id, path):
    return client.get(_url(session_id, "/content"), params={"path": str(path)})


def _save(client, session_id, path, content, base):
    return client.put(
        _url(session_id, "/content"),
        json={"path": str(path), "content": content, "base_version": base},
    )


def _disk_error(*args, **kwargs):
    raise OSError("disk gone")


def test_lists_only_the_documents_the_chat_wrote(client, session_id, home):
    plan = home / "plan.md"
    mid = _wrote(client, session_id, plan)
    _wrote(client, session_id, home / "build.py", "print(1)\n")
    (home / "other.md").write_text("not this chat's", encoding="utf-8")

    items = client.get(_url(session_id)).json()["items"]

    assert [(i["name"], i["kind"], i["message_id"]) for i in items] == [
        ("plan.md", "markdown", mid)
    ]


def test_a_document_is_read_in_full_with_its_version(client, session_id, home):
    plan = home / "plan.md"
    _wrote(client, session_id, plan, "# Plan\r\n\r\nTwo.\r\n")

    body = _read(client, session_id, plan).json()

    assert body["content"] == "# Plan\n\nTwo.\n"
    assert body["kind"] == "markdown"
    assert body["version"] == artifacts.version_of(plan.read_bytes())
    assert body["read_only_reason"] is None


def test_a_file_the_chat_did_not_write_is_not_served(client, session_id, home):
    _wrote(client, session_id, home / "plan.md")
    other = home / "other.md"
    other.write_text("private notes", encoding="utf-8")

    resp = _read(client, session_id, other)

    assert resp.status_code == 404
    assert resp.json()["detail"]["status"] == "not_in_chat"
    assert _save(client, session_id, other, "x", "0" * 64).status_code == 404
    assert other.read_text(encoding="utf-8") == "private notes"


def _previews(client, session_id, *paths):
    resp = client.get(
        _url(session_id, "/previews"), params={"path": [str(p) for p in paths]}
    )
    assert resp.status_code == 200, resp.text
    return {i["path"]: (i["status"], i["text"]) for i in resp.json()["items"]}


def test_previews_read_only_the_start_of_each_document(client, session_id, home):
    plan, long = home / "plan.md", home / "long.md"
    _wrote(client, session_id, plan, "# Plan\r\n\r\nTwo.\r\n")
    # Two-byte letters after one ASCII byte, so the cut falls inside a letter.
    _wrote(client, session_id, long, "a" + "é" * artifacts.MAX_BYTES)

    got = _previews(client, session_id, plan, long)

    assert got[str(plan)] == ("ok", "# Plan\n\nTwo.\n")
    status, text = got[str(long)]
    assert status == "ok"
    assert text == "a" + "é" * ((artifacts.PREVIEW_BYTES - 1) // 2)


def test_previews_say_which_document_is_gone_and_leak_no_other_file(
    client, session_id, home
):
    plan, lost, binary = home / "plan.md", home / "lost.md", home / "binary.md"
    for path in (plan, lost):
        _wrote(client, session_id, path)
    _wrote(client, session_id, binary, raw=b"\x00\x01\x02\xff" * 8)
    lost.unlink()
    private, absent = home / "private.md", home / "absent.md"
    private.write_text("private notes", encoding="utf-8")

    got = _previews(client, session_id, plan, lost, binary, private, absent)

    assert got[str(plan)][0] == "ok"
    assert got[str(lost)] == ("gone", "")
    assert got[str(binary)] == ("not_text", "")
    # Whether a file the chat never wrote exists is not this endpoint's to tell.
    assert got[str(private)] == got[str(absent)] == ("not_in_chat", "")


def test_previews_refuse_an_unbounded_list(client, session_id):
    resp = client.get(
        _url(session_id, "/previews"),
        params={"path": ["x.md"] * (artifacts.MAX_PREVIEWS + 1)},
    )
    assert resp.status_code == 400


def test_another_chats_document_is_not_served(client, session_id, home):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    other_chat = client.post("/api/sessions", json={}).json()["id"]

    assert _read(client, other_chat, plan).status_code == 404


def test_a_document_in_a_folder_granted_outside_home_opens_and_saves(
    client, session_id, tmp_path, monkeypatch
):
    # The OS temp dir sits inside the real home on Windows runners.
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    granted = tmp_path / "external-drive"
    granted.mkdir()
    plan = granted / "plan.md"
    _wrote(client, session_id, plan)

    session_environment.grant_folder(client.app.state.db, session_id, str(granted))
    read = _read(client, session_id, plan)
    assert read.status_code == 200, read.text
    saved = _save(
        client, session_id, plan, "# Plan\n\nEdited.\n", read.json()["version"]
    )
    assert saved.status_code == 200, saved.text
    assert plan.read_text(encoding="utf-8") == "# Plan\n\nEdited.\n"


@pytest.fixture
def outside(tmp_path, monkeypatch):
    """A folder outside home, the document roots and every folder of the chat."""
    # The OS temp dir sits inside the real home on Windows runners.
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def _link_folder(link, target):
    """Make *link* a folder link to *target*: a junction on Windows."""
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except OSError as e:
        if os.name != "nt":
            pytest.skip(f"cannot create folder links here: {e}")
    import _winapi  # pylint: disable=import-outside-toplevel

    _winapi.CreateJunction(str(target), str(link))


def test_a_document_the_chat_wrote_outside_its_folders_opens_and_saves(
    client, session_id, outside
):
    plan = outside / "colors.txt"
    _wrote(client, session_id, plan, "red\n")

    items = client.get(_url(session_id)).json()["items"]
    assert [i["name"] for i in items] == ["colors.txt"]
    read = _read(client, session_id, plan)
    assert read.status_code == 200, read.text
    assert read.json()["content"] == "red\n"
    saved = _save(client, session_id, plan, "red\nblue\n", read.json()["version"])
    assert saved.status_code == 200, saved.text
    assert plan.read_text(encoding="utf-8") == "red\nblue\n"


def _running_turn_wrote(monkeypatch, *paths):
    """A running turn whose write tools have finished writing *paths*."""
    monkeypatch.setattr(
        "gaia.ui._chat_helpers.active_turn_written_files",
        lambda _sid: [str(p) for p in paths],
    )


def test_a_document_a_running_turn_wrote_outside_its_folders_opens(
    client, session_id, outside, monkeypatch
):
    notes = outside / "notes.txt"
    rec = fs.TurnRecorder(session_id, "t-running", fs.snapshots_root())
    rec.capture(notes, "write_file")
    notes.write_text("one\n", encoding="utf-8")
    _running_turn_wrote(monkeypatch, notes)

    (item,) = client.get(_url(session_id)).json()["items"]

    assert item["name"] == "notes.txt"
    assert _read(client, session_id, notes).json()["content"] == "one\n"


@pytest.mark.parametrize("where", ["outside", "home"])
def test_a_file_only_snapshotted_is_never_served(
    client, session_id, outside, home, where
):
    folder = outside if where == "outside" else home
    secret = folder / "secret.md"
    secret.write_text("private notes", encoding="utf-8")
    rec = fs.TurnRecorder(session_id, "t-script", fs.snapshots_root())
    rec.capture(secret, "execute_python_file")

    def refused():
        assert client.get(_url(session_id)).json()["items"] == []
        resp = _read(client, session_id, secret)
        assert resp.status_code == 404
        assert resp.json()["detail"]["status"] == "not_in_chat"
        assert _save(client, session_id, secret, "x", "0" * 64).status_code == 404
        events = client.get(_url(session_id, "/events"), params={"path": str(secret)})
        assert events.status_code == 404

    refused()  # while the turn runs
    rec.finish()
    refused()  # and once it ended without changing the file
    assert secret.read_text(encoding="utf-8") == "private notes"


def test_a_file_only_snapshotted_that_changes_counts_once_the_turn_ends(
    client, session_id, outside
):
    out = outside / "report.md"
    out.write_text("old\n", encoding="utf-8")
    rec = fs.TurnRecorder(session_id, "t-script", fs.snapshots_root())
    rec.capture(out, "execute_python_file")
    out.write_text("new\n", encoding="utf-8")

    assert _read(client, session_id, out).status_code == 404
    rec.finish()
    assert _read(client, session_id, out).json()["content"] == "new\n"


def test_a_revoked_grant_keeps_what_the_chat_wrote_and_nothing_else(
    client, session_id, outside
):
    db = client.app.state.db
    session_environment.grant_folder(db, session_id, str(outside))
    plan = outside / "plan.md"
    _wrote(client, session_id, plan)
    secret = outside / "secret.md"
    secret.write_text("private notes", encoding="utf-8")
    rec = fs.TurnRecorder(session_id, "t-script", fs.snapshots_root())
    rec.capture(secret, "execute_python_file")
    rec.finish()

    db.set_session_environment(session_id, folders=[], withheld=[], internet_off=False)

    assert [i["name"] for i in client.get(_url(session_id)).json()["items"]] == [
        "plan.md"
    ]
    assert _read(client, session_id, plan).status_code == 200
    assert _read(client, session_id, secret).status_code == 404


def test_another_spelling_of_a_recorded_path_opens_only_that_file(
    client, session_id, outside
):
    folder = outside / "Long Folder Name"
    folder.mkdir()
    plan = folder / "Plan.md"
    _wrote(client, session_id, plan, "mine\n")
    other = folder / "PLAN.MD"
    cased = _read(client, session_id, other)

    if os.name == "nt":
        # The same file on a case-insensitive disk: what the chat wrote, nothing else.
        assert cased.status_code == 200
        assert cased.json()["name"] == "Plan.md"
        assert cased.json()["content"] == "mine\n"
        import ctypes  # pylint: disable=import-outside-toplevel

        buf = ctypes.create_unicode_buffer(1024)
        ctypes.windll.kernel32.GetShortPathNameW(str(plan), buf, len(buf))
        if not buf.value or buf.value.lower() == str(plan).lower():
            pytest.skip("8.3 short names are off on this volume")
        short = _read(client, session_id, buf.value)
        assert short.status_code == 404
        assert short.json()["detail"]["status"] == "not_in_chat"
    else:
        assert cased.status_code == 404


def test_outside_its_folders_only_what_the_chat_wrote_is_served(
    client, session_id, outside
):
    _wrote(client, session_id, outside / "colors.txt")
    secret = outside / "secret.md"
    secret.write_text("private notes", encoding="utf-8")
    traversal = outside / "colors.txt" / ".." / "secret.md"

    for path in (secret, traversal):
        resp = _read(client, session_id, path)
        assert resp.status_code == 404
        assert resp.json()["detail"]["status"] == "not_in_chat"
        assert _save(client, session_id, path, "x", "0" * 64).status_code == 404
    events = client.get(_url(session_id, "/events"), params={"path": str(secret)})
    assert events.status_code == 404
    assert secret.read_text(encoding="utf-8") == "private notes"


def test_another_chat_cannot_open_a_document_written_outside_its_folders(
    client, session_id, outside
):
    plan = outside / "colors.txt"
    _wrote(client, session_id, plan)
    other_chat = client.post("/api/sessions", json={}).json()["id"]

    assert client.get(_url(other_chat)).json()["items"] == []
    assert _read(client, other_chat, plan).status_code == 404


def test_a_folder_link_outside_its_folders_is_refused_and_not_offered(
    client, session_id, outside, tmp_path
):
    private = tmp_path / "private"
    private.mkdir()
    (private / "plan.md").write_text("private notes", encoding="utf-8")
    link = outside / "linked"
    _link_folder(link, private)
    through = link / "plan.md"
    db = client.app.state.db
    db.add_message(
        session_id,
        "assistant",
        "done",
        turn_summary={
            "files": [{"path": str(through), "name": "plan.md", "openable": True}],
            "outputs": [],
        },
    )

    resp = _read(client, session_id, through)

    assert resp.status_code == 403
    assert resp.json()["detail"]["status"] == "outside"
    assert client.get(_url(session_id)).json()["items"] == []


def test_a_script_is_never_a_document(client, session_id, home):
    script = home / "build.py"
    _wrote(client, session_id, script, "print(1)\n")

    assert _read(client, session_id, script).status_code == 404
    assert _save(client, session_id, script, "import os", "0" * 64).status_code == 404
    assert script.read_text(encoding="utf-8") == "print(1)\n"


def test_a_document_in_a_credentials_folder_is_refused(
    client, session_id, home, monkeypatch
):
    vault = home / "vault"
    vault.mkdir()
    monkeypatch.setattr(
        artifacts,
        "protected_directory_of",
        lambda path: str(vault) if str(vault) in path else None,
    )
    notes = vault / "notes.md"
    _wrote(client, session_id, notes, "token=abc\n")

    resp = _read(client, session_id, notes)

    assert resp.status_code == 403
    assert resp.json()["detail"]["status"] == "protected"
    assert _save(client, session_id, notes, "x", "0" * 64).status_code == 403


def test_a_symlink_is_refused(client, session_id, home, tmp_path):
    target = tmp_path / "elsewhere.md"
    target.write_text("outside", encoding="utf-8")
    link = home / "link.md"
    try:
        link.symlink_to(target)
    except OSError as e:  # Windows needs Developer Mode or admin rights (WinError 1314)
        pytest.skip(f"cannot create symlinks here: {e}")
    _wrote(client, session_id, home / "plan.md")
    db = client.app.state.db
    db.add_message(
        session_id,
        "assistant",
        "done",
        turn_summary={
            "files": [{"path": str(link), "name": "link.md", "openable": True}],
            "outputs": [],
        },
    )

    resp = _read(client, session_id, link)

    assert resp.status_code == 400
    assert resp.json()["detail"]["status"] == "symlink"


def test_a_document_over_the_size_limit_says_to_open_it_elsewhere(
    client, session_id, home, monkeypatch
):
    monkeypatch.setattr(artifacts, "MAX_BYTES", 20)
    big = home / "big.md"
    _wrote(client, session_id, big, "x" * 50)

    resp = _read(client, session_id, big)

    assert resp.status_code == 413
    assert resp.json()["detail"]["status"] == "too_large"


def test_a_save_replaces_the_file_and_returns_the_new_version(client, session_id, home):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    os.chmod(plan, 0o640)
    base = _read(client, session_id, plan).json()["version"]

    resp = _save(client, session_id, plan, "# Plan\n\nEdited by hand.\n", base)

    assert resp.status_code == 200, resp.text
    assert plan.read_text(encoding="utf-8") == "# Plan\n\nEdited by hand.\n"
    assert resp.json()["version"] == artifacts.version_of(plan.read_bytes())
    if os.name != "nt":  # Windows has no group and other permission bits
        assert (plan.stat().st_mode & 0o777) == 0o640
    assert [p.name for p in home.iterdir()] == ["plan.md"]


def test_a_save_keeps_the_files_line_endings_and_byte_order_mark(
    client, session_id, home
):
    plan = home / "plan.md"
    _wrote(client, session_id, plan, raw=b"\xef\xbb\xbf# Plan\r\n\r\nOne.\r\n")
    body = _read(client, session_id, plan).json()
    assert body["content"] == "# Plan\n\nOne.\n"

    resp = _save(client, session_id, plan, "# Plan\n\nTwo.\n", body["version"])

    assert resp.status_code == 200, resp.text
    assert plan.read_bytes() == b"\xef\xbb\xbf# Plan\r\n\r\nTwo.\r\n"


def test_a_save_from_a_stale_version_is_a_conflict_and_changes_nothing(
    client, session_id, home
):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    base = _read(client, session_id, plan).json()["version"]
    plan.write_text("# Plan\n\nGAIA rewrote this.\n", encoding="utf-8")

    resp = _save(client, session_id, plan, "# Plan\n\nMine.\n", base)

    assert resp.status_code == 409
    body = resp.json()["detail"]
    assert body["status"] == "conflict"
    assert body["version"] == artifacts.version_of(plan.read_bytes())
    assert plan.read_text(encoding="utf-8") == "# Plan\n\nGAIA rewrote this.\n"


def _during_a_turn(client, session_id, call):
    """Run *call* while the chat's turn lock is held, as it is during a reply."""
    lock = client.app.state.session_locks.setdefault(session_id, asyncio.Lock())

    async def held():
        async with lock:
            return await asyncio.to_thread(call)

    return asyncio.run(held())


def test_the_user_can_save_while_gaia_is_working(client, session_id, home):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    base = _read(client, session_id, plan).json()["version"]

    resp = _during_a_turn(
        client, session_id, lambda: _save(client, session_id, plan, "# Mine\n", base)
    )

    assert resp.status_code == 200, resp.text
    assert plan.read_text(encoding="utf-8") == "# Mine\n"


def test_a_turn_that_starts_mid_save_still_records_the_edit(
    client, session_id, home, monkeypatch
):
    """A turn beginning while the save worker runs must still mark the edit."""
    import httpx

    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    base = _read(client, session_id, plan).json()["version"]

    real_write = artifacts.write_artifact
    real_note = artifacts.note_user_edit
    entered_write = threading.Event()
    release_write = threading.Event()
    recorded = []

    def slow_write(*args, **kwargs):
        entered_write.set()
        assert release_write.wait(5)
        return real_write(*args, **kwargs)

    def note(session, path):
        recorded.append((session, path))
        return real_note(session, path)

    monkeypatch.setattr(artifacts, "write_artifact", slow_write)
    monkeypatch.setattr(artifacts, "note_user_edit", note)

    async def race():
        transport = httpx.ASGITransport(app=client.app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1",
            headers={
                "x-gaia-ui": "1",
                "authorization": f"Bearer {client.app.state.ui_api_token}",
            },
        ) as api:
            save = asyncio.create_task(
                api.put(
                    _url(session_id, "/content"),
                    json={
                        "path": str(plan),
                        "content": "# Mine\n",
                        "base_version": base,
                    },
                )
            )
            assert await asyncio.to_thread(entered_write.wait, 5)
            # The chat turn starts only after the save worker is already busy.
            lock = client.app.state.session_locks.setdefault(session_id, asyncio.Lock())
            await lock.acquire()
            try:
                assert not save.done()
                release_write.set()
                saved = await save
            finally:
                lock.release()
            return saved

    saved = asyncio.run(race())

    assert saved.status_code == 200, saved.text
    assert recorded == [(session_id, str(plan))]
    assert plan.read_text(encoding="utf-8") == "# Mine\n"


def test_undo_asks_before_discarding_what_the_user_typed_during_the_turn(
    client, session_id, home, monkeypatch
):
    plan = home / "plan.md"
    plan.write_text("# Plan\n", encoding="utf-8")
    rec = fs.TurnRecorder(session_id, "t-shared", fs.snapshots_root())
    rec.capture(plan, "edit_file")
    plan.write_text("# Plan\n\nGAIA's part.\n", encoding="utf-8")
    _running_turn_wrote(monkeypatch, plan)
    base = _read(client, session_id, plan).json()["version"]
    saved = _during_a_turn(
        client,
        session_id,
        lambda: _save(
            client, session_id, plan, "# Plan\n\nGAIA's part.\n\nMine.\n", base
        ),
    )
    assert saved.status_code == 200, saved.text
    rec.finish()
    undo_url = f"/api/sessions/{session_id}/changes/t-shared/undo"

    refused = client.post(undo_url, json={})

    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["status"] == "conflict"
    assert "You edited 1 file(s) while GAIA was working" in detail["message"]
    assert detail["conflicts"] == [
        {"path": str(plan), "reason": "you edited it while GAIA was working"}
    ]
    assert "Mine." in plan.read_text(encoding="utf-8")
    assert (
        client.post(f"/api/sessions/{session_id}/changes/undo", json={}).status_code
        == 409
    )

    forced = client.post(undo_url, json={"force": True})
    assert forced.status_code == 200, forced.text
    assert plan.read_text(encoding="utf-8") == "# Plan\n"


def test_an_edit_outside_a_turn_is_not_held_against_undo(client, session_id, home):
    plan = home / "plan.md"
    plan.write_text("# Plan\n", encoding="utf-8")
    rec = fs.TurnRecorder(session_id, "t-alone", fs.snapshots_root())
    rec.capture(plan, "edit_file")
    plan.write_text("# Plan\n\nGAIA's part.\n", encoding="utf-8")
    rec.finish()
    other = home / "notes.md"
    _wrote(client, session_id, other, "# Notes\n")
    base = _read(client, session_id, other).json()["version"]
    assert (
        _save(client, session_id, other, "# Notes\n\nMine.\n", base).status_code == 200
    )

    undo = client.post(f"/api/sessions/{session_id}/changes/t-alone/undo", json={})

    assert undo.status_code == 200, undo.text
    assert plan.read_text(encoding="utf-8") == "# Plan\n"


def test_a_save_during_an_undo_is_not_overwritten(
    client, session_id, home, monkeypatch
):
    """A save between Undo's check and restore must not lose the user's text."""
    import httpx

    plan = home / "plan.md"
    # Keep both writes LF so Windows text mode cannot make Undo refuse early.
    plan.write_text("# Before\n", encoding="utf-8", newline="")
    rec = fs.TurnRecorder(session_id, "t-race", fs.snapshots_root())
    rec.capture(plan, "edit_file")
    plan.write_text("# After\n", encoding="utf-8", newline="")
    rec.finish()
    _wrote(client, session_id, plan, text="# After\n")
    base = _read(client, session_id, plan).json()["version"]

    real_apply = fs._apply
    entered = threading.Event()
    release = threading.Event()
    save_attempted = threading.Event()

    class SignallingLock(asyncio.Lock):
        async def acquire(self):
            if self.locked():
                save_attempted.set()
            return await super().acquire()

    client.app.state.document_locks[session_id] = SignallingLock()

    def slow_apply(*args, **kwargs):
        # Undo has already checked that the file matches its snapshot. Pause
        # before it writes, which is the window where a pane save was lost.
        entered.set()
        release.wait(5)
        return real_apply(*args, **kwargs)

    monkeypatch.setattr(fs, "_apply", slow_apply)

    async def race():
        transport = httpx.ASGITransport(app=client.app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1",
            headers={
                "x-gaia-ui": "1",
                "authorization": f"Bearer {client.app.state.ui_api_token}",
            },
        ) as api:
            undo = asyncio.create_task(
                api.post(f"/api/sessions/{session_id}/changes/t-race/undo", json={})
            )
            if not await asyncio.to_thread(entered.wait, 5):
                try:
                    undone = await asyncio.wait_for(undo, 1)
                    detail = f"undo {undone.status_code}: {undone.text}"
                except Exception as e:
                    detail = f"undo exception {e!r}"
                raise AssertionError(f"restore never started; {detail}")
            save = asyncio.create_task(
                api.put(
                    _url(session_id, "/content"),
                    json={
                        "path": str(plan),
                        "content": "# Mine\n",
                        "base_version": base,
                    },
                )
            )
            if not await asyncio.to_thread(save_attempted.wait, 5):
                try:
                    saved = await asyncio.wait_for(save, 1)
                    detail = f"save {saved.status_code}: {saved.text}"
                except Exception as e:
                    detail = f"save exception {e!r}"
                raise AssertionError(f"save never reached the document lock; {detail}")
            assert not save.done(), "save should be waiting for the document lock"
            release.set()
            return await asyncio.gather(save, undo)

    saved, undone = asyncio.run(race())

    assert undone.status_code == 200, undone.text
    # On the old code the save lands while restore is paused, is 200, and is
    # then silently replaced by the restore. With the document lock it waits
    # until the restore is over and is refused with the version to re-read.
    assert saved.status_code == 409, saved.text
    assert saved.json()["detail"]["status"] == "conflict"
    assert saved.json()["detail"]["version"] == artifacts.version_of(plan.read_bytes())
    assert plan.read_text(encoding="utf-8") == "# Before\n"


def test_a_file_that_vanishes_during_a_save_is_gone(
    client, session_id, home, monkeypatch
):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    base = _read(client, session_id, plan).json()["version"]
    real_write = artifacts.write_bytes_atomic

    def write_then_delete(path, data, **kwargs):
        real_write(path, data, **kwargs)
        os.unlink(path)

    monkeypatch.setattr(artifacts, "write_bytes_atomic", write_then_delete)

    resp = _save(client, session_id, plan, "# Mine\n", base)

    assert resp.status_code == 404
    assert resp.json()["detail"]["status"] == "gone"


def test_a_listing_failure_names_listing_not_undo(client, session_id, monkeypatch):
    monkeypatch.setattr(artifacts, "list_artifacts", _disk_error)

    resp = client.get(_url(session_id))

    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not list this chat's documents: disk gone"


def test_a_read_failure_names_opening_not_undo(client, session_id, home, monkeypatch):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    monkeypatch.setattr(artifacts, "read_artifact", _disk_error)

    resp = _read(client, session_id, plan)

    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not open this document: disk gone"


def test_a_save_failure_names_saving_not_undo(client, session_id, home, monkeypatch):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    base = _read(client, session_id, plan).json()["version"]
    monkeypatch.setattr(artifacts, "write_artifact", _disk_error)

    resp = _save(client, session_id, plan, "# Mine\n", base)

    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not save this document: disk gone"


def test_recording_an_edit_for_undo_keeps_its_own_message(
    client, session_id, home, monkeypatch
):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    base = _read(client, session_id, plan).json()["version"]
    monkeypatch.setattr(artifacts, "note_user_edit", _disk_error)

    resp = _during_a_turn(
        client, session_id, lambda: _save(client, session_id, plan, "# Mine\n", base)
    )

    assert resp.status_code == 500
    assert resp.json()["detail"] == "Could not record this edit for Undo: disk gone"


def test_no_save_over_mobile_access(client, session_id, home):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    base = _read(client, session_id, plan).json()["version"]

    resp = client.put(
        _url(session_id, "/content"),
        json={"path": str(plan), "content": "# Mine\n", "base_version": base},
        headers={"X-Forwarded-For": "203.0.113.9"},
    )

    assert resp.status_code == 403
    assert plan.read_text(encoding="utf-8").startswith("# Plan")


def test_a_legacy_encoded_document_is_shown_but_not_saved(client, session_id, home):
    note = home / "note.txt"
    _wrote(client, session_id, note, raw="café déjà vu, señor\n".encode("cp1252"))

    body = _read(client, session_id, note).json()
    assert body["content"] == "café déjà vu, señor\n"
    assert body["read_only_reason"] == "encoding"

    resp = _save(client, session_id, note, "plain\n", body["version"])
    assert resp.status_code == 422
    assert resp.json()["detail"]["status"] == "read_only_encoding"
    assert note.read_bytes() == "café déjà vu, señor\n".encode("cp1252")


def test_a_hard_linked_document_is_shown_but_not_saved(client, session_id, home):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    os.link(plan, home / "second-name.md")

    body = _read(client, session_id, plan).json()
    assert body["read_only_reason"] == "hard_link"
    assert _save(client, session_id, plan, "x", body["version"]).status_code == 422


def test_a_document_being_written_by_a_running_turn_is_listed(
    client, session_id, home, monkeypatch
):
    target = home / "draft.md"
    rec = fs.TurnRecorder(session_id, "t-running", fs.snapshots_root())
    rec.capture(target, "write_file")
    target.write_text("# Draft\n", encoding="utf-8")
    _running_turn_wrote(monkeypatch, target)

    (item,) = client.get(_url(session_id)).json()["items"]

    assert item["name"] == "draft.md"
    assert item["message_id"] is None
    assert _read(client, session_id, target).json()["content"] == "# Draft\n"


def test_a_deleted_document_is_gone(client, session_id, home):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    plan.unlink()

    assert client.get(_url(session_id)).json()["items"] == []
    assert _read(client, session_id, plan).status_code == 404


def test_the_watcher_reports_each_change_and_the_deletion(
    client, session_id, home, monkeypatch
):
    monkeypatch.setattr(artifacts_router, "WATCH_INTERVAL_S", 0.01)
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    db = client.app.state.db

    class Request:
        steps = iter(
            [
                lambda: None,
                lambda: plan.write_text("# Plan\n\nSecond.\n", encoding="utf-8"),
                lambda: None,
                plan.unlink,
                lambda: None,
            ]
        )
        done = False

        async def is_disconnected(self):
            step = next(self.steps, None)
            if step is None:
                return True
            step()
            return False

    async def collect():
        response = await artifacts_router.watch_artifact(
            session_id, str(plan), Request(), db
        )
        return [chunk async for chunk in response.body_iterator]

    first = artifacts.version_of(plan.read_bytes())
    frames = asyncio.run(collect())
    events = [json.loads(f[len("data: ") :]) for f in frames if f.startswith("data: ")]

    assert events[0] == {"type": "changed", "version": first, "size": 21}
    assert events[1]["type"] == "changed" and events[1]["version"] != first
    assert events[2] == {"type": "deleted"}


def test_the_watcher_refuses_a_file_the_chat_did_not_write(client, session_id, home):
    other = home / "other.md"
    other.write_text("x", encoding="utf-8")

    resp = client.get(_url(session_id, "/events"), params={"path": str(other)})

    assert resp.status_code == 404


def test_an_unknown_chat_is_a_404(client, home):
    assert client.get("/api/sessions/nope/artifacts").status_code == 404


def test_a_document_stays_open_after_its_latest_edit_is_undone(
    client, session_id, home
):
    plan = home / "plan.md"
    _wrote(client, session_id, plan, "# Plan\n\nFirst.\n")
    rec = fs.TurnRecorder(session_id, "t-edit", fs.snapshots_root())
    rec.capture(plan, "edit_file")
    plan.write_text("# Plan\n\nSecond.\n", encoding="utf-8")
    rec.finish()
    fs.restore_turn(session_id, "t-edit")

    assert [i["name"] for i in client.get(_url(session_id)).json()["items"]] == [
        "plan.md"
    ]
    assert _read(client, session_id, plan).json()["content"] == "# Plan\n\nFirst.\n"


def test_the_watcher_says_why_and_stops_when_the_file_cannot_be_read(
    client, session_id, home, monkeypatch
):
    plan = home / "plan.md"
    _wrote(client, session_id, plan)
    monkeypatch.setattr(artifacts, "MAX_BYTES", 5)

    assert artifacts.state_of(plan) == {"type": "error", "status": "too_large"}


# ── Every other file an answer made: cards and pictures ─────────────────────

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><path d="M0 0h8v8z"/></svg>'


def _image(client, session_id, path):
    return client.get(_url(session_id, "/image"), params={"path": str(path)})


def _status(resp):
    return resp.status_code, resp.json()["detail"]["status"]


def _picture_bytes(fmt="PNG", size=(4, 4)):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, fmt)
    return out.getvalue()


def _says_it_wrote(client, session_id, path):
    """An answer whose summary names *path*, which this helper does not create."""
    client.app.state.db.add_message(
        session_id,
        "assistant",
        "done",
        turn_summary={
            "files": [{"path": str(path), "name": path.name, "openable": False}],
            "outputs": [],
        },
    )


def test_the_list_names_every_other_file_beside_the_documents(client, session_id, home):
    _wrote(client, session_id, home / "plan.md")
    _wrote(client, session_id, home / "sun.svg", raw=SVG)
    _wrote(client, session_id, home / "sales.xlsx", raw=b"PK")
    (home / "other.png").write_bytes(_picture_bytes())

    listed = client.get(_url(session_id)).json()

    assert [i["name"] for i in listed["items"]] == ["plan.md"]
    assert {f["name"] for f in listed["files"]} == {"sun.svg", "sales.xlsx"}


def test_a_preview_gives_any_files_size_and_what_can_be_done_with_it(
    client, session_id, home, monkeypatch
):
    monkeypatch.setattr(artifacts, "MAX_SVG_BYTES", 200)
    made = {
        "sun.svg": SVG,
        "huge.svg": SVG + b" " * 200,
        "photo.png": _picture_bytes(),
        "sales.xlsx": b"PK\x03\x04",
        "build.py": b"print(1)\n",
        "blob": b"\x00\x01",
    }
    for name, raw in made.items():
        _wrote(client, session_id, home / name, raw=raw)

    resp = client.get(
        _url(session_id, "/previews"), params={"path": [str(home / n) for n in made]}
    )

    got = {os.path.basename(i["path"]): i for i in resp.json()["items"]}
    assert {i["status"] for i in got.values()} == {"ok"}
    assert {n: i["size"] for n, i in got.items()} == {
        n: len(raw) for n, raw in made.items()
    }
    # Only a document's text is sent: an SVG is markup, a script is code.
    assert {i["text"] for i in got.values()} == {""}
    assert [n for n, i in got.items() if i["picture"]] == ["sun.svg", "photo.png"]
    assert [n for n, i in got.items() if i["openable"]] == ["photo.png", "sales.xlsx"]


@pytest.mark.parametrize(
    "name, media_type",
    [
        ("a.png", "image/png"),
        ("a.JPG", "image/jpeg"),
        ("a.gif", "image/gif"),
        ("a.webp", "image/webp"),
        ("a.svg", "image/svg+xml"),
    ],
)
def test_a_picture_the_chat_made_is_served_as_that_picture(
    client, session_id, home, name, media_type
):
    fmt = media_type.split("/")[1].upper()
    raw = SVG if name.endswith("svg") else _picture_bytes(fmt)
    _wrote(client, session_id, home / name, raw=raw)

    resp = _image(client, session_id, home / name)

    assert resp.status_code == 200, resp.text
    assert resp.content == raw
    assert resp.headers["content-type"] == media_type


def test_a_script_in_an_svg_can_never_run_or_load_anything(client, session_id, home):
    evil = home / "evil.svg"
    _wrote(
        client,
        session_id,
        evil,
        raw=b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
        b"<script>alert(1)</script></svg>",
    )

    resp = _image(client, session_id, evil)

    # Opened on its own in a tab, the policy is what stops it.
    policy = resp.headers["content-security-policy"]
    assert policy.startswith("sandbox;") and "default-src 'none'" in policy
    assert "allow-scripts" not in policy and "script-src" not in policy
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_only_a_picture_this_chat_made_is_served(client, session_id, home, outside):
    _wrote(client, session_id, home / "sun.svg", raw=SVG)
    _wrote(client, session_id, home / "plan.md")
    secret = outside / "secret.png"
    secret.write_bytes(_picture_bytes())
    beside = home / "beside.png"
    beside.write_bytes(_picture_bytes())
    other_chat = client.post("/api/sessions", json={}).json()["id"]

    for path in (secret, beside):
        assert _status(_image(client, session_id, path)) == (404, "not_in_chat")
    climbing = home / "sun.svg" / ".." / "beside.png"
    assert _status(_image(client, session_id, climbing)) == (400, "bad_path")
    assert _status(_image(client, other_chat, home / "sun.svg")) == (404, "not_in_chat")
    assert _status(_image(client, session_id, home / "plan.md")) == (415, "not_image")
    assert _status(_image(client, session_id, "")) == (400, "bad_path")


def test_a_picture_that_became_a_link_is_refused(client, session_id, home, outside):
    secret = outside / "secret.png"
    secret.write_bytes(_picture_bytes())
    link = home / "link.png"
    try:
        link.symlink_to(secret)
    except OSError as e:
        pytest.skip(f"cannot create symlinks here: {e}")
    _says_it_wrote(client, session_id, link)

    assert _status(_image(client, session_id, link)) == (400, "symlink")


def test_a_picture_behind_a_folder_link_is_refused(
    client, session_id, outside, tmp_path
):
    private = tmp_path / "private"
    private.mkdir()
    (private / "photo.png").write_bytes(_picture_bytes())
    link = outside / "linked"
    _link_folder(link, private)
    through = link / "photo.png"
    _says_it_wrote(client, session_id, through)

    assert _status(_image(client, session_id, through)) == (403, "outside")
    assert client.get(_url(session_id)).json()["files"] == []
    preview = client.get(
        _url(session_id, "/previews"), params={"path": [str(through)]}
    ).json()["items"][0]
    assert (preview["status"], preview["size"]) == ("outside", None)


def test_a_huge_picture_is_refused_by_bytes_and_by_pixels(
    client, session_id, home, monkeypatch
):
    monkeypatch.setattr(artifacts, "MAX_IMAGE_BYTES", 2_000)
    monkeypatch.setattr(artifacts, "MAX_IMAGE_PIXELS", 100)
    heavy, wide = home / "heavy.png", home / "wide.png"
    _wrote(client, session_id, heavy, raw=_picture_bytes() + b"x" * 2_000)
    _wrote(client, session_id, wide, raw=_picture_bytes(size=(20, 20)))

    assert _status(_image(client, session_id, heavy)) == (413, "too_large")
    assert _status(_image(client, session_id, wide)) == (413, "too_large")


def test_a_file_that_only_claims_to_be_a_picture_is_not_served(
    client, session_id, home
):
    page, swapped = home / "page.png", home / "swapped.png"
    _wrote(client, session_id, page, raw=b"<html><script>alert(1)</script></html>")
    _wrote(client, session_id, swapped, raw=_picture_bytes("GIF"))

    assert _status(_image(client, session_id, page)) == (415, "not_image")
    assert _status(_image(client, session_id, swapped)) == (415, "not_image")


def test_a_deleted_picture_is_gone(client, session_id, home):
    sun = home / "sun.svg"
    _wrote(client, session_id, sun, raw=SVG)
    sun.unlink()

    assert _image(client, session_id, sun).status_code == 404
    assert _previews(client, session_id, sun)[str(sun)] == ("gone", "")


def test_an_answer_that_made_many_files_names_them_all(tmp_path):
    ledger = TurnLedger()
    for i in range(45):
        path = tmp_path / f"icon-{i}.svg"
        path.write_bytes(SVG)
        ledger.tool_started("write_file")
        ledger.tool_args({"file_path": str(path)})
        ledger.tool_result({"path": str(path)}, success=True)

    assert len(ledger.summary(location=None)["files"]) == 45
