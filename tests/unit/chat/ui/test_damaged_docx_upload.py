# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A damaged .docx is refused as unreadable, the way a damaged PDF is."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest
from fastapi.testclient import TestClient

import gaia.rag.sdk as rag_sdk
import gaia.ui._chat_helpers as helpers


@pytest.mark.parametrize(
    "damage", ["crc", "note links crc", "footnote picture", "document"]
)
def test_word_upload_indexes_readable_body_and_marks_bad_notes(
    tmp_path, monkeypatch, damage
):
    """Exercise the upload, RAG reader and library with a local stand-in embedder."""
    from gaia.ui.routers import documents
    from gaia.ui.server import create_app
    from tests.unit.rag.test_docx_extraction import _note_document

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("GAIA_HOME", str(home / ".gaia"))
    # Wait for the small index task to finish within this request.
    monkeypatch.setattr(documents, "_QUICK_INDEX_S", 30)
    indexed = []

    def encode(self, texts, **_):
        indexed.extend(texts)
        return np.ones((len(texts), 4), dtype="float32")

    monkeypatch.setattr(rag_sdk, "AgentSDK", MagicMock())
    monkeypatch.setattr(rag_sdk.RAGSDK, "_load_embedder", lambda self: None)
    monkeypatch.setattr(rag_sdk.RAGSDK, "_encode_texts", encode)
    monkeypatch.setattr(rag_sdk.RAGSDK, "_get_hmac_key", lambda self: b"test-key" * 4)
    client = TestClient(create_app(db_path=":memory:"))
    path = tmp_path / "memo.docx"
    _note_document(path, damage)
    response = client.post(
        "/api/documents/upload", files={"file": (path.name, path.read_bytes())}
    )
    assert response.status_code == 200, response.text
    (row,) = client.get("/api/documents").json()["documents"]
    copy = Path(row["filepath"])
    assert copy.is_relative_to(home)
    assert copy.read_bytes() == path.read_bytes()
    if damage == "document":
        assert row["indexing_status"] == "failed"
        assert row["error_kind"] == "corrupted"
        assert not indexed
    else:
        assert row["indexing_status"] == "complete", row
        assert row["chunk_count"] > 0
        text = " ".join(" ".join(indexed).split())
        assert "Fee x=5 Endnote: Paid Monday." in text
        if damage == "crc":
            assert "Rent | 900 Footnote: [not readable:" in text
        else:
            assert "Rent | 900 Footnote: Monthly." in text
            assert "[not readable:" not in text
        assert "Total." in text


class _DamagedWordRAG:
    def __init__(self, config=None):
        self.embedder = None
        self.llm_client = None
        self.use_lemonade_embeddings = False

    def index_document(self, path, **kwargs):
        return {
            "success": False,
            "error": "Could not read Word file: broken.docx\nReason: not a zip file",
            "docx_status": "corrupted",
        }


def test_a_damaged_word_file_is_unreadable_not_a_server_error(monkeypatch, tmp_path):
    monkeypatch.setattr(rag_sdk, "RAGSDK", _DamagedWordRAG)
    path = tmp_path / "broken.docx"
    path.write_bytes(b"not a zip")

    with pytest.raises(helpers.UnreadableDocumentError) as raised:
        asyncio.run(helpers._index_document(path))

    assert raised.value.kind == "corrupted"


class _HugeWorkbookRAG(_DamagedWordRAG):
    def index_document(self, path, **kwargs):
        return {
            "success": False,
            "error": "Could not index huge.xlsx: it is too large to read safely.",
            "xlsx_status": "workbook_too_large",
        }


def test_a_too_large_workbook_is_unreadable_not_retried(monkeypatch, tmp_path):
    monkeypatch.setattr(rag_sdk, "RAGSDK", _HugeWorkbookRAG)
    path = tmp_path / "huge.xlsx"
    path.write_bytes(b"PK")

    with pytest.raises(helpers.UnreadableDocumentError) as raised:
        asyncio.run(helpers._index_document(path))

    assert raised.value.kind == "workbook_too_large"
