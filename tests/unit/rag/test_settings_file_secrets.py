# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Secret values in settings files never reach the document index (#11533)."""

import json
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


def test_a_cache_written_before_masking_is_replaced(tmp_path):
    doc = tmp_path / "app.conf"
    doc.write_text("db.password = hunter2-x\n", encoding="utf-8")
    with patch("gaia.rag.sdk.SETTINGS_EXTENSIONS", frozenset()):
        assert _rag(tmp_path).index_document(str(doc))["success"]

    sdk = _rag(tmp_path)
    assert sdk.index_document(str(doc))["success"]

    assert "hunter2-x" not in " ".join(sdk.chunks)
    for cached in (tmp_path / "cache").iterdir():
        assert b"hunter2-x" not in cached.read_bytes()
