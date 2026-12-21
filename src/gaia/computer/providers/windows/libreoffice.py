# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Match LibreOffice launchers to the window hosted by soffice.bin."""

import ctypes
from functools import lru_cache
from pathlib import Path

from gaia.computer.errors import ComputerError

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


def _open_on_desktop(shell, program):
    from comtypes.automation import VARIANT

    # IShellWindows::FindWindowSW with CSIDL_DESKTOP, SWC_DESKTOP and
    # SWFO_NEEDDISPATCH. Use Explorer's shell, not the worker's process tree
    # or redirected user profile. No shortcut arguments or command string.
    hwnd = ctypes.c_long()
    desktop = shell.Windows().FindWindowSW(
        ctypes.byref(VARIANT(0)), ctypes.byref(VARIANT()), 8, ctypes.byref(hwnd), 1
    )
    if not desktop or not hwnd.value:
        raise ComputerError("The Windows desktop is not available.")
    desktop.Document.Application.ShellExecute(
        str(program), "", str(program.parent), "open", 1
    )


def open_component(program):
    """Keep a document alive when GAIA's sidecar process tree exits."""
    from gaia.computer.providers.windows._com import ComThread

    def send():
        from comtypes.client import CreateObject

        _open_on_desktop(CreateObject("Shell.Application", dynamic=True), program)

    shell = ComThread("gaia-office-launch")
    try:
        shell.call(send, timeout=5)
    except ComputerError:
        raise
    except Exception as exc:
        raise ComputerError("Windows could not confirm the launch request.") from exc
    finally:
        shell.close()


def window_component(image, title):
    """Only a component frame counts, never the splash or template dialog."""
    root = _program()
    if root is None or Path(image) != root / "soffice.bin":
        return None
    for name in _COMPONENTS:
        if title.endswith((" - LibreOffice " + name, " \u2014 LibreOffice " + name)):
            return "s" + name.lower()
    return None
