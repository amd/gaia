# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Windows setup unpacks only what a run uses.

A solid block is unpacked whole on every run, so a refusal or a terminal-only
install still paid for the desktop app. The two payloads that are already
compressed are stored as they are: lzma only slowed the build for them.
"""

import re
from pathlib import Path

NSI = Path(__file__).parents[2] / "installer" / "tui" / "nsis" / "gaia-setup.nsi"
STORED = (
    '"/oname=${UI_SETUP_NAME}" "${AGENT_UI_SETUP}"',
    '"${PAYLOAD_DIR}\\${AGENT_EXE}"',
)


def _code() -> list[str]:
    lines = NSI.read_text(encoding="utf-8").splitlines()
    return [
        line.strip()
        for line in lines
        if line.strip() and not line.strip().startswith(";")
    ]


def test_the_setup_is_not_one_solid_block():
    compressors = [line for line in _code() if line.startswith("SetCompressor")]
    assert compressors == ["SetCompressor lzma"]


def test_the_already_compressed_payloads_are_stored_and_nothing_else():
    code = _code()
    off = [i for i, line in enumerate(code) if line == "SetCompress off"]
    assert len(off) == len(STORED)
    for i, target in zip(off, STORED):
        assert code[i + 1] == f"File {target}", code[i + 1]
        # Back on at once, so the next file is compressed again.
        assert code[i + 2] == "SetCompress auto"
    assert not [line for line in code if re.match(r"SetCompress\s+force", line)]
