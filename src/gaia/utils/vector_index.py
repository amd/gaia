# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exact (brute-force) vector search in numpy.

:class:`FlatIndex` is what memory, RAG and the code index search with. It
returns what ``faiss.IndexFlatL2`` / ``faiss.IndexFlatIP`` return for the same
vectors — squared L2 distances ascending, or inner products descending, with
``-1`` ids and the ``float32`` max sentinel padding a result shorter than ``k``
— so swapping it in changes no ranking. Equal scores keep the lower positions
and list them as faiss does (ascending for L2, descending for inner product);
the one place faiss differs is which of several exactly-equal inner products
fills the last slot, where its heap order decides.

:func:`read_faiss_flat_index` reads an ``index.faiss`` file that faiss wrote
for a flat index, so an index saved by an older GAIA converts without faiss
and without re-embedding.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Tuple, Union

import numpy as np

METRIC_L2 = "l2"
METRIC_INNER_PRODUCT = "ip"

_METRICS = (METRIC_L2, METRIC_INNER_PRODUCT)
_FLOAT32_MAX = np.finfo(np.float32).max
# Bounds the (queries x vectors) score matrix a batch search holds at once.
_SCORE_BLOCK_ELEMENTS = 1 << 22
# Up to this many vectors, one stable sort of a query batch beats a per-row partition.
_FULL_SORT_MAX = 2048


class FlatIndex:
    """Vectors held in memory, searched exhaustively.

    Not thread-safe for a write racing a search; callers that share an index
    across threads hold a lock, as they did around faiss.
    """

    def __init__(self, d: int, metric: str = METRIC_L2):
        if metric not in _METRICS:
            raise ValueError(f"metric must be one of {_METRICS}, got {metric!r}")
        if int(d) < 1:
            raise ValueError(f"vector dimension must be >= 1, got {d}")
        self.d = int(d)
        self.metric = metric
        self.ntotal = 0
        self._data = np.empty((0, self.d), dtype=np.float32)
        self._sq_norms = np.empty(0, dtype=np.float32)

    def __repr__(self) -> str:
        return f"FlatIndex(d={self.d}, metric={self.metric!r}, ntotal={self.ntotal})"

    @property
    def vectors(self) -> np.ndarray:
        """The stored vectors, ``(ntotal, d)`` float32. A read-only view."""
        view = self._data[: self.ntotal]
        view.flags.writeable = False
        return view

    def _as_matrix(self, x, what: str) -> np.ndarray:
        arr = np.asarray(x, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        if arr.ndim != 2 or arr.shape[1] != self.d:
            raise ValueError(
                f"{what} must have shape (n, {self.d}) for this index, got "
                f"{np.shape(x)} — it was built with a different embedding model "
                "or dimension"
            )
        return np.ascontiguousarray(arr)

    def add(self, x) -> None:
        """Append vectors, ``(n, d)`` or a single ``(d,)`` vector."""
        rows = self._as_matrix(x, "vectors to add")
        n = rows.shape[0]
        if n == 0:
            return
        needed = self.ntotal + n
        if needed > self._data.shape[0]:
            capacity = max(needed, 2 * self._data.shape[0], 16)
            grown = np.empty((capacity, self.d), dtype=np.float32)
            grown[: self.ntotal] = self._data[: self.ntotal]
            self._data = grown
            norms = np.empty(capacity, dtype=np.float32)
            norms[: self.ntotal] = self._sq_norms[: self.ntotal]
            self._sq_norms = norms
        self._data[self.ntotal : needed] = rows
        self._sq_norms[self.ntotal : needed] = np.einsum("ij,ij->i", rows, rows)
        self.ntotal = needed

    def reset(self) -> None:
        """Drop every vector."""
        self.ntotal = 0
        self._data = np.empty((0, self.d), dtype=np.float32)
        self._sq_norms = np.empty(0, dtype=np.float32)

    def remove(self, positions) -> None:
        """Drop the vectors at *positions*; later vectors shift down to fill."""
        drop = np.asarray(positions, dtype=np.int64).reshape(-1)
        if drop.size and (drop.min() < 0 or drop.max() >= self.ntotal):
            raise IndexError(
                f"positions {drop.tolist()} out of range for {self.ntotal} vectors"
            )
        keep = np.ones(self.ntotal, dtype=bool)
        keep[drop] = False
        kept = self._data[: self.ntotal][keep]
        self.reset()
        self.add(kept)

    def reconstruct(self, i: int) -> np.ndarray:
        """A copy of the vector at position *i*."""
        if not 0 <= int(i) < self.ntotal:
            raise IndexError(f"position {i} out of range for {self.ntotal} vectors")
        return self._data[int(i)].copy()

    def reconstruct_n(self, i0: int, n: int) -> np.ndarray:
        """A copy of the *n* vectors starting at position *i0*."""
        i0, n = int(i0), int(n)
        if i0 < 0 or n < 0 or i0 + n > self.ntotal:
            raise IndexError(
                f"range [{i0}, {i0 + n}) out of range for {self.ntotal} vectors"
            )
        return self._data[i0 : i0 + n].copy()

    def copy(self) -> "FlatIndex":
        """An independent index holding the same vectors."""
        clone = FlatIndex(self.d, self.metric)
        clone.add(self._data[: self.ntotal])
        return clone

    def search(self, x, k: int) -> Tuple[np.ndarray, np.ndarray]:
        """The *k* best matches for each query row.

        Returns ``(scores, ids)``, both ``(nq, k)``: float32 squared L2
        distances ascending, or inner products descending; int64 positions.
        Slots past ``ntotal`` hold id ``-1`` and score ``±float32 max``.
        """
        k = int(k)
        if k < 1:
            raise ValueError(f"k must be >= 1, got {k}")
        queries = self._as_matrix(x, "query vectors")
        nq = queries.shape[0]
        is_l2 = self.metric == METRIC_L2
        scores = np.full((nq, k), _FLOAT32_MAX if is_l2 else -_FLOAT32_MAX, np.float32)
        ids = np.full((nq, k), -1, dtype=np.int64)
        n = self.ntotal
        if n == 0 or nq == 0:
            return scores, ids

        data = self._data[:n]
        take = min(k, n)
        block = max(1, _SCORE_BLOCK_ELEMENTS // n)
        for start in range(0, nq, block):
            q = queries[start : start + block]
            dots = q @ data.T
            # Rank on a "smaller is better" key: L2 distance, negated IP.
            if is_l2:
                q_norms = np.einsum("ij,ij->i", q, q)
                key = np.maximum(q_norms[:, None] + self._sq_norms[:n] - 2 * dots, 0)
                values = key
            else:
                key = -dots
                values = dots
            best = _top_k(key, take, ties_descending=not is_l2)
            ids[start : start + q.shape[0], :take] = best
            scores[start : start + q.shape[0], :take] = np.take_along_axis(
                values, best, axis=1
            )
        return scores, ids

    def save(self, path: Union[str, Path]) -> None:
        """Write the vectors to *path* in ``.npy`` format (overwrites)."""
        with open(path, "wb") as f:
            np.save(f, self._data[: self.ntotal], allow_pickle=False)

    @classmethod
    def load(cls, path: Union[str, Path], metric: str = METRIC_L2) -> "FlatIndex":
        """Read an index :meth:`save` wrote.

        Raises:
            ValueError: the file is not a 2-D float32 ``.npy`` array (truncated,
                empty or overwritten).
            OSError: the file cannot be read.
        """
        # read_array, not np.load: np.load would open a zip as an .npz archive.
        with open(path, "rb") as f:
            try:
                vectors = np.lib.format.read_array(f, allow_pickle=False)
            except (ValueError, EOFError) as e:
                raise ValueError(
                    f"vector index {path} is not a readable .npy array: {e}"
                ) from e
        return cls.from_vectors(vectors, metric, source=str(path))

    @classmethod
    def from_vectors(
        cls, vectors: np.ndarray, metric: str = METRIC_L2, source: str = "vectors"
    ) -> "FlatIndex":
        """An index over *vectors*, which must be a 2-D float32 array."""
        if not isinstance(vectors, np.ndarray) or vectors.ndim != 2:
            raise ValueError(f"{source} does not hold a 2-D vector array")
        if vectors.dtype != np.float32:
            raise ValueError(f"{source} holds {vectors.dtype} vectors, not float32")
        if vectors.shape[1] < 1:
            raise ValueError(f"{source} holds zero-width vectors")
        index = cls(vectors.shape[1], metric)
        index.add(vectors)
        return index


def _top_k(key: np.ndarray, k: int, ties_descending: bool) -> np.ndarray:
    """Per row of *key*, the positions of its *k* smallest values, best first.

    A tie keeps the lower positions, as faiss does. Tied positions are listed
    ascending, or descending with *ties_descending* (faiss's IndexFlatIP order).
    """
    if key.shape[0] > 1 and key.shape[1] <= _FULL_SORT_MAX:
        best = np.argsort(key, axis=1, kind="stable")[:, :k]
    else:
        best = np.stack([_row_top_k(row, k) for row in key])
    if ties_descending and k > 1:
        picked = np.take_along_axis(key, best, axis=1)
        if np.any(picked[:, 1:] == picked[:, :-1]):
            order = np.lexsort((-best, picked), axis=1)
            best = np.take_along_axis(best, order, axis=1)
    return best


def _row_top_k(key: np.ndarray, k: int) -> np.ndarray:
    """``_top_k`` for one long row, without sorting all of it."""
    if k >= key.shape[0]:
        candidates = np.arange(key.shape[0])
    else:
        kth = key[np.argpartition(key, k - 1)[:k]].max()
        # Everything tied with the k-th value competes, so a tie never hands
        # the last slot to a later position over an earlier one.
        candidates = np.flatnonzero(key <= kth)
    return candidates[np.lexsort((candidates, key[candidates]))[:k]]


# A faiss flat-index file: fourcc, then the index header and the raw vectors.
_FAISS_FOURCC = {b"IxF2": METRIC_L2, b"IxFI": METRIC_INNER_PRODUCT}
_FAISS_HEADER = struct.Struct("<iqqq?i")  # d, ntotal, 2 unused, is_trained, metric
_FAISS_METRIC_CODES = {METRIC_INNER_PRODUCT: 0, METRIC_L2: 1}


def read_faiss_flat_index(path: Union[str, Path]) -> FlatIndex:
    """Read an ``IndexFlatL2`` / ``IndexFlatIP`` file written by ``faiss.write_index``.

    Raises:
        ValueError: the file is not a complete faiss flat index (truncated,
            empty, another index type, or overwritten).
        OSError: the file cannot be read.
    """
    raw = Path(path).read_bytes()
    fourcc = raw[:4]
    if fourcc not in _FAISS_FOURCC:
        raise ValueError(
            f"{path} is not a faiss flat index (starts with {fourcc!r}, expected "
            "IxF2 or IxFI)"
        )
    metric = _FAISS_FOURCC[fourcc]
    header_end = 4 + _FAISS_HEADER.size
    count_end = header_end + 8
    if len(raw) < count_end:
        raise ValueError(f"{path} is truncated: {len(raw)} bytes, no vector data")
    d, ntotal, _unused1, _unused2, _trained, metric_code = _FAISS_HEADER.unpack(
        raw[4:header_end]
    )
    (n_floats,) = struct.unpack("<Q", raw[header_end:count_end])
    if metric_code != _FAISS_METRIC_CODES[metric]:
        raise ValueError(f"{path} has metric code {metric_code} for {fourcc!r}")
    if d < 1 or ntotal < 0 or n_floats != d * ntotal:
        raise ValueError(
            f"{path} has an inconsistent header (d={d}, ntotal={ntotal}, "
            f"{n_floats} floats)"
        )
    expected_size = count_end + 4 * n_floats
    if len(raw) != expected_size:
        raise ValueError(
            f"{path} is {len(raw)} bytes; a flat index of {ntotal} x {d} vectors "
            f"is {expected_size}"
        )
    vectors = np.frombuffer(raw, dtype="<f4", offset=count_end).reshape(ntotal, d)
    return FlatIndex.from_vectors(
        vectors.astype(np.float32, copy=False), metric, source=str(path)
    )
