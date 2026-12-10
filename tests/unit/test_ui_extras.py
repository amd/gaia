# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Regression test for issue #845.

The Agent UI boot path (gaia.ui.server._import_modules) eagerly imports
numpy, and gaia.rag.sdk lazily imports
pypdf / pypdfium2. After AppImage install — which only
resolves setup.py[ui] — those modules were missing and RAG broke
silently. This test asserts the [ui] extra in setup.py declares every
distribution required by the boot path.

This is a packaging assertion, not a runtime import test, so it works
in the CI unit-tests venv that does not actually install [ui].
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SETUP_PY = Path(__file__).resolve().parents[2] / "setup.py"

# PyPI distribution names (NOT importable module names) that
# setup.py[ui] must declare. Each entry maps a distribution
# requirement-string substring to the import-site that needs it,
# for diagnostic clarity when the assertion fails.
REQUIRED_UI_DISTS = {
    "pypdf": "src/gaia/rag/sdk.py PdfReader",
    "pypdfium2": "src/gaia/rag/pdf_utils.py PDFium image extraction",
    "numpy": "src/gaia/utils/vector_index.py vector search",
}


def _parse_ui_extra() -> list[str]:
    """Extract the list of requirement strings from setup.py[ui].

    Walks the file line by line so brackets that appear inside ``# comments``
    don't confuse a naive non-greedy regex match.
    """
    lines = SETUP_PY.read_text().splitlines()
    in_block = False
    body: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not in_block:
            if re.match(r'"ui"\s*:\s*\[', stripped):
                in_block = True
            continue
        if stripped.startswith("]"):
            break
        # Skip comment-only lines so brackets in comments don't matter.
        if stripped.startswith("#"):
            continue
        body.append(raw)
    assert in_block, 'Could not find "ui" extra in setup.py extras_require'
    return re.findall(r'"([^"]+)"', "\n".join(body))


@pytest.mark.parametrize("dist,reason", list(REQUIRED_UI_DISTS.items()))
def test_ui_extra_declares_rag_runtime_dep(dist: str, reason: str) -> None:
    """setup.py[ui] must declare each RAG runtime dependency — see #845."""
    ui_reqs = _parse_ui_extra()
    matches = [r for r in ui_reqs if r.lower().startswith(dist.lower())]
    assert matches, (
        f"setup.py[ui] is missing distribution '{dist}' (needed by {reason}).\n"
        f"Current [ui] extra: {ui_reqs}"
    )


def test_ui_extra_carries_no_local_model_runtime() -> None:
    """Every model the Agent UI uses is served by Lemonade.

    torch came in only for a memory reranker that was already switched off.
    """
    names = {
        re.split(r"[<>=!~;\[ ]", r, maxsplit=1)[0].lower() for r in _parse_ui_extra()
    }
    heavy = names & {
        "torch",
        "torchvision",
        "torchaudio",
        "sentence-transformers",
        "transformers",
        "safetensors",
        "accelerate",
    }
    assert not heavy, f"setup.py[ui] declares {sorted(heavy)}"


@pytest.mark.parametrize("extra", ["ui", "rag"])
def test_no_extra_brings_faiss_back(extra: str) -> None:
    """Vector search is numpy; faiss-cpu's Linux wheel vendors libquadmath and
    libgfortran, which GAIA stopped shipping (#9535)."""
    text = SETUP_PY.read_text()
    start = re.search(rf'^\s*"{extra}"\s*:\s*\[', text, re.MULTILINE)
    assert start, f'Could not find "{extra}" extra in setup.py'
    block = text[start.end() : text.index("]", start.end())]
    requirements = [
        line for line in block.splitlines() if not line.strip().startswith("#")
    ]
    assert not [r for r in requirements if "faiss" in r.lower()]
