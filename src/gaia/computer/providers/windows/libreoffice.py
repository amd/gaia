# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Match LibreOffice launchers to the window hosted by soffice.bin."""

import ctypes
from functools import lru_cache
from pathlib import Path

_COMPONENTS = ("Writer", "Calc", "Impress", "Draw", "Math", "Base")


@lru_cache(maxsize=1)
def _program():
    # CSIDL_PROGRAM_FILES, independent of the worker's redirected profile.
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x26, None, 0, buf) != 0:
        return None
    return Path(buf.value) / "LibreOffice" / "program" if buf.value else None


def launcher(app_id, exe):
    """Use only a fixed launcher matching both registered ID and executable."""
    for name in _COMPONENTS:
        if app_id != "TheDocumentFoundation.LibreOffice." + name:
            continue
        if exe != "s" + name.lower():
            return None
        root = _program()
        if root is None:
            return None
        program = root / (exe + ".exe")
        if program.is_file() and program.resolve() == program:
            return program
    return None


def window_component(image, title):
    """Only a component frame counts, never the splash or template dialog."""
    root = _program()
    if root is None or Path(image) != root / "soffice.bin":
        return None
    for name in _COMPONENTS:
        if title.endswith((" - LibreOffice " + name, " \u2014 LibreOffice " + name)):
            return "s" + name.lower()
    return None
