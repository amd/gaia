# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
File monitoring tool mixin (shared framework tool).

Provides directory monitoring for auto-indexing. Promoted from the chat agent
to ``gaia.agents.tools`` (#1102) so agents consume it without depending on the
chat package. NOTE: file search is handled by
``shell_tools.run_shell_command`` for flexibility.
"""

import os
from pathlib import Path
from typing import Any, Dict

from gaia.agents.base.verification import NOT_EXECUTED
from gaia.agents.tools.workspace_paths import _workspace_target
from gaia.logger import get_logger
from gaia.utils.thread_switching import fast_thread_switching

logger = get_logger(__name__)


class FileToolsMixin:
    """
    Mixin providing directory monitoring for auto-indexing.

    Tools provided:
    - add_watch_directory: Monitor directory for file changes and auto-index
    """

    def register_file_tools(self) -> None:
        """Register file operation tools."""
        from gaia.agents.base.tools import tool

        @tool()
        def add_watch_directory(directory: str) -> Dict[str, Any]:
            """Add directory to watch list with path validation and auto-indexing."""
            try:
                directory = str(_workspace_target(self, directory))
                is_allowed, reason = self.path_validator.validate_read(directory)
                if not is_allowed:
                    return {**NOT_EXECUTED, "status": "error", "error": reason}

                if not os.path.exists(directory):
                    return {
                        "status": "error",
                        "error": f"Directory not found: {directory}",
                    }

                if directory not in self.watch_directories:
                    if not self._watch_directory(directory):
                        return {
                            "status": "error",
                            "error": f"Failed to start watching directory: {directory}",
                            "has_errors": True,
                            "operation": "add_watch_directory",
                            "directory": directory,
                            "hint": (
                                "The directory was not added to the watch list. "
                                "Check the watcher error and try again."
                            ),
                        }
                    self.watch_directories.append(directory)

                    # Index existing files in the directory
                    path = Path(directory)
                    pdf_files = list(path.glob("*.pdf"))
                    indexed_count = 0

                    for pdf_file in pdf_files:
                        try:
                            with fast_thread_switching():
                                result = self.rag.index_document(str(pdf_file))
                            if result.get("success"):
                                self.indexed_files.add(str(pdf_file))
                                clear_restore_failure = getattr(
                                    self, "_clear_document_restore_failure", None
                                )
                                if callable(clear_restore_failure):
                                    clear_restore_failure(str(pdf_file))
                                indexed_count += 1
                                if hasattr(self, "debug") and self.debug:
                                    logger.debug(f"Auto-indexed: {pdf_file}")
                        except Exception as e:
                            logger.warning(f"Failed to index {pdf_file}: {e}")

                    # Auto-save session after adding watch directory
                    self._auto_save_session()

                    return {
                        "status": "success",
                        "message": f"Now watching: {directory}",
                        "total_files_found": len(pdf_files),
                        "files_indexed": indexed_count,
                    }
                else:
                    return {
                        "status": "success",
                        "message": f"Already watching: {directory}",
                    }
            except Exception as e:
                logger.error(f"Error adding watch directory: {e}")
                return {
                    "status": "error",
                    "error": str(e),
                    "has_errors": True,
                    "operation": "add_watch_directory",
                    "directory": directory,
                    "hint": "Failed to start watching directory. Check if directory exists and is readable.",
                }
