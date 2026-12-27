# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A damaged .docx is refused as unreadable, the way a damaged PDF is."""

from __future__ import annotations

import asyncio

import pytest

import gaia.rag.sdk as rag_sdk
import gaia.ui._chat_helpers as helpers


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
