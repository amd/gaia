# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The document pane's endpoints: only a chat's own documents, saved without
overwriting anyone, and never inside a running turn."""

import asyncio
import json
import os
import threading

import pytest
from fastapi.testclient import TestClient

from gaia.agents.base import file_snapshots as fs
from gaia.ui import artifacts, session_environment
from gaia.ui.routers import artifacts as artifacts_router
from gaia.ui.server import create_app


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

    assert _read(client, session_id, plan).json()["detail"]["status"] == "outside"

    session_environment.grant_folder(client.app.state.db, session_id, str(granted))
    read = _read(client, session_id, plan)
    assert read.status_code == 200, read.text
    saved = _save(
        client, session_id, plan, "# Plan\n\nEdited.\n", read.json()["version"]
    )
    assert saved.status_code == 200, saved.text
    assert plan.read_text(encoding="utf-8") == "# Plan\n\nEdited.\n"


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
    client, session_id, home
):
    plan = home / "plan.md"
    plan.write_text("# Plan\n", encoding="utf-8")
    rec = fs.TurnRecorder(session_id, "t-shared", fs.snapshots_root())
    rec.capture(plan, "edit_file")
    plan.write_text("# Plan\n\nGAIA's part.\n", encoding="utf-8")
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


def test_a_document_being_written_by_a_running_turn_is_listed(client, session_id, home):
    target = home / "draft.md"
    rec = fs.TurnRecorder(session_id, "t-running", fs.snapshots_root())
    rec.capture(target, "write_file")
    target.write_text("# Draft\n", encoding="utf-8")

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


# ── Web pages ────────────────────────────────────────────────────────────

PAGE = "<!doctype html><html><head><title>Plan</title></head><body><h1>Plan</h1></body></html>"


def _page(client, session_id, path):
    return client.get(_url(session_id, "/page"), params={"path": str(path)})


def test_a_web_page_is_a_document_of_its_own_kind(client, session_id, home):
    page = home / "plan.html"
    _wrote(client, session_id, page, PAGE)

    (item,) = client.get(_url(session_id)).json()["items"]
    body = _read(client, session_id, page).json()

    assert item["kind"] == "html"
    assert body["kind"] == "html"
    assert body["content"] == PAGE


def _policy(resp):
    return [d.strip() for d in resp.headers["content-security-policy"].split(";")]


def test_a_web_page_is_served_sealed_off_from_gaia(client, session_id, home):
    page = home / "plan.html"
    _wrote(client, session_id, page, PAGE)

    resp = _page(client, session_id, page)

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    policy = _policy(resp)
    assert policy[0] == "sandbox " + artifacts.PAGE_SANDBOX
    assert "allow-popups" in policy[0]
    # An opaque origin: the page never shares the app's cookies or storage,
    # and it can never move the app.
    assert "allow-same-origin" not in policy[0]
    assert "allow-top-navigation" not in policy[0]
    for must in (
        "default-src 'none'",
        "form-action 'none'",
        "base-uri 'none'",
        "frame-src 'none'",
        "object-src 'none'",
    ):
        assert must in policy
    # GAIA's backend is plain HTTP on this PC; a page never gets plain HTTP.
    assert not any(
        " http:" in d or "http://" in d
        for d in policy
        if not d.startswith("frame-ancestors")
    )
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["cache-control"] == "no-store"


def test_a_page_uses_the_web_only_while_the_chats_internet_is_on(
    client, session_id, home
):
    page = home / "plan.html"
    _wrote(client, session_id, page, PAGE)

    online = _policy(_page(client, session_id, page))
    assert "connect-src https: wss:" in online
    assert any(d.startswith("script-src") and "https:" in d for d in online)
    assert _read(client, session_id, page).json()["online"] is True

    client.put(f"/api/sessions/{session_id}/environment/internet", json={"on": False})
    offline = _policy(_page(client, session_id, page))
    assert "connect-src 'none'" in offline
    # A new window would be a way out no content policy covers.
    assert offline[0] == "sandbox " + artifacts.PAGE_SANDBOX_OFFLINE
    assert "allow-popups" not in offline[0]
    assert not any("https:" in d for d in offline)
    assert _read(client, session_id, page).json()["online"] is False


def test_the_reporter_runs_before_anything_on_the_page(client, session_id, home):
    page = home / "plan.html"
    _wrote(client, session_id, page, PAGE)

    html = _page(client, session_id, page).text

    assert html.startswith("<!doctype html><script>")
    assert html.index("gaia.storage") < html.index("<title>") or html.index(
        "window.gaia"
    ) < html.index("<title>")
    assert html.endswith(PAGE[len("<!doctype html>") :])


@pytest.mark.parametrize(
    "source, before",
    [
        ("<p>bare</p>", ""),
        ("<!DOCTYPE html>\n<p>x</p>", "<!DOCTYPE html>"),
        ("\ufeff<!doctype html><p>x</p>", "\ufeff<!doctype html>"),
        ("  \n<!doctype html><html>", "  \n<!doctype html>"),
        ("<HTML lang=en><BODY>x", ""),
        # A <head> in a comment or a script string never catches the reporter.
        ("<!-- <head> --><html><head></head>", ""),
        ('<html><body><script>var t="<head>"</script>', ""),
    ],
)
def test_the_reporter_goes_first_whatever_the_page_starts_with(source, before):
    html = artifacts._with_reporter(source, "<script>first</script>")

    assert html == before + "<script>first</script>" + source[len(before) :]


def test_only_a_web_page_is_rendered(client, session_id, home):
    notes = home / "notes.md"
    _wrote(client, session_id, notes, "# <script>alert(1)</script>")

    resp = _page(client, session_id, notes)

    assert resp.status_code == 415
    assert resp.json()["detail"]["status"] == "not_a_page"


def test_a_page_the_chat_did_not_write_is_not_rendered(client, session_id, home):
    _wrote(client, session_id, home / "plan.html", PAGE)
    other = home / "other.html"
    other.write_text("<p>private</p>", encoding="utf-8")
    other_chat = client.post("/api/sessions", json={}).json()["id"]

    assert _page(client, session_id, other).status_code == 404
    assert _page(client, other_chat, home / "plan.html").status_code == 404


def test_a_web_page_saves_like_any_document(client, session_id, home):
    page = home / "plan.html"
    _wrote(client, session_id, page, PAGE)
    base = _read(client, session_id, page).json()["version"]

    resp = _save(
        client, session_id, page, PAGE.replace("Plan</h1>", "Plan v2</h1>"), base
    )

    assert resp.status_code == 200, resp.text
    assert "Plan v2" in _page(client, session_id, page).text


def test_a_page_cannot_open_the_api_inside_its_frame(client, session_id, home):
    page = home / "plan.html"
    _wrote(client, session_id, page, PAGE)
    frame = {"Sec-Fetch-Dest": "iframe"}

    for path in (
        "/api/sessions",
        f"/api/sessions/{session_id}/messages",
        "/api/files/preview",
        f"/api/sessions/{session_id}/artifacts/content",
    ):
        resp = client.get(path, params={"path": str(page)}, headers=frame)
        assert resp.status_code == 403, path

    # The page itself still loads into its frame.
    shown = client.get(
        _url(session_id, "/page"), params={"path": str(page)}, headers=frame
    )
    assert shown.status_code == 200
    # And the app's own requests are untouched.
    assert (
        client.get("/api/sessions", headers={"Sec-Fetch-Dest": "empty"}).status_code
        == 200
    )


def test_a_page_is_denied_every_device(client, session_id, home):
    page = home / "plan.html"
    _wrote(client, session_id, page, PAGE)

    policy = _page(client, session_id, page).headers["permissions-policy"]

    for device in (
        "camera=()",
        "microphone=()",
        "geolocation=()",
        "display-capture=()",
    ):
        assert device in policy


def test_the_page_loses_webrtc_before_its_own_scripts_run():
    """No content policy governs WebRTC, which could signal out through a STUN or TURN server."""
    reporter = artifacts.PAGE_BRIDGE
    for name in ("RTCPeerConnection", "webkitRTCPeerConnection", "RTCDataChannel"):
        assert f"'{name}'" in reporter
    assert "configurable:false" in reporter
    assert reporter.index("RTCPeerConnection") < reporter.index("var post")


# ── What a page saves ─────────────────────────────────────────────────────


def _data(client, session_id, path):
    return client.get(_url(session_id, "/data"), params={"path": str(path)})


def _put(client, session_id, path, key, value):
    return client.put(
        _url(session_id, "/data"), json={"path": str(path), "key": key, "value": value}
    )


def test_a_page_saves_to_gaias_database_and_gets_it_back_when_reopened(
    client, session_id, home
):
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)

    assert (
        _put(client, session_id, page, "tasks", '[{"t":"Buy milk"}]').status_code == 200
    )
    assert (
        _put(client, session_id, page, "localStorage:theme", '"dark"').status_code
        == 200
    )

    assert _data(client, session_id, page).json()["data"] == {
        "tasks": '[{"t":"Buy milk"}]',
        "localStorage:theme": '"dark"',
    }
    # The next time the page opens, what it saved is already in it.
    assert (
        _inlined(_page(client, session_id, page).text)
        == _data(client, session_id, page).json()["data"]
    )


def _inlined(html):
    """The saved data as the page's bridge script will parse it."""
    start = html.index("JSON.parse(") + len("JSON.parse(")
    literal, _ = json.JSONDecoder().raw_decode(html[start:])
    return json.loads(literal)


def test_a_key_named_like_the_prototype_comes_back_as_a_key(client, session_id, home):
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)
    _put(client, session_id, page, "__proto__", '"kept"')

    # Parsed by JSON.parse, the key stays a key instead of setting the prototype.
    assert "JSON.parse(" in _page(client, session_id, page).text
    assert _inlined(_page(client, session_id, page).text) == {"__proto__": '"kept"'}


def test_saved_data_cannot_end_the_bridge_script_early(client, session_id, home):
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)
    _put(client, session_id, page, "note", '"</script><script>alert(1)</script>"')

    html = _page(client, session_id, page).text

    bridge = html[: html.index("</script>")]
    assert "<script>alert(1)" not in bridge
    assert html.count("</script>") == 1


def test_a_page_removes_a_key_and_clears_everything(client, session_id, home):
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)
    _put(client, session_id, page, "a", "1")
    _put(client, session_id, page, "b", "2")

    assert _put(client, session_id, page, "a", None).status_code == 200
    assert _data(client, session_id, page).json()["data"] == {"b": "2"}
    cleared = client.delete(_url(session_id, "/data"), params={"path": str(page)})
    assert cleared.json()["removed"] == 1
    assert _data(client, session_id, page).json()["data"] == {}


def test_each_page_and_chat_keeps_its_own_data(client, session_id, home):
    one, two = home / "one.html", home / "two.html"
    _wrote(client, session_id, one, PAGE)
    _wrote(client, session_id, two, PAGE)
    _put(client, session_id, one, "k", '"one"')

    assert _data(client, session_id, two).json()["data"] == {}
    other_chat = client.post("/api/sessions", json={}).json()["id"]
    assert _data(client, other_chat, one).status_code == 404
    assert _put(client, other_chat, one, "k", '"x"').status_code == 404


def test_a_page_has_a_size_limit_and_is_told_when_it_is_full(
    client, session_id, home, monkeypatch
):
    monkeypatch.setattr(artifacts, "MAX_DATA_BYTES", 100)
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)

    assert _put(client, session_id, page, "k", '"' + "x" * 50 + '"').status_code == 200
    # Replacing a key counts only its new size.
    assert _put(client, session_id, page, "k", '"' + "y" * 60 + '"').status_code == 200
    full = _put(client, session_id, page, "more", '"' + "z" * 60 + '"')
    assert full.status_code == 413
    assert full.json()["detail"]["status"] == "data_full"


def test_only_a_web_page_keeps_data(client, session_id, home):
    notes = home / "notes.md"
    _wrote(client, session_id, notes)

    assert _put(client, session_id, notes, "k", "1").status_code == 415
    assert _put(client, session_id, home / "nope.html", "k", "1").status_code == 404


def test_a_page_may_save_while_gaia_is_working(client, session_id, home):
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)

    resp = _during_a_turn(
        client, session_id, lambda: _put(client, session_id, page, "k", "1")
    )

    assert resp.status_code == 200


def test_a_deleted_chat_takes_its_pages_data_with_it(client, session_id, home):
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)
    _put(client, session_id, page, "k", "1")

    client.delete(f"/api/sessions/{session_id}")

    assert client.app.state.db.artifact_data(session_id, str(page)) == {}


def test_the_size_limit_holds_when_saves_race(client, session_id, home, monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_DATA_BYTES", 100)
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)
    db = client.app.state.db

    from concurrent.futures import ThreadPoolExecutor

    def save(i):
        try:
            artifacts.save_page_data(
                db, session_id, str(page), f"k{i}", '"' + "x" * 40 + '"'
            )
            return True
        except artifacts.ArtifactError:
            return False

    with ThreadPoolExecutor(8) as pool:
        saved = list(pool.map(save, range(8)))

    assert sum(saved) == 2
    assert db.artifact_data_size(session_id, str(page)) <= 100


def test_the_limit_travels_with_the_bridge(client, session_id, home, monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_DATA_BYTES", 1234)
    page = home / "tracker.html"
    _wrote(client, session_id, page, PAGE)

    html = _page(client, session_id, page).text

    assert "MAX=1234" in html
    assert "__GAIA_" not in html
