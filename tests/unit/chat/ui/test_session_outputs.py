# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Everything a chat produced, for the session panel's Outputs (#5277).

Each artifact appears once with the turn that made it, survives a reload
(it is read back from the database and snapshots), and shows as undone once
Undo restores its turn.
"""

import json
import os

import pytest
from fastapi.testclient import TestClient

from gaia.agents.base import file_snapshots as fs
from gaia.ui._chat_helpers import _resolve_rag_paths, _turn_summary
from gaia.ui.server import create_app
from gaia.ui.sidecar.relay import _dispatch_one
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.turn_summary import TurnLedger


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    return gaia_home


@pytest.fixture
def client(home):
    return TestClient(create_app(db_path=":memory:"))


@pytest.fixture
def session_id(client):
    return client.post("/api/sessions", json={}).json()["id"]


def _ledger(*calls):
    ledger = TurnLedger()
    for tool, args, data, success in calls:
        ledger.tool_started(tool)
        ledger.tool_args(args)
        ledger.tool_result(data, success)
    return ledger


class TestLedgerOutputs:
    def test_records_images_documents_memories_and_schedules(self, tmp_path):
        img = tmp_path / "cat.png"
        img.write_bytes(b"png")
        ledger = _ledger(
            (
                "generate_image",
                {"prompt": "a cat"},
                {"status": "success", "image_path": str(img)},
                True,
            ),
            (
                "index_document",
                {"file_path": str(tmp_path / "r.pdf")},
                {"status": "success"},
                True,
            ),
            (
                "remember",
                {"fact": "Prefers metric units", "category": "preference"},
                {"status": "stored", "knowledge_id": "k1"},
                True,
            ),
            (
                "run_shell_command",
                {
                    "command": 'gaia schedule add --name "Morning brief" --cron "0 8 * * *" --prompt hi'
                },
                "ok",
                True,
            ),
        )
        outs = ledger.summary(location=None)["outputs"]
        assert [(o["kind"], o["name"]) for o in outs] == [
            ("image", "cat.png"),
            ("document", "r.pdf"),
            ("memory", "Prefers metric units"),
            ("schedule", "Morning brief"),
        ]
        assert outs[2]["ref"] == "k1"

    def test_failed_and_skipped_calls_produce_nothing(self, tmp_path):
        ledger = _ledger(
            ("generate_image", {"prompt": "x"}, {"status": "error"}, False),
            ("remember", {"fact": "a secret key"}, {"status": "skipped"}, True),
            (
                "index_document",
                {"file_path": "x.pdf"},
                {"status": "error", "error": "no"},
                True,
            ),
        )
        assert ledger.summary(location=None)["outputs"] == []


def _answer(db, session_id, summary, text="ok"):
    db.add_message(session_id, "user", "do it")
    return db.add_message(session_id, "assistant", text, turn_summary=summary)


def _summary(files=(), outputs=()):
    return {
        "pages": [],
        "documents": [],
        "files": [
            {"path": str(p), "name": p.name, "openable": True, "mtime": 0}
            for p in files
        ],
        "sites": [],
        "outputs": list(outputs),
        "live_data": {"attempted": 0, "failed": 0},
        "cost": {"kind": "local"},
    }


def test_every_artifact_appears_once_newest_first(client, session_id, tmp_path):
    db = client.app.state.db
    report = tmp_path / "report.md"
    report.write_text("v1", encoding="utf-8")
    first = _answer(db, session_id, _summary(files=[report]))
    script = tmp_path / "build.py"
    script.write_text("print(1)", encoding="utf-8")
    page = tmp_path / "page.html"
    page.write_text("<p>", encoding="utf-8")
    second = _answer(
        db,
        session_id,
        _summary(
            files=[report, script, page],
            outputs=[{"kind": "memory", "name": "Likes tea", "ref": "k9"}],
        ),
    )

    items = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    names = [i["name"] for i in items]
    assert names.count("report.md") == 1, "a file edited twice is listed once"
    by = {i["name"]: i for i in items}
    assert by["report.md"]["message_id"] == second
    assert by["Likes tea"]["kind"] == "memory"
    # Open runs nothing: scripts and web pages only show in their folder.
    assert by["report.md"]["openable"] is True
    assert by["build.py"]["openable"] is False and by["build.py"]["revealable"] is True
    assert (
        by["page.html"]["openable"] is False and by["page.html"]["revealable"] is True
    )
    assert first < second


def _mark_temporary(rec, draft):
    """The native recorder marks leftovers before the UI links the answer."""
    manifest = rec.dir / "manifest.json"
    record = json.loads(manifest.read_text("utf-8"))
    for entry in record["files"]:
        if entry["path"] == str(draft.resolve()):
            entry["temporary"] = True
    manifest.write_text(json.dumps(record), "utf-8")


def test_a_chart_a_command_made_is_listed_unless_it_was_a_leftover(
    client, session_id, tmp_path
):
    """A chart only in GAIA's own folder has no other way to be opened."""
    db = client.app.state.db
    chart, draft = tmp_path / "chart.png", tmp_path / "draft.png"
    with fs.recording_turn(session_id) as rec:
        for file in (chart, draft):
            fs.before_change(file, "bash_execute")
            file.write_bytes(b"png")
    _mark_temporary(rec, draft)
    rec.link_message(_answer(db, session_id, _summary()))

    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert (item["name"], item["openable"]) == ("chart.png", True)


def test_a_chart_a_command_saved_by_name_alone_is_listed_and_undo_leaves_it(
    client, session_id, tmp_path
):
    """The command may have moved the person's only copy there, so Undo must not delete it."""
    chart = tmp_path / "sales_chart.png"
    chart.write_bytes(b"png")
    with fs.recording_turn(session_id) as rec:
        fs.note_untracked("shell", "python chart.py", [str(chart)])
    rec.link_message(_answer(client.app.state.db, session_id, _summary()))
    url = f"/api/sessions/{session_id}"

    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["name"], item["openable"], item["state"]) == (
        "sales_chart.png",
        True,
        "present",
    )
    assert item["observed_only"] is True
    # What the "Undo doesn't cover" line under the answer reads.
    (turn,) = client.get(f"{url}/changes").json()["turns"]
    assert (turn["files"], turn["incomplete"]) == ([], True)
    assert [u["kind"] for u in turn["untracked"]] == ["shell"]
    client.post(f"{url}/changes/{rec.turn_id}/undo", json={})
    assert chart.exists()
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert item["state"] == "present"
    assert item["observed_only"] is True


def test_a_file_seen_during_a_command_does_not_become_a_chat_document(
    client, session_id, tmp_path, monkeypatch
):
    monkeypatch.setattr("gaia.ui.artifacts.document_roots", lambda: [tmp_path])
    report = tmp_path / "report.md"
    other = tmp_path / "another-app.md"
    with fs.recording_turn(session_id) as rec:
        fs.before_change(report, "file_write")
        report.write_text("GAIA wrote this", encoding="utf-8")
        other.write_text("Saved in another app", encoding="utf-8")
        fs.note_untracked("shell", "python chart.py", [str(other), str(report)])
    rec.link_message(_answer(client.app.state.db, session_id, _summary()))
    url = f"/api/sessions/{session_id}"
    items = client.get(f"{url}/outputs").json()["items"]
    assert {item["name"]: item.get("observed_only", False) for item in items} == {
        report.name: False,
        other.name: True,
    }
    (doc,) = client.get(f"{url}/artifacts").json()["items"]
    assert doc["name"] == report.name
    assert client.post(f"{url}/changes/{rec.turn_id}/undo", json={}).status_code == 200
    assert other.read_text(encoding="utf-8") == "Saved in another app"


def test_recorded_tool_output_takes_precedence_over_a_folder_observation(
    client, session_id, tmp_path
):
    chart = tmp_path / "chart.png"
    chart.write_bytes(b"png")
    with fs.recording_turn(session_id) as rec:
        fs.note_untracked("shell", "python plot.py", [str(chart)])
    rec.link_message(_answer(client.app.state.db, session_id, _summary(files=[chart])))
    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert not item.get("observed_only")


@pytest.mark.parametrize("edited", [False, True])
def test_native_file_write_leftovers_stay_out_of_outputs_and_documents(
    client, session_id, tmp_path, edited, monkeypatch
):
    monkeypatch.setattr("gaia.ui.artifacts.document_roots", lambda: [tmp_path])
    db = client.app.state.db
    url = f"/api/sessions/{session_id}"
    report, draft = tmp_path / "report.md", tmp_path / "draft.md"
    handler = SSEOutputHandler()
    with fs.recording_turn(session_id) as rec:
        for path in (report, draft):
            args = {"path": str(path), "content": "text"}
            _dispatch_one(
                handler, {"type": "tool_call", "tool": "file_write", "args": args}
            )
            fs.before_change(path, "file_write")
            path.write_text("text", encoding="utf-8")
            _dispatch_one(
                handler,
                {
                    "type": "tool_result",
                    "tool": "file_write",
                    "data": {"success": True, "path": str(path), "bytes_written": 4},
                },
            )
    _mark_temporary(rec, draft)
    summary = _turn_summary(handler, None, "write a report", None)
    assert {item["name"] for item in summary["files"]} == {"draft.md", "report.md"}
    rec.link_message(_answer(db, session_id, summary))

    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["name"], item["change"]) == ("report.md", "created")
    (document,) = client.get(f"{url}/artifacts").json()["items"]
    assert document["name"] == report.name
    (turn,) = client.get(f"{url}/changes").json()["turns"]
    assert [f["path"] for f in turn["files"]] == [str(report.resolve())]
    assert "temporary_paths" not in turn
    if edited:
        draft.write_text("user edit", encoding="utf-8")
    assert client.post(f"{url}/changes/{rec.turn_id}/undo", json={}).status_code == 200
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["name"], item["state"]) == ("report.md", "undone")
    assert not report.exists()
    if edited:
        assert draft.read_text(encoding="utf-8") == "user edit"
    else:
        assert not draft.exists()
    previews = client.get(f"{url}/artifacts/previews", params={"path": str(draft)})
    assert previews.json()["items"][0]["status"] == "not_in_chat"


def test_a_temporary_write_does_not_hide_an_earlier_output(
    client, session_id, tmp_path
):
    db = client.app.state.db
    path = tmp_path / "chart.png"
    path.write_bytes(b"original")
    first = _answer(db, session_id, _summary(files=[path]))
    with fs.recording_turn(session_id) as rec:
        fs.before_change(path, "file_edit")
        path.write_bytes(b"edited")
    _mark_temporary(rec, path)
    rec.link_message(_answer(db, session_id, _summary(files=[path])))

    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert (item["message_id"], item["name"]) == (first, "chart.png")


def test_undone_turn_shows_its_files_as_undone(client, session_id, tmp_path):
    db = client.app.state.db
    target = tmp_path / "notes.md"
    with fs.recording_turn(session_id) as rec:
        fs.before_change(target, "write_file")
        target.write_text("new", encoding="utf-8")
    mid = _answer(db, session_id, _summary(files=[target]))
    rec.link_message(mid)

    item = client.get(f"/api/sessions/{session_id}/outputs").json()["items"][0]
    assert (item["change"], item["state"]) == ("created", "present")

    client.post(f"/api/sessions/{session_id}/changes/{rec.turn_id}/undo", json={})
    item = client.get(f"/api/sessions/{session_id}/outputs").json()["items"][0]
    assert item["state"] == "undone"
    assert item["openable"] is False and item["revealable"] is False


@pytest.mark.parametrize("action", ["write", "delete", "undo_edit"])
def test_observing_a_path_does_not_replace_its_live_edit_history(
    client, session_id, tmp_path, monkeypatch, action
):
    monkeypatch.setattr("gaia.ui.artifacts.document_roots", lambda: [tmp_path])
    db = client.app.state.db
    path = tmp_path / "notes.md"
    url = f"/api/sessions/{session_id}"
    if action == "delete":
        path.write_text("earlier", encoding="utf-8")
    if action != "undo_edit":
        with fs.recording_turn(session_id) as first:
            if action == "write":
                fs.before_change(path, "file_write")
                path.write_text("original", encoding="utf-8")
            else:
                fs.before_change(path, "delete_file")
                path.unlink()
        original = _answer(db, session_id, _summary())
        first.link_message(original)

    with fs.recording_turn(session_id) as scan:
        path.write_text("from another app", encoding="utf-8")
        fs.note_untracked("shell", "python plot.py", [str(path)])
    seen = _answer(db, session_id, _summary())
    scan.link_message(seen)

    if action == "undo_edit":
        with fs.recording_turn(session_id) as edit:
            fs.before_change(path, "edit_file")
            path.write_text("revised", encoding="utf-8")
        edited = _answer(db, session_id, _summary(files=[path]))
        edit.link_message(edited)
        (item,) = client.get(f"{url}/outputs").json()["items"]
        assert item["message_id"] == edited and not item.get("observed_only")
        assert (
            client.post(f"{url}/changes/{edit.turn_id}/undo", json={}).status_code
            == 200
        )

    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert path.read_text(encoding="utf-8") == "from another app"
    docs = client.get(f"{url}/artifacts").json()["items"]
    if action == "write":
        assert item["message_id"] == original and item["change"] == "created"
        assert not item.get("observed_only")
        assert [doc["name"] for doc in docs] == [path.name]
    else:
        assert item["message_id"] == seen and item["observed_only"]
        assert item["state"] == "present" and item["change"] is None
        assert not docs


def test_undo_keeps_the_latest_live_file_and_its_actions(client, session_id, tmp_path):
    db = client.app.state.db
    file = tmp_path / "notes.md"
    turns = []
    for text in ("first", "second"):
        with fs.recording_turn(session_id) as rec:
            fs.before_change(file, "edit_file" if file.exists() else "write_file")
            file.write_text(text, encoding="utf-8")
        mid = _answer(db, session_id, _summary(files=[file]))
        rec.link_message(mid)
        turns.append((rec.turn_id, mid))

    url = f"/api/sessions/{session_id}"
    first, second = turns
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["message_id"], item["change"]) == (second[1], "edited")
    (change,) = client.get(f"{url}/changes/total").json()["files"]
    assert change["change"] == "created"

    assert client.post(f"{url}/changes/{second[0]}/undo", json={}).status_code == 200
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["message_id"], item["state"], item["change"]) == (
        first[1],
        "present",
        "created",
    )
    assert item["openable"] and item["revealable"]
    assert file.read_text(encoding="utf-8") == "first"

    assert client.post(f"{url}/changes/{first[0]}/undo", json={}).status_code == 200
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["message_id"], item["state"]) == (second[1], "undone")
    assert not item["openable"] and not item["revealable"]


def test_a_deleted_file_is_listed_from_the_snapshots(client, session_id, tmp_path):
    db = client.app.state.db
    target = tmp_path / "old.txt"
    target.write_text("bye", encoding="utf-8")
    with fs.recording_turn(session_id) as rec:
        fs.before_change(target, "delete_file")
        target.unlink()
    mid = _answer(db, session_id, _summary())
    rec.link_message(mid)
    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert (item["name"], item["change"], item["message_id"]) == (
        "old.txt",
        "deleted",
        mid,
    )
    assert item["state"] == "present"


def test_a_file_deleted_outside_gaia_is_gone(client, session_id, tmp_path):
    db = client.app.state.db
    target = tmp_path / "gone.md"
    target.write_text("x", encoding="utf-8")
    _answer(db, session_id, _summary(files=[target]))
    target.unlink()
    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert item["state"] == "gone" and item["openable"] is False


def test_documents_attached_to_the_chat_are_not_outputs(client, session_id, tmp_path):
    db = client.app.state.db
    doc = tmp_path / "manual.pdf"
    doc.write_bytes(b"%PDF")
    record = db.add_document("manual.pdf", str(doc), "hash1", 4, 1)
    assert db.attach_document(session_id, record["id"])
    assert db.get_session_documents(session_id)
    assert client.get(f"/api/sessions/{session_id}/outputs").json()["items"] == []


@pytest.mark.parametrize("native", [True, False])
def test_reindexing_an_input_is_not_an_output(client, session_id, tmp_path, native):
    db = client.app.state.db
    attached = tmp_path / "manual.pdf"
    other = tmp_path / "other" / "manual.pdf"
    other.parent.mkdir()
    attached.write_bytes(b"input")
    other.write_bytes(b"other")
    doc = db.add_document(attached.name, str(attached), "hash1", 5, 1)
    assert db.attach_document(session_id, doc["id"])
    paths, _ = _resolve_rag_paths(db, db.get_session(session_id)["document_ids"])
    handler = SSEOutputHandler()
    for path in (attached, other, other):
        args = {"path" if native else "file_path": path.name}
        _dispatch_one(
            handler, {"type": "tool_call", "tool": "index_document", "args": args}
        )
        indexed = (
            {"indexed": [{"file": str(path), "chunks": 3}]}
            if native
            else {"file_path": str(path), "num_chunks": 3}
        )
        _dispatch_one(
            handler,
            {
                "type": "tool_result",
                "tool": "index_document",
                "data": {"status": "success", **indexed},
            },
        )

    summary = _turn_summary(
        handler, None, "index these", None, attached_documents=paths
    )
    assert handler.turn_ledger.indexed_documents() == [
        (str(attached), 3),
        (str(other), 3),
    ]
    assert summary["outputs"] == [
        {"kind": "document", "path": str(other), "name": other.name}
    ]
    mid = _answer(db, session_id, summary)
    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert (item["path"], item["message_id"]) == (str(other), mid)


@pytest.mark.parametrize(
    "names, expected",
    [
        (["attached.pdf", "new.pdf"], ["new.pdf"]),
        (["new.pdf", "another.pdf"], ["new.pdf", "another.pdf"]),
    ],
)
def test_native_folder_index_lists_every_new_document(tmp_path, names, expected):
    ledger = _ledger(
        (
            "index_document",
            {"file_path": str(tmp_path)},
            {
                "status": "success",
                "indexed": [
                    {"file": str(tmp_path / name), "chunks": 2} for name in names
                ],
            },
            True,
        )
    )
    summary = ledger.summary(
        location=None, attached_documents=[str(tmp_path / "attached.pdf")]
    )
    assert [item["path"] for item in summary["outputs"]] == [
        str(tmp_path / name) for name in expected
    ]


def test_a_large_folder_does_not_hide_later_outputs(tmp_path):
    files = [{"file": str(tmp_path / f"{n}.md"), "chunks": 1} for n in range(40)]
    ledger = _ledger(
        (
            "index_document",
            {"path": "."},
            {"status": "success", "indexed": files},
            True,
        ),
        (
            "remember",
            {"fact": "Uses metric units"},
            {"status": "stored", "knowledge_id": "k1"},
            True,
        ),
        (
            "generate_image",
            {"prompt": "a tree"},
            {"status": "success", "image_path": str(tmp_path / "tree.png")},
            True,
        ),
    )
    outputs = ledger.summary(location=None)["outputs"]
    assert [item["kind"] for item in outputs] == ["document"] * 30 + ["memory", "image"]
    assert outputs[-1]["name"] == "tree.png"


@pytest.mark.parametrize("twice", [False, True])
def test_linked_folder_matches_the_real_undo_record(
    client, session_id, tmp_path, monkeypatch, twice
):
    db = client.app.state.db
    file = tmp_path / "notes.md"
    alias = tmp_path / "linked" / file.name
    with fs.recording_turn(session_id) as rec:
        fs.before_change(file, "write_file")
        file.write_text("new", encoding="utf-8")
    mid = _answer(db, session_id, _summary(files=[alias, file] if twice else [alias]))
    rec.link_message(mid)

    # Exercise the same path mapping on Windows without symlink privileges.
    resolve = os.path.realpath

    def linked(path, *args, **kwargs):
        return resolve(file if str(path) == str(alias) else path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", linked)
    url = f"/api/sessions/{session_id}"
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["path"], item["change"], item["state"]) == (
        str(file),
        "created",
        "present",
    )
    assert item["aliases"] == [str(alias)]
    (turn,) = client.get(f"{url}/changes").json()["turns"]
    assert turn["message_id"] == mid
    assert turn["aliases"] == {str(alias): str(file)}
    assert client.post(f"{url}/changes/{rec.turn_id}/undo", json={}).status_code == 200
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["message_id"], item["state"]) == (mid, "undone")


def test_command_observation_matches_only_its_own_answer(
    client, session_id, tmp_path, monkeypatch
):
    db = client.app.state.db
    file = tmp_path / "May.csv"
    file.write_text("Shifts,318", encoding="utf-8")
    alias = tmp_path / "linked" / file.name
    owners = []
    for files in ([alias], [file], []):
        with fs.recording_turn(session_id) as rec:
            fs.note_untracked("shell", "python report.py", [str(file)])
        mid = _answer(db, session_id, _summary(files=files))
        rec.link_message(mid)
        owners.append(mid)

    resolve = os.path.realpath

    def linked(path, *args, **kwargs):
        return resolve(file if str(path) == str(alias) else path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", linked)
    url = f"/api/sessions/{session_id}"
    turns = client.get(f"{url}/changes").json()["turns"]
    names = {t["message_id"]: t.get("aliases", {}) for t in turns}
    assert names == {owners[0]: {str(alias): str(file)}, owners[1]: {}, owners[2]: {}}
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert item["aliases"] == [str(alias)]
    assert item["message_id"] == owners[1] and not item.get("observed_only")


def test_indexing_a_written_file_keeps_its_actions(client, session_id, tmp_path):
    db = client.app.state.db
    file = tmp_path / "report.md"
    file.write_text("report", encoding="utf-8")
    made = _answer(db, session_id, _summary(files=[file]))
    indexed = {"kind": "document", "name": file.name, "path": str(file)}
    _answer(db, session_id, _summary(outputs=[indexed]))

    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert (item["kind"], item["message_id"], item["openable"]) == ("file", made, True)


def test_survives_a_reload(home, tmp_path):
    db_path = tmp_path / "chat.db"
    target = tmp_path / "keep.md"
    target.write_text("x", encoding="utf-8")
    first = TestClient(create_app(db_path=str(db_path)))
    sid = first.post("/api/sessions", json={}).json()["id"]
    _answer(first.app.state.db, sid, _summary(files=[target]))
    first.app.state.db.close()

    second = TestClient(create_app(db_path=str(db_path)))
    items = second.get(f"/api/sessions/{sid}/outputs").json()["items"]
    assert [i["name"] for i in items] == ["keep.md"]


def test_empty_chat_has_no_outputs(client, session_id):
    assert client.get(f"/api/sessions/{session_id}/outputs").json()["items"] == []


def test_a_running_turn_has_no_change_kind_yet(client, session_id, tmp_path):
    target = tmp_path / "draft.md"
    rec = fs.TurnRecorder(session_id, "t-running", fs.snapshots_root())
    rec.capture(target, "write_file")
    target.write_text("x", encoding="utf-8")
    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert item["name"] == "draft.md"
    assert item["change"] is None


@pytest.mark.parametrize("undo_all", [False, True])
@pytest.mark.parametrize("kind", ["image", "audio"])
def test_undo_marks_the_matching_media_output_once(
    client, session_id, tmp_path, kind, undo_all
):
    saved = tmp_path / ("cover.png" if kind == "image" else "intro.wav")
    cached = tmp_path / "source.wav"
    tool = "edit_image" if kind == "image" else "text_to_speech"
    paths = [saved] if kind == "image" else [cached, saved]
    with fs.recording_turn(session_id) as rec:
        for path in paths:
            fs.before_change(path, tool)
            path.write_bytes(b"placeholder")
    media = {"kind": kind, "name": saved.name, "path": str(saved)}
    if kind == "audio":
        media["copy_of"] = str(cached)
    # Some turn summaries also list the media among their file writes.
    summary = _summary(files=paths if undo_all else (), outputs=[media])
    mid = _answer(client.app.state.db, session_id, summary)
    rec.link_message(mid)
    url = f"/api/sessions/{session_id}"
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["kind"], item["path"], item["state"]) == (kind, str(saved), "present")
    action = "undo" if undo_all else f"{rec.turn_id}/undo"
    reply = client.post(f"{url}/changes/{action}", json={})
    assert reply.status_code == 200, reply.text
    assert not any(path.exists() for path in paths)
    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert (item["message_id"], item["kind"], item["state"]) == (mid, kind, "undone")
    assert not item["openable"] and not item["revealable"]


@pytest.mark.parametrize("kind", ["image", "audio"])
@pytest.mark.parametrize("undone", [False, True])
def test_observing_generated_media_keeps_one_row_and_its_undo_state(
    client, session_id, tmp_path, kind, undone
):
    saved = tmp_path / ("cover.png" if kind == "image" else "intro.wav")
    with fs.recording_turn(session_id) as rec:
        fs.before_change(saved, "edit_image" if kind == "image" else "text_to_speech")
        saved.write_bytes(b"media")
    media = {"kind": kind, "name": saved.name, "path": str(saved), "detail": "prompt"}
    db = client.app.state.db
    made = _answer(db, session_id, _summary(outputs=[media]))
    rec.link_message(made)
    url = f"/api/sessions/{session_id}"
    if undone:
        assert (
            client.post(f"{url}/changes/{rec.turn_id}/undo", json={}).status_code == 200
        )
        assert not saved.exists()
    with fs.recording_turn(session_id) as command:
        saved.write_bytes(b"separate save")
        fs.note_untracked("shell", "python plot.py", [str(saved)])
    seen = _answer(db, session_id, _summary())
    command.link_message(seen)

    (item,) = client.get(f"{url}/outputs").json()["items"]
    assert item["state"] == "present"
    if undone:
        assert item["message_id"] == seen and item["observed_only"]
        assert not item["detail"]
    else:
        assert item["message_id"] == made and not item.get("observed_only")
        assert item["detail"] == "prompt"


def test_generated_audio_is_listed_once_and_can_be_opened(client, session_id, tmp_path):
    db = client.app.state.db
    wav = tmp_path / "music_1.wav"
    with fs.recording_turn(session_id) as rec:
        # The tool snapshots its WAV like any write; it must still list once.
        fs.before_change(wav, "generate_music")
        wav.write_bytes(b"RIFF")
    mid = _answer(
        db,
        session_id,
        _summary(
            outputs=[
                {
                    "kind": "audio",
                    "name": wav.name,
                    "path": str(wav),
                    "detail": "lo-fi piano",
                }
            ]
        ),
    )
    rec.link_message(mid)

    items = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert [(i["kind"], i["name"]) for i in items] == [("audio", "music_1.wav")]
    assert items[0]["openable"] is True and items[0]["revealable"] is True
    assert items[0]["detail"] == "lo-fi piano"

    wav.unlink()
    (item,) = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert item["state"] == "gone"
    assert item["openable"] is False and item["revealable"] is False


class TestGeneratedAudioOutputs:
    def test_a_document_read_aloud_is_an_output_named_for_its_source(self, tmp_path):
        mp3 = str(tmp_path / "cache" / "dictation_notes_1.mp3")
        ledger = _ledger(
            (
                "dictate_document",
                {"file_path": str(tmp_path / "docs" / "notes.md")},
                {"status": "success", "audio_path": mp3, "file_path": mp3},
                True,
            )
        )
        (out,) = ledger.summary(location=None)["outputs"]
        assert out == {
            "kind": "audio",
            "name": "dictation_notes_1.mp3",
            "path": mp3,
            "detail": "notes.md",
        }

    def test_a_read_aloud_copy_saved_for_the_user_is_the_output(self, tmp_path):
        kept = str(tmp_path / "cache" / "dictation_notes_1.mp3")
        saved = str(tmp_path / "out" / "notes.mp3")
        ledger = _ledger(
            (
                "dictate_document",
                {"file_path": str(tmp_path / "notes.md"), "output_path": saved},
                {"status": "success", "audio_path": kept, "file_path": saved},
                True,
            )
        )
        (out,) = ledger.summary(location=None)["outputs"]
        assert out["path"] == saved and out["name"] == "notes.mp3"
        assert out["copy_of"] == kept

    def test_a_saved_copy_is_the_output_and_names_gaias_own(self, tmp_path):
        ledger = _ledger(
            (
                "generate_music",
                {"prompt": "lo-fi piano"},
                {
                    "status": "success",
                    "audio_path": str(tmp_path / "cache" / "music_1.wav"),
                    "saved_to": str(tmp_path / "game" / "theme.wav"),
                },
                True,
            )
        )
        (out,) = ledger.summary(location=None)["outputs"]
        assert out == {
            "kind": "audio",
            "name": "theme.wav",
            "path": str(tmp_path / "game" / "theme.wav"),
            "detail": "lo-fi piano",
            "copy_of": str(tmp_path / "cache" / "music_1.wav"),
        }

    def test_a_failed_generation_is_not_an_output(self, tmp_path):
        ledger = _ledger(
            ("generate_music", {"prompt": "x"}, {"status": "error"}, False),
            (
                "generate_sound_effect",
                {"prompt": "door"},
                {"status": "success", "audio_path": str(tmp_path / "sfx_1.wav")},
                True,
            ),
        )
        outputs = ledger.summary(location=None)["outputs"]
        assert [(o["kind"], o["name"], o["detail"]) for o in outputs] == [
            ("audio", "sfx_1.wav", "door")
        ]
        assert "copy_of" not in outputs[0]


def test_a_saved_audio_copy_lists_once_without_gaias_own_copy(
    client, session_id, tmp_path
):
    db = client.app.state.db
    kept = tmp_path / "cache" / "music_1.wav"
    saved = tmp_path / "game" / "theme.wav"
    with fs.recording_turn(session_id) as rec:
        for wav in (kept, saved):
            wav.parent.mkdir(parents=True, exist_ok=True)
            fs.before_change(wav, "generate_music")
            wav.write_bytes(b"RIFF")
    mid = _answer(
        db,
        session_id,
        _summary(
            outputs=[
                {
                    "kind": "audio",
                    "name": saved.name,
                    "path": str(saved),
                    "detail": "menu theme",
                    "copy_of": str(kept),
                }
            ]
        ),
    )
    rec.link_message(mid)
    with fs.recording_turn(session_id) as later:
        fs.note_untracked("shell", "python plot.py", [str(kept), str(saved)])
    later.link_message(_answer(db, session_id, _summary()))

    items = client.get(f"/api/sessions/{session_id}/outputs").json()["items"]
    assert [(i["kind"], i["name"]) for i in items] == [("audio", "theme.wav")]
    assert items[0]["path"] == str(saved)


def test_a_generated_wav_can_be_opened_from_the_outputs_rail():
    from gaia.ui.turn_summary import is_openable

    assert is_openable("C:/Users/me/music_1.WAV")
    assert not is_openable("C:/Users/me/music_1.wav.exe")


def test_a_document_read_aloud_can_be_opened_from_the_outputs_rail():
    from gaia.ui.turn_summary import is_openable

    assert is_openable("C:/Users/me/dictation_notes_1.mp3")
    assert not is_openable("C:/Users/me/dictation_notes_1.mp3.bat")
