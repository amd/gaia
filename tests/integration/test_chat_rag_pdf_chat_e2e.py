# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia chat --index <pdf> --query` against a real Lemonade, as a user types it.

The PDF is made here and holds a fact no model can know, so the right answer
proves the document was indexed, found and read.
"""

import os
import subprocess
import sys

import pytest

#: What tests/test_rag_integration.py runs on, so the lane pulls one chat model.
CHAT_MODEL = "Qwen3-4B-Instruct-2507-GGUF"
FACT = "The access code for the Halvorsen boathouse is 7319-KESTREL."


@pytest.mark.integration
def test_chat_answers_from_an_indexed_pdf(require_lemonade, tmp_path):
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    pdf = tmp_path / "boathouse.pdf"
    page = canvas.Canvas(str(pdf))
    for line, text in enumerate(
        ["Halvorsen boathouse: notes for the caretaker.", FACT, "Lock up by nine."]
    ):
        page.drawString(72, 720 - 20 * line, text)
    page.save()

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gaia.cli",
            "chat",
            "--model",
            CHAT_MODEL,
            "--index",
            str(pdf),
            "--query",
            "What is the access code for the Halvorsen boathouse?",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        cwd=tmp_path,
        env={**os.environ, "GAIA_HOME": str(tmp_path / "gaia"), "PYTHONUTF8": "1"},
        check=False,
    )
    shown = f"exit {proc.returncode}\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    assert proc.returncode == 0, shown
    assert "7319-KESTREL" in proc.stdout, shown
