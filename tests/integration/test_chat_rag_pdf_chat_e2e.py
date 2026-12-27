# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check that native chat loads a document at startup and answers from it."""

import os
import re
import subprocess
import sys

import pytest

from tests.fixtures.word_reading import QUESTION, current_reading

pytestmark = pytest.mark.integration


def _chat(model, path, question):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gaia.cli",
            "chat",
            "--model",
            model,
            "--index",
            str(path),
            "--query",
            question,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        cwd=path.parent,
        env={**os.environ, "GAIA_HOME": str(path.parent / "gaia"), "PYTHONUTF8": "1"},
        check=False,
    )
    shown = f"exit {proc.returncode}\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    assert proc.returncode == 0, shown
    # A model can discover the file by itself. Check that --index loaded it at startup.
    indexed = rf"Indexed {re.escape(str(path))} \([1-9]\d* passages?\)"
    assert re.search(indexed, proc.stderr), shown
    return proc.stdout


def test_chat_answers_from_an_indexed_pdf(rag_answer_model, boathouse_pdf):
    answer = _chat(
        rag_answer_model,
        boathouse_pdf,
        "According to the indexed PDF, what is the service reference for the Halvorsen boathouse?",
    )
    assert "7319-KESTREL" in answer, answer[-500:]


def test_chat_reads_the_current_word_equation(rag_answer_model, meter_docx):
    """The Python reader and native chat have separate Word parsers."""
    answer = _chat(
        rag_answer_model,
        meter_docx,
        QUESTION,
    )
    assert current_reading(answer), answer[-500:]
