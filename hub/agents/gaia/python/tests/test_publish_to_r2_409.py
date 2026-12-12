# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The gaia publisher hands an HTTP 409 to the shared reader correctly.

What each 409 means is tested once, against ``util/hub_r2_publish.py``, in
tests/unit/test_hub_r2_publish.py. This file proves only this script's wiring:
its own ``_download_published`` / ``_listed_sha256`` names are the ones called,
``strict_immutable`` reaches the reader, and the summary record reports the
PUBLISHED bytes.
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

import pytest
import requests

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
_spec = importlib.util.spec_from_file_location(
    "gaia_publish_to_r2_409", PACKAGING / "publish_to_r2.py"
)
assert _spec and _spec.loader
pub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pub)

ARTIFACT_BYTES = b"x" * 1024
LOCAL_SHA = hashlib.sha256(ARTIFACT_BYTES).hexdigest()


class _Resp409:
    status_code = 409
    text = '{"error": {"code": "version_exists"}}'

    def json(self) -> dict:
        return {"error": {"code": "version_exists"}}


@pytest.fixture
def hub(monkeypatch, tmp_path):
    """Answer the POST with 409 version_exists and serve `remote` as published."""
    state = {"remote": (LOCAL_SHA, 1024)}
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Resp409())
    monkeypatch.setattr(pub, "_download_published", lambda *a, **k: state["remote"])
    monkeypatch.setattr(pub, "_listed_sha256", lambda *a, **k: state["remote"][0])
    manifest = tmp_path / "gaia-agent.yaml"
    manifest.write_text("id: gaia\nversion: 1.2.3\n", encoding="utf-8")
    artifact = tmp_path / "gaia-agent-linux-x64"
    artifact.write_bytes(ARTIFACT_BYTES)
    state["publish"] = lambda strict=False: pub.publish_one(
        base_url="https://hub.example",
        manifest_path=manifest,
        manifest={"id": "gaia", "version": "1.2.3"},
        artifact_path=artifact,
        component="sidecar",
        platform_key="linux-x64",
        token="tok",
        docs={},
        strict_immutable=strict,
    )
    return state


def test_version_exists_with_identical_bytes_is_a_no_op(hub):
    result = hub["publish"]()
    assert result["sha256"] == LOCAL_SHA
    assert result["_published"] is False


def test_version_exists_with_different_bytes_reports_the_published_ones(hub):
    hub["remote"] = ("f" * 64, 2048)
    result = hub["publish"]()
    assert (result["sha256"], result["size"]) == ("f" * 64, 2048)
    assert result["_published"] is False


def test_strict_immutable_refuses_different_published_bytes(hub):
    hub["remote"] = ("f" * 64, 2048)
    with pytest.raises(SystemExit, match="DIFFERENT sha256"):
        hub["publish"](strict=True)
