# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Agent UI keeps answering while a large CSV is read and chunked.

On v0.28.1-rc8 an 18 MB CSV held the server's event loop for minutes: the
chunker ran on a thread but held the GIL, so chat turns and
``/api/system/resources`` timed out (#10930). Reading and chunking now run
in a child process; this indexes a generated CSV the real way, with only the
embedder stood in for, and times every request made meanwhile.
"""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

import gaia.rag.sdk as rag_sdk
from gaia.rag import extraction_worker
from gaia.ui.utils import DOCUMENT_ROOTS_ENV

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine

#: Big enough that reading and chunking take a few seconds here.
CSV_MEGABYTES = 6
#: The bar the issue set: a request answers within a second.
MAX_LATENCY_S = 1.0


class _EmbedsNothing(rag_sdk.RAGSDK):
    def __init__(self, config=None, path_validator=None):
        with patch("gaia.rag.sdk.AgentSDK"):
            super().__init__(config, path_validator)
        self._load_embedder = lambda: None
        self._encode_texts = lambda texts, **_: np.ones(
            (len(texts), 4), dtype="float32"
        )
        self._get_hmac_key = lambda: b"test-cache-key" * 3


@pytest.fixture
def home(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.delenv(DOCUMENT_ROOTS_ENV, raising=False)
    monkeypatch.setattr(rag_sdk, "RAGSDK", _EmbedsNothing)
    return fake_home


def _csv(path: Path, megabytes: float) -> Path:
    with open(path, "w", encoding="utf-8") as f:
        f.write("id,station,litres,note\n")
        i = 0
        while f.tell() < megabytes * 1024 * 1024:
            f.write(f"{i},Station {i % 97},{i * 7 % 1000},reading at hour {i % 24}\n")
            i += 1
    return path


def test_requests_answer_within_a_second_while_a_big_csv_indexes(home):
    from gaia.ui.server import create_app

    folder = home / "data"
    folder.mkdir()
    _csv(folder / "readings.csv", CSV_MEGABYTES)
    worker = extraction_worker.default_worker()
    latencies = []

    def timed_get(url):
        started = time.perf_counter()
        response = client.get(url)
        latencies.append((time.perf_counter() - started, url))
        return response

    sampled_while_extracting = 0
    child_pid = None

    with TestClient(create_app(db_path=":memory:")) as client:
        resp = client.post(
            "/api/documents/index-folder",
            json={"folder_path": str(folder), "recursive": False},
        )
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]
        deadline = time.monotonic() + 300
        job = resp.json()
        while job["state"] == "running":
            assert time.monotonic() < deadline, "the folder job did not end"
            assert timed_get("/api/health").status_code == 200
            job = timed_get(f"/api/documents/index-jobs/{job_id}").json()
            if job["files"][0]["state"] == "extracting":
                sampled_while_extracting += 1
                child_pid = worker.pid or child_pid
            time.sleep(0.05)

    assert job["state"] == "done", job
    assert job["files"][0]["chunk_count"] > 100
    assert sampled_while_extracting >= 3, "the CSV was read too fast to measure"
    assert child_pid is not None, "the CSV was not read in the worker process"
    slowest, url = max(latencies)
    assert slowest < MAX_LATENCY_S, f"slowest answer: {slowest:.2f}s for {url}"
