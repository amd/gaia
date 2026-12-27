# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The library accepts every type the reader reads, Markdown spellings included."""

import re
from pathlib import Path

import pytest

from gaia.rag import sdk
from gaia.ui import utils
from gaia.ui.utils import ALLOWED_EXTENSIONS, TEXT_EXTENSIONS

MARKDOWN = {".md", ".mdx", ".markdown", ".rst"}
WEBUI_LIST = (
    Path(__file__).resolve().parents[4]
    / "src/gaia/apps/webui/src/utils/uploadErrors.core.ts"
)


def test_markdown_spellings_are_accepted_and_previewable():
    assert MARKDOWN <= ALLOWED_EXTENSIONS
    assert MARKDOWN <= TEXT_EXTENSIONS


@pytest.mark.parametrize("ext", [".tsx", ".jsx", ".cs", ".sql", ".css", ".bat"])
def test_code_the_reader_reads_can_be_added(ext):
    assert ext in ALLOWED_EXTENSIONS
    assert ext in sdk.FOLDER_INDEX_EXTENSIONS


def test_the_library_uses_the_readers_list():
    assert utils.FOLDER_INDEX_EXTENSIONS == sdk.FOLDER_INDEX_EXTENSIONS


def test_env_files_stay_out_of_the_library():
    """They hold secrets."""
    assert ".env" not in ALLOWED_EXTENSIONS


def test_the_agent_ui_accepts_the_same_extensions_as_the_server():
    source = WEBUI_LIST.read_text(encoding="utf-8")
    block = re.search(r"SUPPORTED_EXTENSIONS = new Set\(\[(.*?)\]\)", source, re.S)
    assert block, f"SUPPORTED_EXTENSIONS not found in {WEBUI_LIST}"
    webui = set(re.findall(r"'(\.[a-z0-9]+)'", block.group(1)))
    assert webui == set(ALLOWED_EXTENSIONS)
