# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Python splitter makes the chunks gaiacpp's test_chunking.cpp is held to,
and a file that is one long line becomes normal-sized chunks (#11968)."""

import json
import unicodedata
from pathlib import Path
from unittest.mock import patch

import pytest

from gaia.rag.sdk import _SENTENCE_SCAN_MAX_CHARS, EMBED_MAX_CHARS, RAGSDK, RAGConfig

FIXTURES = Path(__file__).parents[3] / "cpp" / "tests" / "fixtures" / "chunking"
CASES = json.loads((FIXTURES / "parity_expected.json").read_text("utf-8"))["cases"]


def _sdk(size=500, overlap=100):
    with patch("gaia.rag.sdk.AgentSDK"):
        return RAGSDK(RAGConfig(chunk_size=size, chunk_overlap=overlap))


@pytest.mark.parametrize(
    "case",
    # An overlap of 0 repeats nothing since #8382; its saved chunks predate that.
    [c for c in CASES if c["chunk_overlap"]],
    ids=lambda c: f"{c['file']}-{c['chunk_size']}",
)
def test_chunks_match_the_fixture_gaiacpp_is_held_to(case):
    text = (FIXTURES / case["file"]).read_bytes().decode("utf-8").strip()
    sdk = _sdk(case["chunk_size"], case["chunk_overlap"])
    assert sdk._split_text_into_chunks(text) == case["chunks"]


def test_a_minified_file_is_cut_after_punctuation_into_chunk_sized_pieces():
    records = [f'{{"id":{i},"name":"bird{i}"}}' for i in range(20_000)]
    text = "[" + ",".join(records) + "]"
    assert len(text) > _SENTENCE_SCAN_MAX_CHARS

    chunks = _sdk()._split_text_into_chunks(text)

    assert max(map(len, chunks)) <= EMBED_MAX_CHARS
    # A chunk is no shorter than half a piece, so the file is not shredded either.
    assert len(chunks) < len(text) / 700
    assert all(chunk[-1] in ",;}]>" for chunk in chunks)
    # Whole in one chunk, or in two where the overlap repeats it, wherever the cuts fell.
    for record in records[::97]:
        assert 1 <= sum(record in chunk for chunk in chunks) <= 2, record


def test_text_with_no_place_to_cut_gets_no_space_added():
    text = "".join(f"{i:05d}x" for i in range(5_000))

    chunks = _sdk()._split_text_into_chunks(text)

    assert len(chunks) > 10
    assert all(chunk in text for chunk in chunks)


def test_one_long_line_with_a_sentence_in_it_is_cut_too():
    text = "It starts here. Then " + "a,b;" * 5_000

    chunks = _sdk()._split_text_into_chunks(text)

    assert len(chunks) > 10
    assert all(chunk[-1] in ",;" for chunk in chunks[1:])


@pytest.mark.parametrize(
    "unit", ["e\u0301", "\U0001f44d\U0001f3fd", "\U0001f468\u200d\U0001f469"]
)
def test_a_hard_cut_never_parts_a_character_from_its_marks(unit):
    sdk = _sdk()
    pieces = sdk._split_long_line(unit * 3_000, 400)

    assert "".join(pieces) == unit * 3_000
    for piece in pieces:
        assert not unicodedata.combining(piece[0])
        assert piece[0] not in "\u200d\U0001f3fd" and piece[-1] != "\u200d"


@pytest.mark.parametrize(
    "size,overlap,text",
    [(1, 0, "abcdefghijklmnopqrstuvwx"), (2, 1, "x" * 400), (3, 1, "xx," * 200)],
)
def test_tiny_pieces_cannot_regrow_into_a_whole_line(size, overlap, text):
    chunks = _sdk(size, overlap)._split_text_into_chunks(text)
    assert len(chunks) > 1
    assert all(0 < len(part) <= 4 * size and part in text for part in chunks)
    if overlap == 0:
        assert "".join(chunks) == text


def test_long_middle_row_keeps_both_neighbours():
    text = "before row\n" + "field," * 4_000 + "uniquevalue\nafter row"
    chunks = _sdk()._split_text_into_chunks(text)
    assert len(chunks) > 10
    assert chunks[0].startswith("before row")
    assert chunks[-1].endswith("after row")
    assert "uniquevalue" in chunks[-1]
    assert max(map(len, chunks)) <= EMBED_MAX_CHARS


def test_a_line_that_fits_the_budget_is_not_cut():
    rows = [f"row {i}, alpha; beta, gamma" for i in range(400)]
    chunks = _sdk()._split_text_into_chunks("\n".join(rows))
    joined = "\n".join(chunks)
    assert all(row in joined for row in rows)
