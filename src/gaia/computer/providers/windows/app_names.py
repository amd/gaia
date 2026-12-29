# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Everyday process names shared by Windows app and window discovery."""

from typing import Dict, Tuple

#: Everyday names for apps whose process name says little.
APP_ALIASES: Dict[str, Tuple[str, ...]] = {
    "settings": ("systemsettings",),
    "windows settings": ("systemsettings",),
    "calculator": ("calculatorapp", "calc"),
    "calc": ("calculatorapp", "calc"),
    "notepad": ("notepad",),
    "paint": ("mspaint",),
    "file explorer": ("explorer",),
    "explorer": ("explorer",),
    "files": ("explorer",),
    "word": ("winword",),
    "excel": ("excel",),
    "powerpoint": ("powerpnt",),
    "outlook": ("olk", "outlook"),
    "teams": ("ms-teams", "teams"),
    "edge": ("msedge",),
    "chrome": ("chrome",),
    "firefox": ("firefox",),
    "terminal": ("windowsterminal",),
    "task manager": ("taskmgr",),
    "photos": ("photos", "microsoft.photos"),
    "clock": ("time",),
    "snipping tool": ("snippingtool",),
    "media player": ("microsoft.media.player",),
    "spotify": ("spotify",),
    "discord": ("discord",),
    "slack": ("slack",),
    "vs code": ("code",),
    "vscode": ("code",),
    "visual studio code": ("code",),
}
