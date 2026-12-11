# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What the terminal-hub publisher adds on top of the shared publish path.

The lane an artifact takes (inline through the Worker, or straight into R2 by
reference) and the exact wire shape of both live in ``util/hub_r2_publish.py``
and are tested once, in tests/unit/test_hub_r2_publish.py. This file covers only
what this script does: which doc bytes ride under which Worker field, and the
summary record gen_binaries_lock.py reads.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest
import requests

PACKAGING = Path(__file__).resolve().parents[2] / "hub" / "components" / "terminal-hub"
_spec = importlib.util.spec_from_file_location(
    "terminal_hub_publish_to_r2", PACKAGING / "publish_to_r2.py"
)
assert _spec and _spec.loader
pub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pub)

R2_ENV = ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "CLOUDFLARE_ACCOUNT_ID")

# publish_one keyword -> (Worker field, upload filename, content type)
DOC_FIELDS = {
    "readme_bytes": ("readme", "README.md", "text/markdown"),
    "changelog_bytes": ("changelog", "CHANGELOG.md", "text/markdown"),
    "spec_bytes": ("spec", "SPEC.md", "text/markdown"),
    "skill_bytes": ("skill", "SKILL.md", "text/markdown"),
    "evaluation_bytes": ("evaluation", "EVALUATION.md", "text/markdown"),
    "capability_matrix_bytes": (
        "capability_matrix",
        "CAPABILITY_MATRIX.md",
        "text/markdown",
    ),
    "eval_scorecard_bytes": ("eval_scorecard", "eval-scorecard.md", "text/markdown"),
    "package_files_bytes": (
        "package_files",
        "package-files.json",
        "application/json",
    ),
}


class _Resp:
    """Stands in for the Worker, echoing the sha it would have recorded."""

    status_code = 201

    def __init__(self, sha: str) -> None:
        self._sha = sha

    def json(self) -> dict:
        return {"published": {"artifact": {"sha256": self._sha}}}


@pytest.fixture
def manifest(tmp_path: Path) -> Path:
    p = tmp_path / "gaia-agent.yaml"
    p.write_text("id: demo\nversion: 1.2.3\n", encoding="utf-8")
    return p


@pytest.fixture
def captured(monkeypatch):
    """Capture the outgoing POST and any R2 upload, without performing either."""
    seen: dict = {"files": None, "put": None}

    def fake_post(url, headers=None, files=None, timeout=None):
        seen["files"] = files
        sha = (files.get("artifact_ref_sha256") or (None, None))[1]
        if sha is None:
            sha = hashlib.sha256(files["artifact"][1].read()).hexdigest()
        return _Resp(sha)

    class _S3:
        def put_object(self, **kw):
            seen["put"] = kw

    class _Config:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(
        requests, "head", lambda *a, **k: type("H", (), {"status_code": 404})()
    )
    monkeypatch.setitem(
        sys.modules,
        "boto3",
        type("m", (), {"client": staticmethod(lambda *a, **k: _S3())}),
    )
    monkeypatch.setitem(sys.modules, "botocore", type("m", (), {}))
    monkeypatch.setitem(
        sys.modules, "botocore.config", type("m", (), {"Config": _Config})
    )
    for name in R2_ENV:
        monkeypatch.setenv(name, "v")
    return seen


def _artifact(tmp_path: Path, size: int, name: str) -> Path:
    p = tmp_path / name
    p.write_bytes(b"x" * size)
    return p


def test_doc_bytes_ride_under_the_workers_field_names(manifest, tmp_path, captured):
    docs = {kw: kw.encode() for kw in DOC_FIELDS}

    pub.publish_one(
        base_url="https://hub.example",
        manifest_path=manifest,
        manifest={"id": "demo", "version": "1.2.3"},
        artifact_path=_artifact(tmp_path, 1024, "gaia-agent-win-x64.exe"),
        platform_key="win-x64",
        token="tok",
        **docs,
    )

    files = captured["files"]
    for kw, (field, upload_name, content_type) in DOC_FIELDS.items():
        assert files[field] == (upload_name, kw.encode(), content_type)


def test_absent_docs_send_no_part(manifest, tmp_path, captured):
    pub.publish_one(
        base_url="https://hub.example",
        manifest_path=manifest,
        manifest={"id": "demo", "version": "1.2.3"},
        artifact_path=_artifact(tmp_path, 1024, "gaia-agent-win-x64.exe"),
        platform_key="win-x64",
        token="tok",
    )

    assert set(captured["files"]) == {"manifest", "artifact"}


@pytest.mark.parametrize(
    "name, executable",
    [
        ("gaia-agent-linux-x64", "gaia-agent"),
        ("gaia-agent-win-x64.exe", "gaia-agent.exe"),
        ("demo-1.2.3-x64-setup.exe", "demo-1.2.3-x64-setup.exe"),
    ],
)
def test_an_oversized_artifact_keeps_the_summary_record_shape(
    manifest, tmp_path, captured, name, executable
):
    """The by-reference lane must not change what gen_binaries_lock.py reads."""
    size = pub.DIRECT_UPLOAD_THRESHOLD + 1
    rec = pub.publish_one(
        base_url="https://hub.example",
        manifest_path=manifest,
        manifest={"id": "demo", "version": "1.2.3"},
        artifact_path=_artifact(tmp_path, size, name),
        platform_key="x",
        token="tok",
    )

    assert captured["put"] is not None
    assert rec == {
        "platform": "x",
        "filename": name,
        "executable": executable,
        "sha256": hashlib.sha256(b"x" * size).hexdigest(),
        "size": size,
        "_published": True,
    }
