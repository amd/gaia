# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""FlatIndex returns what faiss's flat indexes returned, and reads their files.

The expected values marked "faiss 1.13.2" were produced by
``faiss.IndexFlatL2`` / ``faiss.IndexFlatIP`` over the same vectors; the last
two tests re-check against a live faiss when one happens to be installed.
"""

import struct

import numpy as np
import pytest

from gaia.utils import vector_index
from gaia.utils.vector_index import (
    METRIC_INNER_PRODUCT,
    METRIC_L2,
    FlatIndex,
    read_faiss_flat_index,
)

F32_MAX = np.finfo(np.float32).max


def _index(vectors, metric=METRIC_L2):
    vectors = np.asarray(vectors, dtype=np.float32)
    index = FlatIndex(vectors.shape[1], metric)
    index.add(vectors)
    return index


def _faiss_bytes(vectors, metric):
    """A flat index file laid out exactly as ``faiss.write_index`` writes one."""
    vectors = np.ascontiguousarray(vectors, dtype="<f4")
    n, d = vectors.shape
    fourcc = b"IxF2" if metric == METRIC_L2 else b"IxFI"
    metric_code = 1 if metric == METRIC_L2 else 0
    header = struct.pack("<iqqq?i", d, n, 1 << 20, 1 << 20, True, metric_code)
    return fourcc + header + struct.pack("<Q", n * d) + vectors.tobytes()


def _exact_scores(data, query, metric):
    data64, q64 = data.astype(np.float64), query.astype(np.float64)
    if metric == METRIC_L2:
        return ((data64 - q64) ** 2).sum(axis=1)
    return data64 @ q64


# --- scores, ordering, padding ----------------------------------------------


def test_l2_returns_squared_distances_ascending():
    index = _index([[0, 0], [3, 4], [1, 0]])
    scores, ids = index.search([[0, 0]], 3)
    assert ids.tolist() == [[0, 2, 1]]
    assert scores.tolist() == [[0.0, 1.0, 25.0]]
    assert scores.dtype == np.float32 and ids.dtype == np.int64


def test_inner_product_returns_scores_descending():
    index = _index([[1, 0], [0.6, 0.8], [-1, 0]], METRIC_INNER_PRODUCT)
    scores, ids = index.search([[1, 0]], 3)
    assert ids.tolist() == [[0, 1, 2]]
    np.testing.assert_allclose(scores, [[1.0, 0.6, -1.0]], rtol=1e-6)


@pytest.mark.parametrize(
    "metric,pad", [(METRIC_L2, F32_MAX), (METRIC_INNER_PRODUCT, -F32_MAX)]
)
def test_k_past_the_index_pads_like_faiss(metric, pad):
    index = _index(np.eye(3), metric)
    scores, ids = index.search(np.eye(3)[:1], 5)
    assert ids[0, 3:].tolist() == [-1, -1]
    assert scores[0, 3:].tolist() == [pad, pad]
    assert sorted(ids[0, :3].tolist()) == [0, 1, 2]


@pytest.mark.parametrize(
    "metric,pad", [(METRIC_L2, F32_MAX), (METRIC_INNER_PRODUCT, -F32_MAX)]
)
def test_an_empty_index_returns_only_padding(metric, pad):
    scores, ids = FlatIndex(4, metric).search(np.ones((2, 4)), 3)
    assert ids.tolist() == [[-1] * 3] * 2
    assert scores.tolist() == [[pad] * 3] * 2


@pytest.mark.parametrize("k", [0, -1])
def test_k_below_one_is_refused(k):
    with pytest.raises(ValueError, match="k must be >= 1"):
        _index(np.eye(2)).search(np.eye(2), k)


def test_a_query_of_the_wrong_width_is_refused():
    with pytest.raises(ValueError, match="shape"):
        _index(np.eye(4)).search(np.ones((1, 3)), 1)


def test_vectors_of_the_wrong_width_are_refused():
    index = _index(np.eye(4))
    with pytest.raises(ValueError, match="shape"):
        index.add(np.ones((2, 5)))
    assert index.ntotal == 4


@pytest.mark.parametrize("bad", [0, -3])
def test_a_zero_or_negative_dimension_is_refused(bad):
    with pytest.raises(ValueError, match="dimension"):
        FlatIndex(bad)


def test_an_unknown_metric_is_refused():
    with pytest.raises(ValueError, match="metric"):
        FlatIndex(4, "cosine")


def test_float64_and_single_vectors_are_accepted():
    index = FlatIndex(3, METRIC_INNER_PRODUCT)
    index.add(np.array([1.0, 0.0, 0.0]))
    index.add(np.array([[0.0, 1.0, 0.0]], dtype=np.float64))
    scores, ids = index.search(np.array([0.0, 1.0, 0.0]), 1)
    assert ids.tolist() == [[1]]
    assert scores.tolist() == [[1.0]]


# --- ties: the order faiss's single-query search gives ----------------------

TIE_DATA = np.zeros((10, 4), dtype=np.float32)
TIE_DATA[:, 0] = [1, 2, 2, 2, 3, 3, 1, 2, 3, 2]
TIE_QUERY = np.array([[1, 0, 0, 0]], dtype=np.float32)


@pytest.mark.parametrize(
    "k,expected",
    [  # faiss 1.13.2
        (1, [0]),
        (3, [0, 6, 1]),
        (7, [0, 6, 1, 2, 3, 7, 9]),
        (10, [0, 6, 1, 2, 3, 7, 9, 4, 5, 8]),
    ],
)
def test_l2_ties_rank_the_lower_position_first(k, expected):
    _, ids = _index(TIE_DATA).search(TIE_QUERY, k)
    assert ids[0].tolist() == expected


@pytest.mark.parametrize(
    "k,expected",
    [  # faiss 1.13.2
        (1, [4]),
        (2, [5, 4]),
        (3, [8, 5, 4]),
        (7, [8, 5, 4, 7, 3, 2, 1]),
        (10, [8, 5, 4, 9, 7, 3, 2, 1, 6, 0]),
    ],
)
def test_inner_product_ties_list_the_higher_position_first(k, expected):
    _, ids = _index(TIE_DATA, METRIC_INNER_PRODUCT).search(TIE_QUERY, k)
    assert ids[0].tolist() == expected


def test_a_tie_at_the_last_slot_keeps_the_lower_positions():
    data = np.zeros((6, 2), dtype=np.float32)
    data[:, 0] = [5, 1, 1, 1, 1, 0]
    _, ids = _index(data).search([[1, 0]], 3)
    assert ids[0].tolist() == [1, 2, 3]


# --- agreement with an exact float64 reference ------------------------------


@pytest.mark.parametrize("metric", [METRIC_L2, METRIC_INNER_PRODUCT])
@pytest.mark.parametrize("n", [5, 300, vector_index._FULL_SORT_MAX + 500])
def test_ranking_matches_exact_scores(metric, n):
    rng = np.random.default_rng(n)
    data = rng.standard_normal((n, 32)).astype(np.float32)
    queries = rng.standard_normal((25, 32)).astype(np.float32)
    k = min(20, n)
    index = _index(data, metric)
    batch_scores, batch_ids = index.search(queries, k)
    for row, query in enumerate(queries):
        exact = _exact_scores(data, query, metric)
        order = np.argsort(exact if metric == METRIC_L2 else -exact, kind="stable")
        single_scores, single_ids = index.search(query, k)
        assert single_ids[0].tolist() == order[:k].tolist()
        assert batch_ids[row].tolist() == order[:k].tolist()
        np.testing.assert_allclose(
            single_scores[0], exact[order[:k]], rtol=1e-4, atol=1e-4
        )
        # A batch runs one matrix product, so float32 rounding may differ.
        np.testing.assert_allclose(batch_scores[row], single_scores[0], rtol=1e-5)


def test_a_query_batch_larger_than_one_block_matches_single_queries(monkeypatch):
    monkeypatch.setattr(vector_index, "_SCORE_BLOCK_ELEMENTS", 64)
    rng = np.random.default_rng(7)
    data = rng.standard_normal((40, 8)).astype(np.float32)
    queries = rng.standard_normal((9, 8)).astype(np.float32)
    index = _index(data)
    _, batch_ids = index.search(queries, 4)
    for row, query in enumerate(queries):
        assert batch_ids[row].tolist() == index.search(query, 4)[1][0].tolist()


def test_l2_distance_is_never_negative():
    vec = np.full((1, 64), 1e3, dtype=np.float32)
    scores, _ = _index(vec).search(vec, 1)
    assert scores[0, 0] >= 0.0


# --- mutation -----------------------------------------------------------------


def test_one_at_a_time_adds_match_a_bulk_add():
    rng = np.random.default_rng(3)
    data = rng.standard_normal((100, 16)).astype(np.float32)
    grown = FlatIndex(16)
    for vec in data:
        grown.add(vec.reshape(1, -1))
    bulk = _index(data)
    assert grown.ntotal == 100
    np.testing.assert_array_equal(grown.vectors, data)
    for a, b in zip(grown.search(data[:5], 7), bulk.search(data[:5], 7)):
        np.testing.assert_array_equal(a, b)


def test_remove_shifts_later_vectors_down():
    data = np.eye(4, dtype=np.float32)
    index = _index(data)
    index.remove([1])
    assert index.ntotal == 3
    np.testing.assert_array_equal(index.vectors, data[[0, 2, 3]])
    assert index.search(data[3], 1)[1].tolist() == [[2]]


def test_removing_the_last_vector_leaves_an_empty_index():
    index = _index([[1.0, 2.0]])
    index.remove([0])
    assert index.ntotal == 0
    assert index.search([[1.0, 2.0]], 1)[1].tolist() == [[-1]]


@pytest.mark.parametrize("position", [-1, 3])
def test_removing_a_position_out_of_range_raises_and_changes_nothing(position):
    index = _index(np.eye(3))
    with pytest.raises(IndexError):
        index.remove([position])
    assert index.ntotal == 3


def test_reset_empties_the_index():
    index = _index(np.eye(3))
    index.reset()
    assert index.ntotal == 0 and index.vectors.shape == (0, 3)


def test_reconstruct_returns_copies():
    data = np.eye(3, dtype=np.float32)
    index = _index(data)
    vec = index.reconstruct(1)
    vec[:] = 9
    np.testing.assert_array_equal(index.reconstruct(1), data[1])
    np.testing.assert_array_equal(index.reconstruct_n(1, 2), data[1:])
    with pytest.raises(IndexError):
        index.reconstruct(3)
    with pytest.raises(IndexError):
        index.reconstruct_n(2, 2)


def test_vectors_view_is_read_only():
    index = _index(np.eye(2))
    with pytest.raises(ValueError):
        index.vectors[0, 0] = 5


def test_copy_is_independent():
    index = _index(np.eye(2))
    clone = index.copy()
    clone.add(np.ones((1, 2)))
    assert index.ntotal == 2 and clone.ntotal == 3
    assert clone.metric == index.metric


def test_a_snapshot_survives_later_adds_to_its_source():
    index = _index(np.eye(4)[:2])
    snapshot = index.vectors
    index.add(np.eye(4)[2:])
    index.add(np.ones((20, 4)))
    np.testing.assert_array_equal(snapshot, np.eye(4, dtype=np.float32)[:2])


# --- .npy persistence ---------------------------------------------------------


def test_save_and_load_round_trip(tmp_path):
    rng = np.random.default_rng(11)
    index = _index(rng.standard_normal((7, 5)), METRIC_INNER_PRODUCT)
    path = tmp_path / "index.tmp.npy"
    index.save(path)
    assert path.exists() and not (tmp_path / "index.tmp.npy.npy").exists()
    loaded = FlatIndex.load(path, METRIC_INNER_PRODUCT)
    assert loaded.metric == METRIC_INNER_PRODUCT
    np.testing.assert_array_equal(loaded.vectors, index.vectors)


def test_an_empty_index_round_trips(tmp_path):
    path = tmp_path / "index.npy"
    FlatIndex(6).save(path)
    loaded = FlatIndex.load(path)
    assert loaded.ntotal == 0 and loaded.d == 6


def _saved(tmp_path):
    path = tmp_path / "index.npy"
    _index(np.random.default_rng(0).standard_normal((50, 8))).save(path)
    return path


@pytest.mark.parametrize(
    "damage",
    [
        lambda p: p.write_bytes(p.read_bytes()[: len(p.read_bytes()) // 2]),
        lambda p: p.write_bytes(b""),
        lambda p: p.write_bytes(np.random.default_rng(1).bytes(p.stat().st_size)),
        lambda p: p.write_bytes(b"PK\x03\x04" + b"\x00" * 60),
    ],
    ids=["truncated", "empty", "garbage", "zip-magic"],
)
def test_a_damaged_index_file_raises_value_error(tmp_path, damage):
    path = _saved(tmp_path)
    damage(path)
    with pytest.raises(ValueError):
        FlatIndex.load(path)


@pytest.mark.parametrize(
    "array,match",
    [
        (np.zeros((3, 4), dtype=np.float64), "float64"),
        (np.zeros(4, dtype=np.float32), "2-D"),
        (np.zeros((3, 0), dtype=np.float32), "zero-width"),
    ],
)
def test_a_well_formed_npy_of_the_wrong_shape_or_type_raises(tmp_path, array, match):
    path = tmp_path / "index.npy"
    np.save(path, array)
    with pytest.raises(ValueError, match=match):
        FlatIndex.load(path)


def test_a_pickled_npy_is_never_unpickled(tmp_path):
    path = tmp_path / "index.npy"
    np.save(path, np.array([{"x": 1}], dtype=object), allow_pickle=True)
    with pytest.raises(ValueError):
        FlatIndex.load(path)


def test_a_missing_file_raises_os_error(tmp_path):
    with pytest.raises(OSError):
        FlatIndex.load(tmp_path / "absent.npy")


# --- reading faiss's own files ----------------------------------------------


@pytest.mark.parametrize("metric", [METRIC_L2, METRIC_INNER_PRODUCT])
def test_a_faiss_flat_index_file_is_read_exactly(tmp_path, metric):
    data = np.random.default_rng(5).standard_normal((9, 6)).astype(np.float32)
    path = tmp_path / "index.faiss"
    path.write_bytes(_faiss_bytes(data, metric))
    index = read_faiss_flat_index(path)
    assert index.metric == metric and index.d == 6 and index.ntotal == 9
    np.testing.assert_array_equal(index.vectors, data)


def test_an_empty_faiss_flat_index_file_is_read(tmp_path):
    path = tmp_path / "index.faiss"
    path.write_bytes(_faiss_bytes(np.zeros((0, 4), dtype=np.float32), METRIC_L2))
    index = read_faiss_flat_index(path)
    assert index.ntotal == 0 and index.d == 4


def _faiss_file(tmp_path):
    data = np.random.default_rng(6).standard_normal((4, 3)).astype(np.float32)
    return _faiss_bytes(data, METRIC_L2)


@pytest.mark.parametrize(
    "mutate,match",
    [
        (lambda b: b"", "not a faiss flat index"),
        (lambda b: b[:20], "truncated"),
        (lambda b: b[: len(b) - 4], "bytes"),
        (lambda b: b + b"\x00" * 4, "bytes"),
        (lambda b: b"IwFl" + b[4:], "not a faiss flat index"),
        (lambda b: b[:4] + struct.pack("<i", 5) + b[8:], "inconsistent header"),
        (lambda b: b[:33] + struct.pack("<i", 0) + b[37:], "metric code"),
    ],
    ids=[
        "empty",
        "header-only",
        "short-data",
        "trailing-bytes",
        "other-index-type",
        "wrong-dim",
        "metric-mismatch",
    ],
)
def test_a_damaged_faiss_file_raises_value_error(tmp_path, mutate, match):
    path = tmp_path / "index.faiss"
    path.write_bytes(mutate(_faiss_file(tmp_path)))
    with pytest.raises(ValueError, match=match):
        read_faiss_flat_index(path)


def test_random_bytes_are_not_mistaken_for_a_faiss_index(tmp_path):
    path = tmp_path / "index.faiss"
    path.write_bytes(np.random.default_rng(2).bytes(len(_faiss_file(tmp_path))))
    with pytest.raises(ValueError):
        read_faiss_flat_index(path)


# --- optional: cross-check against a live faiss --------------------------------


@pytest.mark.parametrize("metric", [METRIC_L2, METRIC_INNER_PRODUCT])
def test_files_written_by_faiss_read_back_identically(tmp_path, metric):
    faiss = pytest.importorskip("faiss")
    data = np.random.default_rng(8).standard_normal((50, 24)).astype(np.float32)
    native = (faiss.IndexFlatL2 if metric == METRIC_L2 else faiss.IndexFlatIP)(24)
    native.add(data)
    path = tmp_path / "index.faiss"
    faiss.write_index(native, str(path))
    assert path.read_bytes() == _faiss_bytes(data, metric)
    np.testing.assert_array_equal(read_faiss_flat_index(path).vectors, data)


@pytest.mark.parametrize("metric", [METRIC_L2, METRIC_INNER_PRODUCT])
def test_search_matches_faiss_on_random_vectors(metric):
    faiss = pytest.importorskip("faiss")
    rng = np.random.default_rng(9)
    data = rng.standard_normal((3000, 64)).astype(np.float32)
    data /= np.linalg.norm(data, axis=1, keepdims=True)
    queries = rng.standard_normal((10, 64)).astype(np.float32)
    native = (faiss.IndexFlatL2 if metric == METRIC_L2 else faiss.IndexFlatIP)(64)
    native.add(data)
    ours = _index(data, metric)
    for query in queries:
        theirs_scores, theirs_ids = native.search(query.reshape(1, -1), 20)
        our_scores, our_ids = ours.search(query, 20)
        assert our_ids.tolist() == theirs_ids.tolist()
        np.testing.assert_allclose(our_scores, theirs_scores, rtol=1e-5, atol=1e-5)
