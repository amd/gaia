# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Whether this account can open this Linux PC's GPU.

Lemonade lists GPUs from sysfs, which any account can read. Vulkan needs the
GPU's ``/dev/dri/renderD*`` device, usually open to the ``render`` group only.
``cpp/src/gpu_linux.cpp`` mirrors this check.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

from gaia.llm.npu_linux import _group_name

#: NVIDIA's Vulkan driver uses /dev/nvidia*, so its render node decides nothing.
_NVIDIA_VENDOR = "0x10de"


def _can_open(node: Path) -> bool:
    return os.access(node, os.R_OK | os.W_OK)


def access_problem(root: Path = Path("/")) -> Optional[str]:
    """What stops this account from using the GPU and how to fix it, or None.

    None too when there is no GPU to judge, or when any GPU can be opened.
    """
    if not sys.platform.startswith("linux"):
        return None
    blocked = None
    for entry in sorted((root / "sys/class/drm").glob("renderD*")):
        try:
            vendor = (entry / "device/vendor").read_text().strip().lower()
        except OSError:
            return None  # not a PCI GPU this check knows
        node = root / "dev/dri" / entry.name
        if vendor == _NVIDIA_VENDOR or _can_open(node):
            return None
        blocked = blocked or node
    if blocked is None:
        return None
    where = blocked.as_posix()
    try:
        group = _group_name(blocked.stat().st_gid)
    except FileNotFoundError:
        return (
            f"The GPU's device ({where}) is missing, so models can't use the GPU. "
            "In a container, pass /dev/dri through to it; otherwise reinstall the "
            "GPU driver and restart the PC."
        )
    except OSError:
        group = None
    fix = (
        f"Add your account to the {group} group"
        if group
        else "Give your account read and write access to it"
    )
    return (
        f"Your account can't open the GPU ({where}), so models can't use it. "
        f"{fix}, then sign out and back in, and restart GAIA."
    )
