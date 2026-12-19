# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Linux desktop app ships a terminal add-on that loads on its floor distro.

node-pty publishes no Linux prebuild, so ``npm ci`` compiles ``pty.node`` on the
build runner and inherits that runner's glibc. rc10 built on ``ubuntu-latest``
(glibc 2.42) and the terminal failed to load on Debian 13 (#10993).
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "build-installers.yml"
BUILDER = REPO_ROOT / "src" / "gaia" / "apps" / "webui" / "electron-builder.yml"
CHECK_GLIBC = REPO_ROOT / "util" / "check_glibc_floor.py"

# The desktop app's Linux floor: Ubuntu 24.04, since Lemonade needs glibc 2.38.
FLOOR = "2.39"
GLIBCXX_FLOOR = "3.4.33"

# The glibc needs of the pty.node in the v0.28.1-rc10 .deb, in objdump -p layout.
RC10_PTY_NODE = """
Version References:
  required from libstdc++.so.6:
    0x0297f871 0x00 09 GLIBCXX_3.4.22
    0x08922974 0x00 07 GLIBCXX_3.4
  required from libgcc_s.so.1:
    0x0b792650 0x00 08 GCC_3.0
  required from libc.so.6:
    0x069691b2 0x00 06 GLIBC_2.42
    0x06969194 0x00 05 GLIBC_2.34
    0x09691a75 0x00 02 GLIBC_2.2.5
"""


def _load_check_glibc():
    spec = importlib.util.spec_from_file_location("check_glibc_floor", CHECK_GLIBC)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_job():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]


def _linux_row():
    rows = _build_job()["strategy"]["matrix"]["include"]
    return next(row for row in rows if row["platform"] == "linux")


def test_node_pty_is_unpacked_from_the_asar():
    unpack = yaml.safe_load(BUILDER.read_text(encoding="utf-8"))["asarUnpack"]
    assert "node_modules/node-pty/**" in unpack


def test_the_linux_build_runs_on_the_floor_distro_not_ubuntu_latest():
    assert _linux_row()["runner"] == "ubuntu-24.04"


def test_the_linux_build_checks_the_packaged_pty_node():
    step = next(
        s
        for s in _build_job()["steps"]
        if s.get("name") == "Verify the terminal's native module loads (Linux)"
    )
    assert step["if"] == "matrix.platform == 'linux'"
    script = step["run"]
    assert "app.asar.unpacked/node_modules/node-pty/build/Release/pty.node" in script
    assert "elf64-x86-64" in script
    assert re.search(
        rf"check_glibc_floor\.py \"\$\{{PTY\}}\" --max {re.escape(FLOOR)} "
        rf"--max-glibcxx {re.escape(GLIBCXX_FLOOR)}",
        script,
    )
    assert "ELECTRON_RUN_AS_NODE=1" in script and "pty.spawn" in script
    assert '"${APP}/.gaia-ui-bin" -e' in script
    assert "dpkg-deb -c" in script


def test_the_glibc_check_rejects_the_rc10_pty_node():
    cgf = _load_check_glibc()
    refs = cgf.version_references(RC10_PTY_NODE)
    found = cgf.offenders(
        refs, cgf.parse_version(FLOOR), cgf.parse_version(GLIBCXX_FLOOR)
    )
    assert found == ["libc.so.6: GLIBC_2.42 (floor 2.39)"]
