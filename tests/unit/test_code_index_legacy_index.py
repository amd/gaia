# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An ``index.faiss`` left by an older GAIA converts to ``index.npy`` on first load.

The vectors carry over byte for byte, nothing is re-embedded, and a legacy file
that is damaged or does not match its metadata is reported, never dropped.
"""

import json
import struct

import numpy as np
import pytest

from gaia.code_index.sdk import (
    _CACHE_VERSION,
    INDEX_FILE,
    LEGACY_FAISS_INDEX_FILE,
    CodeIndexCacheError,
    CodeIndexConfig,
    CodeIndexSDK,
)
from gaia.utils.hashing import sha256_file

DIM = 8


def _faiss_bytes(vectors, fourcc=b"IxF2", metric_code=1):
    n, d = vectors.shape
    header = struct.pack("<iqqq?i", d, n, 1 << 20, 1 << 20, True, metric_code)
    return (
        fourcc
        + header
        + struct.pack("<Q", n * d)
        + np.ascontiguousarray(vectors, "<f4").tobytes()
    )


def _chunk(i):
    return {
        "chunk_type": "code",
        "content": f"def f{i}(): return {i}",
        "file_path": f"m{i}.py",
        "language": "python",
        "start_line": 1,
        "end_line": 1,
        "symbol_name": f"f{i}",
        "symbol_type": "function",
        "docstring": None,
        "imports": [],
    }


@pytest.fixture
def legacy_cache(tmp_path):
    """A cache exactly as the faiss-era SDK left it: metadata + index.faiss."""
    repo = tmp_path / "repo"
    repo.mkdir()
    sdk = CodeIndexSDK(CodeIndexConfig(repo_path=str(repo), cache_dir=str(tmp_path)))
    vectors = np.random.default_rng(0).standard_normal((3, DIM)).astype(np.float32)
    sdk._cache_dir.mkdir(parents=True)
    legacy = sdk._cache_dir / LEGACY_FAISS_INDEX_FILE
    legacy.write_bytes(_faiss_bytes(vectors))
    meta = {
        "version": _CACHE_VERSION,
        "embedding_model": sdk.config.embedding_model,
        "embedding_dim": DIM,
        "file_hashes": {},
        "chunks": [_chunk(i) for i in range(3)],
        "created_at": 0.0,
        "index_sha256": sha256_file(legacy),
    }
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")
    return sdk, vectors, legacy


def _fresh(sdk):
    """A new SDK over the same cache, as the next process would build."""
    return CodeIndexSDK(sdk.config)


def test_a_legacy_index_is_reported_as_indexed(legacy_cache):
    sdk, _vectors, _legacy = legacy_cache
    assert sdk.is_indexed()


def test_a_legacy_index_converts_without_re_embedding(legacy_cache):
    sdk, vectors, legacy = legacy_cache

    assert sdk._ensure_index_loaded() is True

    assert sdk._embedder is None  # nothing was embedded
    converted = sdk._cache_dir / INDEX_FILE
    assert converted.exists() and not legacy.exists()
    np.testing.assert_array_equal(sdk._vector_index.vectors, vectors)
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    assert meta["index_sha256"] == sha256_file(converted)
    assert len(meta["chunks"]) == 3


def test_the_converted_index_loads_on_the_next_start(legacy_cache):
    sdk, vectors, _legacy = legacy_cache
    sdk._ensure_index_loaded()

    again = _fresh(sdk)
    assert again._ensure_index_loaded() is True
    np.testing.assert_array_equal(again._vector_index.vectors, vectors)
    assert again.get_status()["indexed"] is True


def test_search_ranks_the_same_before_and_after_conversion(legacy_cache):
    sdk, vectors, _legacy = legacy_cache
    sdk._ensure_index_loaded()
    query = vectors[2:3] + 0.01
    sdk._load_embedder = lambda: None
    sdk._encode_texts = lambda _texts: query

    results = sdk.search("f2", top_k=3)

    assert [r.chunk.symbol_name for r in results][0] == "f2"
    expected = np.argsort(((vectors - query) ** 2).sum(axis=1))
    assert [r.chunk.symbol_name for r in results] == [f"f{i}" for i in expected]


def test_a_legacy_index_that_fails_its_checksum_is_kept_and_reported(legacy_cache):
    sdk, vectors, legacy = legacy_cache
    legacy.write_bytes(_faiss_bytes(vectors + 1))

    with pytest.raises(CodeIndexCacheError, match="does not match its metadata"):
        sdk._ensure_index_loaded()

    assert legacy.exists()
    assert not (sdk._cache_dir / INDEX_FILE).exists()


@pytest.mark.parametrize(
    "damage",
    [
        lambda b: b[: len(b) // 2],
        lambda b: b"",
        lambda b: np.random.default_rng(3).bytes(len(b)),
    ],
    ids=["truncated", "empty", "garbage"],
)
def test_a_damaged_legacy_index_raises_and_is_kept(legacy_cache, damage):
    sdk, _vectors, legacy = legacy_cache
    legacy.write_bytes(damage(legacy.read_bytes()))

    with pytest.raises(RuntimeError, match="Failed to load the code index"):
        sdk._ensure_index_loaded()

    assert legacy.exists()
    assert not (sdk._cache_dir / INDEX_FILE).exists()


def test_a_legacy_index_of_the_wrong_size_is_reported(legacy_cache):
    sdk, _vectors, legacy = legacy_cache
    four = np.ones((4, DIM), dtype=np.float32)
    legacy.write_bytes(_faiss_bytes(four))
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    meta["index_sha256"] = sha256_file(legacy)
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")

    with pytest.raises(CodeIndexCacheError, match="4 vectors"):
        sdk._ensure_index_loaded()
    assert legacy.exists()


def test_a_legacy_inner_product_index_is_refused(legacy_cache):
    sdk, vectors, legacy = legacy_cache
    legacy.write_bytes(_faiss_bytes(vectors, fourcc=b"IxFI", metric_code=0))
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    meta["index_sha256"] = sha256_file(legacy)
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")

    with pytest.raises(CodeIndexCacheError, match="not an L2 index"):
        sdk._ensure_index_loaded()
    assert legacy.exists()


def test_a_new_index_wins_over_a_leftover_legacy_file(legacy_cache):
    sdk, vectors, legacy = legacy_cache
    sdk._ensure_index_loaded()
    legacy.write_bytes(b"left behind by a crash")

    again = _fresh(sdk)
    assert again._ensure_index_loaded() is True
    np.testing.assert_array_equal(again._vector_index.vectors, vectors)


def test_a_save_removes_the_legacy_file(legacy_cache):
    sdk, vectors, legacy = legacy_cache
    sdk._save_atomic(sdk._build_flat_index(vectors), {"chunks": []})
    assert not legacy.exists()
    assert (sdk._cache_dir / INDEX_FILE).exists()


def test_an_undeletable_legacy_file_does_not_fail_the_conversion(
    legacy_cache, monkeypatch, caplog
):
    sdk, vectors, legacy = legacy_cache
    real_unlink = type(legacy).unlink

    def refuse(path, *args, **kwargs):
        if path == legacy:
            raise PermissionError("in use by another program")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(type(legacy), "unlink", refuse)

    assert sdk._ensure_index_loaded() is True
    np.testing.assert_array_equal(sdk._vector_index.vectors, vectors)
    assert (sdk._cache_dir / INDEX_FILE).exists()
    assert "could not delete" in caplog.text


def _write_meta_sha(sdk, path):
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    meta["index_sha256"] = sha256_file(path)
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")


def test_an_older_gaia_rewriting_index_faiss_is_picked_up_not_re_embedded(
    legacy_cache,
):
    """Two GAIA versions sharing one cache must not re-embed each other forever."""
    sdk, _vectors, legacy = legacy_cache
    sdk._ensure_index_loaded()  # we convert: index.npy, legacy removed
    newer = np.random.default_rng(9).standard_normal((3, DIM)).astype(np.float32)
    legacy.write_bytes(_faiss_bytes(newer))  # the older GAIA re-indexes
    _write_meta_sha(sdk, legacy)

    again = _fresh(sdk)
    assert again._ensure_index_loaded() is True

    np.testing.assert_array_equal(again._vector_index.vectors, newer)
    converted = sdk._cache_dir / INDEX_FILE
    assert not legacy.exists()
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    assert meta["index_sha256"] == sha256_file(converted)


def test_when_neither_file_matches_the_metadata_both_are_kept(legacy_cache):
    sdk, vectors, legacy = legacy_cache
    sdk._ensure_index_loaded()
    legacy.write_bytes(_faiss_bytes(vectors + 1))
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    meta["index_sha256"] = "0" * 64
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")

    with pytest.raises(CodeIndexCacheError, match="does not match its metadata"):
        _fresh(sdk)._ensure_index_loaded()
    assert legacy.exists() and (sdk._cache_dir / INDEX_FILE).exists()


def test_a_cache_that_cannot_be_written_still_serves_the_verified_index(
    legacy_cache, monkeypatch, caplog
):
    sdk, vectors, legacy = legacy_cache
    meta_before = sdk._meta_path.read_bytes()

    def read_only(*_args, **_kwargs):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(sdk, "_save_atomic", read_only)

    assert sdk._ensure_index_loaded() is True
    np.testing.assert_array_equal(sdk._vector_index.vectors, vectors)
    assert str(legacy) in caplog.text and "read-only file system" in caplog.text
    assert legacy.exists()
    assert sdk._meta_path.read_bytes() == meta_before
    assert sdk._metadata["index_sha256"] == sha256_file(legacy)


def test_a_conversion_failure_that_is_not_an_os_error_propagates(
    legacy_cache, monkeypatch
):
    sdk, _vectors, _legacy = legacy_cache

    def broken(*_args, **_kwargs):
        raise ValueError("bug in the writer")

    monkeypatch.setattr(sdk, "_save_atomic", broken)

    with pytest.raises(ValueError, match="bug in the writer"):
        sdk._ensure_index_loaded()


def test_another_process_converting_first_is_followed(legacy_cache, monkeypatch):
    """index.faiss vanishes between our existence check and our read."""
    import gaia.code_index.sdk as sdk_mod

    sdk, vectors, legacy = legacy_cache
    real_sha = sdk_mod._file_sha256
    raced = []

    def sha_after_a_rival_converts(path):
        if path == legacy and not raced:
            raced.append(True)
            _fresh(sdk)._ensure_index_loaded()  # the rival converts and deletes
        return real_sha(path)

    monkeypatch.setattr(sdk_mod, "_file_sha256", sha_after_a_rival_converts)

    assert sdk._ensure_index_loaded() is True
    assert raced and not legacy.exists()
    np.testing.assert_array_equal(sdk._vector_index.vectors, vectors)


def test_a_rival_converting_during_our_conversion_is_harmless(
    legacy_cache, monkeypatch
):
    """We read index.faiss, then a rival converts and deletes it before we write."""
    import gaia.code_index.sdk as sdk_mod

    sdk, vectors, legacy = legacy_cache
    real_read = sdk_mod.read_faiss_flat_index

    raced = []

    def read_then_rival_converts(path):
        index = real_read(path)
        if not raced:
            raced.append(True)
            _fresh(sdk)._ensure_index_loaded()
        return index

    monkeypatch.setattr(sdk_mod, "read_faiss_flat_index", read_then_rival_converts)

    assert sdk._ensure_index_loaded() is True
    assert raced
    np.testing.assert_array_equal(sdk._vector_index.vectors, vectors)
    assert not legacy.exists()
    again = _fresh(sdk)
    assert again._ensure_index_loaded() is True
    np.testing.assert_array_equal(again._vector_index.vectors, vectors)
