# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI backend keeps answering while a large spreadsheet is indexed.

#10930: while an 18 MB, 600k-row CSV indexed, chat turns failed and deletes
took seconds. The indexer is CPU-bound Python on a worker thread, and at the
interpreter's default 5 ms thread switch every request waited that long each
time it took the GIL back. The end-to-end test indexes a CSV of the issue's
shape through the real upload route and the real chunker, with only the
embedder faked, and times the health probe and a session create meanwhile.
Every request must answer within a second: the budget a user reads as "the app
is still there". (Written by the author of #10953; adopted here with the fix.)
"""

from __future__ import annotations

import asyncio
import random
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gaia.rag import sdk as rag_sdk
from gaia.ui import _chat_helpers
from gaia.ui.server import create_app

ROWS = 600_000  # the issue's spreadsheet: 600k rows, ~18 MB
BUDGET_S = 1.0  # what a request may take while indexing runs
WATCH_S = 45.0  # how long to watch; the stall shows in the first minute
PROBE_EVERY_S = 0.1


class _FakeEmbedder:
    """Vectors without a model server: the chunker is what this test times."""

    def embeddings(self, texts, model=None, timeout=None):
        return {"data": [{"embedding": [0.01] * 64} for _ in texts]}

    def is_users_server(self):
        return True  # a server GAIA does not own is never unloaded or reloaded


def _fake_load_embedder(self):
    self.llm_client = self.embedder = _FakeEmbedder()
    self.use_lemonade_embeddings = True


def _write_csv(path: Path, rows: int) -> None:
    rng = random.Random(10930)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("id,name,city,amount\n")
        for i in range(rows):
            fh.write(
                f"{i},person {i},city {rng.randint(1, 500)},{rng.random() * 1000:.2f}\n"
            )


def _status(client, doc_id: str):
    docs = client.get("/api/documents").json().get("documents", [])
    return next((d.get("indexing_status") for d in docs if d.get("id") == doc_id), None)


@pytest.mark.slow
def test_health_and_session_requests_answer_within_a_second_while_a_big_csv_indexes(
    mock_home, tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_DOCUMENT_ROOTS", str(tmp_path))
    monkeypatch.setattr(rag_sdk.RAGSDK, "_load_embedder", _fake_load_embedder)
    csv_path = tmp_path / "big.csv"
    _write_csv(csv_path, ROWS)
    assert (
        csv_path.stat().st_size > 15 * 1024 * 1024
    ), "the fixture must be the issue's size"

    app = create_app(db_path=":memory:")
    with TestClient(app) as client:
        started = client.post(
            "/api/documents/upload-path", json={"filepath": str(csv_path)}
        )
        assert started.status_code == 200, started.text
        doc_id = started.json()["id"]
        assert (
            started.json()["indexing_status"] == "indexing"
        ), "a big file indexes in the background"

        slow: list[str] = []
        probes = 0
        deadline = time.monotonic() + WATCH_S
        try:
            while time.monotonic() < deadline:
                for label, call in (
                    ("GET /api/health", lambda: client.get("/api/health")),
                    (
                        "POST /api/sessions",
                        lambda: client.post("/api/sessions", json={}),
                    ),
                ):
                    t0 = time.monotonic()
                    response = call()
                    took = time.monotonic() - t0
                    probes += 1
                    assert response.status_code == 200, (label, response.text)
                    if took > BUDGET_S:
                        slow.append(f"{label} took {took:.2f}s")
                if _status(client, doc_id) != "indexing":
                    break
                time.sleep(PROBE_EVERY_S)
        finally:
            client.post(f"/api/documents/{doc_id}/cancel")

        assert (
            probes >= 20
        ), "indexing ended before the backend was under load; make the fixture larger"
        assert not slow, (
            f"{len(slow)} of {probes} requests took over {BUDGET_S:g}s while big.csv indexed: "
            + "; ".join(slow[:8])
        )


def test_threads_switch_fast_while_any_index_runs_and_the_old_interval_returns():
    before = sys.getswitchinterval()
    fast = _chat_helpers.INDEXING_SWITCH_INTERVAL_S
    assert before > fast, "the default interval is what starves requests"
    with _chat_helpers.fast_thread_switching():
        assert sys.getswitchinterval() == pytest.approx(fast)
        with _chat_helpers.fast_thread_switching():
            assert sys.getswitchinterval() == pytest.approx(fast)
        assert sys.getswitchinterval() == pytest.approx(
            fast
        ), "one index ending must not slow the other down"
    assert sys.getswitchinterval() == pytest.approx(before)

    with pytest.raises(RuntimeError):
        with _chat_helpers.fast_thread_switching():
            raise RuntimeError("index failed")
    assert sys.getswitchinterval() == pytest.approx(before)


def test_the_indexing_worker_runs_with_fast_thread_switching(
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
    assert seen["interval"] == pytest.approx(_chat_helpers.INDEXING_SWITCH_INTERVAL_S)
    assert sys.getswitchinterval() == pytest.approx(before)
