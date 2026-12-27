# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""File tool ownership when an agent combines several mixins."""

from typing import Any, Callable, Optional

from gaia.agents.base import tools

# Keep the signatures used by the existing profiles when the mixins overlap.
_SEARCH = "gaia.agents.tools.file_tools"
_IO = "gaia.agents.tools.file_io_tools"
_FS = "gaia.agents.tools.filesystem_tools"
_PRIORITY = {"read_file": (_IO, _SEARCH, _FS), "browse_directory": (_SEARCH, _FS)}


def current_owner(host: Any, name: str) -> Optional[str]:
    """Check this registration phase first, then this agent's earlier snapshot."""
    build = tools._BUILD_NAMES.get()
    # A cached agent refreshes outside a build and takes a fresh snapshot
    # from the registry. Its old snapshot cannot supply a missing entry.
    if build is None or name in build:
        entry = tools._TOOL_REGISTRY.get(name)
    else:
        # A subclass can register another mixin after super().__init__().
        # Its snapshot can also contain unrelated agents' global entries.
        snapshot = getattr(host, "_instance_tools", None) or {}
        withheld = getattr(host, "_withheld_tool_entries", None) or {}
        entry = snapshot.get(name) or withheld.get(name)
    function = (entry or {}).get("function")
    if getattr(function, "_gaia_file_host", None) is host:
        return function.__module__
    return None


def file_tool(host: Any, **options: Any) -> Callable:
    """Bind a file tool to its host and only replace a lower-priority sibling."""

    def register(function: Callable) -> Callable:
        order = _PRIORITY.get(function.__name__, ())
        owner = current_owner(host, function.__name__)
        source = function.__module__
        replace = owner in order and source in order and owner != source
        if replace and order.index(owner) < order.index(source):
            return function
        function._gaia_file_host = host
        return tools.tool(override=replace, **options)(function)

    return register
