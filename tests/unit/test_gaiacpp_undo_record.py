# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp and the Python agent write one undo record format.

``tests/fixtures/undo_record`` is one turn's record with the working folder,
times and file modes left out. ``cpp/tests/test_file_changes.cpp`` runs the same
turn through gaiacpp's recorder and compares it to the fixture; here the Python
recorder is compared to it, and the host's restore reads it. A change to either
writer, or to what the reader needs, fails one of the two.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from gaia.agents.base import file_snapshots

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "undo_record"
SESSION = "chat"
TURN = "20260102030405-0123abcd"
BEFORE = {
    "edited.txt": b"before\r\n\x00\xff",
    "gone.txt": "محذوف\n".encode(),
}
AFTER = {"edited.txt": b"after\n", "sub/made.txt": b"made\n"}


def _write(work: Path, files: dict) -> None:
    for name, data in files.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _on_disk(work: Path) -> dict:
    return {
        p.relative_to(work).as_posix(): p.read_bytes()
        for p in work.rglob("*")
        if p.is_file()
    }


def _portable(manifest: dict, work: Path) -> dict:
    """*manifest* as the fixture holds it: no times, modes or folder of this run."""

    def path(value: str) -> str:
        return "WORK/" + Path(value).relative_to(work).as_posix()

    out = json.loads(json.dumps(manifest))
    for key in ("started_at", "finished_at"):
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", out[key])
        out[key] = "TIME"
    for entry in out["files"]:
        entry["path"] = path(entry["path"])
        entry["created_dirs"] = [path(d) for d in entry["created_dirs"]]
        if entry["mode"] is not None:
            entry["mode"] = "MODE"
    return out


@pytest.fixture
def work(tmp_path):
    folder = (tmp_path / "work").resolve()
    folder.mkdir()
    return folder


@pytest.fixture
def recorded(tmp_path, work):
    """The fixture as gaiacpp would have left it for this *work* folder."""
    root = tmp_path / "snapshots"
    turn = root / SESSION / TURN
    shutil.copytree(FIXTURE, turn)
    manifest = json.loads((turn / "manifest.json").read_text("utf-8"))
    for key in ("started_at", "finished_at"):
        manifest[key] = "2026-01-02T03:04:05+00:00"
    for entry in manifest["files"]:
        entry["path"] = str(work / entry["path"].removeprefix("WORK/"))
        entry["created_dirs"] = [
            str(work / d.removeprefix("WORK/")) for d in entry["created_dirs"]
        ]
        if entry["mode"] is not None:
            entry["mode"] = 0o644
    (turn / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    return root


def test_the_python_recorder_writes_the_fixture(tmp_path, work):
    root = tmp_path / "snapshots"
    _write(work, BEFORE)
    recorder = file_snapshots.TurnRecorder(SESSION, TURN, root)
    for name in ("edited.txt", "sub/made.txt", "gone.txt"):
        recorder.capture(work / name, "file_write")
    recorder.note_untracked("shell", "make all")
    _write(work, AFTER)
    (work / "gone.txt").unlink()
    recorder.finish()

    written = json.loads((recorder.dir / "manifest.json").read_text("utf-8"))
    expected = json.loads((FIXTURE / "manifest.json").read_text("utf-8"))
    assert _portable(written, work) == expected
    assert _on_disk(recorder.dir / "blobs") == _on_disk(FIXTURE / "blobs")


def test_the_host_lists_diffs_and_restores_it(recorded, work):
    _write(work, AFTER)

    (turn,) = file_snapshots.list_turns(SESSION, recorded)
    assert {Path(f["path"]).name: f["change"] for f in turn["files"]} == {
        "edited.txt": "edited",
        "made.txt": "created",
        "gone.txt": "deleted",
    }
    assert turn["incomplete"] and turn["untracked"][0]["detail"] == "make all"
    assert len(file_snapshots.diff_turn(SESSION, TURN, recorded)) == 3

    result = file_snapshots.restore_turn(SESSION, TURN, root=recorded)
    assert _on_disk(work) == BEFORE
    assert not (work / "sub").exists()
    assert result["incomplete"] and not result["kept_folders"]


def test_a_later_change_refuses_the_whole_undo(recorded, work):
    _write(work, {**AFTER, "edited.txt": b"mine now"})
    before = _on_disk(work)
    with pytest.raises(file_snapshots.RestoreConflict, match="edited.txt"):
        file_snapshots.restore_turn(SESSION, TURN, root=recorded)
    assert _on_disk(work) == before


@pytest.fixture
def with_leftover(recorded, work):
    """The same turn, where ``sub/made.txt`` is a leftover in GAIA's own folder."""
    path = recorded / SESSION / TURN / "manifest.json"
    manifest = json.loads(path.read_text("utf-8"))
    for entry in manifest["files"]:
        if entry["path"].endswith("made.txt"):
            entry["temporary"] = True
    path.write_text(json.dumps(manifest), "utf-8")
    return recorded


def _named(files):
    return {Path(f["path"]).name for f in files}


def test_a_leftover_is_undone_but_never_listed_or_counted(with_leftover, work):
    _write(work, AFTER)
    (turn,) = file_snapshots.list_turns(SESSION, with_leftover)
    assert _named(turn["files"]) == {"edited.txt", "gone.txt"}
    diffs = file_snapshots.diff_turn(SESSION, TURN, with_leftover)
    assert _named(diffs) == {"edited.txt", "gone.txt"}
    chat = file_snapshots.session_changes(SESSION, with_leftover)
    assert _named(chat["files"]) == {"edited.txt", "gone.txt"}
    assert chat["totals"]["files"] == 2

    result = file_snapshots.restore_turn(SESSION, TURN, root=with_leftover)
    assert _on_disk(work) == BEFORE and not (work / "sub").exists()
    assert result["removed"] == []


@pytest.mark.parametrize("state", ["gone", "changed"])
@pytest.mark.parametrize("whole_chat", [False, True])
def test_a_leftover_never_blocks_undo(with_leftover, work, state, whole_chat):
    _write(work, AFTER)
    leftover = work / "sub" / "made.txt"
    if state == "gone":  # GAIA empties its folder when it closes
        leftover.unlink()
    else:
        leftover.write_text("a later turn's", encoding="utf-8")
    if whole_chat:
        result = file_snapshots.restore_session(SESSION, root=with_leftover)
    else:
        result = file_snapshots.restore_turn(SESSION, TURN, root=with_leftover)
    assert _on_disk(work).items() >= BEFORE.items()
    assert leftover.exists() is (state == "changed")
    assert result["removed"] == [] and result["kept_folders"] == []


def test_a_named_file_a_later_turn_changed_is_still_the_chats(recorded, work):
    """Named once, it stays listed, and Undo all goes back past the later turn."""
    _write(work, AFTER)
    made = work / "sub" / "made.txt"
    later = "20260102040405-0123abcd"
    recorder = file_snapshots.TurnRecorder(SESSION, later, recorded)
    recorder.capture(made, "file_write")
    made.write_text("second version", encoding="utf-8")
    recorder.finish()
    path = recorder.dir / "manifest.json"
    manifest = json.loads(path.read_text("utf-8"))
    manifest["files"][0]["temporary"] = True
    path.write_text(json.dumps(manifest), "utf-8")

    assert file_snapshots.list_turns(SESSION, recorded)[1]["files"] == []
    chat = file_snapshots.session_changes(SESSION, recorded)
    assert "made.txt" in _named(chat["files"])
    result = file_snapshots.restore_session(SESSION, root=recorded)
    assert _on_disk(work) == BEFORE
    assert _named({"path": p} for p in result["removed"]) == {"made.txt"}
