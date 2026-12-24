# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shared stand-ins for tests that drive the file search tools."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin


class Sandbox:
    """Stand-in for PathValidator: the paths the chat was granted."""

    scratch_dir = None

    def __init__(self, *paths):
        self.allowed_paths = {Path(p).resolve() for p in paths}

    def is_path_allowed(self, path, prompt_user=True):
        resolved = Path(path).resolve()
        return any(
            resolved == root or root in resolved.parents for root in self.allowed_paths
        )

    def validate_read(self, path, prompt_user=True):
        if not self.is_path_allowed(path, prompt_user=prompt_user):
            return False, f"Access denied: '{path}' is not in allowed paths"
        return True, ""

    def confine_roots(self, roots):
        """Keeps a drive-wide walk inside the temp home, off the real disk."""
        confined = []
        for root in map(Path, roots):
            if self.is_path_allowed(root):
                confined.append(root)
            else:
                confined.extend(
                    a for a in sorted(self.allowed_paths) if root in a.parents
                )
        return confined


def find_files_in(*allowed):
    """The ``find_files`` tool of an agent granted the folders *allowed*."""

    class Agent(FileSystemToolsMixin):
        def __init__(self):
            self._web_client = None
            self._path_validator = Sandbox(*allowed)
            self._fs_index = None
            self._tools = {}
            self._bookmarks = {}

    registered = {}

    def mock_tool(atomic=True, **_kwargs):
        def decorator(func):
            registered[func.__name__] = func
            return func

        return decorator

    with patch("gaia.agents.base.tools.tool", mock_tool):
        Agent().register_filesystem_tools()
    return registered["find_files"]
