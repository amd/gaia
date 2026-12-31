# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp's tool calls, read as the flagship's so the UI words them the same.

gaiacpp names its tools and their arguments differently from the Python agent
(``bash_execute`` / ``file_edit`` with ``old_string``), and every card, label
and summary in the Agent UI is keyed on the Python names. This is a display
translation only: the sidecar's own ``confirm_id`` and ``always_scope`` are
never touched, so approvals and grants still reach the tool that asked.
"""

import re
from typing import Any, Dict, Optional, Tuple

from gaia.agents.base.tool_grants import MCP_SCOPE_PREFIX

_DENIED_BY_USER_RE = re.compile(r"^Tool '[^']+' execution denied by user$")

#: gaiacpp's one card for several new files in one folder: ``{folder, files: [{path, content}]}``.
WRITE_FILES_PROMPT = "write_files"

#: What an "always" answer covers when it also opens a place outside the chat's
#: folders, runs any code of a language or uses a skill's tool. It ends with the
#: chat, so it is never kept for every chat.
_CHAT_ONLY_SCOPES = (
    "new files in ",
    "reading files in ",
    "bash_execute:chat:",
    "wait_for_condition:chat:",
    "run_skill_tool:",
)


_CHANGES_SCOPE = "changes to files in "


def is_changes_scope(scope: Optional[str]) -> bool:
    """Whether *scope* is gaiacpp's "changes to files in" a folder."""
    return bool(scope) and scope.startswith(_CHANGES_SCOPE)


def is_chat_only_scope(scope: str) -> bool:
    """Whether *scope* may be allowed for this chat but never for every chat."""
    return scope.startswith(_CHAT_ONLY_SCOPES) or scope.startswith(MCP_SCOPE_PREFIX)


def changes_label(scope: str) -> str:
    """The saved grant's wording for a card's wider "changes to files in" scope."""
    return scope.replace(_CHANGES_SCOPE, "changing files in ", 1)


def grant_tool(tool: str) -> str:
    """The tool a saved grant is matched on: a list of writes shares one write's."""
    return "file_write" if tool == WRITE_FILES_PROMPT else tool


#: gaiacpp tool -> (flagship tool, {gaiacpp argument: flagship argument}).
_TWINS: Dict[str, Tuple[str, Dict[str, str]]] = {
    "bash_execute": ("run_shell_command", {}),
    "file_read": ("read_file", {"path": "file_path"}),
    "file_write": ("write_file", {"path": "file_path"}),
    "file_edit": (
        "edit_file",
        {
            "path": "file_path",
            "old_string": "old_content",
            "new_string": "new_content",
        },
    ),
    "web_fetch": ("fetch_page", {}),
    # Fallback rename in case a model emits max_results instead of num_results.
    "web_search": ("search_web", {"max_results": "num_results"}),
    "transcribe_audio": ("transcribe_media", {"path": "file_path"}),
    "search_code": ("search_code_index", {}),
}

#: gaiacpp tools the Python agent has no twin for, in the profile's label style.
NATIVE_TOOL_LABELS: Dict[str, str] = {
    "review_skill_suggestion": "Reviewing a skill correction",
    "dismiss_skill_suggestion": "Dismissing a skill correction",
    "undo_skill_changes": "Undoing skill changes",
    "list_skill_suggestions": "Checking pending skill corrections",
    "git_status": "Checking git status",
    "git_diff": "Reading changes",
    "git_log": "Reading git history",
    "git_show": "Reading a commit",
    "env_inspect": "Checking this machine",
    "verify_app": "Checking desktop and phone layouts",
    "delegate_task": "Handing work to helpers",
    "tasks": "Tracking progress",
    "list_mcp_prompts": "Listing a connector's prompts",
    "get_mcp_prompt": "Reading a connector's prompt",
    "list_mcp_resources": "Listing a connector's resources",
    "read_mcp_resource": "Reading a connector's resource",
    "list_automations": "Listing automations",
    "create_automation": "Creating automation",
    "edit_automation": "Editing automation",
    "pause_automation": "Pausing automation",
    "resume_automation": "Resuming automation",
    "remove_automation": "Removing automation",
    "browser_tabs": "Checking browser tabs",
    "browser_scroll": "Scrolling the page",
    "browser_batch": "Running browser actions",
    "browser_browse": "Browsing pages",
    "browser_wait_for_login": "Waiting for sign-in in browser",
    WRITE_FILES_PROMPT: "Writing files",
    # gaiacpp's wrapper for a held-back tool, when it doesn't say which.
    "call_tool": "Running a found tool",
}

#: gaiacpp-only tools that write or modify durable state (no Python @tool twin).
NATIVE_MUTATING_TOOLS = frozenset(
    {
        "review_skill_suggestion",
        "dismiss_skill_suggestion",
        "undo_skill_changes",
        "browser_browse",
        "create_automation",
        "edit_automation",
        "pause_automation",
        "resume_automation",
        "remove_automation",
    }
)

#: Tools both agents name the same way, whose gaiacpp argument names differ.
_SAME_NAME_ARG_RENAMES: Dict[str, Dict[str, str]] = {
    "analyze_data_file": {"path": "file_path"},
    "index_document": {"path": "file_path"},
}

#: Every gaiacpp-only tool name this module words, for the drift test.
NATIVE_TOOL_NAMES = frozenset(_TWINS) | frozenset(NATIVE_TOOL_LABELS) | {"file_search"}


def unwrap_call_tool(tool: str, args: Any) -> Tuple[str, Any]:
    """The held-back tool gaiacpp's ``call_tool`` ran, with its arguments; any other call unchanged."""
    if tool == "call_tool" and isinstance(args, dict):
        inner, inner_args = args.get("name"), args.get("arguments")
        if isinstance(inner, str) and inner and inner != tool:
            return inner, inner_args if isinstance(inner_args, dict) else {}
    return tool, args


def skill_tool_call(tool: str, args: Any) -> Tuple[str, Any]:
    """``run_skill_tool`` as the ``skill/tool`` it ran, the name the apps have words for."""
    if tool == "run_skill_tool" and isinstance(args, dict):
        skill, inner = args.get("skill"), args.get("tool")
        if isinstance(skill, str) and isinstance(inner, str) and skill and inner:
            inner_args = args.get("arguments")
            return f"{skill}/{inner}", (
                inner_args if isinstance(inner_args, dict) else {}
            )
    return tool, args


def as_flagship_call(tool: str, args: Any) -> Tuple[str, Any]:
    """*tool* and *args* under the flagship's names; unchanged for any other tool."""
    tool, args = unwrap_call_tool(tool, args)
    if tool == "file_search":
        return _file_search(args)
    twin = _TWINS.get(tool)
    if twin is None:
        renames = _SAME_NAME_ARG_RENAMES.get(tool)
        if not renames or not isinstance(args, dict):
            return tool, args
        return tool, {
            renames[key] if key in renames and renames[key] not in args else key: value
            for key, value in args.items()
        }
    # The Python agent's own search_code is a pattern search, not the code index.
    if tool == "search_code" and isinstance(args, dict) and "pattern" in args:
        return tool, args
    name, renames = twin
    if not isinstance(args, dict) or not renames:
        return name, args
    return name, {renames.get(key, key): value for key, value in args.items()}


def _file_search(args: Any) -> Tuple[str, Any]:
    """One gaiacpp tool finds files by name and, given ``content_pattern``, by text."""
    if not isinstance(args, dict):
        return "search_file", args
    out = {k: v for k, v in args.items() if k not in ("pattern", "path")}
    if "path" in args:
        out["directory"] = args["path"]
    if args.get("content_pattern"):
        out["pattern"] = out.pop("content_pattern")
        if "pattern" in args:
            out["file_pattern"] = args["pattern"]
        return "search_file_content", out
    out.pop("content_pattern", None)
    if "pattern" in args:
        out["file_pattern"] = args["pattern"]
    return "search_file", out


def _count(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def is_native_denied(data: Any) -> bool:
    """Whether *data* says the call was turned down before it ran."""
    if not isinstance(data, dict):
        return False
    if data.get("status") == "denied" or data.get("already_declined") is True:
        return True
    err = data.get("error")
    return isinstance(err, str) and bool(_DENIED_BY_USER_RE.match(err.strip()))


def _is_unanswered(data: Any) -> bool:
    """Whether gaiacpp says a call never ran because nobody answered its prompt."""
    return (
        isinstance(data, dict)
        and data.get("status") == "error"
        and data.get("not_executed") is True
    )


def normalize_native_result(data: Any) -> Any:
    """Ensure a gaiacpp call that was turned down carries ``status: "denied"``.

    One nobody answered also carries ``timed_out``, as the Python agent sends it.
    """
    if _is_unanswered(data):
        return {**data, "status": "denied", "timed_out": True}
    if not is_native_denied(data) or data.get("status") == "denied":
        return data
    return {**data, "status": "denied"}


def skill_tool_result(tool: str, data: Any) -> Any:
    """What a skill's own tool returned, out of ``run_skill_tool``'s wrapper; else *data*."""
    if tool == "run_skill_tool" and isinstance(data, dict):
        return data.get("result")
    return data


def native_command_output(
    tool: str, command: Any, data: Any
) -> Optional[Dict[str, Any]]:
    """gaiacpp's shell result as the Agent UI's terminal view reads one, else None.

    The whole command and output: a step's detail and summary are shortened.
    """
    if tool != "bash_execute" or not isinstance(data, dict) or "exit_code" not in data:
        return None
    return {
        "command": command if isinstance(command, str) else "",
        "stdout": str(data.get("stdout") or ""),
        "stderr": str(data.get("stderr") or ""),
        "return_code": data["exit_code"],
        "cwd": str(data.get("cwd") or ""),
    }


def native_result_summary(tool: str, data: Any) -> Optional[str]:
    """A gaiacpp tool's result in plain words, or None to summarize it generically.

    *tool* is gaiacpp's own name. Failures generally return None so the generic
    path shows them, except declined gaiacpp calls (whose raw error exposes the
    C++ tool name) and ``web_fetch`` (which returns its plain error text
    directly so the UI does not prepend ``error: `` or clip it mid-word).
    """
    if not isinstance(data, dict):
        return None
    if is_native_denied(data):
        # The Python agent's sidecar words its own refusals, not all of them the user's.
        if tool not in NATIVE_TOOL_NAMES and isinstance(data.get("summary"), str):
            return None
        # GAIA's own redirect (read the file first, a guarded file): nobody was asked.
        if data.get("declined_by") == "agent":
            return "Not run: GAIA took another route"
        if data.get("already_declined") is True:
            return "Not run (declined earlier)"
        if data.get("timed_out") and data.get("not_executed") is True:
            return "Timed out with no answer. Nothing ran."
        # Nobody answered, or a policy refused it: the generic path gives that reason.
        if data.get("timed_out") or data.get("denied_by") == "policy":
            return None
        return "Declined by user"
    if tool in ("web_fetch", "web_search") and data.get("error"):
        err = str(data["error"]).strip()
        # Strip raw internal tool IDs emitted by older gaiacpp offline refusals.
        err = err.replace("didn't run web_search", "didn't search the web").replace(
            "didn't run web_fetch", "didn't open that web page"
        )
        http_status = data.get("http_status")
        if (
            isinstance(http_status, int)
            and http_status > 0
            and str(http_status) not in err
        ):
            return f"HTTP {http_status}: {err}"
        return err
    if data.get("error"):
        return None
    if tool == "verify_app":
        if data.get("appearance_pending") and data.get("action_confirmed"):
            return "Action confirmed on both layouts. Visual concern remains"
        verdict = data.get("verdict")
        if not isinstance(verdict, str):
            return None
        return {
            "pass": "No issues found in the two views",
            "fix": "The app check found issues to review",
            "inspect": "The visual review was inconclusive",
        }.get(verdict)
    path = data.get("path")
    name = str(path).replace("\\", "/").rsplit("/", 1)[-1] if path else "the file"
    if tool == "file_edit" and isinstance(data.get("replacements"), int):
        return f"Changed {_count(data['replacements'], 'place', 'places')} in {name}"
    if tool == "file_write" and isinstance(data.get("bytes_written"), int):
        verb = "Replaced" if data.get("recreated") else "Saved"
        return f"{verb} {name} ({_count(data['bytes_written'], 'byte', 'bytes')})"
    if tool == "file_read" and isinstance(data.get("lines"), int):
        cut = ", shortened" if data.get("truncated") else ""
        return f"Read {_count(data['lines'], 'line', 'lines')} from {name}{cut}"
    if tool == "file_search" and isinstance(data.get("matches"), list):
        total = data.get("total")
        found = total if isinstance(total, int) else len(data["matches"])
        return f"Found {_count(found, 'match', 'matches')}"
    if tool == "file_search" and "largest_folders" in data:
        so_far = " so far" if data.get("incomplete") else ""
        return (
            f"Added up {_count(data['files'], 'file', 'files')}: {data['size']}{so_far}"
        )
    if tool == "bash_execute" and "exit_code" in data:
        return _shell_summary(data)
    if tool == "web_fetch" and isinstance(data.get("total_chars"), int):
        cut = ", shortened" if data.get("truncated") else ""
        read = _count(data["total_chars"], "character", "characters")
        return f"Read {read} from the page{cut}"
    if tool == "web_search" and isinstance(data.get("results"), list):
        found = len(data["results"])
        if found == 0:
            return "No results found"
        return f"Found {_count(found, 'result', 'results')}"
    if tool == "list_automations" and isinstance(data.get("count"), int):
        return _count(data["count"], "automation", "automations")
    if tool in NATIVE_MUTATING_TOOLS and isinstance(data.get("message"), str):
        msg = data["message"].strip()
        if msg:
            return msg
    return None


def _shell_summary(data: Dict[str, Any]) -> str:
    if data.get("cancelled"):
        return "Command stopped"
    if data.get("timed_out"):
        return "Command timed out"
    code = data.get("exit_code")
    stdout = str(data.get("stdout") or "").strip()
    if code not in (0, None) and isinstance(data.get("expected_exit"), str):
        return f"{data['expected_exit']} (exit {code})"
    if code not in (0, None):
        detail = (str(data.get("stderr") or "").strip() or stdout)[:150]
        return f"Command failed (exit {code})" + (f": {detail}" if detail else "")
    if not stdout:
        return "Command completed (no output)"
    lines = stdout.split("\n")
    preview = "\n".join(lines[:5])
    if len(lines) > 5:
        preview += f"\n... ({len(lines)} lines total)"
    return preview


def native_prompt_summary(tool: str, summary: str, label: str) -> str:
    """gaiacpp's prompt summary without its tool name: the command, or *label*."""
    if tool == "bash_execute" and summary.startswith("Run: "):
        return summary[len("Run: ") :]
    if summary == f"Use {tool}":
        return f"{label}?"
    return summary
