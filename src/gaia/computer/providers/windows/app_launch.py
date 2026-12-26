# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Open a desktop program outside the lifetime of the GAIA worker."""

import ctypes
from pathlib import Path

from gaia.computer.errors import ComputerError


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


def open_program(program: Path) -> None:
    """Keep a document alive when GAIA's sidecar process tree exits."""
    from gaia.computer.providers.windows._com import ComThread

    def send():
        from comtypes.client import CreateObject

        _open_on_desktop(CreateObject("Shell.Application", dynamic=True), program)

    shell = ComThread("gaia-app-launch")
    try:
        shell.call(send, timeout=5)
    except ComputerError:
        raise
    except Exception as exc:
        raise ComputerError("Windows could not confirm the launch request.") from exc
    finally:
        shell.close()
