# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia chat --index <pdf> --query` against a real Lemonade, as a user types it.

The native agent must read a reference that appears only inside the PDF.
"""

import os
import re
import subprocess
import sys

import pytest


@pytest.mark.integration
def test_chat_answers_from_an_indexed_pdf(rag_answer_model, boathouse_pdf, tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gaia.cli",
            "chat",
            "--model",
            rag_answer_model,
            "--index",
            str(boathouse_pdf),
            "--query",
            "According to the indexed PDF, what is the service reference for the Halvorsen boathouse?",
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
    # A model can discover the PDF by itself. Check that --index loaded it at startup.
    indexed = rf"Indexed {re.escape(str(boathouse_pdf))} \([1-9]\d* passages?\)"
    assert re.search(indexed, proc.stderr), shown
    assert "7319-KESTREL" in proc.stdout, shown
