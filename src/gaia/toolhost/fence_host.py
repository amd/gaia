# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The workspace sandbox for gaiacpp's shell commands, as the Python agent runs it.

gaiacpp's workspace mode runs a command that starts in the chat's folders without
asking, inside the OS sandbox :mod:`gaia.agents.base.workspace_sandbox` builds.
gaiacpp runs the command itself; this host gives it the sandboxed argv before the
run and sets aside what the command left at a path that runs code on its own
after it. One copy of those rules serves both agents. It serves no tools.
"""

from __future__ import annotations

import secrets
from typing import Any, Callable, Dict, List

#: Runs begun and not settled yet. A command that never settles (gaiacpp died)
#: leaves one behind; the oldest go once this many are open.
_MAX_OPEN = 64


def _strings(params: Dict[str, Any], key: str) -> List[str]:
    value = params.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{key} must be a list of paths")
    return value


def _string(params: Dict[str, Any], key: str, required: bool = True) -> str:
    value = params.get(key, "")
    if not isinstance(value, str) or (required and not value):
        raise ValueError(f"{key} must be a non-empty string")
    return value


class FenceHost:
    """Answers gaiacpp's ``gaia/fence/*`` requests."""

    ASKS_FIRST = False

    def __init__(self) -> None:
        self.tools: Dict[str, Dict[str, Any]] = {}
        self._open: Dict[str, Any] = {}

    def load(self) -> None:
        """Nothing to load: the sandbox is probed on the first request."""

    @property
    def methods(self) -> Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]]:
        return {
            "gaia/fence/status": self.status,
            "gaia/fence/folder": self.folder,
            "gaia/fence/begin": self.begin,
            "gaia/fence/settle": self.settle,
        }

    def status(self, _params: Dict[str, Any]) -> Dict[str, Any]:
        """Why commands still ask on this PC; nulls when they run sandboxed."""
        from gaia.agents.base import workspace_sandbox

        return {
            "commands_ask": workspace_sandbox.unavailable_code(),
            "reason": workspace_sandbox.unavailable_reason(),
        }

    def folder(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """The workspace folder a command in *cwd* would run fenced in, or null."""
        from gaia.agents.base import workspace_sandbox

        cwd = _string(params, "cwd")
        roots = _strings(params, "roots")
        if workspace_sandbox.unavailable_code() is not None:
            return {"folder": None}
        return {"folder": workspace_sandbox.fenced_folder(cwd, roots)}

    def begin(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """The argv that runs *command* fenced, and the token :meth:`settle` takes.

        ``{"error": ...}`` when it can't be fenced: gaiacpp then doesn't run it.
        """
        from gaia.agents.base import workspace_sandbox

        command = _string(params, "command")
        cwd = _string(params, "cwd")
        roots = _strings(params, "roots")
        withheld = _strings(params, "withheld")
        scratch = _string(params, "scratch", required=False) or None
        try:
            guard = workspace_sandbox.WorkspaceGuard(
                workspace_sandbox.usable_roots(roots)
            )
            argv = workspace_sandbox.command_argv(
                command,
                cwd,
                roots,
                withheld=withheld,
                scratch=scratch,
                guard=guard,
            )
        except workspace_sandbox.FenceUnavailable as exc:
            return {"error": str(exc)}
        while len(self._open) >= _MAX_OPEN:
            self._open.pop(next(iter(self._open)))
        token = secrets.token_hex(16)
        self._open[token] = guard
        return {"argv": argv, "token": token}

    def settle(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Set aside what the fenced run left at a path that runs code on its own."""
        token = _string(params, "token")
        guard = self._open.pop(token, None)
        if guard is None:
            raise ValueError(f"no fenced run {token!r} is open")
        set_aside, where = guard.settle()
        return {
            "set_aside": list(set_aside),
            "set_aside_to": where,
            "unverified": list(guard.unverified),
        }
