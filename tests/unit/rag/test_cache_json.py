# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A document's cache is written and read without one long JSON call."""

import json
import random
from unittest.mock import patch

import pytest

from gaia.rag import cache_json
from gaia.rag import sdk as rag_sdk
from gaia.utils import file_lock

#: A JSON call this size takes about a millisecond.
MAX_CALL_CHARS = 512 * 1024


@pytest.fixture
def rag(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = rag_sdk.RAGSDK(rag_sdk.RAGConfig(cache_dir=str(tmp_path / "cache")))
    sdk._get_hmac_key = lambda: b"test-cache-key" * 3
    return sdk


def _document(megabytes):
    line = 'Row "7"\tC:\\data\\été 数据 😀 litres\n'
    text = line * (megabytes * 1024 * 1024 // len(line))
    return {
        "chunks": [text[i : i + 1500] for i in range(0, len(text), 1500)],
        "full_text": text,
        "metadata": {"num_pages": None, "page_warnings": {"3": "blurry"}},
    }


def _as_before(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def test_no_json_call_covers_a_big_document(rag, tmp_path, monkeypatch):
    # json holds the interpreter lock for a whole call, so its size is the freeze.
    data = _document(4)
    sizes = []
    dumps, loads, decode = json.dumps, json.loads, cache_json._DECODE

    def recorded_dumps(*args, **kwargs):
        out = dumps(*args, **kwargs)
        sizes.append(len(out))
        return out

    def recorded_loads(raw, *args, **kwargs):
        sizes.append(len(raw))
        return loads(raw, *args, **kwargs)

    def recorded_decode(text, at):
        value, end = decode(text, at)
        sizes.append(end - at)
        return value, end

    monkeypatch.setattr(json, "dumps", recorded_dumps)
    monkeypatch.setattr(json, "loads", recorded_loads)
    monkeypatch.setattr(cache_json, "_DECODE", recorded_decode)
    path = str(tmp_path / "cache" / "doc.json")
    rag._save_cache(path, data)
    assert rag._verify_and_load_cache(path) == data
    assert sizes and max(sizes) <= MAX_CALL_CHARS


def test_the_file_is_the_same_as_before(rag, tmp_path):
    data = _document(1)
    path = tmp_path / "cache" / "doc.json"
    rag._save_cache(str(path), data)
    assert path.read_bytes() == _as_before(data)


@pytest.mark.parametrize("key", [1, None, False])
def test_bad_cache_key_cannot_replace_a_readable_document(rag, tmp_path, key):
    path = str(tmp_path / "cache" / "doc.json")
    original = {"full_text": "First", "metadata": {"pages": {"1": 12}}}
    rag._save_cache(path, original)
    with pytest.raises(TypeError, match="cache keys must be strings"):
        rag._save_cache(path, {"full_text": "Second", key: 12})
    assert rag._verify_and_load_cache(path) == original


def test_any_document_survives_and_damage_is_refused_like_json_does():
    rng = random.Random(7)
    letters = 'ab "\\/\n\t\x00\x1f\x7fé語😀\u2028u{}[],:'

    def word(most):
        return "".join(rng.choice(letters) for _ in range(rng.randrange(most)))

    def outcome(parse, raw):
        try:
            return parse(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return "refused"

    for _ in range(300):
        data = {
            word(5): rng.choice(
                [word(700), [word(30) for _ in range(rng.randrange(80))], {}, [], 1.5]
            )
            for _ in range(rng.randrange(5))
        }
        raw = b"".join(cache_json.dump_pieces(data))
        assert raw == _as_before(data)
        assert cache_json.load(raw) == data
        assert cache_json.load(json.dumps(data, indent=2).encode()) == data
        cut = rng.randrange(len(raw))
        damaged = raw[:cut] + rng.choice([b"", b'"', b"}", b"\\", b"\xff"])
        damaged += raw[cut + 1 :]
        assert outcome(cache_json.load, damaged) == outcome(json.loads, damaged)


@pytest.mark.parametrize("tail", ["\\", "😀", "é"])
def test_a_slice_never_cuts_an_escape_or_a_character(tail):
    for pad in range(8):
        data = {"full_text": "x" * pad + tail * 200_000}
        assert cache_json.load(b"".join(cache_json.dump_pieces(data))) == data
        assert cache_json.load(json.dumps(data).encode()) == data


def test_a_full_disk_leaves_the_old_cache_readable(rag, tmp_path, monkeypatch):
    path = str(tmp_path / "cache" / "doc.json")
    old = {"chunks": ["old"], "full_text": "old", "metadata": {}}
    rag._save_cache(path, old)

    def full(_fd):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(file_lock.os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        rag._save_cache(path, _document(1))
    monkeypatch.undo()
    assert rag._verify_and_load_cache(path) == old
    left = sorted(p.name for p in (tmp_path / "cache").iterdir())
    assert [n for n in left if "lock" not in n] == ["doc.json", "doc.json.sig"]
