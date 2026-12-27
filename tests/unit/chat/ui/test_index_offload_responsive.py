# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Agent UI keeps answering while a large CSV is read and chunked.

On v0.28.1-rc8 an 18 MB CSV held the server's event loop for minutes: the
chunker ran on a thread but held the GIL, so chat turns and
``/api/system/resources`` timed out (#10930). Reading and chunking now run
in a child process; this indexes a generated CSV the real way, with only the
embedder stood in for, and measures every request made meanwhile.

It counts the CPU time GAIA itself uses between two answers, not the clock:
a busy PC can make any request slow, but only GAIA can use up its own time.
"""

from __future__ import annotations

import gc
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
#: Healthy answers are under 0.5 s of work apart, and up to 1 s on a starved PC.
MAX_CPU_S = 3.0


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
def no_pytest_garbage():
    """A collection stops every thread; keep it to GAIA's objects, not pytest's."""
    gc.collect()
    gc.freeze()
    yield
    gc.unfreeze()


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


def _index_folder(client, folder, get):
    """Index *folder* as a background job, asking for its progress with *get*."""
    resp = client.post(
        "/api/documents/index-folder",
        json={"folder_path": str(folder), "recursive": False},
    )
    assert resp.status_code == 200, resp.text
    job = resp.json()
    url = f"/api/documents/index-jobs/{job['job_id']}"
    deadline = time.monotonic() + 300
    while job["state"] == "running":
        assert time.monotonic() < deadline, "the folder job did not end"
        assert get("/api/health").status_code == 200
        job = get(url).json()
        yield job["files"][0]
        time.sleep(0.05)
    assert job["state"] == "done", job
    yield job["files"][0]


def test_indexing_a_big_csv_never_holds_up_a_request(home, no_pytest_garbage):
    from gaia.ui.server import create_app

    small, big = home / "small", home / "big"
    small.mkdir()
    big.mkdir()
    _csv(small / "first.csv", 0.01)
    _csv(big / "readings.csv", CSV_MEGABYTES)
    worker = extraction_worker.default_worker()
    answered = []

    def measured_get(url):
        response = client.get(url)
        answered.append((time.process_time(), url))
        return response

    sampled_while_extracting = 0
    child_pid = None

    with TestClient(create_app(db_path=":memory:")) as client:
        # From source, the first document also compiles the modules it needs.
        list(_index_folder(client, small, client.get))
        for file in _index_folder(client, big, measured_get):
            if file["state"] == "extracting":
                sampled_while_extracting += 1
                child_pid = worker.pid or child_pid

    assert file["chunk_count"] > 100
    assert sampled_while_extracting >= 3, "the CSV was read too fast to measure"
    assert child_pid is not None, "the CSV was not read in the worker process"
    # From answer to answer: a hold can also start between two requests.
    cost, url = max(
        (now - before, url) for (before, _), (now, url) in zip(answered, answered[1:])
    )
    assert cost < MAX_CPU_S, f"GAIA was busy for {cost:.2f}s before it answered {url}"
