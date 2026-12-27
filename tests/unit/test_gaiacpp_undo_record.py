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
