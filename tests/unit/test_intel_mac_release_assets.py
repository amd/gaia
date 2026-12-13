# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/intel_mac_release_assets.py: the Intel Mac files reach a published release.

publish.yml publishes without darwin-x64 and attaches it afterwards, so these pin
what that late attach uploads, the checksum lines it adds, and the note it
leaves when the Intel build did not deliver.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import intel_mac_release_assets as ima  # noqa: E402

TAG = "v0.28.0-rc7"
VERSION = "0.28.0-rc.7"
PKG = f"gaia-{VERSION}-darwin-x64.pkg"
AGENT = "gaia-agent-darwin-x64"
BODY = "## Release notes\n\nThe rest of the release.\n"


def _leg(root: Path, platform: str) -> None:
    exe = platform.startswith("win32")
    filename = f"gaia-agent-{platform}{'.exe' if exe else ''}"
    leg = root / f"gaia-agent-{platform}"
    leg.mkdir(parents=True)
    data = platform.encode()
    (leg / filename).write_bytes(data)
    meta = {
        "component": "sidecar",
        "platform": platform,
        "filename": filename,
        "executable": "gaia-agent.exe" if exe else "gaia-agent",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    (leg / f"sidecar-{platform}.meta.json").write_text(json.dumps([meta]))


def _sums(*names: str) -> str:
    return "".join(f"{'0' * 64}  {n}\n" for n in names)


@pytest.fixture
def ws(tmp_path):
    """A run where every Intel Mac build delivered, after the release exists."""
    root = tmp_path
    (root / "core" / "tui-gaia-core-darwin-x64").mkdir(parents=True)
    (root / "core" / "tui-gaia-core-darwin-x64" / ima.CORE).write_bytes(b"core")
    (root / "pkg").mkdir()
    (root / "pkg" / PKG).write_bytes(b"pkg")
    for p in ("win32-x64", "darwin-arm64", "linux-x64", "darwin-x64"):
        _leg(root / "flagship", p)
    cur = root / "current"
    cur.mkdir()
    (cur / ima.CORE_SUMS).write_text(_sums("gaia-core-win32-x64.tar.gz"))
    (cur / ima.INSTALLER_SUMS).write_text(_sums(f"gaia-{VERSION}-darwin-arm64.pkg"))
    (cur / "body.md").write_text(BODY)
    return root


def _prepare(ws: Path, **overrides):
    kwargs = dict(
        tag=TAG,
        version=VERSION,
        commit="deadbeef",
        package=True,
        installers_attached=True,
        core_dir=ws / "core",
        pkg_dir=ws / "pkg",
        flagship_dir=ws / "flagship",
        current=ws / "current",
        out=ws / "out",
    )
    kwargs.update(overrides)
    return ima.prepare(**kwargs)


def _summed(path: Path) -> dict[str, str]:
    return {
        line.split()[1]: line.split()[0]
        for line in path.read_text().splitlines()
        if line.strip()
    }


def test_everything_delivered_attaches_with_checksums_and_no_note(ws):
    uploads, missing, changed = _prepare(ws)
    assert missing == [] and changed is False
    assert sorted(uploads) == sorted(
        [
            ima.CORE,
            ima.CORE_SUMS,
            PKG,
            ima.INSTALLER_SUMS,
            AGENT,
            "gaia-agent-release.json",
        ]
    )
    out = ws / "out"
    assert (out / "upload.txt").read_text().split() == uploads
    core_sums = _summed(out / ima.CORE_SUMS)
    assert core_sums[ima.CORE] == hashlib.sha256(b"core").hexdigest()
    assert "gaia-core-win32-x64.tar.gz" in core_sums  # the rest are kept
    pkg_sums = _summed(out / ima.INSTALLER_SUMS)
    assert pkg_sums[PKG] == hashlib.sha256(b"pkg").hexdigest()
    assert f"gaia-{VERSION}-darwin-arm64.pkg" in pkg_sums
    manifest = json.loads((out / "gaia-agent-release.json").read_text())
    assert sorted(manifest["platforms"]) == [
        "darwin-arm64",
        "darwin-x64",
        "linux-x64",
        "win32-x64",
    ]
    assert manifest["releaseTag"] == TAG and manifest["commit"] == "deadbeef"
    assert not (out / "body.md").exists()


def test_nothing_delivered_attaches_nothing_and_says_so(tmp_path):
    cur = tmp_path / "current"
    cur.mkdir()
    (cur / "body.md").write_text(BODY)
    # The other platforms' agents are there; the Intel one is not.
    for p in ("win32-x64", "darwin-arm64", "linux-x64"):
        _leg(tmp_path / "flagship", p)
    uploads, missing, changed = _prepare(tmp_path)
    assert uploads == []
    assert missing == [ima.CORE, PKG, AGENT]
    assert changed is True
    body = (tmp_path / "out" / "body.md").read_text()
    assert body.startswith(BODY.rstrip("\n"))
    assert ima.NOTES_START in body and ima.NOTES_END in body
    for name in missing:
        assert f"`{name}`" in body
    assert (tmp_path / "out" / "upload.txt").read_text() == ""


def test_a_package_built_before_its_checksums_were_published_is_held(ws):
    uploads, missing, _ = _prepare(ws, installers_attached=False)
    assert missing == [PKG]
    assert PKG not in uploads and ima.INSTALLER_SUMS not in uploads


def test_a_final_with_no_intel_package_expects_none_and_no_agent(ws):
    final = dict(tag="v0.28.0", version="0.28.0", flagship_dir=None, package=False)
    uploads, missing, changed = _prepare(ws, **final)
    assert uploads == [ima.CORE, ima.CORE_SUMS]
    assert missing == [] and changed is False


def test_a_missing_checksum_file_stops_instead_of_writing_a_partial_one(ws):
    (ws / "current" / ima.CORE_SUMS).unlink()
    with pytest.raises(SystemExit, match="no gaia-core-SHA256SUMS.txt"):
        _prepare(ws)


def test_a_rerun_that_delivers_removes_the_note(ws):
    noted = ima.notes_with(BODY, [PKG])
    (ws / "current" / "body.md").write_text(noted)
    _, missing, changed = _prepare(ws)
    assert missing == [] and changed is True
    body = (ws / "out" / "body.md").read_text()
    assert ima.NOTES_START not in body
    assert body.rstrip("\n") == BODY.rstrip("\n")


def test_the_note_is_replaced_not_repeated():
    once = ima.notes_with(BODY, [PKG])
    twice = ima.notes_with(once, [AGENT])
    assert twice.count(ima.NOTES_START) == 1
    assert f"`{AGENT}`" in twice and f"`{PKG}`" not in twice


@pytest.mark.parametrize("prefix", ["", "*"])
def test_a_checksum_line_is_replaced(prefix):
    sums = f"{'1' * 64}  a.tar.gz\n{'2' * 64}  {prefix}{ima.CORE}\n"
    got = ima.with_checksum(sums, ima.CORE, "f" * 64)
    assert got == f"{'1' * 64}  a.tar.gz\n{'f' * 64}  {ima.CORE}\n"


def test_the_cli_writes_its_outputs(ws, monkeypatch):
    out_file = ws / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    (ws / "pkg" / PKG).unlink()
    code = ima.main(
        [
            "--tag", TAG, "--version", VERSION, "--commit", "deadbeef",
            "--package", "true", "--installers-attached", "true",
            "--core-dir", str(ws / "core"), "--pkg-dir", str(ws / "pkg"),
            "--flagship-dir", str(ws / "flagship"),
            "--current", str(ws / "current"), "--out", str(ws / "out"),
        ]
    )  # fmt: skip
    assert code == 0
    lines = out_file.read_text().splitlines()
    assert lines == ["uploads=true", "notes=true", f"missing={PKG}"]


def test_the_cli_refuses_a_flag_that_is_not_true_or_false(ws):
    with pytest.raises(SystemExit):
        ima.main(
            [
                "--tag", TAG, "--version", VERSION, "--commit", "x",
                "--package", "yes", "--installers-attached", "true",
                "--core-dir", "c", "--pkg-dir", "p", "--current", "c", "--out", "o",
            ]
        )  # fmt: skip
