# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The flagship release pins the newest terminal UI and gaiacpp, not the committed ones.

The release used to copy the committed terminal-hub pin forward, and no one
moved it: `npx @amd-gaia/gaia` installed 0.25.0 while 0.28.1 was published.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
_spec = importlib.util.spec_from_file_location(
    "gaia_release_pins", PACKAGING / "release_pins.py"
)
assert _spec and _spec.loader
pins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pins)

HUB = "https://hub.test/agents/terminal-hub"


def _lock(tui="0.25.0", gaiacpp="0.28.0"):
    return {
        "components": {
            "tui": {"componentVersion": tui, "baseUrl": f"{HUB}/{tui}"},
            "gaiacpp": {"componentVersion": gaiacpp},
        }
    }


def _server(tui="0.28.1", tag="v0.28.1", files=None):
    pages = {
        f"{HUB}/manifest.json": json.dumps({"latest_version": tui}).encode(),
        pins.LATEST_RELEASE_URL: json.dumps({"tag_name": tag}).encode(),
        **(files or {}),
    }
    return pages.__getitem__


def test_a_stale_committed_pin_moves_to_the_newest_published_version():
    assert pins.newest_pins(_lock(), get=_server()) == {
        "tui_version": "0.28.1",
        "tui_base_url": f"{HUB}/0.28.1",
        "gaiacpp_version": "0.28.1",
        "gaiacpp_base_url": "https://github.com/amd/gaia/releases/download/v0.28.1",
    }


@pytest.mark.parametrize("server", [{"tui": "0.24.1"}, {"tag": "v0.27.9"}])
def test_users_are_never_moved_back(server):
    with pytest.raises(SystemExit, match="Refusing to move users back"):
        pins.newest_pins(_lock(), get=_server(**server))


@pytest.mark.parametrize("tag", ["v0.28.2-rc13", "agent-pkg-gaia-v0.3.14"])
def test_only_a_final_core_release_is_pinned(tag):
    with pytest.raises(SystemExit, match="not a final"):
        pins.newest_pins(_lock(), get=_server(tag=tag))


def _release(tampered=None):
    base = f"{pins.RELEASES_DOWNLOAD_URL}/v0.28.1"
    files = {
        f"{base}/{n}": n.encode() * 3 for n in pins.GAIACPP_ARTIFACT_NAMES.values()
    }
    sums = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {url.rsplit('/', 1)[1]}\n"
        for url, data in files.items()
    )
    files[f"{base}/{pins.SUMS_NAME}"] = sums.encode()
    if tampered:
        files[f"{base}/{tampered}"] = b"other bytes"
    return files


def test_every_gaiacpp_is_hashed_from_its_own_bytes():
    metas = pins.gaiacpp_metas("0.28.1", get=_server(files=_release()))
    assert {m["platform"] for m in metas} == set(pins.GAIACPP_ARTIFACT_NAMES)
    win = next(m for m in metas if m["platform"] == "win32-x64")
    assert win["executable"] == "gaiacpp.exe"
    data = b"gaiacpp-windows-x64.exe" * 3
    assert (win["sha256"], win["size"]) == (hashlib.sha256(data).hexdigest(), len(data))


def test_bytes_that_differ_from_the_release_list_are_not_pinned():
    files = _release(tampered="gaiacpp-linux-x64")
    with pytest.raises(SystemExit, match="Refusing to pin"):
        pins.gaiacpp_metas("0.28.1", get=_server(files=files))


def test_the_flagship_release_uses_these_pins():
    root = PACKAGING.parents[4]
    text = (root / ".github/workflows/release_agent_gaia.yml").read_text("utf-8")
    assert 'release_pins.py" newest' in text
    for name in ("tui_version", "tui_base_url", "gaiacpp_version", "gaiacpp_base_url"):
        flag = "--" + name.replace("_", "-")
        assert f'{flag} "${{{{ needs.version.outputs.{name} }}}}"' in text
