# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A fact on page 2 of a two-page PDF is cited as page 2 (#6702).

Page 2 opened with a "### " heading, which the page splitter took for one of
the extractor's in-page labels. The whole document came back as one passage
tagged page 1, so the answer cited page 1.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.rag_tools import RAGToolsMixin
from gaia.rag.sdk import RAGSDK, RAGConfig

FACT = "The badge-renewal passphrase for 2026 is copper-heron-64."


def _two_page_pdf(path: Path, page_two_heading: str) -> Path:
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    pdf = canvas.Canvas(str(path))
    pdf.drawString(72, 760, "Harbor Policy. Visitors sign the ledger at the gate.")
    pdf.drawString(72, 746, "Parking is in lot B on weekdays.")
    pdf.showPage()
    pdf.drawString(72, 760, page_two_heading)
    pdf.drawString(72, 746, FACT)
    pdf.showPage()
    pdf.save()
    return path


class _Host(RAGToolsMixin):
    def __init__(self, rag):
        self.rag = rag
        self.indexed_files = set()
        self.attached_documents = []
        self.current_session = None
        self.max_chunks = 5
        self.rebuild_system_prompt = MagicMock()

    def _generate_search_keys(self, query):
        return [query]


@pytest.fixture
def tools(tmp_path):
    pytest.importorskip("pypdf", reason="needs the [rag] extra")
    saved = dict(_TOOL_REGISTRY)
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = RAGSDK(
            RAGConfig(
                cache_dir=str(tmp_path / "cache"),
                allowed_paths=[str(tmp_path)],
                use_llm_chunking=False,
                use_vlm=False,
            )
        )
    sdk._load_embedder = lambda: None
    sdk._encode_texts = lambda texts, **_: np.ones((len(texts), 4), dtype="float32")
    sdk._encode_query = lambda _q: np.ones((1, 4), dtype="float32")
    sdk._get_hmac_key = lambda: b"test-cache-key" * 3
    _Host(sdk).register_rag_tools()
    try:
        yield {name: entry["function"] for name, entry in _TOOL_REGISTRY.items()}
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def _page_of_fact(passages):
    [page] = [p.get("page") for p in passages if "copper-heron-64" in p["content"]]
    return page


@pytest.mark.parametrize("heading", ["### Badge renewal", "Badge renewal"])
def test_a_fact_on_page_two_is_cited_as_page_two(tools, tmp_path, heading):
    pdf = _two_page_pdf(tmp_path / "harbor_policy.pdf", heading)
    assert tools["index_document"](file_path=str(pdf))["status"] == "success"
    query = "What is the badge-renewal passphrase?"

    in_file = tools["query_specific_file"](file_path=str(pdf), query=query)
    across = tools["query_documents"](query=query)
    exact = tools["search_indexed_chunks"](pattern="copper-heron-64")

    assert _page_of_fact(in_file["chunks"]) == 2
    assert _page_of_fact(across["chunks"]) == 2
    assert _page_of_fact(exact["match_details"]) == 2
    # Page 1's text keeps its own page instead of borrowing page 2's.
    page_one = [c for c in in_file["chunks"] if "lot B" in c["content"]]
    assert [c["page"] for c in page_one] == [1]
