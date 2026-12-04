# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The app undoes a turn from the record gaiacpp wrote.

gaiacpp writes a turn's undo record itself; the Agent UI backend lists, diffs
and restores it with the Python reader. The fixture is a record the C++
recorder wrote, so a field the two disagree on fails here, not in the app.
"""

import shutil
from pathlib import Path

import pytest

from gaia.agents.base import file_snapshots as snapshots

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "gaiacpp_turn_record"
SESSION = "chat-fixture"
TURN = "20261128215003-0a1b2c3d"


@pytest.fixture
def recorded(tmp_path):
    """The fixture laid out as the turn left it: (snapshots root, work folder)."""
    work = (tmp_path / "work").resolve()
    root = tmp_path / "snapshots"
    turn_dir = root / SESSION / TURN
    shutil.copytree(FIXTURE / "blobs", turn_dir / "blobs")
    manifest = (FIXTURE / "manifest.json").read_text(encoding="utf-8")
    (turn_dir / "manifest.json").write_text(
        manifest.replace("{WORK}", work.as_posix()), encoding="utf-8"
    )
    (work / "new" / "deep").mkdir(parents=True)
    (work / "edited.txt").write_bytes(b"second draft\n")
    (work / "new" / "deep" / "made.txt").write_bytes(b"made by the turn\n")
    return root, work


def test_the_turn_is_listed_with_each_change_named(recorded):
    root, work = recorded
    (turn,) = snapshots.list_turns(SESSION, root=root)
    assert turn["turn_id"] == TURN
    assert turn["finished_at"] and turn["restored_at"] is None
    assert {(Path(f["path"]).name, f["change"], f["tool"]) for f in turn["files"]} == {
        ("edited.txt", "edited", "edit_file"),
        ("made.txt", "created", "write_file"),
        ("removed.txt", "deleted", "write_file"),
    }
    # The shell command is work undo could not track, so the turn says so.
    assert turn["incomplete"] is True
    assert turn["untracked"][0]["kind"] == "shell"


def test_the_diff_shows_the_edit(recorded):
    root, work = recorded
    diff = snapshots.diff_turn(SESSION, TURN, root=root)
    text = str(diff)
    assert "first draft" in text and "second draft" in text


def test_undo_puts_every_file_back(recorded):
    root, work = recorded
    result = snapshots.restore_turn(SESSION, TURN, root=root)
    assert (work / "edited.txt").read_bytes() == b"first draft\n"
    assert (work / "removed.txt").read_bytes() == b"this file goes away\n"
    assert not (work / "new").exists(), "the folders the turn made were left behind"
    assert len(result["restored"]) == 2 and len(result["removed"]) == 1
    with pytest.raises(snapshots.SnapshotError, match="already undone"):
        snapshots.restore_turn(SESSION, TURN, root=root)


def test_a_file_changed_since_the_turn_is_not_overwritten(recorded):
    root, work = recorded
    (work / "edited.txt").write_bytes(b"the user's own later edit\n")
    with pytest.raises(snapshots.RestoreConflict):
        snapshots.restore_turn(SESSION, TURN, root=root)
    assert (work / "edited.txt").read_bytes() == b"the user's own later edit\n"
