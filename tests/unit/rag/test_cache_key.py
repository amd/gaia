# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What the RAG document cache is keyed on, and what it may reuse (#4606).

Cached chunks are cut to ``chunk_size`` / ``chunk_overlap`` / ``use_llm_chunking``,
so those settings are part of the key. The embedder is not: the chunk cache stores
text only, and its vectors sit beside it in a file named for the embedder and the
exact chunks, so a reload reuses them and a different embedder re-embeds.
"""

import json
import os
import shutil
from unittest.mock import patch

import numpy as np
import pytest

from gaia.rag.sdk import _CACHE_OWNED_FILE, RAGSDK, RAGConfig


def _make(tmp_path, **overrides):
    config = RAGConfig(
        cache_dir=str(tmp_path / "cache"),
        allowed_paths=[str(tmp_path)],
        **{"use_llm_chunking": False, **overrides},
    )
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = RAGSDK(config)
    sdk.encoded_with = []

    def _encode(texts, **_kwargs):
        sdk.encoded_with.append(sdk.config.embedding_model)
        return np.ones((len(texts), 4), dtype="float32")

    sdk._load_embedder = lambda: None
    sdk._encode_texts = _encode
    sdk._get_hmac_key = lambda: b"test-cache-key" * 3
    return sdk


@pytest.fixture
def document(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("The launch is on Tuesday. " * 40, encoding="utf-8")
    return str(path)


def test_same_config_gives_a_stable_path(tmp_path, document):
    first, second = _make(tmp_path), _make(tmp_path)
    assert first._get_cache_path(document) == second._get_cache_path(document)


@pytest.mark.parametrize(
    "change",
    [{"chunk_size": 250}, {"chunk_overlap": 10}, {"use_llm_chunking": True}],
    ids=["chunk_size", "chunk_overlap", "use_llm_chunking"],
)
def test_each_chunking_setting_changes_the_path(tmp_path, document, change):
    baseline = _make(tmp_path)._get_cache_path(document)
    assert _make(tmp_path, **change)._get_cache_path(document) != baseline


def test_embedder_does_not_change_the_path(tmp_path, document):
    a = _make(tmp_path, embedding_model="user.embedder-a")
    b = _make(tmp_path, embedding_model="user.embedder-b")
    assert a._get_cache_path(document) == b._get_cache_path(document)


def test_new_cache_names_are_ones_clear_cache_owns(tmp_path, document):
    name = os.path.basename(_make(tmp_path)._get_cache_path(document))
    assert _CACHE_OWNED_FILE.search(name)
    assert _CACHE_OWNED_FILE.search(name + ".sig")


def test_new_chunk_size_reindexes_instead_of_reusing_old_chunks(tmp_path, document):
    first = _make(tmp_path, chunk_size=500)
    assert first.index_document(document)["success"]

    resized = _make(tmp_path, chunk_size=50, chunk_overlap=10)
    stats = resized.index_document(document)
    assert stats["success"]
    assert not stats.get("from_cache"), "chunks cut to chunk_size=500 were reused"

    again = _make(tmp_path, chunk_size=50, chunk_overlap=10)
    assert again.index_document(document).get("from_cache")


def test_chunk_cache_holds_no_vectors_and_a_new_embedder_re_embeds(tmp_path, document):
    first = _make(tmp_path, embedding_model="user.embedder-a")
    assert first.index_document(document)["success"]
    with open(first._get_cache_path(document), encoding="utf-8") as f:
        assert set(json.load(f)) == {"chunks", "full_text", "metadata"}

    switched = _make(tmp_path, embedding_model="user.embedder-b")
    stats = switched.index_document(document)
    assert stats.get("from_cache")
    assert switched.encoded_with, "cache load reused another embedder's vectors"
    assert set(switched.encoded_with) == {"user.embedder-b"}


def test_reloading_with_the_same_embedder_reuses_saved_vectors(tmp_path, document):
    first = _make(tmp_path)
    assert first.index_document(document)["success"]
    assert first.encoded_with

    reopened = _make(tmp_path)
    stats = reopened.index_document(document)
    assert stats["success"] and stats.get("from_cache")
    assert reopened.encoded_with == [], "a reopened document was re-embedded"
    assert reopened.index.ntotal == len(reopened.chunks)


def test_the_same_text_from_a_new_temp_copy_adds_no_second_vectors_file(
    tmp_path, document
):
    first = _make(tmp_path)
    assert first.index_document(document)["success"]
    copy = tmp_path / "gaia_upload_copy.txt"
    shutil.copy(document, copy)

    reindexed = _make(tmp_path)
    assert reindexed.index_document(str(copy))["success"]

    names = os.listdir(first.config.cache_dir)
    assert len([n for n in names if n.endswith(".npy")]) == 1


def test_damaged_saved_vectors_are_re_embedded(tmp_path, document):
    first = _make(tmp_path)
    assert first.index_document(document)["success"]
    vectors = [n for n in os.listdir(first.config.cache_dir) if n.endswith(".npy")]
    assert len(vectors) == 1
    with open(os.path.join(first.config.cache_dir, vectors[0]), "wb") as f:
        f.write(b"not numpy")

    reopened = _make(tmp_path)
    assert reopened.index_document(document)["success"]
    assert reopened.encoded_with, "unreadable vectors were used"


def test_a_copy_of_the_same_bytes_is_not_read_twice(tmp_path, document):
    """The library indexes a temp copy of an upload; chats index the original."""
    sdk = _make(tmp_path)
    temp_copy = tmp_path / "gaia_upload_abc.txt"
    shutil.copy(document, temp_copy)
    assert sdk.index_document(str(temp_copy))["success"]

    chat = _make(tmp_path)
    with patch.object(chat, "_extract_text_from_file") as extract:
        result = chat.index_document(document)

    extract.assert_not_called()
    assert result["success"] and result["from_cache"]
    assert document in chat.indexed_files


@pytest.mark.parametrize("upload_copy", [False, True])
def test_reindex_refreshes_word_text_from_an_older_reader(tmp_path, upload_copy):
    """A previous reader silently dropped the missing note. Reopen its signed cache."""
    from tests.unit.rag.test_docx_extraction import _note_document

    source = tmp_path / "terms.docx"
    _note_document(source, "no id")
    original = source.read_bytes()
    prior = _make(tmp_path)
    cache = prior._get_cache_path(str(source))
    old = "Fee x=5\nRent | 900\nTotal."
    prior._save_cache(
        cache,
        {
            "chunks": [old],
            "full_text": old,
            "metadata": {"reader_version": 1} if upload_copy else {},
        },
    )
    # The UI indexes a fresh temporary copy, so the path changes on every retry.
    target = tmp_path / "gaia_upload_copy.docx" if upload_copy else source
    if upload_copy:
        shutil.copy(source, target)
    current = _make(tmp_path)
    result = current.reindex_document(str(target))
    assert result["success"] and not result.get("from_cache")
    assert "Footnote: [not readable:" in " ".join(current.chunks)
    assert source.read_bytes() == target.read_bytes() == original

    reopened = _make(tmp_path)
    with patch.object(reopened, "_extract_text_from_file") as extract:
        assert reopened.index_document(str(source))["from_cache"]
    extract.assert_not_called()
    assert reopened.chunks == current.chunks
    assert current.reindex_document(str(target))["already_indexed"]

    # An edit in the same chat still wins over the refreshed cache.
    _note_document(target, "healthy")
    edited = target.read_bytes()
    assert current.reindex_document(str(target))["reindexed"]
    assert "Footnote: Monthly." in " ".join(current.chunks)
    assert target.read_bytes() == edited


@pytest.mark.parametrize("upload_copy", [False, True])
def test_reindex_refreshes_excel_rows_from_an_older_reader(tmp_path, upload_copy):
    from tests.unit.rag.test_xlsx_extraction import _multiline_workbook

    source = tmp_path / "invoices.xlsx"
    _multiline_workbook(source)
    prior = _make(tmp_path)
    old = "Region: North | Payment notes: Late\nPaid | Total: 40"
    prior._save_cache(
        prior._get_cache_path(str(source)),
        {"chunks": [old], "full_text": old, "metadata": {}},
    )
    target = tmp_path / "gaia_upload_copy.xlsx" if upload_copy else source
    if upload_copy:
        shutil.copy(source, target)

    current = _make(tmp_path)
    result = current.reindex_document(str(target))
    assert result["success"] and not result.get("from_cache")
    assert "Region: North | Payment notes: Late Paid | Total: 40" in " ".join(
        current.chunks
    )
    reopened = _make(tmp_path)
    assert reopened.index_document(str(source))["from_cache"]
    assert reopened.chunks == current.chunks


def test_a_copy_with_other_bytes_is_read(tmp_path, document):
    sdk = _make(tmp_path)
    assert sdk.index_document(document)["success"]
    other = tmp_path / "other.txt"
    other.write_text("Entirely different notes about something else.", encoding="utf-8")

    assert not sdk.index_document(str(other)).get("from_cache")


def test_a_copy_chunked_differently_is_read(tmp_path, document):
    sdk = _make(tmp_path, chunk_size=400)
    temp_copy = tmp_path / "gaia_upload_abc.txt"
    shutil.copy(document, temp_copy)
    assert sdk.index_document(str(temp_copy))["success"]

    assert (
        not _make(tmp_path, chunk_size=300).index_document(document).get("from_cache")
    )


def test_chunk_cache_and_markdown_share_one_content_key(tmp_path, document):
    sdk = _make(tmp_path)
    assert sdk.index_document(document)["success"]
    key = sdk._content_key(document)
    names = sorted(os.listdir(sdk.config.cache_dir))
    assert f"{key}_extracted.md" in names
    assert os.path.basename(sdk._get_cache_path(document)) in names
    # rag-cache.lock is the cross-process lock every entry in the dir shares.
    # Vectors are named by their text, so a new temp copy of a document reuses them.
    keyed = [n for n in names if not n.startswith(("rag-cache.lock", "vectors_"))]
    assert all(name.startswith(key) for name in keyed)
    assert all(_CACHE_OWNED_FILE.search(n) for n in names if n != "rag-cache.lock")


def test_an_edit_changes_the_content_key(tmp_path, document):
    sdk = _make(tmp_path)
    before = sdk._content_key(document)
    with open(document, "a", encoding="utf-8") as f:
        f.write("Moved to Wednesday.")
    assert sdk._content_key(document) != before


def test_unreadable_file_gets_a_name_clear_cache_owns(tmp_path):
    sdk = _make(tmp_path)
    missing = str(tmp_path / "gone.txt")
    key = sdk._content_key(missing)
    assert key.endswith("_notfound")
    name = os.path.basename(sdk._get_cache_path(missing))
    assert _CACHE_OWNED_FILE.search(name)
    assert _CACHE_OWNED_FILE.search(os.path.basename(sdk._extracted_markdown_path(key)))


def test_a_document_that_cannot_be_hashed_is_not_indexed_or_cached(tmp_path, document):
    """PDF, DOCX, XLSX and PPTX open the path themselves, so extraction can succeed
    on a file hashing could not read. Caching that under the path-only key would
    serve the first version's text for every later edit (#4800)."""
    sdk = _make(tmp_path)
    with (
        patch.object(sdk, "_safe_open", side_effect=OSError("denied")),
        patch.object(
            sdk, "_extract_text_from_file", return_value=("First version. " * 40, {})
        ) as extract,
    ):
        result = sdk.index_document(document)

    assert not result.get("success")
    assert result["error_type"] == "file_unreadable"
    assert "notes.txt" in result["error"]
    extract.assert_not_called()
    assert document not in sdk.indexed_files
    cache_dir = tmp_path / "cache"
    cached = [p.name for p in cache_dir.iterdir()] if cache_dir.exists() else []
    assert not [name for name in cached if "_notfound" in name]


def test_an_edit_to_a_document_that_cannot_be_hashed_is_never_served_stale(
    tmp_path, document
):
    for text in ("First version. " * 40, "Second version. " * 40):
        sdk = _make(tmp_path)  # a new session each time, as after a restart
        with (
            patch.object(sdk, "_safe_open", side_effect=OSError("denied")),
            patch.object(sdk, "_extract_text_from_file", return_value=(text, {})),
        ):
            result = sdk.index_document(document)
        assert result["error_type"] == "file_unreadable"
        assert not sdk.chunks, "text reached the index"


def test_a_readable_document_still_indexes(tmp_path, document):
    result = _make(tmp_path).index_document(document)
    assert result["success"]
    assert "error_type" not in result
