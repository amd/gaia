# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Undo offers the original everywhere, and saves whatever it does not put back.

The record is built here in gaiacpp's shape;
``tests/integration/test_gaiacpp_undo_contract.py`` checks a real one.
"""

import hashlib
import itertools
import json
import re
from pathlib import Path

import pytest

from gaia.agents.base import file_snapshots as fs

SID = "session-1"
STATE = ("existed", "before_blob", "before_sha256", "before_size", "mode")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "snapshots"


@pytest.fixture
def target(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder / "notes.txt"


def _turn(root, target, *between, after=b"done", turn_id=None):
    """GAIA's edit, each version someone else left in *between*, GAIA's edit."""
    with fs.recording_turn(SID, turn_id, root=root) as rec:
        fs.before_change(target, "file_write")
        target.write_bytes(after)
    if not between:
        return rec.turn_id
    folder = root / SID / rec.turn_id
    manifest = json.loads((folder / fs.MANIFEST).read_text(encoding="utf-8"))
    (entry,) = manifest["files"]
    entry["turn_start"] = {k: entry[k] for k in (*STATE, "created_dirs")}
    (folder / "blobs").mkdir(exist_ok=True)
    names = []
    for i, data in enumerate(between):
        names.append(f"{i:04d}.reviewed")
        (folder / "blobs" / names[-1]).write_bytes(data)
    sha = hashlib.sha256(between[-1]).hexdigest()
    state = (True, names[-1], sha, len(between[-1]), None)
    entry.update(zip(STATE, state), created_dirs=[])
    if names[:-1]:
        entry["earlier_blobs"] = names[:-1]
    (folder / fs.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    return rec.turn_id


def _undo(root, turn, whole_chat, **options):
    if whole_chat:
        return fs.restore_session(SID, root=root, **options)
    return fs.restore_turn(SID, turn, root=root, **options)


def _kept(result):
    return sorted(Path(p).read_bytes() for p in result["kept_copies"])


both = pytest.mark.parametrize("whole_chat", [False, True])


@both
def test_either_version_can_return_and_the_other_is_saved(root, target, whole_chat):
    for pick, back, kept in (
        (True, b"original", b"mine"),
        (False, b"mine", b"original"),
    ):
        target.write_bytes(b"original")
        turn = _turn(root, target, b"mine")
        picked = [str(target)] if pick else []
        result = _undo(root, turn, whole_chat, original_paths=picked)
        assert target.read_bytes() == back
        assert _kept(result) == [kept]
        assert Path(result["kept_copies"][0]).name == target.name


@both
def test_a_file_gaia_made_can_be_removed_and_its_later_version_saved(
    root, target, whole_chat
):
    turn = _turn(root, target, b"formatted")
    (listed,) = fs.session_changes(SID, root=root)["files"]
    assert listed["turn_start"] == "remove"
    result = _undo(root, turn, whole_chat, original_paths=[str(target)])
    assert not target.exists()
    assert result["removed"] == [str(target)] and _kept(result) == [b"formatted"]


@both
def test_every_version_in_between_is_saved(root, target, whole_chat):
    target.write_bytes(b"original")
    turn = _turn(root, target, b"mine 1", b"mine 2")
    result = _undo(root, turn, whole_chat, original_paths=[str(target)])
    assert _kept(result) == [b"mine 1", b"mine 2"]


@both
def test_undoing_over_a_later_change_saves_that_change(root, target, whole_chat):
    target.write_bytes(b"original")
    turn = _turn(root, target)
    target.write_bytes(b"later")
    with pytest.raises(fs.RestoreConflict):
        _undo(root, turn, whole_chat)
    result = _undo(root, turn, whole_chat, force=True)
    assert target.read_bytes() == b"original"
    assert _kept(result) == [b"later"]


@both
def test_undo_anyway_saves_an_edit_the_turn_itself_recorded(root, target, whole_chat):
    """A document-pane save mid-turn ends up in the turn's own last version."""
    target.write_bytes(b"original")
    turn = _turn(root, target, after=b"GAIA and theirs")
    result = _undo(root, turn, whole_chat, force=True)
    assert target.read_bytes() == b"original"
    assert _kept(result) == [b"GAIA and theirs"]


@both
def test_nothing_is_saved_when_there_was_no_other_version(root, target, whole_chat):
    target.write_bytes(b"original")
    result = _undo(root, _turn(root, target), whole_chat)
    assert target.read_bytes() == b"original" and result["kept_copies"] == []


@both
def test_undoing_twice_is_refused_and_changes_nothing(root, target, whole_chat):
    target.write_bytes(b"original")
    turn = _turn(root, target, b"mine")
    result = _undo(root, turn, whole_chat)
    with pytest.raises(fs.SnapshotError):
        _undo(root, turn, whole_chat, original_paths=[str(target)])
    assert target.read_bytes() == b"mine" and _kept(result) == [b"original"]


def test_undo_all_goes_back_past_a_mid_turn_change_to_before_the_chat(root, target):
    target.write_bytes(b"original")
    _turn(root, target, after=b"one", turn_id="t1")
    _turn(root, target, b"mine", after=b"two", turn_id="t2")
    _turn(root, target, after=b"three", turn_id="t3")
    result = fs.restore_session(SID, root=root, original_paths=[str(target)])
    assert target.read_bytes() == b"original" and _kept(result) == [b"mine"]


@pytest.mark.parametrize("reread", [(), (b"formatted",)])
def test_undo_all_saves_an_edit_made_between_two_turns(root, target, reread):
    target.write_bytes(b"original")
    _turn(root, target, after=b"one", turn_id="t1")
    target.write_bytes(b"theirs")
    _turn(root, target, *reread, after=b"two", turn_id="t2")
    picked = [str(target)] if reread else []
    result = fs.restore_session(SID, root=root, original_paths=picked)
    assert target.read_bytes() == b"original"
    assert _kept(result) == sorted([*reread, b"theirs"])


def test_turns_within_one_second_keep_their_order(root, target, monkeypatch):
    start = 1_790_000_000 * 10**9
    ticks = itertools.count(start, 10**6)
    monkeypatch.setattr(fs.time, "time_ns", lambda: next(ticks))
    ids = [fs.new_turn_id() for _ in range(40)]
    assert ids == sorted(ids) and len({i.split("-")[0] for i in ids}) == 1
    assert all(re.match(fs.TURN_ID_PATTERN, i) for i in ids)


def test_an_edit_that_ends_as_the_later_version_is_still_offered(root, target):
    target.write_bytes(b"original")
    _turn(root, target, b"mine", after=b"mine")
    (listed,) = fs.session_changes(SID, root=root)["files"]
    assert (listed["change"], listed["turn_start"]) == ("edited", "restore")
    fs.restore_session(SID, root=root, original_paths=[str(target)])
    assert target.read_bytes() == b"original"


def test_undo_all_refuses_a_path_with_no_separate_original(root, target):
    target.write_bytes(b"original")
    _turn(root, target)
    with pytest.raises(fs.SnapshotError, match="Nothing was restored"):
        fs.restore_session(SID, root=root, original_paths=[str(target)])
    assert target.read_bytes() == b"done"


def test_a_copy_that_cannot_be_saved_stops_the_undo(root, target, monkeypatch):
    target.write_bytes(b"original")
    turn = _turn(root, target, b"mine")

    def full(*_):
        raise OSError("disk full")

    monkeypatch.setattr(fs.shutil, "copyfile", full)
    with pytest.raises(fs.SnapshotError, match="disk full"):
        fs.restore_turn(SID, turn, root=root)
    assert target.read_bytes() == b"done"


def test_the_undo_history_limit_covers_the_saved_copies(root, target):
    target.write_bytes(b"o" * 5000)
    old = _turn(root, target, b"m" * 5000)
    before = fs.usage(root)["bytes"]
    fs.restore_turn(SID, old, root=root)
    assert fs.usage(root)["bytes"] >= before + 5000
    newer = _turn(root, target)
    fs.prune(retention_days=7, max_bytes=100, root=root, keep=root / SID / newer)
    assert not (root / SID / old).exists()
