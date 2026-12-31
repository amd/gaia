# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A code index whose files don't belong together fails loudly (#3540).

Search used to return [] (count mismatch) or confidently wrong hits (same
count, wrong metadata) while get_status reported the cache as indexed.
"""

import hashlib
import json
import os
import pathlib
import shutil
import threading

import pytest

np = pytest.importorskip("numpy")

from gaia.code_index.sdk import (  # noqa: E402
    CodeIndexCacheError,
    CodeIndexConfig,
    CodeIndexSDK,
)

DIM = 16


def _vector(text: str) -> list:
    seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:4], "little")
    return np.random.default_rng(seed).random(DIM).astype("float32").tolist()


def _sdk(repo, cache, embedded=None):
    sdk = CodeIndexSDK(CodeIndexConfig(repo_path=str(repo), cache_dir=str(cache)))
    sdk._load_embedder = lambda: None

    def embed(batch):
        if embedded is not None:
            embedded.extend(batch)
        return [_vector(t) for t in batch]

    sdk._embed_batch_call = embed
    return sdk


def _repo(root, name, functions):
    repo = root / name
    repo.mkdir()
    for fname, body in functions.items():
        (repo / f"{fname}.py").write_text(
            f"def {fname}():\n    {body}\n", encoding="utf-8"
        )
    return repo


@pytest.fixture
def cache(tmp_path):
    return tmp_path / "cache"


@pytest.fixture
def repo(tmp_path):
    return _repo(
        tmp_path,
        "repo",
        {"clock_divider": "return 'divide the clock'", "uart": "return 'serial'"},
    )


def _built(repo, cache):
    sdk = _sdk(repo, cache)
    sdk.index_repository()
    return sdk


def test_a_fresh_index_is_fingerprinted_and_searchable(repo, cache):
    sdk = _built(repo, cache)
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    assert (
        meta["index_sha256"] == hashlib.sha256(sdk._index_path.read_bytes()).hexdigest()
    )

    fresh = _sdk(repo, cache)
    status = fresh.get_status()
    assert status["indexed"] is True
    assert "error" not in status
    assert fresh.search("clock divider")


def test_same_size_metadata_from_another_index_is_caught(tmp_path, repo, cache):
    sdk = _built(repo, cache)
    other = _repo(tmp_path, "other", {"alpha": "return 1", "beta": "return 2"})
    other_sdk = _built(other, cache)
    other_meta = json.loads(other_sdk._meta_path.read_text(encoding="utf-8"))
    assert len(other_meta["chunks"]) == len(
        json.loads(sdk._meta_path.read_text(encoding="utf-8"))["chunks"]
    )
    shutil.copyfile(other_sdk._meta_path, sdk._meta_path)

    fresh = _sdk(repo, cache)
    with pytest.raises(CodeIndexCacheError, match="re-index|Re-index"):
        fresh.search("clock divider")

    status = _sdk(repo, cache).get_status()
    assert status["indexed"] is False
    assert str(sdk._cache_dir) in status["error"]
    assert "Re-index" in status["error"]


def test_a_count_mismatch_raises_instead_of_returning_nothing(repo, cache):
    sdk = _built(repo, cache)
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    meta["chunks"] = meta["chunks"][:1]
    del meta["index_sha256"]
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")

    with pytest.raises(CodeIndexCacheError, match="vectors but the metadata"):
        _sdk(repo, cache).search("clock divider")
    assert _sdk(repo, cache).get_status()["indexed"] is False


def test_a_tampered_index_file_is_caught(repo, cache):
    sdk = _built(repo, cache)
    data = bytearray(sdk._index_path.read_bytes())
    data[-1] ^= 0xFF
    sdk._index_path.write_bytes(bytes(data))

    with pytest.raises(CodeIndexCacheError, match="does not match its metadata"):
        _sdk(repo, cache).search("uart")


def test_a_crash_between_the_two_renames_is_caught(repo, cache, monkeypatch):
    _built(repo, cache)
    # Same chunk count, different content: only a fingerprint can tell.
    (repo / "uart.py").write_text("def uart():\n    return 'rs232'\n", "utf-8")

    real_replace = os.replace
    calls = []

    def crash_on_second(source, target):
        calls.append(pathlib.Path(source).name)
        if len(calls) == 2:
            raise OSError("simulated crash")
        return real_replace(source, target)

    monkeypatch.setattr(os, "replace", crash_on_second)
    with pytest.raises(OSError, match="simulated crash"):
        _sdk(repo, cache).index_repository()
    monkeypatch.setattr(os, "replace", real_replace)

    assert calls[0].endswith(".json"), "metadata must be published first"
    with pytest.raises(CodeIndexCacheError):
        _sdk(repo, cache).search("uart")


def test_a_reindex_waits_for_a_search_reading_the_index(repo, cache):
    """Windows refuses to rename over a file a search has open."""
    sdk = _built(repo, cache)
    (repo / "uart.py").write_text("def uart():\n    return 'rs232'\n", "utf-8")
    # pylint: disable-next=consider-using-with
    readers = [open(p, "rb") for p in (sdk._meta_path, sdk._index_path)]
    for reader in readers:
        threading.Timer(0.2, reader.close).start()

    _sdk(repo, cache).index_repository()

    assert _sdk(repo, cache).search("uart")


def test_reindexing_repairs_an_inconsistent_cache(tmp_path, repo, cache):
    sdk = _built(repo, cache)
    other = _repo(tmp_path, "other", {"alpha": "return 1", "beta": "return 2"})
    shutil.copyfile(_built(other, cache)._meta_path, sdk._meta_path)

    embedded = []
    repair = _sdk(repo, cache, embedded)
    repair.index_repository()

    assert embedded, "nothing from the inconsistent cache may be reused"
    status = _sdk(repo, cache).get_status()
    assert status["indexed"] is True
    loaded = _sdk(repo, cache)
    assert loaded._ensure_index_loaded()
    for row, chunk_dict in enumerate(loaded._metadata["chunks"]):
        text = loaded._chunk_to_embed_text(loaded._dict_to_chunk(chunk_dict))
        np.testing.assert_array_equal(
            loaded._vector_index.reconstruct(row), np.float32(_vector(text))
        )


def test_an_unchanged_reindex_still_reuses_embeddings(repo, cache):
    _built(repo, cache)
    embedded = []
    _sdk(repo, cache, embedded).index_repository()
    assert embedded == []


def test_a_cache_written_before_fingerprints_still_loads(repo, cache):
    sdk = _built(repo, cache)
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    del meta["index_sha256"]
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert _sdk(repo, cache).get_status()["indexed"] is True
    assert _sdk(repo, cache).search("uart")


def test_no_index_is_still_not_an_error(repo, cache):
    sdk = _sdk(repo, cache)
    assert sdk.search("anything") == []
    status = sdk.get_status()
    assert status["indexed"] is False
    assert "error" not in status


@pytest.mark.parametrize(
    "damage, reason",
    [
        ("missing-index", "vector index"),
        ("missing-metadata", "metadata.json"),
        ("truncated", "metadata.json"),
        ("empty", "metadata.json"),
        ("invalid-utf8", "metadata.json"),
        ("non-object", "metadata.json"),
        ("old-version", "version"),
        ("null-chunks", "chunks"),
        ("broken-row", "chunks"),
        ("null-hashes", "file_hashes"),
    ],
)
def test_an_incomplete_cache_reports_the_problem_and_rebuilds(
    repo, cache, damage, reason
):
    built = _built(repo, cache)
    expected = _sdk(repo, cache).search("uart")
    assert expected
    path = built._meta_path
    if damage == "missing-index":
        built._index_path.unlink()
    elif damage == "missing-metadata":
        path.unlink()
    elif damage in {"old-version", "null-chunks", "broken-row", "null-hashes"}:
        meta = json.loads(path.read_text(encoding="utf-8"))
        if damage == "old-version":
            meta["version"] -= 1
        elif damage == "broken-row":
            meta["chunks"][0] = None
        elif damage == "null-hashes":
            meta["file_hashes"] = None
        else:
            meta["chunks"] = None
        path.write_text(json.dumps(meta), encoding="utf-8")
    else:
        path.write_bytes(
            {
                "truncated": b'{"version":',
                "empty": b"",
                "invalid-utf8": b"\xff",
                "non-object": b"[]",
            }[damage]
        )

    fresh = _sdk(repo, cache)
    with pytest.raises(CodeIndexCacheError, match=reason) as failure:
        fresh.search("uart")
    status = fresh.get_status()
    assert status["indexed"] is False
    assert status["error"] == str(failure.value)
    assert "Re-index" in status["error"]
    assert "rebuild_index" in status["error"]

    fresh.index_repository()
    assert _sdk(repo, cache).search("uart") == expected


@pytest.mark.parametrize(
    "change", [{"file_path": None}, {"chunk_type": "other"}, {"missing": "content"}]
)
def test_invalid_chunk_records_report_a_cache_error(repo, cache, change):
    sdk = _built(repo, cache)
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    chunk = meta["chunks"][0]
    if "missing" in change:
        del chunk[change["missing"]]
    else:
        chunk.update(change)
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")

    with pytest.raises(CodeIndexCacheError, match="invalid record"):
        _sdk(repo, cache).search("uart")
    fresh = _sdk(repo, cache)
    fresh.index_repository()
    assert fresh.search("uart")


def test_older_caches_can_omit_optional_fields(repo, cache):
    sdk = _built(repo, cache)
    meta = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    del meta["file_hashes"]
    for chunk in meta["chunks"]:
        del chunk["chunk_type"]
    sdk._meta_path.write_text(json.dumps(meta), encoding="utf-8")

    fresh = _sdk(repo, cache)
    status = fresh.get_status()
    assert status["indexed"] is True
    assert status["code_chunks"] == status["total_chunks"] > 0
    assert fresh.search("uart")


@pytest.mark.parametrize("operation", ["read_text", "stat", "open"])
def test_a_read_error_must_not_trigger_a_rebuild(repo, cache, monkeypatch, operation):
    sdk = _built(repo, cache)
    path = sdk._meta_path if operation == "read_text" else sdk._index_path
    original = open if operation == "open" else getattr(pathlib.Path, operation)
    before = (sdk._meta_path.read_bytes(), sdk._index_path.read_bytes())

    def denied(target, *args, **kwargs):
        if target == path:
            raise PermissionError("cache file is busy")
        return original(target, *args, **kwargs)

    embedded = []
    fresh = _sdk(repo, cache, embedded)
    with monkeypatch.context() as patch:
        if operation == "open":
            # The stat and checksum succeeded. Opening the vectors now fails.
            patch.setattr("gaia.utils.vector_index.open", denied, raising=False)
        else:
            patch.setattr(pathlib.Path, operation, denied)
        message = fresh.get_status()["error"]
        assert "cache file is busy" in message
        assert "clear_index" not in message
        with pytest.raises(RuntimeError, match="cache file is busy"):
            fresh.search("uart")
        with pytest.raises(RuntimeError, match="cache file is busy"):
            fresh.index_repository()
    assert not embedded
    assert (sdk._meta_path.read_bytes(), sdk._index_path.read_bytes()) == before


def test_status_and_search_agree(repo, cache):
    """Whatever get_status says, search must not contradict it."""
    sdk = _built(repo, cache)
    sdk._index_path.write_bytes(sdk._index_path.read_bytes()[:-8])

    status = _sdk(repo, cache).get_status()
    assert status["indexed"] is False
    with pytest.raises(RuntimeError):
        _sdk(repo, cache).search("uart")


@pytest.mark.parametrize("damage", ["one-row", "all-rows", "truncated-vectors"])
@pytest.mark.parametrize("warm", [False, True])
def test_reindex_repairs_missing_chunks_from_source(repo, cache, damage, warm):
    sdk = _built(repo, cache)
    original = json.loads(sdk._meta_path.read_text(encoding="utf-8"))
    if damage == "truncated-vectors":
        sdk._index_path.write_bytes(sdk._index_path.read_bytes()[:16])
    else:
        broken = dict(
            original, chunks=original["chunks"][1:] if damage == "one-row" else []
        )
        sdk._meta_path.write_text(json.dumps(broken), encoding="utf-8")

    with pytest.raises(RuntimeError):
        _sdk(repo, cache).search("clock divider")

    repair = sdk if warm else _sdk(repo, cache)
    repair.index_repository()
    loaded = _sdk(repo, cache)
    assert loaded._ensure_index_loaded()
    assert loaded._metadata["chunks"] == original["chunks"]
    for i, chunk in enumerate(original["chunks"]):
        text = loaded._chunk_to_embed_text(loaded._dict_to_chunk(chunk))
        np.testing.assert_array_equal(
            loaded._vector_index.reconstruct(i), np.float32(_vector(text))
        )


def test_reindex_reuses_rows_from_the_same_generation(repo, cache):
    warm = _built(repo, cache)
    (repo / "clock_divider.py").write_text(
        "def new_clock(): return 100\n", encoding="utf-8"
    )
    newer = _built(repo, cache)
    expected = newer._metadata["chunks"]
    warm.index_repository()
    actual = warm._metadata["chunks"]
    assert sorted(c["content"] for c in actual) == sorted(
        c["content"] for c in expected
    )
    for row, chunk in enumerate(actual):
        text = warm._chunk_to_embed_text(warm._dict_to_chunk(chunk))
        np.testing.assert_array_equal(
            warm._vector_index.reconstruct(row), np.float32(_vector(text))
        )


def test_replacement_between_checksum_and_load_forces_rebuild(repo, cache, monkeypatch):
    import gaia.code_index.sdk as module

    sdk = _built(repo, cache)
    replacement = cache / "replacement.npy"
    np.save(replacement, sdk._vector_index.vectors[::-1])
    digest = module._file_sha256

    def replace_after_hash(path):
        result = digest(path)
        if path == sdk._index_path and replacement.exists():
            os.replace(replacement, path)
        return result

    monkeypatch.setattr(module, "_file_sha256", replace_after_hash)
    embedded = []
    _sdk(repo, cache, embedded).index_repository()
    assert not replacement.exists()
    assert embedded
    loaded = _sdk(repo, cache)
    assert loaded._ensure_index_loaded()
    for row, chunk in enumerate(loaded._metadata["chunks"]):
        text = loaded._chunk_to_embed_text(loaded._dict_to_chunk(chunk))
        np.testing.assert_array_equal(
            loaded._vector_index.reconstruct(row), np.float32(_vector(text))
        )
