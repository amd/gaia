# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``run_python`` for gaiacpp: the Python agent's own tool, served over MCP.

The scan before a snippet runs reads it with Python's parser and the folder guard
runs inside the child, so gaiacpp sends the run here instead of keeping a second
copy of either. gaiacpp owns the approval and cuts ``timeout`` to the turn's time
left; each call's ``_meta`` carries what the Python agent would have read off
itself: the folders, the working folder, full access and gaiacpp's tool names.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from gaia.agents.tools.python_tools import PythonToolsMixin

WORKING_DIRECTORY_KEY = "gaia/working_directory"
TOOL_NAMES_KEY = "gaia/tool_names"

#: The one tool served: ``execute_python_file`` is ``run_python`` with a ``path``.
SERVED = ("run_python",)


class _RunAgent(PythonToolsMixin):
    """What ``run_python`` reads of the agent it runs for, set from one call."""

    def __init__(self) -> None:
        self.config = SimpleNamespace(project_root=None, working_directory=None)
        self.console = SimpleNamespace(full_access=False)
        self.path_validator: Any = None
        self.scratch_dir: Optional[Path] = None
        self._scratch_held: Optional[Path] = None
        self._tools_registry: Dict[str, Any] = {}

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(
            f"'{name}' is not available to run_python in gaiacpp's tool host"
        )

    def _full_access_on(self) -> bool:
        return self.console.full_access is True

    def time_capped_run_seconds(self, seconds: int) -> int:
        # gaiacpp already cut the call's timeout to its turn's time left.
        return seconds

    def _retain_run_output(self, text: str, budget: int) -> str:
        # gaiacpp clips a long result itself and keeps the rest for its read_tool_output.
        return text


class PythonHost:
    """Serve ``run_python`` with the checks the Python agent runs it with."""

    def __init__(self, validator_for) -> None:
        self._validator_for = validator_for
        self._agent: Optional[_RunAgent] = None
        self._tools: Dict[str, Dict[str, Any]] = {}

    @property
    def name(self) -> str:
        return "python"

    def load(self) -> None:
        from gaia.agents.base.tools import _TOOL_REGISTRY

        agent = _RunAgent()
        agent.register_python_tools()
        self._tools = {name: _TOOL_REGISTRY[name] for name in SERVED}
        self._agent = agent

    @property
    def tools(self) -> Dict[str, Dict[str, Any]]:
        return self._tools

    def prepare(self, meta: Dict[str, Any]) -> _RunAgent:
        """The agent, set from this call's *meta*; raises ValueError for a bad field."""
        agent = self._agent
        assert agent is not None, "load() first"
        full = meta.get("gaia/full_access") is True
        folder = meta.get(WORKING_DIRECTORY_KEY)
        if folder is not None and not (isinstance(folder, str) and folder.strip()):
            raise ValueError(f"_meta['{WORKING_DIRECTORY_KEY}'] must name a folder.")
        agent.console.full_access = full
        agent.path_validator = (
            self._open_validator(folder) if full else self._validator_for(meta)
        )
        # Outside the run's folders, a snippet runs in the scratch folder, as on gaiapy.
        inside = bool(folder) and (
            full or agent.path_validator.is_path_allowed(folder, prompt_user=False)
        )
        agent.config.project_root = folder if inside else None
        agent.config.working_directory = folder if inside else None
        names = meta.get(TOOL_NAMES_KEY) or []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError(f"_meta['{TOOL_NAMES_KEY}'] must be a list of names.")
        agent._tools_registry = {n: None for n in names}
        self._scratch(agent, folder, full)
        return agent

    @staticmethod
    def _open_validator(folder: Optional[str]) -> Any:
        """Full access: no folder limit, but the checks that ask a validator still have one."""
        from gaia.security import PathValidator

        return PathValidator(
            allowed_paths=[folder or os.getcwd()], interactive_check=lambda: False
        )

    @staticmethod
    def _scratch(agent: _RunAgent, folder: Optional[str], full: bool) -> None:
        """A private folder to run in when the working folder is outside the run's."""
        if full:
            agent.scratch_dir = None  # full access runs where it is asked to
            return
        from gaia.security import acquire_scratch_dir, ensure_scratch_dir

        if agent._scratch_held is None:
            agent._scratch_held = acquire_scratch_dir(folder or os.getcwd())
        else:
            # Another process, or a temp cleaner, may have removed it since the last call.
            ensure_scratch_dir(agent._scratch_held)
        agent.path_validator.set_scratch_dir(str(agent._scratch_held))
        agent.scratch_dir = agent.path_validator.scratch_dir

    def describe(self) -> List[Dict[str, Any]]:
        return [
            {"name": name, "entry": entry, "asks_first": True}
            for name, entry in self._tools.items()
        ]
