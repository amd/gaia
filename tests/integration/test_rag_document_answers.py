# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check both the source passed to the model and the final answer."""

import re

import pytest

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


def test_word_equation_keeps_the_current_value(rag_answer_model, tmp_path):
    """#11592. The reading appears only in editable Word math, with a superseded value."""
    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls

    path = tmp_path / "meter.docx"
    doc = Document()
    paragraph = doc.add_paragraph("Kestrel meter calibration. The reference signal is ")
    paragraph._p.append(
        parse_xml(
            f'<m:oMath {nsdecls("m", "w")}>'
            "<m:r><m:t>V=</m:t></m:r>"
            '<w:del w:id="1" w:author="Editor"><m:r><m:t>2741</m:t></m:r></w:del>'
            '<w:ins w:id="2" w:author="Editor"><m:r><m:t>6385</m:t></m:r></w:ins>'
            "</m:oMath>"
        )
    )
    paragraph.add_run(" millivolts.")
    doc.save(path)

    context, answer = _ask(
        path,
        rag_answer_model,
        "What is the Kestrel meter's reference signal in millivolts? Give the number.",
    )
    assert "V=6385" in context and "2741" not in context, context[:300]
    assert re.search(r"\b6,?385\b", answer), answer[:300]
    assert not re.search(r"\b2,?741\b", answer), answer[:300]
