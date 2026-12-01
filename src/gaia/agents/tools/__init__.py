# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Shared tools for GAIA agents.

This package contains tool mixins that can be used across multiple agents.
"""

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
from .rag_tools import RAGToolsMixin
from .reasoning_tools import ReasoningEffortToolsMixin
from .scratchpad_tools import ScratchpadToolsMixin
from .screenshot_tools import ScreenshotToolsMixin
from .shell_tools import ShellToolsMixin
from .system_tools import SystemToolsMixin
from .user_input_tools import UserInputToolsMixin
from .wait_tools import WaitToolsMixin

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
    "RAGToolsMixin",
    "ReasoningEffortToolsMixin",
    "ScratchpadToolsMixin",
    "ScreenshotToolsMixin",
    "ShellToolsMixin",
    "SystemToolsMixin",
    "UserInputToolsMixin",
    "WaitToolsMixin",
    "DictationToolsMixin",
]
