# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An unchanged Word or PowerPoint file is read again after its reader changes."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from gaia.rag.sdk import RAGSDK, RAGConfig

NEW_TEXT = "Fees rise in May."


def _docx(path):
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph(NEW_TEXT)
    document.save(str(path))


def _pptx(path):
    pptx = pytest.importorskip("pptx")
    deck = pptx.Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = NEW_TEXT
    deck.save(str(path))


_WRITERS = {".docx": _docx, ".pptx": _pptx}


@pytest.fixture(params=sorted(_WRITERS))
def document(request, tmp_path):
    path = tmp_path / f"report{request.param}"
    _WRITERS[request.param](path)
    return path


def _sdk(tmp_path):
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = RAGSDK(
            RAGConfig(
                cache_dir=str(tmp_path / "cache"),
                allowed_paths=[str(tmp_path)],
                vlm_model="vision-model",
            )
        )
    sdk._load_embedder = lambda: None
    sdk._encode_texts = lambda texts, **_: np.ones((len(texts), 4), dtype="float32")
    sdk._get_hmac_key = lambda: b"test-cache-key" * 3
    return sdk


def _index(tmp_path, path, vision_up=False, method="index_document"):
    """Index *path* in a new session that shares the cache."""
    sdk = _sdk(tmp_path)
    vlm = MagicMock()
    vlm.check_availability.return_value = vision_up
    vlm.extract_from_page_images.return_value = []
    with (
        patch("gaia.llm.VLMClient", return_value=vlm),
        patch("gaia.rag.sdk.resident_vision_model", return_value="vision-model"),
    ):
        result = getattr(sdk, method)(str(path))
    assert result["success"], result
    return result, " ".join(sdk.chunks)


def _cache_older_text(tmp_path, path, **metadata):
    """Leave the entry a reader with other output wrote for *path*."""
    record = {"num_pages": None, "vlm_pages": None, "total_images": None, **metadata}
    with patch.object(
        RAGSDK, "_extract_text_from_file", return_value=("Old text.", record)
    ):
        _index(tmp_path, path)


@pytest.mark.parametrize("method", ["index_document", "reindex_document"])
@pytest.mark.parametrize("older", [{}, {"reader_version": 0}], ids=["none", "older"])
def test_text_from_an_older_reader_is_read_again(tmp_path, document, older, method):
    _cache_older_text(tmp_path, document, **older)

    result, served = _index(tmp_path, document, method=method)

    assert not result.get("from_cache")
    assert NEW_TEXT in served
    assert "Old text" not in served
    # The entry was replaced, so the next session loads it.
    result, served = _index(tmp_path, document)
    assert result["from_cache"]
    assert NEW_TEXT in served


def test_raising_a_reader_version_reads_the_file_again(tmp_path, document):
    _index(tmp_path, document)
    assert _index(tmp_path, document)[0]["from_cache"]

    with patch.dict("gaia.rag.sdk._READER_VERSIONS", {document.suffix: 99}):
        assert not _index(tmp_path, document)[0].get("from_cache")
        assert _index(tmp_path, document)[0]["from_cache"]


def test_other_formats_keep_their_cache(tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("Plain notes.", encoding="utf-8")
    _cache_older_text(tmp_path, notes)

    result, served = _index(tmp_path, notes)

    assert result["from_cache"]
    assert "Old text" in served


def test_image_text_is_kept_until_the_vision_model_can_read_it_again(tmp_path):
    deck = tmp_path / "deck.pptx"
    _pptx(deck)
    _cache_older_text(tmp_path, deck, vlm_pages=1, total_images=1)

    result, served = _index(tmp_path, deck, vision_up=False)
    assert result["from_cache"]
    assert "Old text" in served

    result, served = _index(tmp_path, deck, vision_up=True)
    assert not result.get("from_cache")
    assert NEW_TEXT in served
