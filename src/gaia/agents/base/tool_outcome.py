# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Whether a tool result reports a failure — one reading for every consumer.

Tools return dicts, JSON strings (the email agent's ``{"ok": false, ...}``
envelope, the code-index tools' ``{"error": ...}``), or plain text. The agent
loop, its failure detectors, completion evidence, turn metrics and the Agent
UI must all agree on which of those failed.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Optional, Tuple

#: Statuses the agent loop treats as a failed call. ``denied`` is separate there:
#: a refusal is not a bug to recover from.
ERROR_STATUSES: Tuple[str, ...] = ("error",)

#: Statuses where the tool did not do its job, refusals included.
FAILED_STATUSES: Tuple[str, ...] = ("error", "denied")

#: Status of a call that ran and said no. Not a failure: the loop passes the
#: result to the model as an ordinary answer, with no error-recovery prompt.
REFUSED_STATUS = "refused"


_changes: ContextVar[Optional[List[Tuple[str, bool]]]] = ContextVar(
    "tool_changes", default=None
)


@contextmanager
def watch_changes() -> Iterator[List[Tuple[str, bool]]]:
    """Collect ``(what, sure)`` for each change made, or possibly made, in this block."""
    seen: List[Tuple[str, bool]] = []
    token = _changes.set(seen)
    try:
        yield seen
    finally:
        _changes.reset(token)


def note_change(what: str, *, sure: bool = True) -> None:
    """Record, for :func:`watch_changes`, that *what* was or may have been changed."""
    seen = _changes.get()
    if seen is not None:
        seen.append((what, sure))


def tool_refusal(message: str, **fields: Any) -> Dict[str, Any]:
    """The result of a tool that ran and declined, for the model to relay.

    Use it when "no" is the correct outcome of the call: a business rule, a
    record the caller may not see. Unlike ``{"error": ...}``, it starts no
    error recovery and does not count as a failed call.
    """
    if not isinstance(message, str) or not message.strip():
        raise ValueError("tool_refusal() needs the reason as a non-empty string.")
    clash = {"status", "error"} & set(fields)
    if clash:
        raise ValueError(
            f"tool_refusal() sets {sorted(clash)} itself; an 'error' field would "
            "turn the refusal back into a failed call."
        )
    return {"status": REFUSED_STATUS, "message": message, **fields}


# Only the envelope tools build: "Error: ..." or "Error reading file: ...".
# Anchored and case-sensitive so prose that mentions an error never matches.
_PLAIN_ERROR_RE = re.compile(r"\AError(?::| [a-z]+ing [^\n:]{1,80}:)\s")


def tool_result_dict(result: Any) -> Optional[Dict[str, Any]]:
    """The result as a dict: itself, or the JSON object a string encodes."""
    if isinstance(result, dict):
        return result
    if isinstance(result, str):
        text = result.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            # Nesting too deep for the parser is not an envelope a tool built.
            except (ValueError, RecursionError):
                return None
            if isinstance(parsed, dict):
                return parsed
    return None


def reports_findings(data: Dict[str, Any]) -> bool:
    """Whether *data* is a check that ran and reports on what it checked.

    A check tool names its own outcome (``"status": "errors_found"``) and sets
    ``ok`` to false for the file it looked at. The call itself worked: its
    findings are the result, for the model to act on, not a tool error.
    """
    status = data.get("status")
    return (
        isinstance(status, str)
        and bool(status.strip())
        and status not in FAILED_STATUSES
        and not data.get("error")
    )


def tool_result_failed(
    result: Any, failed_statuses: Tuple[str, ...] = ERROR_STATUSES
) -> bool:
    """Whether *result* reports that the tool call failed.

    A non-zero ``return_code`` or ``exit_code`` counts unless the tool marked it
    ``expected_exit`` (grep's exit 1 is "no match"). ``timed_out`` or
    ``cancelled`` counts unless the call was ``denied`` (a confirmation timeout
    is handled through ``failed_statuses``). A bare ``error`` counts only when
    nothing in the result claims success. ``ok: false`` beside a status the tool
    named itself is a check's verdict, not a failed call
    (:func:`reports_findings`).
    """
    data = tool_result_dict(result)
    if data is None:
        return isinstance(result, str) and bool(_PLAIN_ERROR_RE.match(result))
    status = data.get("status")
    if (
        status in failed_statuses
        or data.get("success") is False
        or (data.get("ok") is False and not reports_findings(data))
        or data.get("has_errors") is True
    ):
        return True
    if (
        data.get("return_code") not in (None, 0)
        or data.get("exit_code") not in (None, 0)
    ) and not data.get("expected_exit"):
        return True
    if (
        data.get("timed_out") is True or data.get("cancelled") is True
    ) and status != "denied":
        return True
    error = data.get("error")
    return (
        isinstance(error, str)
        and bool(error.strip())
        and status is None
        and "ok" not in data
        and "success" not in data
    )


def tool_result_error_fields(result: Any) -> Dict[str, Any]:
    """The fields to read a failed result's error from, for any result shape."""
    data = tool_result_dict(result)
    if data is not None:
        return data
    return {"error": str(result).strip()} if result is not None else {}
