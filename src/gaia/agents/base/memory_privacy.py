# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Privacy rules shared by memory writers, tool traces and the agent log."""

import json
from typing import Any, Optional

MEMORY_NOT_LOGGED = "[not logged: memory tool]"
MEMORY_TOOLS = frozenset(
    {
        "remember",
        "recall",
        "update_memory",
        "forget",
        "forget_everything",
        "search_past_conversations",
    }
)
# Agent._resolve_tool_name accepts unique suffixes before the registry name is known.
_MEMORY_NAMES = MEMORY_TOOLS | {
    name[index + 1 :]
    for name in MEMORY_TOOLS
    for index, char in enumerate(name)
    if char == "_"
}


def _tool_name(name: Any) -> str:
    if not isinstance(name, str):
        return ""
    return name.strip().removesuffix("()").strip().replace("-", "_").lower()


def is_memory_call(name: str, args: Any) -> bool:
    """Recognize a memory call even before dispatch or when the tool is off."""
    name = _tool_name(name)
    if name != "call_tool":
        return name in _MEMORY_NAMES
    # Relayed calls can carry JSON arguments. A missing target isn't safe to log.
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, RecursionError):
            return True
    if not isinstance(args, dict):
        return True
    targets = {_tool_name(args.get(key)) for key in ("name", "tool", "tool_name")}
    targets.discard("")
    return not targets or "call_tool" in targets or bool(targets & _MEMORY_NAMES)


def tool_log_value(name: str, args: Any, value: Any) -> Any:
    """Keep private arguments, results and errors out of diagnostic records."""
    return MEMORY_NOT_LOGGED if is_memory_call(name, args) else value


def memory_off_reason(agent) -> str:
    """Why *agent* is not storing memory, in words the user can act on."""
    reason = getattr(agent, "_incognito_reason", None)
    if reason == "private":
        return "This is a private chat, so nothing is saved to memory."
    if reason == "memory_off":
        return (
            "Memory is turned off in Settings, so nothing is saved. "
            "It can be turned back on there."
        )
    return "Memory is off for this session, so nothing is saved."


def memory_writes_refused(agent) -> Optional[str]:
    """Why *agent* may not change memory now, or None.

    Every memory writer goes through this: the memory tools, extraction,
    lessons, procedures and use counts. A private chat or memory-off changes
    nothing stored, not even by reading it.
    """
    if getattr(agent, "_incognito", False):
        return memory_off_reason(agent)
    return None
