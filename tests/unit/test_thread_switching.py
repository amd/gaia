# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every indexing path switches threads fast so the backend keeps answering (#10930)."""

from __future__ import annotations

import asyncio
import sys
import threading
from unittest.mock import MagicMock

import pytest

from gaia.agents.tools import rag_tools
from gaia.rag import sdk as rag_sdk
from gaia.ui import _chat_helpers
from gaia.utils.thread_switching import (
    INDEXING_SWITCH_INTERVAL_S,
    fast_thread_switching,
)


def test_threads_switch_fast_while_any_index_runs_and_the_old_interval_returns():
    before = sys.getswitchinterval()
    assert before > INDEXING_SWITCH_INTERVAL_S, "the default is what starves requests"
    with fast_thread_switching():
        assert sys.getswitchinterval() == pytest.approx(INDEXING_SWITCH_INTERVAL_S)
        with fast_thread_switching():
            pass
        assert sys.getswitchinterval() == pytest.approx(
            INDEXING_SWITCH_INTERVAL_S
        ), "one index ending must not slow the other down"
    assert sys.getswitchinterval() == pytest.approx(before)

    with pytest.raises(RuntimeError):
        with fast_thread_switching():
            raise RuntimeError("index failed")
    assert sys.getswitchinterval() == pytest.approx(before)


def test_the_upload_indexing_worker_runs_with_fast_thread_switching(
    mock_home, tmp_path, monkeypatch
):
    seen = {}

    class _RAG:
        def __init__(self, config):
            self.embedder = None

        def index_document(self, path, **kwargs):
            seen["interval"] = sys.getswitchinterval()
            seen["thread"] = threading.current_thread().name
            return {"success": True, "num_chunks": 1}

    monkeypatch.setattr(rag_sdk, "RAGSDK", _RAG)
    doc = tmp_path / "a.txt"
    doc.write_text("hello", encoding="utf-8")
    before = sys.getswitchinterval()

    assert asyncio.run(_chat_helpers._index_document(doc)) == 1
    assert seen["thread"].startswith("gaia-index")
    assert seen["interval"] == pytest.approx(INDEXING_SWITCH_INTERVAL_S)
    assert sys.getswitchinterval() == pytest.approx(before)


def test_a_document_the_agent_indexes_in_a_chat_holds_fast_thread_switching(tmp_path):
    seen = {}
    rag = MagicMock()
    rag.indexed_files = set()

    def index_document(path, progress_callback=None, wait_callback=None):
        seen["interval"] = sys.getswitchinterval()
        seen["same_thread"] = threading.current_thread() is threading.main_thread()
        return {"success": True}

    rag.index_document.side_effect = index_document
    before = sys.getswitchinterval()

    result, _ = rag_tools._index_within_budget(rag, str(tmp_path / "big.csv"), budget=5)

    assert result == {"success": True}
    assert not seen["same_thread"], "the tool indexes on its own job thread"
    assert seen["interval"] == pytest.approx(INDEXING_SWITCH_INTERVAL_S)
    assert sys.getswitchinterval() == pytest.approx(before)
