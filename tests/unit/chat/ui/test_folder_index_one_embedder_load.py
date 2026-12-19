# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Indexing a folder loads the embedder once, not once per file.

In v0.26.0-rc18 each file of a folder index built its own ``RAGSDK``, and
each one unloaded and reloaded the embedder: 2.9 s of loading against
0.07 s of embedding per file, so 300 small files took 15 minutes.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import gaia.rag.sdk as rag_sdk
import gaia.ui._chat_helpers as helpers
from gaia.ui.server import create_app


class _FakeRAG:
    """Loads its embedder on first use, as ``RAGSDK._load_embedder`` does."""

    loads = 0
    vlm_pages = 0
    unread_image_pages = 0

    def __init__(self, config=None):
        self.config = config
        self.embedder = None
        self.llm_client = None
        self.use_lemonade_embeddings = False

    def index_document(self, path, **kwargs):
        if self.embedder is None:
            type(self).loads += 1
            self.llm_client = self.embedder = object()
            self.use_lemonade_embeddings = True
        result = {"success": True, "num_chunks": 1, "vlm_pages": type(self).vlm_pages}
        if type(self).unread_image_pages:
            result["unread_image_pages"] = type(self).unread_image_pages
        return result


@pytest.fixture
def fake_rag(monkeypatch):
    _FakeRAG.loads = 0
    _FakeRAG.vlm_pages = 0
    _FakeRAG.unread_image_pages = 0
    monkeypatch.setattr(rag_sdk, "RAGSDK", _FakeRAG)
    return _FakeRAG


def _files(folder, count):
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        path = folder / f"station_{i:03d}.txt"
        path.write_text(f"Station {i} logs {i * 7} litres.", encoding="utf-8")
        paths.append(path)
    return paths


async def _index_all(paths, batch: bool):
    if batch:
        with helpers.one_embedder_load():
            return [await helpers._index_document(p) for p in paths]
    return [await helpers._index_document(p) for p in paths]


def test_a_batch_loads_the_embedder_once(fake_rag, tmp_path):
    paths = _files(tmp_path / "small", 5)

    assert asyncio.run(_index_all(paths, batch=True)) == [1] * 5
    assert fake_rag.loads == 1


def test_a_single_document_still_loads_its_own(fake_rag, tmp_path):
    paths = _files(tmp_path / "small", 3)

    asyncio.run(_index_all(paths, batch=False))

    assert fake_rag.loads == 3


def test_a_file_read_with_the_vision_model_reloads_the_embedder_after_it(
    fake_rag, tmp_path
):
    """A vision model may have pushed the embedder out; the next file reloads it."""
    fake_rag.vlm_pages = 2
    paths = _files(tmp_path / "small", 3)

    asyncio.run(_index_all(paths, batch=True))

    assert fake_rag.loads == 3


def test_a_file_whose_images_went_unread_reloads_the_embedder_after_it(
    fake_rag, tmp_path
):
    """The vision model may have loaded and then read nothing."""
    fake_rag.unread_image_pages = 2
    paths = _files(tmp_path / "small", 3)

    asyncio.run(_index_all(paths, batch=True))

    assert fake_rag.loads == 3


def test_index_folder_indexes_on_one_embedder_load(fake_rag, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    folder = home / "lib"
    _files(folder, 6)
    # The folder is added by a background job, so the client keeps its loop.
    with TestClient(create_app(db_path=":memory:")) as client:
        resp = client.post(
            "/api/documents/index-folder", json={"folder_path": str(folder)}
        )
        assert resp.status_code == 200, resp.text
        job_id = resp.json()["job_id"]
        deadline = time.monotonic() + 30
        while resp.json()["state"] == "running":
            assert time.monotonic() < deadline, "folder job did not end"
            time.sleep(0.05)
            resp = client.get(f"/api/documents/index-jobs/{job_id}")

    assert resp.json()["indexed"] == 6
    assert fake_rag.loads == 1


def test_a_failed_file_gives_the_embedder_up_and_the_rest_share_one(
    fake_rag, tmp_path, monkeypatch
):
    paths = _files(tmp_path / "small", 4)
    real = _FakeRAG.index_document

    def flaky(self, path, **kwargs):
        if Path(path).name == "station_001.txt":
            if self.embedder is None:
                type(self).loads += 1
            raise RuntimeError("embedder dropped mid-file")
        return real(self, path, **kwargs)

    monkeypatch.setattr(_FakeRAG, "index_document", flaky)

    async def run():
        out = []
        with helpers.one_embedder_load():
            for p in paths:
                try:
                    out.append(await helpers._index_document(p))
                except Exception:  # pylint: disable=broad-except
                    out.append("failed")
        return out

    assert asyncio.run(run()) == [1, "failed", 1, 1]
    # The failing file took the first load with it; the next file reloads.
    assert fake_rag.loads == 2


def test_two_batches_at_once_never_share_an_embedder(fake_rag, tmp_path):
    a = _files(tmp_path / "a", 3)
    b = _files(tmp_path / "b", 3)

    async def run():
        await asyncio.gather(_index_all(a, batch=True), _index_all(b, batch=True))

    asyncio.run(run())

    assert fake_rag.loads == 2


def test_the_embedder_is_not_kept_after_the_batch_ends(fake_rag, tmp_path):
    paths = _files(tmp_path / "small", 3)

    async def run():
        with helpers.one_embedder_load():
            await helpers._index_document(paths[0])
            await helpers._index_document(paths[1])
        await helpers._index_document(paths[2])

    asyncio.run(run())

    assert fake_rag.loads == 2
