# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A big CSV chunks by rows, and an unpunctuated wall of text chunks fast (#10930)."""

import gc
import time
from unittest.mock import patch

import numpy as np
import pytest

from gaia.rag.sdk import _SENTENCE_SCAN_MAX_CHARS, EMBED_MAX_CHARS, RAGSDK, RAGConfig

# Generous: each case takes well under a second; the bug took minutes.
TIME_LIMIT_S = 2.0
HEADER = "Columns: order_id, customer, region, amount"
#: Time for 4x the input over time for 1x: linear work gives ~4, quadratic ~16.
LINEAR_RATIO_LIMIT = 8.0


def _make(tmp_path, **config):
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = RAGSDK(
            RAGConfig(
                cache_dir=str(tmp_path / "cache"),
                allowed_paths=[str(tmp_path)],
                **config,
            )
        )
    sdk._load_embedder = lambda: None
    sdk._encode_texts = lambda texts, **kwargs: np.ones(
        (len(texts), 4), dtype="float32"
    )
    sdk._get_hmac_key = lambda: b"test-index-key" * 3
    return sdk


def _timed(fn, arg):
    gc.collect()
    gc.disable()
    try:
        started = time.perf_counter()
        fn(arg)
        return time.perf_counter() - started
    finally:
        gc.enable()


def _growth_ratio(fn, small, large, rounds=3):
    """Best time on *large* over best time on *small*, measured in turns.

    A ratio, not a time limit: a slow or busy runner slows both sizes alike.
    """
    small_times, large_times = [], []
    for _ in range(rounds):
        small_times.append(_timed(fn, small))
        large_times.append(_timed(fn, large))
    return min(large_times) / min(small_times)


def _write_csv(tmp_path, rows, planted_row=None, name="orders.csv", sep=","):
    lines = [sep.join(["order_id", "customer", "region", "amount"])]
    for i in range(rows):
        customer = "ZEBRA-PLANTED-7731" if i == planted_row else f"cust{i % 977}"
        lines.append(sep.join([str(i), customer, f"region{i % 13}", f"{i * 3}.50"]))
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


class TestCsvRowChunks:
    def test_100k_rows_chunk_fast_with_header_on_every_chunk(self, tmp_path):
        rag = _make(tmp_path)
        text = rag._extract_text_from_csv(_write_csv(tmp_path, 100_000, 61_234))

        started = time.perf_counter()
        chunks = rag._chunk_csv_rows(text, "orders.csv")
        elapsed = time.perf_counter() - started

        assert elapsed < TIME_LIMIT_S, f"chunking took {elapsed:.2f}s"
        assert len(chunks) > 100
        assert all(chunk.startswith(HEADER + "\n") for chunk in chunks)
        assert all(len(chunk) <= EMBED_MAX_CHARS for chunk in chunks)
        planted = [c for c in chunks if "ZEBRA-PLANTED-7731" in c]
        assert len(planted) == 1
        assert "order_id: 61234 | customer: ZEBRA-PLANTED-7731" in planted[0]

    def test_rows_are_never_split_or_lost(self, tmp_path):
        rag = _make(tmp_path)
        text = rag._extract_text_from_csv(_write_csv(tmp_path, 2_000))
        chunks = rag._chunk_csv_rows(text, "orders.csv")

        rows = [line for c in chunks for line in c.split("\n")[1:]]
        assert rows == text.split("\n")[2:]

    @pytest.mark.parametrize(("name", "sep"), [("orders.csv", ","), ("o.tsv", "\t")])
    def test_index_document_routes_tables_to_row_chunks(self, tmp_path, name, sep):
        rag = _make(tmp_path)
        result = rag.index_document(_write_csv(tmp_path, 500, 42, name, sep))

        assert result["success"], result
        assert all(chunk.startswith(HEADER + "\n") for chunk in rag.chunks)
        assert sum("ZEBRA-PLANTED-7731" in chunk for chunk in rag.chunks) == 1

    def test_multiline_cell_keeps_its_row_on_one_line(self, tmp_path):
        rag = _make(tmp_path)
        path = tmp_path / "notes.csv"
        path.write_text('id,note\n1,"first line\nsecond line"\n2,plain\n', "utf-8")

        chunks = rag._chunk_csv_rows(rag._extract_text_from_csv(str(path)), "n.csv")

        assert chunks == [
            "Columns: id, note\nid: 1 | note: first line second line\nid: 2 | note: plain"
        ]

    def test_row_longer_than_a_chunk_is_cut_with_header_on_each_piece(self, tmp_path):
        rag = _make(tmp_path)
        path = tmp_path / "long.csv"
        path.write_text("id,body\n1," + "word " * 3_000 + "\n", "utf-8")

        chunks = rag._chunk_csv_rows(rag._extract_text_from_csv(str(path)), "l.csv")

        assert len(chunks) > 1
        assert all(c.startswith("Columns: id, body\n") for c in chunks)
        assert all(len(c) <= EMBED_MAX_CHARS for c in chunks)

    def test_header_too_wide_to_repeat_is_left_off(self, tmp_path):
        rag = _make(tmp_path)
        columns = [f"a_rather_long_column_name_{i}" for i in range(80)]
        path = tmp_path / "wide.csv"
        path.write_text(",".join(columns) + "\n" + ",".join("x" * 80) + "\n", "utf-8")

        chunks = rag._chunk_csv_rows(rag._extract_text_from_csv(str(path)), "w.csv")

        assert chunks and not any(c.startswith("Columns: ") for c in chunks)
        assert all(len(c) <= EMBED_MAX_CHARS for c in chunks)
        assert "a_rather_long_column_name_79: x" in chunks[-1]

    def test_header_only_file_indexes_its_column_names(self, tmp_path):
        rag = _make(tmp_path)
        path = tmp_path / "empty.csv"
        path.write_text("id,note\n", "utf-8")

        chunks = rag._chunk_csv_rows(rag._extract_text_from_csv(str(path)), "e.csv")

        assert chunks == ["Columns: id, note"]

    def test_text_without_the_header_line_raises(self, tmp_path):
        rag = _make(tmp_path)
        with pytest.raises(ValueError, match="Columns: "):
            rag._chunk_csv_rows("id: 1 | note: x", "broken.csv")


class TestUnpunctuatedProse:
    def test_5mb_of_lines_with_no_sentence_break_chunks_fast(self, tmp_path):
        rag = _make(tmp_path)
        line = "entry {} alpha beta gamma delta epsilon zeta eta theta iota kappa"

        def text_of(chars):
            return "\n".join(line.format(i) for i in range(chars // len(line)))

        ratio = _growth_ratio(
            rag._split_text_into_chunks, text_of(500_000), text_of(2_000_000)
        )
        assert (
            ratio < LINEAR_RATIO_LIMIT
        ), f"4x the text took {ratio:.1f}x as long to chunk: not linear"

        lines = [line.format(i) for i in range(5_000_000 // len(line))]
        text = "\n".join(lines)
        assert len(text) >= 5_000_000
        chunks = rag._split_text_into_chunks(text)
        assert all(len(chunk) <= EMBED_MAX_CHARS for chunk in chunks)
        joined = "\n".join(chunks)
        for i in (0, 12_345, len(lines) - 1):
            assert line.format(i) in joined

    def test_one_huge_line_is_cut_without_rescanning(self, tmp_path):
        rag = _make(tmp_path)
        text = " ".join(f"token{i}" for i in range(300_000))
        assert len(text) > _SENTENCE_SCAN_MAX_CHARS

        started = time.perf_counter()
        chunks = rag._split_text_into_chunks(text)
        elapsed = time.perf_counter() - started

        assert elapsed < TIME_LIMIT_S, f"chunking took {elapsed:.2f}s"
        assert all(len(chunk) <= EMBED_MAX_CHARS for chunk in chunks)
        assert "token299999" in chunks[-1]

    def test_long_punctuated_paragraph_still_splits_on_sentences(self, tmp_path):
        rag = _make(tmp_path)
        text = " ".join(f"Sentence number {i} ends here." for i in range(400))

        pieces = rag._split_long_paragraph(text)

        assert pieces[:2] == [
            "Sentence number 0 ends here.",
            "Sentence number 1 ends here.",
        ]
        assert len(pieces) == 400

    def test_one_line_json_is_cut_at_punctuation(self, tmp_path):
        rag = _make(tmp_path)
        names = [f'"record{i}"' for i in range(20_000)]
        text = "[" + ",".join(f'{{"name":{name}}}' for name in names) + "]"

        pieces = rag._split_long_paragraph(text)

        assert len(pieces) > 100
        assert "".join(pieces) == text
        assert all(piece[-1] in ",}]" for piece in pieces)

    def test_line_with_nowhere_to_break_is_cut_at_the_limit(self, tmp_path):
        rag = _make(tmp_path)
        pieces = rag._split_long_paragraph("x" * 10_000)
        assert [len(piece) for piece in pieces] == [1600] * 6 + [400]

    def test_sentence_splitter_refuses_an_unbounded_slice(self, tmp_path):
        rag = _make(tmp_path)
        with pytest.raises(ValueError, match="limit"):
            rag._split_into_sentences("a" * (_SENTENCE_SCAN_MAX_CHARS + 1))
