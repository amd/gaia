# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Secret values in settings files never reach the document index (#11533)."""

import json
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from gaia.credential_shapes import redact_config_secrets
from gaia.rag.sdk import RAGSDK, RAGConfig
from gaia.utils.document_formats import SETTINGS_EXTENSIONS

_FIXTURE = json.loads(
    (
        Path(__file__).resolve().parents[2] / "fixtures" / "config_secret_cases.json"
    ).read_text(encoding="utf-8")
)


def _rag(tmp_path):
    config = RAGConfig(
        cache_dir=str(tmp_path / "cache"),
        allowed_paths=[str(tmp_path)],
        use_llm_chunking=False,
    )
    with patch("gaia.rag.sdk.AgentSDK"):
        sdk = RAGSDK(config)
    sdk._load_embedder = lambda: None
    sdk._encode_texts = lambda texts, **_: np.ones((len(texts), 4), dtype="float32")
    sdk._get_hmac_key = lambda: b"test-cache-key" * 3
    return sdk


@pytest.mark.parametrize("case", _FIXTURE["cases"], ids=lambda c: c["input"][:40])
def test_a_secret_value_is_masked_and_its_name_kept(case):
    assert redact_config_secrets(case["input"]) == case["masked"]


#: One-line and many-line files that once took minutes, or could.
_SHAPES = {
    "nested braces": "{a: ",
    "nested secrets": "{token: ",
    "nested templates": "{token: <",
    "nested maps": "{tokens: {",
    "nested names": "{name: ",
    "groups": "api_keys:\n  a: b\n",
    "quotes": '"a=',
    "unclosed quotes": ",a='",
    "commas": ",a",
    "minified": '{"a":"b"},',
    "secret pairs": "{password: ab},",
    "brackets": "token = [\n",
    "open lists": "x = [\n",
    "lone brackets": "[\n",
    "list items": '\n["a"',
    "headings": '\n[a "b" tokens:c]\nd = e',
    "wide headings": '[a "b":',
    "triple quotes": 'token = """\n',
    "blocks": "password:\n",
    "blank lines": "password:\n\n\n\n\n",
    "spaces": " ",
    "continuations": "token=\\\n",
    "strings ending in a name": '"x;token="\n',
    "lists in strings": '"token=[',
    "escaped quotes": ';token=\\"',
    "words": " a",
    "wide gaps": "a          ",
    "spaced settings": " token=true",
    "spaced names": " api key=true",
    "equals signs": "=token",
    "open templates": " token=<a",
    "values over lines": 'token="a\nb"\n',
    "open quotes": '- "\n',
    "commas in strings": '"token=a,b',
    "commented settings": "#token:\n",
    "commented lists": "#token: [\n",
    "short comments": "#token: a\n\nb\n",
    "flags": " --token a",
    "flags in a list": '"--token", ',
    "flags with nothing after": '"--token" #',
    "flags in comments": '# x "--token",\n',
    "flags over lines": "- --token\n\n",
    "dashes": "- ",
}


def _mixes(count):
    """The same random files as SettingsFileMixes in cpp/tests/test_secrets.cpp."""
    seed = 1

    def pick(items):
        nonlocal seed
        seed = seed * 48271 % 2147483647
        return items[seed % len(items)]

    kinds = (_FIXTURE["mixes"]["lines"], _FIXTURE["mixes"]["secrets"])
    for _ in range(count):
        size = pick(range(2, 7))
        yield "\n".join(pick(pick(kinds)) for _ in range(size)) + pick(("", "\n"))


def test_no_mix_of_addresses_and_quotes_shows_a_secret():
    for text in _mixes(20_000):
        assert "hunter2-x" not in redact_config_secrets(text), text


@pytest.mark.parametrize("shape", _SHAPES)
def test_a_megabyte_of_any_shape_is_read_in_one_pass(shape, monkeypatch):
    # The generic file mask has its own tests; this times the settings mask.
    monkeypatch.setattr("gaia.credential_shapes.redact_file_text", lambda text: text)
    unit = _SHAPES[shape]
    text = "x = " + unit * (1_000_000 // len(unit))
    started = time.process_time()
    redact_config_secrets(text)
    # A few seconds on a slow PC; reading the rest again per setting takes minutes.
    assert time.process_time() - started < 40


def test_a_secret_at_the_end_of_a_long_line_is_masked():
    line = "x = " + "{a: " * 50_000 + "{password: hunter2-x}"
    assert "hunter2-x" not in redact_config_secrets(line)


@pytest.mark.parametrize("opens, closes", [("[", "]"), ('"""', '"""')])
def test_a_long_value_is_masked_to_its_end(opens, closes):
    entries = "hunter2-x,\n" * 5_000
    text = f"api_keys = {opens}\n{entries}{closes}\nport = 1"
    assert redact_config_secrets(text) == "api_keys = [redacted]\nport = 1"


def test_every_settings_file_type_is_masked():
    assert sorted(SETTINGS_EXTENSIONS) == _FIXTURE["extensions"]


@pytest.mark.parametrize("suffix", [".conf", ".properties", ".ini", ".yaml"])
def test_the_index_and_its_cache_hold_no_secret(tmp_path, suffix):
    doc = tmp_path / f"app{suffix}"
    doc.write_text("server.port: 8443\ndb.password: hunter2-x\n", encoding="utf-8")
    sdk = _rag(tmp_path)

    assert sdk.index_document(str(doc))["success"]

    assert "8443" in " ".join(sdk.chunks) and "db.password" in " ".join(sdk.chunks)
    assert "hunter2-x" not in " ".join(sdk.chunks)
    for cached in (tmp_path / "cache").iterdir():
        assert b"hunter2-x" not in cached.read_bytes()


@pytest.mark.parametrize(
    "older",
    [
        {"SETTINGS_EXTENSIONS": frozenset()},
        {"_SETTINGS_MASK": True, "redact_config_secrets": lambda text: text},
    ],
    ids=["no masking", "less masking"],
)
def test_a_cache_written_before_masking_is_replaced(tmp_path, older):
    doc = tmp_path / "app.conf"
    doc.write_text("# run: app --password hunter2-x\n", encoding="utf-8")
    with patch.multiple("gaia.rag.sdk", **older):
        assert _rag(tmp_path).index_document(str(doc))["success"]

    sdk = _rag(tmp_path)
    assert sdk.index_document(str(doc))["success"]

    assert "hunter2-x" not in " ".join(sdk.chunks)
    for cached in (tmp_path / "cache").iterdir():
        assert b"hunter2-x" not in cached.read_bytes()
