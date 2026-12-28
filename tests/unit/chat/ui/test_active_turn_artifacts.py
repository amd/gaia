# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Files written during an active turn are readable as artifacts before the turn ends."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gaia.ui import _chat_helpers as helpers
from gaia.ui import artifacts, session_outputs
from gaia.ui.database import ChatDatabase
from gaia.ui.turn_summary import TurnLedger


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = ChatDatabase(":memory:")
    session = db.create_session(model="M-GGUF", agent_type="gaia")
    docs_dir = tmp_path / "documents"
    docs_dir.mkdir()
    monkeypatch.setattr(artifacts, "document_roots", lambda: [docs_dir])
    try:
        yield db, session["id"], docs_dir
    finally:
        helpers._active_sse_handlers.pop(session["id"], None)
        db.close()


def test_active_turn_written_file_is_listed_and_readable_before_turn_ends(env):
    """A harness without file_snapshots (gaiacpp) still exposes a written file mid-turn."""
    db, session_id, docs_dir = env
    target = docs_dir / "grant_test.txt"
    target.write_text("grant check ok", encoding="utf-8")

    ledger = TurnLedger()
    ledger.tool_started("write_file")
    ledger.tool_args({"file_path": str(target), "content": "grant check ok"})
    ledger.tool_result({"path": str(target), "bytes_written": 14}, success=True)
    helpers._active_sse_handlers[session_id] = SimpleNamespace(turn_ledger=ledger)

    with patch("gaia.agents.base.file_snapshots.list_turns", return_value=[]):
        listed = artifacts.list_artifacts(db, session_id)
        assert len(listed) == 1
        assert listed[0]["path"] == str(target)
        assert listed[0]["message_id"] is None

        doc = artifacts.read_artifact(db, session_id, str(target))
        assert doc["content"] == "grant check ok"
        assert doc["name"] == "grant_test.txt"


def test_failed_active_turn_write_is_not_exposed_as_artifact(env):
    """A denied or failed write_file in the running turn stays refused with not_in_chat."""
    db, session_id, docs_dir = env
    target = docs_dir / "denied.txt"
    target.write_text("preexisting", encoding="utf-8")

    ledger = TurnLedger()
    ledger.tool_started("write_file")
    ledger.tool_args({"file_path": str(target)})
    ledger.tool_result({"status": "denied"}, success=False)
    helpers._active_sse_handlers[session_id] = SimpleNamespace(turn_ledger=ledger)

    with patch("gaia.agents.base.file_snapshots.list_turns", return_value=[]):
        assert artifacts.list_artifacts(db, session_id) == []
        with pytest.raises(artifacts.ArtifactError) as exc_info:
            artifacts.read_artifact(db, session_id, str(target))
        assert exc_info.value.code == "not_in_chat"


def test_active_turn_written_file_does_not_overwrite_file_snapshots_metadata(env):
    """Harnesses that do record file_snapshots keep their change/timestamp metadata."""
    db, session_id, docs_dir = env
    target = docs_dir / "plan.md"
    target.write_text("# Plan\n", encoding="utf-8")

    ledger = TurnLedger()
    ledger.tool_started("write_file")
    ledger.tool_args({"file_path": str(target)})
    ledger.tool_result({"file_path": str(target)}, success=True)
    helpers._active_sse_handlers[session_id] = SimpleNamespace(turn_ledger=ledger)

    snapshot_turns = [
        {
            "message_id": None,
            "restored_at": None,
            "untracked": [],
            "started_at": "2026-12-07 10:00:00",
            "finished_at": None,
            "files": [{"path": str(target), "change": "created"}],
        }
    ]
    with patch(
        "gaia.agents.base.file_snapshots.list_turns", return_value=snapshot_turns
    ):
        outputs = session_outputs.list_outputs(db, session_id)["items"]
        assert len(outputs) == 1
        assert outputs[0]["change"] == "created"
        assert outputs[0]["created_at"] == "2026-12-07 10:00:00"
