# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check both the source passed to the model and the final answer."""

import pytest

from tests.fixtures.word_reading import QUESTION, current_reading

pytestmark = pytest.mark.integration


def _ask(path, model, question):
    from gaia.rag.sdk import RAGSDK, RAGConfig

    sdk = RAGSDK(
        config=RAGConfig(
            cache_dir=str(path.parent / ".rag_cache"),
            allowed_paths=[str(path.parent)],
            use_vlm=False,
            model=model,
        )
    )
    indexed = sdk.index_document(str(path))
    assert indexed["success"], indexed.get("error")
    response = sdk.query(question)
    assert response.chunks, f"No context retrieved for {path.name}"
    return "\n".join(response.chunks), response.text


def test_pdf_reference_reaches_the_answer(rag_answer_model, boathouse_pdf):
    context, answer = _ask(
        boathouse_pdf,
        rag_answer_model,
        "According to the indexed PDF, what is the service reference for the Halvorsen boathouse?",
    )
    assert "7319-KESTREL" in context
    assert "7319-KESTREL" in answer, answer[:300]


def test_word_equation_keeps_the_current_value(rag_answer_model, meter_docx):
    """#11592. The reading appears only in editable Word math, with a superseded value."""
    context, answer = _ask(
        meter_docx,
        rag_answer_model,
        QUESTION,
    )
    assert "V=6385" in context and "2741" not in context, context[:300]
    assert current_reading(answer), answer[-500:]
