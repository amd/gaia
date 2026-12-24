# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""GAIA utilities."""

import importlib
from typing import TYPE_CHECKING

from gaia.utils.parsing import (
    PdfRenderError,
    detect_field_changes,
    extract_json_from_text,
    password_protected_message,
    pdf_open_error,
    pdf_page_to_image,
    validate_required_fields,
)

if TYPE_CHECKING:
    from gaia.utils.file_watcher import (  # noqa: F401
        FileChangeHandler,
        FileWatcher,
        FileWatcherMixin,
        compute_bytes_hash,
        compute_file_hash,
    )

# Loaded on first use: watchdog is slow to import, and every `gaia` command
# imports this package.
_LAZY = {
    "FileChangeHandler": "gaia.utils.file_watcher",
    "FileWatcher": "gaia.utils.file_watcher",
    "FileWatcherMixin": "gaia.utils.file_watcher",
    "compute_bytes_hash": "gaia.utils.file_watcher",
    "compute_file_hash": "gaia.utils.file_watcher",
}


def __getattr__(name):
    if name in _LAZY:
        return getattr(importlib.import_module(_LAZY[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    # File watching
    "FileChangeHandler",
    "FileWatcher",
    "FileWatcherMixin",
    # File hashing
    "compute_file_hash",
    "compute_bytes_hash",
    # Parsing utilities
    "extract_json_from_text",
    "password_protected_message",
    "pdf_open_error",
    "pdf_page_to_image",
    "PdfRenderError",
    "detect_field_changes",
    "validate_required_fields",
]
