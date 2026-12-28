# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Shared tools for GAIA agents.

This package contains tool mixins that can be used across multiple agents.
"""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .app_help_tools import AppHelpToolsMixin
    from .audio_generation_tools import AudioGenerationToolsMixin
    from .audio_tools import AudioToolsMixin
    from .browser_tools import BrowserToolsMixin
    from .browser_use_tools import BrowserUseToolsMixin
    from .cli_setup_tools import CliSetupToolsMixin
    from .code_index_tools import CodeIndexToolsMixin
    from .dictation_tools import DictationToolsMixin
    from .file_io_tools import FileIOToolsMixin
    from .file_monitor_tools import FileToolsMixin
    from .file_tools import FileSearchToolsMixin
    from .filesystem_tools import FileSystemToolsMixin
    from .plan_tools import PlanToolsMixin
    from .rag_tools import RAGToolsMixin
    from .reasoning_tools import ReasoningEffortToolsMixin
    from .scratchpad_tools import ScratchpadToolsMixin
    from .screenshot_tools import ScreenshotToolsMixin
    from .shell_tools import ShellToolsMixin
    from .system_tools import SystemToolsMixin
    from .user_input_tools import UserInputToolsMixin
    from .wait_tools import WaitToolsMixin

# Each mixin loads on first use: importing one tool module must not pull in
# every other mixin's dependencies (the RAG SDK, pypdf, numpy).
_MIXIN_MODULES = {
    "AppHelpToolsMixin": "app_help_tools",
    "AudioGenerationToolsMixin": "audio_generation_tools",
    "AudioToolsMixin": "audio_tools",
    "BrowserToolsMixin": "browser_tools",
    "BrowserUseToolsMixin": "browser_use_tools",
    "CliSetupToolsMixin": "cli_setup_tools",
    "CodeIndexToolsMixin": "code_index_tools",
    "DictationToolsMixin": "dictation_tools",
    "FileIOToolsMixin": "file_io_tools",
    "FileToolsMixin": "file_monitor_tools",
    "FileSearchToolsMixin": "file_tools",
    "FileSystemToolsMixin": "filesystem_tools",
    "PlanToolsMixin": "plan_tools",
    "RAGToolsMixin": "rag_tools",
    "SystemToolsMixin": "system_tools",
    "ReasoningEffortToolsMixin": "reasoning_tools",
    "ScratchpadToolsMixin": "scratchpad_tools",
    "ScreenshotToolsMixin": "screenshot_tools",
    "ShellToolsMixin": "shell_tools",
    "UserInputToolsMixin": "user_input_tools",
    "WaitToolsMixin": "wait_tools",
}


def __getattr__(name: str) -> Any:
    module = _MIXIN_MODULES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


__all__ = [
    "AppHelpToolsMixin",
    "AudioGenerationToolsMixin",
    "AudioToolsMixin",
    "BrowserToolsMixin",
    "BrowserUseToolsMixin",
    "CliSetupToolsMixin",
    "CodeIndexToolsMixin",
    "FileIOToolsMixin",
    "FileSearchToolsMixin",
    "FileToolsMixin",
    "FileSystemToolsMixin",
    "PlanToolsMixin",
    "RAGToolsMixin",
    "SystemToolsMixin",
    "ReasoningEffortToolsMixin",
    "ScratchpadToolsMixin",
    "ScreenshotToolsMixin",
    "ShellToolsMixin",
    "UserInputToolsMixin",
    "WaitToolsMixin",
    "DictationToolsMixin",
]
