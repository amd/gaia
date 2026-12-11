# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Procedure recall searches a real index and fails loudly on a caller's mistake.

The search is plain numpy, so it runs without faiss and beside torch: there is
no second OpenMP runtime to collide with any more.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from gaia.agents.base import memory as memory_mod
from gaia.agents.base.procedural_memory import ProceduralMemoryMixin
from gaia.utils.vector_index import METRIC_INNER_PRODUCT, FlatIndex


def test_memory_never_imports_a_reranker_runtime():
    """The cross-encoder reranker is gone; recall must not pull torch back in."""
    assert not hasattr(memory_mod, "_get_cross_encoder")
    assert "sentence_transformers" not in Path(memory_mod.__file__).read_text(
        encoding="utf-8"
    )


class _ProcHost(ProceduralMemoryMixin):
    """Bare host for the procedures search — the real mixin method, real index."""

    def __init__(self, index, id_map):
        self._proc_vector_index = index
        self._proc_vector_id_map = id_map


def _proc_host(dim=8, n=3):
    index = FlatIndex(dim, METRIC_INNER_PRODUCT)
    index.add(np.eye(n, dim, dtype=np.float32))
    return _ProcHost(index, [f"proc-{i}" for i in range(n)])


def test_a_procedure_search_ranks_by_cosine():
    query = np.array([1, 0.5, 0, 0, 0, 0, 0, 0], dtype=np.float32)
    query /= np.linalg.norm(query)

    hits = _proc_host()._proc_vector_search(query, 2)

    assert [pid for pid, _ in hits] == ["proc-0", "proc-1"]
    assert hits[0][1] == pytest.approx(float(query[0]))


def test_a_stale_index_says_so_instead_of_recalling_nothing():
    """A width mismatch is a wrong-model index, not an empty memory."""
    with pytest.raises(RuntimeError, match="different embedding model|dimensions"):
        _proc_host(dim=8)._proc_vector_search(np.ones(4, dtype=np.float32), 2)


def test_top_k_below_one_is_a_caller_bug():
    with pytest.raises(ValueError, match="top_k"):
        _proc_host()._proc_vector_search(np.ones(8, dtype=np.float32), 0)


def test_recall_runs_where_faiss_cannot_be_imported(tmp_path):
    """In a child that cannot import faiss, recall and reconciliation still search."""
    script = tmp_path / "no_faiss.py"
    script.write_text(textwrap.dedent("""
            import sys

            sys.modules["faiss"] = None  # any `import faiss` now raises

            import numpy as np

            from gaia.agents.base.procedural_memory import ProceduralMemoryMixin
            from gaia.utils.vector_index import METRIC_INNER_PRODUCT, FlatIndex

            class Host(ProceduralMemoryMixin):
                def __init__(self):
                    index = FlatIndex(8, METRIC_INNER_PRODUCT)
                    index.add(np.eye(2, 8, dtype=np.float32))
                    self._proc_vector_index = index
                    self._proc_vector_id_map = ["a", "b"]

            hits = Host()._proc_vector_search(np.eye(1, 8, dtype=np.float32)[0], 2)
            print(",".join(pid for pid, _ in hits))
            """))

    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=300,
        # The child inherits this run's import path, so it tests THIS checkout.
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
    )

    assert result.returncode == 0, result.stderr[-800:]
    assert result.stdout.strip().splitlines()[-1] == "a,b"
