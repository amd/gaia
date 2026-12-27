# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every terminal package ships gaia-agent's install record beside it.

The daemon starts a packaged gaia-agent only when it matches the
``gaia-agent.install.json`` beside it. The build scripts install that record
from the payload, and refuse a payload whose record does not match its agent.
They are run here up to their toolchain check, which needs fpm or pkgbuild.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER_TUI = REPO_ROOT / "installer" / "tui"
RECORD = "gaia-agent.install.json"
AGENT = b"\x7fELF pretend gaia-agent"

posix_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="the package build scripts run under a POSIX bash",
)

SCRIPTS = {
    "linux/build-packages.sh": ["--version", "1.2.3"],
    "macos/build-pkg.sh": ["--version", "1.2.3", "--arch", "arm64", "--allow-unsigned"],
}


def _payload(tmp_path: Path, record: dict | None) -> Path:
    payload = tmp_path / "payload"
    (payload / "core" / "_internal").mkdir(parents=True)
    for name in ("gaia-cli", "gaiacpp", "core/gaia"):
        (payload / name).write_bytes(b"#!/bin/sh\n")
    (payload / "gaia-agent").write_bytes(AGENT)
    (payload / "LICENSE.md").write_text("MIT\n", encoding="utf-8")
    if record is not None:
        (payload / RECORD).write_text(json.dumps(record) + "\n", encoding="utf-8")
    return payload


def _build(script: str, payload: Path, tmp_path: Path):
    # Toolchain-free PATH: the script must decide about the record before it
    # ever looks for fpm or pkgbuild.
    bin_dir = tmp_path / "tools"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("sha256sum", "shasum", "sed", "tr", "cut", "mkdir", "dirname"):
        found = shutil.which(tool)
        if found:
            (bin_dir / tool).symlink_to(found)
    return subprocess.run(
        [
            shutil.which("bash"),
            str(INSTALLER_TUI / script),
            *SCRIPTS[script],
            "--payload",
            str(payload),
            "--out",
            str(tmp_path / "out"),
        ],
        capture_output=True,
        text=True,
        env={"PATH": str(bin_dir)},
        check=False,
    )


def _toolchain_reached(result) -> bool:
    return "'fpm' not found" in result.stderr or "'pkgbuild' not found" in result.stderr


@posix_bash
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_wrapper_without_the_required_native_engine_cannot_ship(script, tmp_path):
    payload = _payload(tmp_path, None)
    (payload / "gaiacpp").unlink()
    result = _build(script, payload, tmp_path)
    assert result.returncode == 1
    assert "payload is missing 'gaiacpp'" in result.stderr
    assert not _toolchain_reached(result)


@posix_bash
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_matching_record_passes_and_reaches_the_toolchain(script, tmp_path):
    sha = hashlib.sha256(AGENT).hexdigest()
    payload = _payload(tmp_path, {"id": "gaia", "version": "0.3.0", "sha256": sha})
    result = _build(script, payload, tmp_path)
    assert result.returncode != 0
    assert _toolchain_reached(result), result.stderr
    assert "WARNING - the payload has no" not in result.stderr


@posix_bash
@pytest.mark.parametrize("script", SCRIPTS)
def test_an_uppercase_digest_still_matches(script, tmp_path):
    sha = hashlib.sha256(AGENT).hexdigest().upper()
    payload = _payload(tmp_path, {"id": "gaia", "version": "0.3.0", "sha256": sha})
    assert _toolchain_reached(_build(script, payload, tmp_path))


@posix_bash
@pytest.mark.parametrize("script", SCRIPTS)
def test_an_agent_changed_after_staging_stops_the_build(script, tmp_path):
    sha = hashlib.sha256(b"what was verified").hexdigest()
    payload = _payload(tmp_path, {"id": "gaia", "version": "0.3.0", "sha256": sha})
    result = _build(script, payload, tmp_path)
    assert result.returncode == 1
    assert "does not match" in result.stderr
    assert "fetch_gaiapy.py" in result.stderr
    assert not _toolchain_reached(result)


@posix_bash
@pytest.mark.parametrize("script", SCRIPTS)
@pytest.mark.parametrize(
    "record",
    [
        {"id": "gaia", "version": "0.3.0"},
        {"id": "gaia", "version": "0.3.0", "sha256": "PENDING"},
        {"id": "gaia", "version": "0.3.0", "sha256": "a" * 63},
    ],
    ids=["no-digest", "placeholder", "short"],
)
def test_a_record_without_a_real_digest_stops_the_build(script, record, tmp_path):
    result = _build(script, _payload(tmp_path, record), tmp_path)
    assert result.returncode == 1
    assert not _toolchain_reached(result)


@posix_bash
@pytest.mark.parametrize("script", SCRIPTS)
def test_a_stand_in_without_a_record_builds_with_a_warning(script, tmp_path):
    result = _build(script, _payload(tmp_path, None), tmp_path)
    assert _toolchain_reached(result), result.stderr
    assert f"WARNING - the payload has no {RECORD}" in result.stderr


@pytest.mark.parametrize("script", SCRIPTS)
def test_the_record_lands_beside_gaia_agent(script):
    text = (INSTALLER_TUI / script).read_text(encoding="utf-8")
    assert f'readonly AGENT_RECORD="{RECORD}"' in text
    if script.startswith("linux"):
        assert '"${STAGE}/usr/bin/${AGENT_RECORD}"' in text
    else:
        assert '"${BIN_ROOT}/${AGENT_RECORD}"' in text
        assert 'BIN_FILES+=("$AGENT_RECORD")' in text
        # Data, not a Mach-O: it must stay out of the codesign check.
        assert 'SIGNED_BINARIES+=("$AGENT_RECORD")' not in text


def _nsi() -> str:
    return (
        (INSTALLER_TUI / "nsis" / "gaia-setup.nsi")
        .read_text(encoding="utf-8")
        .replace("\r\n", "\n")
    )


def test_the_windows_setup_installs_and_removes_the_record():
    nsi = _nsi()
    assert re.search(rf'^!define AGENT_RECORD\s+"{re.escape(RECORD)}"', nsi, re.M)
    main = re.search(
        r'^Section "GAIA Terminal UI \(terminal\)" SecMain\n(.*?)^SectionEnd',
        nsi,
        re.M | re.S,
    ).group(1)
    assert (
        '!ifdef SHIP_AGENT_RECORD\n  File "${PAYLOAD_DIR}\\${AGENT_RECORD}"\n'
        '!else\n  Delete "$INSTDIR\\${AGENT_RECORD}"\n!endif'
    ) in main
    uninstall = re.search(
        r'^Section "Uninstall"\n(.*?)^SectionEnd', nsi, re.M | re.S
    ).group(1)
    assert 'Delete "$INSTDIR\\${AGENT_RECORD}"' in uninstall
    build = (INSTALLER_TUI / "nsis" / "build-setup.sh").read_text(encoding="utf-8")
    assert 'RECORD_DEFINE=("-DSHIP_AGENT_RECORD=1")' in build
    assert '"${RECORD_DEFINE[@]+"${RECORD_DEFINE[@]}"}"' in build


def test_the_smoke_tests_check_the_installed_record_on_real_agents():
    workflows = REPO_ROOT / ".github" / "workflows"
    tui = (workflows / "tui_installers.yml").read_text(encoding="utf-8")
    assert len(re.findall(r"^\s*agent_record$", tui, re.M)) == 2
    assert len(re.findall(rf"^\s*absent /usr/bin/{re.escape(RECORD)}$", tui, re.M)) == 2
    assert f"record=/usr/local/bin/{RECORD}" in tui
    win = (workflows / "windows_setup.yml").read_text(encoding="utf-8")
    assert "-StubSidecar:($env:SIDECAR -eq 'stub')" in win
    smoke = (INSTALLER_TUI / "nsis" / "smoke-test.ps1").read_text(encoding="utf-8")
    assert f'$record = "$tuiDir\\{RECORD}"' in smoke
