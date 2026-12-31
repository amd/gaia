# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Relay the sidecar's canonical ``/query`` SSE loop into the UI's own SSE
vocabulary (issue #2109).

A sidecar's ``POST /v1/<agent>/query`` speaks a frozen, 8-event
canonical vocabulary (spec #2015/#2016, ``needs_input`` added by #2595) —

    status | token | tool_call | tool_result | needs_confirmation | needs_input
    | final | error

terminated by exactly one ``final`` or ``error``. The Agent UI's own SSE
consumer (``gaia.ui._chat_helpers``'s streaming trunk) speaks a different,
older vocabulary (``status`` / ``chunk`` / ``tool_start`` / ``tool_args`` /
``tool_result`` / ``answer`` / ``agent_error`` / ...). This module is the
translation layer between the two: it translates the canonical vocabulary
back OUT to the UI's own wire.

Events are emitted via direct, pinned ``handler._emit(...)`` shapes — NOT via
``SSEOutputHandler.print_streaming_text`` / ``print_tool_usage`` /
``pretty_print_json``, which add brace-buffering and tool-registry lookups
meant for the in-process agent loop and would be label-dead here.

Agent-agnostic: everything that differs between sidecars — the contract
floor, the user-facing copy, tool labels, which tools mutate — lives in
:mod:`gaia.ui.sidecar.profiles`.

Cancellation: the relay registers the live (still-open) HTTP response on
``handler.active_relay_response`` via ``query_stream``'s ``on_response`` hook
so a cancel arriving on another thread (``routers/chat.py``'s
``/api/chat/cancel``) can force a blocked socket read to error out by calling
``.close()`` on it — a between-events ``handler.cancelled`` check alone cannot
observe cancellation while parked in a blocking read. See Design 2 of the
issue #2109 plan for the full rationale.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any, Callable, ContextManager, Dict, List, Optional, TypeGuard

from gaia.agents.base.call_risk import NEW_FILES_ARG, RISK_NOTE_ARG, SCRIPT_ARG
from gaia.agents.base.live_output import COMMAND_OUTPUT_PHASE
from gaia.agents.base.tool_grants import (
    PATH_ACCESS_PROMPT_TOOL,
    PROJECT_TRUST_PROMPT_TOOL,
    SITE_ARG,
    is_mcp_tool_name,
)
from gaia.agents.base.tools import reasoning_progress_message
from gaia.agents.tools.app_help import APP_HELP_CARD_KIND, APP_HELP_TOOL, app_card_in
from gaia.agents.tools.connect_card import CONNECT_CARD_KIND, chat_connect_card
from gaia.daemon.sidecars.errors import SidecarError, SidecarHTTPError
from gaia.logger import get_logger
from gaia.ui import saved_grants
from gaia.ui.error_wording import plain_error
from gaia.ui.event_narration import (
    MEMORY_WRITE_TOOLS,
    derive_narration,
    is_private_memory_write,
    memory_result_narration,
    private_memory_detail,
    private_memory_summary,
    sanitize_memory_args,
    sanitize_memory_result,
    step_reason,
    unasked_mode,
    unasked_notice,
)
from gaia.ui.sidecar.native_tools import (
    NATIVE_MUTATING_TOOLS,
    NATIVE_TOOL_LABELS,
    as_flagship_call,
    grant_tool,
    is_chat_only_scope,
    native_command_output,
    native_prompt_summary,
    native_result_summary,
    normalize_native_result,
    skill_tool_call,
    skill_tool_result,
    unwrap_call_tool,
)
from gaia.ui.sidecar.profiles import GAIA_PROFILE, RelayProfile
from gaia.ui.sse_handler import (
    SSEOutputHandler,
    _format_tool_args,
    _strip_balanced_json_blobs,
    _summarize_tool_result,
    tool_result_failed,
)
from gaia.ui.sse_translation import MCP_TOOL_FIELDS, SUMMARY_VIEW_KEYS
from gaia.ui.turn_insights import turn_record_problem
from gaia.unexpected import is_unexplained_reply

logger = get_logger(__name__)

#: ``source`` on the terminal ``error`` the daemon synthesizes when an agent's
#: stream ends with no terminal event (``gaia.daemon.relay``).
_DAEMON_RELAY_SOURCE = "daemon_relay"

#: A turn's cause (``done.failure``) when the agent itself stopped: it
#: couldn't start, crashed, or its stream ended. Switching agents may help.
AGENT_FAILED = "agent_failed"

PROVIDER_FAILURES = {
    404: "provider_model_missing",
    403: "provider_refused",
    429: "provider_rate_limited",
}

#: GAIA's own model server failing to start, in the outage bar's words. The
#: daemon starts it again on the next message, so that comes first.
ENGINE_START_FAILED_MESSAGE = (
    "The model server isn't answering, so GAIA can't reply yet. It normally "
    "starts again on its own, so send your message again in a moment. If it "
    "keeps happening, open Settings > Models > Setup and press Run setup again."
)

#: Connection/timeout-shaped fragments of requests/urllib3 error reprs.
#: Deliberately narrow: a non-match passes through untouched.
_CONNECTION_SHAPED_RE = re.compile(
    r"connection\s+(?:refused|reset|aborted|error)"
    r"|connectionerror"
    r"|connectionpool"
    r"|failed to establish a new connection"
    r"|max retries exceeded"
    r"|newconnectionerror"
    r"|(?:read |connect(?:ion)? )?timed?\s*out"
    r"|timeout",
    re.IGNORECASE,
)


#: A model server nobody is listening for: both harnesses' wording for it.
_REFUSED_RE = re.compile(
    r"connection\s+refused|could not connect|failed to establish a new connection"
    r"|newconnectionerror",
    re.IGNORECASE,
)
#: The failed call was to the model server, not a tool's own fetch.
_MODEL_SERVER_RE = re.compile(
    r"model server|\bLLM\b|lemonade|/api/v1/(?:health|chat|completions|models|load)\b",
    re.IGNORECASE,
)

#: What the chat says when the model server refused the connection; the
#: address and socket error go to the log, and the app's banner offers Start.
SERVER_DOWN_MESSAGE = "The model server isn't answering, so GAIA couldn't reply."


def _plan_event(plan: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The sidecar's checklist (a status event's ``plan``) as the chat's ``plan`` event."""
    steps = plan.get("steps")
    if not isinstance(steps, list):
        return None
    labels: List[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        text = str(step.get("description") or "").strip()
        if not text and step.get("tool"):
            tool, args = as_flagship_call(str(step["tool"]), step.get("args") or {})
            text = derive_narration(tool, args if isinstance(args, dict) else {})
        if text:
            labels.append(text)
    if not labels:
        return None
    current = plan.get("current_step")
    at = current if isinstance(current, int) else 0
    return {
        "type": "plan",
        "steps": labels,
        "step_narrations": labels,
        "current_step": at,
        # gaiacpp sends only the step under way; the ones before it are done.
        "stage_statuses": [
            "completed" if i < at else "in_progress" if i == at else "pending"
            for i in range(len(labels))
        ],
    }


def _loop_state_directive(args: Dict[str, Any]) -> Dict[str, Any]:
    """A relayed set_loop_state call as the agent loop reads it, checked as the tool checks it."""
    state = str(args.get("state") or "")
    if state not in ("idle", "scheduled", "paused"):
        state = "idle"
    try:
        wake = int(args.get("wake_in_seconds") or 0)
    except (TypeError, ValueError):
        wake = 0
    if state == "scheduled":
        wake = max(30, min(86400, wake))
    from gaia.agents.base.goal_store import GOAL_OUTCOMES

    outcome = str(args.get("goal_outcome") or "")
    return {
        "directive": state,
        "reason": str(args.get("reason") or ""),
        "wake_in_seconds": wake,
        # An unknown outcome is the tool's refusal, so the goal is unfinished.
        "goal_outcome": outcome if outcome in GOAL_OUTCOMES else "",
    }


#: Wording of a message that already tells the user what to do next.
_ALREADY_ADVISED_RE = re.compile(
    r"send (?:the|your) message again|run setup again", re.IGNORECASE
)


def _augment_error_detail(detail: str, profile: RelayProfile = GAIA_PROFILE) -> str:
    """Append an actionable hint to connection-shaped error text — boundary
    translation, not a fallback: the original detail stays verbatim at the
    front. Text that already names its next step is left alone, so the user
    never reads two versions of it.

    Two outages are reworded instead, with the raw text in the log: GAIA's
    own server failing to start (its reason quotes server log lines), and a
    model server that refused the connection (an address and socket error).
    """
    from gaia.llm.providers.lemonade import LemonadeEngineStartError
    from gaia.llm.surface_hints import surface_wording

    if detail.startswith(LemonadeEngineStartError.headline):
        logger.warning(
            "%s relay: GAIA's model server could not start: %s",
            profile.agent_id,
            detail,
        )
        return ENGINE_START_FAILED_MESSAGE
    # The sidecar words its remedies for the TUI; this app has its own screens.
    detail = surface_wording(detail, "agent_ui")
    if (
        profile.lemonade_hint
        and not _ALREADY_ADVISED_RE.search(detail)
        and _REFUSED_RE.search(detail)
        and _MODEL_SERVER_RE.search(detail)
    ):
        from gaia.llm.lemonade_launcher import server_down_advice

        logger.warning(
            "%s relay: the model server refused the connection: %s",
            profile.agent_id,
            detail,
        )
        return f"{SERVER_DOWN_MESSAGE} {server_down_advice()}"
    if (
        profile.lemonade_hint
        and not _ALREADY_ADVISED_RE.search(detail)
        and _CONNECTION_SHAPED_RE.search(detail)
    ):
        from gaia.llm.lemonade_launcher import server_down_advice

        return f"{detail}{profile.lemonade_hint} {server_down_advice()}"
    return detail


#: ``final.usage`` fields copied onto the UI's ``answer`` event, under the
#: names :meth:`SSEOutputHandler.print_final_answer` gives them.
_ANSWER_USAGE_KEYS = (
    "steps",
    "tools_used",
    "elapsed",
    "tokens",
    "ttft",
    "tok_per_s",
    "input_tokens",
    "cached_tokens",
    "metrics",
)


def _humanize_tool(tool: str) -> str:
    return tool.replace("_", " ").strip() or "tool"


def _tool_label(tool: str, profile: RelayProfile = GAIA_PROFILE) -> str:
    return (
        profile.tool_labels.get(tool)
        or NATIVE_TOOL_LABELS.get(tool)
        or _humanize_tool(tool)
    )


def _is_summary_view(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and isinstance(data.get("summary"), str)
        and set(data) <= set(SUMMARY_VIEW_KEYS)
    )


def _derive_summary(
    tool: str, data: Any, profile: RelayProfile = GAIA_PROFILE, preview: str = ""
) -> str:
    """Short, human summary for a ``tool_result`` — never a bare status word.

    *preview* is the sidecar's own line, for a result whose fields say nothing readable.
    """
    if _is_summary_view(data) and data["summary"]:
        # The sidecar already summarized it; re-summarizing names its keys.
        return data["summary"]
    if (
        tool == "index_documents"
        and isinstance(data, dict)
        and isinstance(data.get("summary"), str)
        and data["summary"].strip()
    ):
        if data.get("indexed"):
            if data.get("search_mode") == "keyword":
                return data["summary"] + " (word search only)"
            if data.get("search_mode") == "hybrid":
                return data["summary"] + " (word and semantic search)"
        return data["summary"]
    if isinstance(data, dict) and data:
        words = _summarize_tool_result(data)
        generic = ("", "Done", "success", "ok")
        line = preview.strip()
        # The number of visible matches alone omits private matches.
        if tool == "recall" and data.get("sensitive_withheld") and line not in generic:
            return line
        if words not in generic:
            return words
        if line not in generic:
            return line
    return f"Ran {_tool_label(tool, profile).lower()}"


def _derive_success(data: Any) -> bool:
    """Whether the tool worked, by the same rule the in-process handler uses."""
    if _is_summary_view(data) and isinstance(data.get("success"), bool):
        return data["success"]
    return not tool_result_failed(data)


def _kind_re() -> "re.Pattern":
    # Built from the shared render-map source so the echo-strip pattern stays
    # in sync as render tools are added, without duplicating the map here.
    langs = sorted(set(SSEOutputHandler._RENDER_TOOL_TO_LANG.values()))
    alt = "|".join(re.escape(lang) for lang in langs)
    return re.compile(rf'"kind"\s*:\s*"(?:{alt})"')


#: Tools whose every call asks afresh, so "always" is never relayed for them:
#: the Agent UI's ``requiresFreshConsent``, mirrored so no client can grant one.
_FRESH_CONSENT_TOOLS = frozenset(
    {
        "share_engineering_context",
        "append_engineering_context",
        "approve_engineering_code",
        "start_gaia_fix",
        "open_engineering_app",
        "revoke_engineering_context",
        "capture_skill",
        PATH_ACCESS_PROMPT_TOOL,
        PROJECT_TRUST_PROMPT_TOOL,
    }
)


class _NobodyToApprove(Exception):
    """An unattended run reached a step that needs a person's approval."""


def _unattended_approval_text(tool: str, profile: RelayProfile) -> str:
    return (
        f'GAIA stopped this unattended run at "{_tool_label(tool, profile)}": '
        "that step needs your approval, and nobody is there to give it. "
        "Unattended runs, such as scheduled tasks and autonomous goals, "
        "can't use steps that ask first, "
        "such as writing files or running commands. Ask GAIA in a chat "
        "instead, where you can approve it."
    )


def _is_query_route(path: str, profile: RelayProfile) -> bool:
    return path.rstrip("/") == f"/v1/{profile.agent_id}/query"


def _has_risk_note(event: Dict[str, Any]) -> bool:
    """True when the sidecar warns about this call: a saved grant never answers it."""
    context = event.get("prompt_context")
    return isinstance(context, dict) and bool(context.get("risk_note"))


def _user_wait(
    event: Dict[str, Any], answers_confirmations: bool, handler: Any = None
) -> Optional[str]:
    """The prompt or question id the sidecar now waits on the user for, if any.

    A prompt a saved grant answered without showing waits on nobody.
    """
    etype = event.get("type")
    if etype == "needs_input":
        return str(event.get("request_id") or "") or None
    if etype == "needs_confirmation" and answers_confirmations:
        confirm_id = str(event.get("confirm_id") or "") or None
        if confirm_id and handler is not None:
            if not handler.relay_confirmation_pending(confirm_id):
                return None
        return confirm_id
    return None


#: ``failure`` codes a sidecar names; each has its own remedy in the UI.
_FAILURE_CODE_RE = re.compile(r"[a-z]+(?:_[a-z]+)+")


def _is_refusal(status: Any) -> bool:
    """Whether *status* says the request was refused, such as a wrong key or no credit."""
    return isinstance(status, int) and 400 <= status < 500


def _unexplained(failure: Optional[str], text: str) -> bool:
    """Whether a relayed failure has no cause GAIA can name."""
    if failure and _FAILURE_CODE_RE.fullmatch(failure):
        return False
    return is_unexplained_reply(RuntimeError(failure or text))


def _with_relayed_failure_record(
    content: str,
    failure: Optional[str],
    *,
    detail: Optional[str] = None,
    model_id: Optional[str] = None,
    agent: Optional[str] = None,
) -> str:
    """Append a local GF-* failure record note when the sidecar did not write one."""
    from gaia.llm.failure_record import (
        RECORD_ID_RE,
        record_local_failure,
        record_note,
    )

    if RECORD_ID_RE.search(content) or (failure and RECORD_ID_RE.search(failure)):
        return content
    reason = detail or content or failure or ""
    if not reason:
        return content
    note = record_note(
        record_local_failure(
            RuntimeError(reason),
            where="ui_chat",
            model=model_id,
            agent=agent,
        )
    )
    if not note:
        return content
    return f"{content}\n\n{note}" if content else note


def _recording_fields(event: Dict[str, Any]) -> Dict[str, Any]:
    """Only forward the recording card's fields, never the raw transcript."""

    def is_int(value: object) -> TypeGuard[int]:
        # JSON booleans are distinct from numbers, even though bool subclasses int.
        return isinstance(value, int) and not isinstance(value, bool)

    if event.get("phase") == "recording":
        stage, state = event.get("stage"), event.get("state")
        if (
            not is_int(stage)
            or stage not in range(6)
            or not is_int(state)
            or state not in range(3)
        ):
            raise TypeError("Expected a recording stage and its state")
        result = {"stage": stage, "state": state}
        for key in ("percent", "eta_seconds"):
            if key in event:
                value = event[key]
                if not is_int(value) or value < 0 or (key == "percent" and value > 100):
                    raise TypeError(f"Invalid recording {key}")
                result[key] = value
        return result
    section, sections = event.get("section"), event.get("sections")
    if not is_int(section) or not is_int(sections) or not 1 <= section <= sections:
        raise TypeError("Invalid recording section number")
    items = event.get("items")
    if not isinstance(items, list):
        raise TypeError("Expected a list of recording findings")
    findings = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("title"), str)
            or not isinstance(item.get("start"), str)
            or not isinstance(item.get("seconds"), (float, int))
            or isinstance(item["seconds"], bool)
        ):
            raise TypeError("Expected a recording finding with a title and timestamp")
        findings.append({key: item[key] for key in ("title", "start", "seconds")})
    return {
        "section": section,
        "sections": sections,
        "items": findings,
        **{
            key: event[key]
            for key in ("start", "end", "summary")
            if isinstance(event.get(key), str)
        },
    }


def _dispatch_one(
    handler: Any,
    event: Dict[str, Any],
    profile: RelayProfile = GAIA_PROFILE,
    answers_confirmations: bool = False,
    offers_always: bool = False,
    session_id: Optional[str] = None,
    approved_before: Optional[List[str]] = None,
    on_followup_taken: Optional[Callable[[str], None]] = None,
    model_id: Optional[str] = None,
) -> bool:
    """Emit one canonical event as a UI event. Returns True if terminal.

    *answers_confirmations* says the sidecar waits on a ``needs_confirmation``
    for an answer over ``tool_decision``; otherwise the prompt is a card only.
    *offers_always* says the chat can list and revoke the sidecar's "always"
    grants, so a prompt that carries a scope may offer one.
    *session_id* lets a ``session_created`` terminal event (the sidecar built
    a fresh agent — eviction, a restart, or first use) drop any path this
    chat had approved at a prompt for the agent instance that no longer
    exists, instead of leaving the panel listing it as still reachable.
    *approved_before* is this turn's own approved-paths snapshot, taken at
    its start (``relay_query``) — only those paths are dropped, so an
    approval the user makes during this very turn (the common case on the
    first turn of a rebuilt agent) survives rather than being erased by the
    terminal event that reports the rebuild.
    """
    if event.get("session_created") and session_id:
        from gaia.ui import session_environment

        session_environment.forget_approved_before(session_id, approved_before or [])
    etype = event.get("type")
    if answers_confirmations:
        # Any event after a prompt means the sidecar has stopped waiting on it.
        handler.set_relay_confirmation(None)
    # Likewise for a question: the run is parked until it is answered.
    handler.set_relay_question(None)

    if etype == "needs_confirmation" and answers_confirmations:
        confirm_id = str(event.get("confirm_id") or "")
        if confirm_id:
            tool = str(event.get("action", ""))
            rerun_question = event.get("rerun_question")
            if not (isinstance(rerun_question, str) and rerun_question.strip()):
                rerun_question = None
            offered = str(event.get("always_scope") or "")
            # Reading a folder's files for this chat is the one lasting answer to a folder card.
            fresh_consent = tool in _FRESH_CONSENT_TOOLS and not (
                tool == PATH_ACCESS_PROMPT_TOOL and is_chat_only_scope(offered)
            )
            # A re-run of a declined call is allowed once or not at all.
            grantable = (
                bool(offered)
                and not fresh_consent
                and rerun_question is None
                and event.get("needs_person") is not True
                and not _has_risk_note(event)
            )
            skill = event.get("skill") if isinstance(event.get("skill"), dict) else {}
            always_key = str(event.get("always_key") or "")
            if (event.get("always_exact") is True or skill) and not always_key:
                # The wording alone could match another call, so nothing saved may.
                grantable = False
            asked_args = event.get("args")
            command = asked_args.get("command") if isinstance(asked_args, dict) else ""
            # The eval's scripted user (#8851): its no beats a saved grant and
            # auto-approval alike, as on the in-process path. Spending happens
            # only once the deny is delivered, so a prompt that falls through
            # to the card below does not burn a limited script's decline.
            from gaia.ui import scripted_user

            if isinstance(asked_args, dict) and scripted_user.declines(
                tool, asked_args
            ):
                handler.set_relay_confirmation(
                    confirm_id,
                    None,
                    [],
                    grant_tool(tool),
                    None,
                    None,
                    _has_risk_note(event),
                )
                if handler.resolve_relay_confirmation(False, confirm_id):
                    scripted_user.take_decline(tool, asked_args)
                    shown_tool, _ = as_flagship_call(tool, None)
                    from gaia.agents.base.console import user_denial_message

                    handler._emit(
                        {
                            "type": "tool_confirm_denied",
                            "tool": shown_tool,
                            "reason": "scripted_user",
                            "message": user_denial_message(shown_tool),
                        }
                    )
                    return False
            legacy = f"{tool}:exact:{str(command or '').strip()}"
            # Covered by an "always allow" the person kept for every chat: this
            # scope, or this very command from before its programs had a name.
            if grantable and any(
                saved_grants.allows(grant_tool(tool), scope)
                for scope in ((always_key,) if always_key else (offered, legacy))
                if not is_chat_only_scope(scope)
            ):
                if handler.allow_relay_without_asking(confirm_id):
                    return False
            always_scope = (
                offered
                if offers_always
                and not fresh_consent
                and rerun_question is None
                and event.get("needs_person") is not True
                else ""
            )
            # The wider answer beside "new files in <folder>" on the same card.
            changes_scope = (
                str(event.get("changes_scope") or "") if always_scope else ""
            )
            event_args = event.get("args")
            opens: List[Any] = []
            if tool == PATH_ACCESS_PROMPT_TOOL and isinstance(event_args, dict):
                named = event_args.get("paths")
                opens = named if isinstance(named, list) else [event_args.get("path")]
            handler.set_relay_confirmation(
                confirm_id,
                always_scope or None,
                [path for path in opens if isinstance(path, str)],
                grant_tool(tool),
                str(event.get("always_label") or "") or None,
                changes_scope or None,
                _has_risk_note(event),
                always_key or None,
                skill or None,
            )
            # The UI's own approval prompt.
            # gaiacpp's names for a tool and its arguments, read as the flagship's.
            shown_tool, _ = as_flagship_call(tool, None)
            label = _tool_label(shown_tool, profile)
            request: Dict[str, Any] = {
                "type": "permission_request",
                "tool": shown_tool,
                "confirm_id": confirm_id,
                "summary": native_prompt_summary(
                    tool, str(event.get("summary", "")), label
                ),
            }
            if always_scope:
                request["always_scope"] = always_scope
                if event.get("always_label"):
                    request["always_label"] = str(event["always_label"])
            if changes_scope:
                request["changes_scope"] = changes_scope
            if always_scope and event.get("always_exact") is True:
                request["always_exact"] = True
            if skill:
                request["skill"] = skill
            if isinstance(event.get("in_words"), dict):
                request["in_words"] = event["in_words"]
            if event.get("risk"):
                request["risk"] = str(event["risk"])
            if rerun_question is not None:
                request["rerun_question"] = rerun_question
            if event.get("needs_person") is True or rerun_question is not None:
                request["needs_person"] = True
            if event.get("tool_label"):
                sent = str(event["tool_label"])
                # gaiacpp sends its tool's name as the label.
                request["tool_label"] = label if sent == tool else sent
            # Which connector an MCP call reaches, so the card names it.
            for field in MCP_TOOL_FIELDS:
                if event.get(field):
                    request[field] = str(event[field])
            # The whole call: the summary shortens code, and a path prompt is
            # worded from the path's kind. The card reads GAIA's folder, risk note
            # and resolved path from args, as in-process, so prompt_context goes
            # back there.
            args = dict(event["args"]) if isinstance(event.get("args"), dict) else {}
            context = event.get("prompt_context")
            if isinstance(context, dict):
                # A connector's tool receives no folder: the card must not suggest one was sent.
                if context.get("working_directory") and not is_mcp_tool_name(tool):
                    args["working_directory"] = str(context["working_directory"])
                if context.get("risk_note"):
                    args[RISK_NOTE_ARG] = str(context["risk_note"])
                if context.get("site"):
                    args[SITE_ARG] = str(context["site"])
                if context.get("file_path"):
                    args["file_path"] = str(context["file_path"])
                if isinstance(context.get("script"), dict):
                    args[SCRIPT_ARG] = context["script"]
                # What GAIA checked, in place of the model's own spelling.
                if isinstance(context.get("shown_args"), dict):
                    args.update(context["shown_args"])
            _, args = as_flagship_call(tool, args)
            # Only the agent's own finding counts, never one among the arguments.
            args.pop(NEW_FILES_ARG, None)
            new_files = context.get("new_files") if isinstance(context, dict) else None
            if args:
                request["args"] = args
                if event.get("args_truncated"):
                    request["args_truncated"] = True
            # Auto: answer what the check clears; say why on the prompt otherwise.
            auto_verdict = getattr(handler, "auto_verdict", None)
            if auto_verdict is not None and "needs_person" not in request:
                verdict = auto_verdict(
                    shown_tool,
                    {**args, NEW_FILES_ARG: new_files} if new_files else args,
                    request.get("risk"),
                    truncated=bool(event.get("args_truncated")),
                )
                if verdict is not None and verdict.allow:
                    if handler.resolve_relay_confirmation(True, confirm_id):
                        handler.note_auto_ran(shown_tool, args)
                        return False
                    logger.warning(
                        "Auto mode cleared %s, but prompt %s was no longer "
                        "pending; showing it",
                        shown_tool,
                        confirm_id,
                    )
                elif verdict is not None:
                    request.update(verdict.prompt_fields())
            timeout = getattr(handler, "confirm_timeout_seconds", None)
            if isinstance(timeout, (int, float)) and timeout > 0:
                request["timeout_seconds"] = timeout
                request["expires_at"] = time.time() + timeout
            if getattr(handler, "background_mode", False) is True:
                # Unattended run (a schedule): nobody can answer, so end it here
                # rather than race the sidecar, which ends a session-less run
                # on its own and then 404s a deny.
                raise _NobodyToApprove(_unattended_approval_text(shown_tool, profile))
            handler._emit(request)
            return False

    if etype == "status" and isinstance(event.get("plan"), dict):
        plan_event = _plan_event(event["plan"])
        if plan_event:
            handler._emit(plan_event)
        # A plan's status line is empty: the checklist is the whole update.
        if not str(event.get("message") or "").strip():
            return False

    if etype == "status":
        status: Dict[str, Any] = {
            "type": "status",
            "message": str(event.get("message", "")),
        }
        skipped = event.get("auto_approved")
        unasked = unasked_mode(status["message"])
        if isinstance(skipped, dict):
            # gaiacpp ran a gated tool unasked: word it as the Python engine does.
            raw_args = skipped.get("args")
            tool, args = as_flagship_call(
                str(skipped.get("action", "")),
                raw_args if isinstance(raw_args, dict) else {},
            )
            mode = (
                "workspace_access"
                if skipped.get("mode") == "workspace_access"
                else "full_access"
            )
            status["message"] = unasked_notice(
                mode, tool, args if isinstance(args, dict) else {}
            )
            status["auto_approved"] = {"action": tool, "mode": mode}
        elif unasked:
            # The Python engine sends only the line; the UI marks the call's step from it.
            status["auto_approved"] = {"mode": unasked}
        if event.get("level") == "warning":
            status["status"] = "warning"
            if isinstance(event.get("key"), str):
                status["key"] = event["key"]
                if isinstance(event.get("params"), dict):
                    status["params"] = event["params"]
        cut = event.get("history_cut")
        if isinstance(cut, dict):
            # The chat keeps this line above the reply, as for an in-process agent.
            status["status"] = "history_cut"
            for key in ("turns", "tokens"):
                if isinstance(cut.get(key), int):
                    status[key] = cut[key]
        # The phase is what makes it the live line ("Reading your request").
        for key in ("phase", "words", "chars", "queue"):
            if key in event:
                status[key] = event[key]
        words = event.get("words")
        if (
            event.get("phase") == "reasoning"
            and isinstance(words, int)
            and not isinstance(words, bool)
        ):
            # gaiacpp words its count its own way; both engines say it the same.
            status["message"] = reasoning_progress_message(words)
        if event.get("phase") in ("recording", "recording_found"):
            status.update(_recording_fields(event))
        if event.get("phase") == COMMAND_OUTPUT_PHASE:
            lines = event.get("lines")
            if not isinstance(lines, list) or not all(
                isinstance(line, str) for line in lines
            ):
                raise TypeError(
                    f"a {COMMAND_OUTPUT_PHASE} status needs `lines`, a list of "
                    f"strings; the agent sent {lines!r}"
                )
            status["lines"] = lines
        if event.get("retracts_answer"):
            status["retracts_answer"] = True
        handler._emit(status)

    elif etype == "draft":
        # gaiacpp drafts under its own tool name; the UI knows the flagship's.
        shown_tool, _ = as_flagship_call(str(event.get("tool", "")), None)
        draft = {
            "type": "draft",
            "tool": shown_tool,
            "text": str(event.get("text", "")),
        }
        if event.get("target"):
            draft["target"] = str(event["target"])
        # An appending draft's text is only the new part: the flag must reach the pane.
        if event.get("append"):
            draft["append"] = True
        handler._emit(draft)

    elif etype == "token":
        delta = event.get("delta", "")
        if delta:
            handler._emit({"type": "chunk", "content": delta})

    elif etype == "reasoning":
        delta = event.get("delta", "")
        if delta:
            thinking = {"type": "thinking", "content": delta}
            if event.get("retracts_answer"):
                thinking["retracts_answer"] = True
            handler._emit(thinking)

    elif etype == "tool_call":
        sent_tool = str(event.get("tool") or "unknown")
        ran_tool, args = unwrap_call_tool(sent_tool, event.get("args") or {})
        tool, args = as_flagship_call(ran_tool, args)
        tool, args = skill_tool_call(tool, args)
        # The result carries no arguments, so it is named as its call was.
        handler.relay_shown_tool = (sent_tool, ran_tool, tool)
        handler.relay_command = args.get("command") if isinstance(args, dict) else None
        label = _tool_label(tool, profile)
        # The turn summary and the heartbeat read this state, not the events.
        handler.record_tool_started(tool)
        args_dict = args if isinstance(args, dict) else {}
        sensitive_memory = is_private_memory_write(tool, args_dict)
        handler.relay_sensitive_memory = sensitive_memory
        safe_args = (
            sanitize_memory_args(tool, args_dict) if isinstance(args, dict) else args
        )
        if isinstance(safe_args, dict):
            handler.record_tool_args(safe_args)
            if tool == "set_loop_state" and hasattr(handler, "loop_state_directive"):
                # The tool sets this on the console in-process; relayed, here.
                handler.loop_state_directive = _loop_state_directive(safe_args)
        # The call in plain words; memory writes also get privacy/UUID normalization
        # and fact enrichment here when an older sidecar binary omits them.
        raw_narration = str(event.get("narration") or "")
        derived = derive_narration(tool, args_dict)
        if tool in MEMORY_WRITE_TOOLS:
            if sensitive_memory or not raw_narration:
                narration = derived
            elif ": " not in raw_narration and derived.startswith(f"{raw_narration}: "):
                narration = derived
            elif (
                tool in ("forget", "update_memory")
                and ": " in raw_narration
                and derived == raw_narration.split(": ", 1)[0]
            ):
                narration = derived
            else:
                narration = raw_narration
        elif tool == "run_shell_command":
            # gaiacpp narrates the raw command; GAIA titles it in plain words.
            narration = derived
        elif ran_tool == "run_skill_tool" and tool != ran_tool:
            # The tool's name only: the UI swaps this wording for its own label.
            words = re.split(r"[_\-.\s]+", tool)
            narration = f"Running {' '.join(filter(None, words)).lower()}"
        else:
            native_label = NATIVE_TOOL_LABELS.get(tool)
            if raw_narration:
                narration = raw_narration
            elif native_label:
                detail = derived.split(": ", 1)[1] if ": " in derived else ""
                narration = f"{native_label}: {detail}" if detail else native_label
            else:
                narration = derived
        start: Dict[str, Any] = {
            "type": "tool_start",
            "tool": tool,
            "detail": label,
            "narration": narration,
        }
        start.update({k: event[k] for k in MCP_TOOL_FIELDS if event.get(k)})
        args_event: Dict[str, Any] = {
            "type": "tool_args",
            "tool": tool,
            "args": safe_args,
            "detail": _format_tool_args(tool, safe_args) or label,
            "narration": narration,
        }
        if narration == step_reason(tool, args_dict):
            # The model's own words: the UI shows them as written, untranslated.
            start["model_title"] = args_event["model_title"] = True
        handler._emit(start)
        handler._emit(args_event)
        if {tool, ran_tool} & (profile.mutating_tools | NATIVE_MUTATING_TOOLS):
            handler._emit(
                {
                    "type": "status",
                    "message": f"✎ {profile.change_noun}: {tool}",
                }
            )

    elif etype == "tool_result":
        sent_tool = str(event.get("tool") or "unknown")
        called = getattr(handler, "relay_shown_tool", None)
        if isinstance(called, tuple) and called[0] == sent_tool:
            _, ran_tool, tool = called
        else:
            ran_tool = sent_tool
            tool, _ = as_flagship_call(sent_tool, None)
        data = normalize_native_result(event.get("data"))
        preview = event.get("preview")
        if not isinstance(preview, str):
            preview = ""
        was_sensitive = getattr(handler, "relay_sensitive_memory", False)
        handler.relay_sensitive_memory = False
        private_summary = private_memory_summary(tool, data, was_sensitive)
        data = sanitize_memory_result(tool, data, was_sensitive)
        if was_sensitive:
            preview = ""  # it can quote the memory
        success = _derive_success(data)
        latency_ms = handler.record_tool_result(data, success)
        out: Dict[str, Any] = {
            "type": "tool_result",
            "tool": tool,
            "summary": private_summary
            or native_result_summary(ran_tool, data)
            or _derive_summary(tool, data, profile, preview),
            "success": success,
            "data": data if data is not None else {},
        }
        finished = memory_result_narration(tool, data)
        if finished:
            out["narration"] = finished
        if masked := private_memory_detail(tool, data):
            out["detail"] = _format_tool_args(tool, masked)
        # The call's time, so its row shows it live and in a reopened chat.
        if latency_ms is not None:
            out["latency_ms"] = latency_ms
        if isinstance(data, dict) and isinstance(data.get("mcp_output"), dict):
            out["mcp_output"] = data["mcp_output"]
        if isinstance(event.get("skill"), dict):
            out["skill"] = event["skill"]
        # The step's detail and summary are cut short; this is the whole command and output.
        command_output = native_command_output(
            ran_tool, getattr(handler, "relay_command", None), data
        )
        if command_output is not None:
            out["command_output"] = command_output
        render = event.get("render")
        # "media" is the terminal's card; the Agent UI draws generated media
        # itself (``media_card``) from the path the payload carries.
        if render and render != "media":
            out["render"] = render
        # gaiacpp sends a card inside its raw result, and the registered name
        # of the tool in ``ran``: the call may spell it another way.
        elif (
            connect := chat_connect_card(
                event.get("ran"), skill_tool_result(event.get("ran"), data), success
            )
        ) is not None:
            out["summary"] = connect["display_message"]
            out["render"] = CONNECT_CARD_KIND
            out["data"] = connect
        elif tool == APP_HELP_TOOL and (app_card := app_card_in(data)):
            app_card = {
                **app_card,
                "success": success,
                "status": "ok" if success else "error",
                "display_message": out["summary"] or "",
            }
            out["render"] = APP_HELP_CARD_KIND
            out["data"] = app_card
        handler._emit(out)

    elif etype == "needs_confirmation":
        handler._emit(
            {
                "type": "needs_confirmation",
                "action": str(event.get("action", "")),
                "summary": str(event.get("summary", "")),
            }
        )

    elif etype == "needs_input":
        # Answerable, non-terminal (#2595) — unlike needs_confirmation this
        # blocks the sidecar run until POST /api/chat/user-input delivers an
        # answer, so every field the frontend needs to build and submit the
        # prompt must cross this hop; run continues on the same stream.
        options = event.get("options")
        # Recorded so the chat list shows the chat as waiting on the user.
        handler.set_relay_question(str(event.get("request_id") or "") or None)
        handler._emit(
            {
                "type": "needs_input",
                "request_id": str(event.get("request_id") or ""),
                "question": str(event.get("question") or ""),
                "options": options if isinstance(options, list) else [],
                "allow_free_text": bool(event.get("allow_free_text", True)),
                "sensitive": bool(event.get("sensitive", False)),
                "timeout_seconds": event.get("timeout_seconds"),
            }
        )

    elif etype == "speed":
        # Live writing speed from a sidecar on contract 2.33, for the strip's Speed tile.
        handler._emit(
            {"type": "speed", "tokens": event.get("tokens"), "ms": event.get("ms")}
        )

    elif etype == "context_usage":
        # A live measurement from a sidecar on contract 2.28, streamed before
        # the answer so the composer fills during a long turn. Its shape is the
        # in-process one; the relay's own cuts are turns the sidecar never saw,
        # so they are added here as they are on ``final``.
        payload = {k: v for k, v in event.items() if k != "type"}
        hidden = getattr(handler, "relay_hidden_turns", 0)
        if hidden:
            payload["turns_hidden"] = payload.get("turns_hidden", 0) + hidden
        handler.relay_context = payload
        handler._emit({"type": "context_usage", **payload})

    elif etype == "final":
        answer = str(event.get("answer", "") or "")
        cleaned = _strip_balanced_json_blobs(answer, _kind_re()).strip()
        out = {"type": "answer", "content": cleaned}
        if event.get("failed") is True:
            # The sidecar's turn ended on a model failure; the answer says so.
            out["failed"] = True
            failure_text = (
                event["failure"] if isinstance(event.get("failure"), str) else None
            )
            if failure_text is not None:
                out["failure"] = failure_text
            refusal = event.get("provider_error")
            # Set when a reply broke off: the answer is what it had written, so
            # the log and the report take the technical reason, never the text.
            failure_detail = event.get("failure_detail")
            if not isinstance(failure_detail, str) or not failure_detail:
                failure_detail = None
            if failure_detail:
                logger.warning(
                    "%s relay: reply cut off mid-answer: %s",
                    profile.agent_id,
                    failure_detail,
                )
                # Judged here: the partial answer's own words say nothing about it.
                out["retryable"] = True
            elif isinstance(refusal, dict):
                # A provider can still list a model it no longer serves.
                status = refusal.get("status_code")
                model = refusal.get("model")
                if (
                    isinstance(status, int)
                    and status in PROVIDER_FAILURES
                    and isinstance(model, str)
                    and model
                ):
                    out["failure"] = PROVIDER_FAILURES[status]
                    out["retryable"] = status == 429
                    model_id = model  # the model that answered, also for the report
                    out["provider_model"] = model_id
            if not failure_detail and out.get("failure") == failure_text:
                refused = isinstance(refusal, dict) and _is_refusal(
                    refusal.get("status_code")
                )
                out["unexpected"] = not refused and _unexplained(failure_text, cleaned)
            # A native sidecar writes no GF-* fault record of its own.
            out["content"] = _with_relayed_failure_record(
                cleaned,
                failure_text,
                detail=failure_detail,
                model_id=model_id,
                agent=profile.agent_id,
            )
            # A live pre-answer estimate is not this failed turn's usage, and
            # ``final`` carries none: do not leave the meter showing the guess.
            handler.relay_context = None
        # Same top-level fields an in-process answer carries, so the turn's
        # token counts and cost are recorded for a relayed turn too.
        usage = event.get("usage")
        if isinstance(usage, dict):
            out.update({k: usage[k] for k in _ANSWER_USAGE_KEYS if k in usage})
        context = event.get("context")
        if isinstance(context, dict):
            # Contract >= 2.21: the composer's meter, as an in-process turn streams it.
            hidden = getattr(handler, "relay_hidden_turns", 0)
            if hidden:
                context = {
                    **context,
                    "turns_hidden": context.get("turns_hidden", 0) + hidden,
                }
            handler.relay_context = context
            handler._emit({"type": "context_usage", **context})
        elif isinstance(event.get("context_error"), str):
            # A live pre-answer estimate is only a hint. When the measurement
            # failed, the error is the turn's result and the estimate must not
            # outrank it when the meter is recorded.
            handler.relay_context = None
            handler.relay_context_error = event["context_error"]
        if isinstance(event.get("model_messages"), list):
            # Saved with the reply so later turns replay its tool calls.
            handler.relayed_model_messages = event["model_messages"]
        route = event.get("route")
        if isinstance(route, dict) and isinstance(route.get("model"), str):
            # Contract >= 2.29: a hybrid turn is billed to the model it ran on.
            handler.relayed_route = route
        # Update the same record as direct Python requests. Replaying an old
        # chat in a new UI process must never overwrite a later success.
        if not event.get("cancelled"):
            from gaia.llm.lemonade_client import (
                cloud_model_provider,
                remember_cloud_availability,
            )

            if (
                out.get("provider_model")
                and out.get("failure") == "provider_model_missing"
            ):
                remember_cloud_availability(out["provider_model"], ok=False)
            elif cleaned and not out.get("failed"):
                answered = route.get("model") if isinstance(route, dict) else model_id
                if isinstance(answered, str) and cloud_model_provider(answered):
                    remember_cloud_availability(answered, ok=True)
        performance = event.get("performance")
        problem = None if performance is None else turn_record_problem(performance)
        if performance is not None and problem is None:
            # What summarize_turn reads, so Under the hood measures this turn.
            handler.relay_performance = performance
        elif problem is not None:
            logger.warning(
                "Sidecar's performance record refused because %s; "
                "the turn shows as not measured",
                problem,
            )
        handler._emit(out)
        return True

    elif etype == "error":
        failure = None
        if event.get("source") == _DAEMON_RELAY_SOURCE:
            # The daemon's crash frame is worded for API callers, not chat users.
            logger.warning(
                "%s relay: daemon reported the agent ended mid-run: %s",
                profile.agent_id,
                event.get("detail"),
            )
            content = profile.stream_ended_text()
            failure = AGENT_FAILED
            unexpected = True
        else:
            detail = (
                event.get("detail")
                or f"Unknown error from the {profile.display_name} agent."
            )
            content = _augment_error_detail(str(detail), profile)
            unexpected = not _is_refusal(event.get("status")) and _unexplained(
                None, str(detail)
            )
        error = {
            "type": "agent_error",
            "content": content,
            # Ends the turn, unlike an in-process tool's agent_error.
            "fatal": True,
            "unexpected": unexpected,
        }
        if failure:
            error["failure"] = failure
        handler._emit(error)
        return True

    elif etype == "followup_taken":
        text = event.get("text")
        if isinstance(text, str) and text and on_followup_taken is not None:
            on_followup_taken(text)

    elif etype == "followup_returned":
        # Untaken messages are returned uniformly by close_relay_inbox() when
        # the turn closes so normal end and Stop cancel behave identically.
        pass

    else:
        handler._emit(
            {
                "type": "status",
                "message": f"[unsupported agent event: {etype}]",
            }
        )

    return False


def _full_access_error(
    profile: RelayProfile, enabled: bool, exc: Exception
) -> Dict[str, Any]:
    """The terminal event for a turn stopped because its mode could not be set."""
    action = "turn on" if enabled else "turn off"
    return {
        "type": "agent_error",
        "content": (
            f"Couldn't {action} Full access for the {profile.display_name} "
            f"agent, so this turn was stopped: {plain_error(exc)}. Send the message again; "
            "if it keeps failing, restart the agent from its card."
        ),
        "fatal": True,
    }


class _SettingNotSet(SidecarError):
    """A chat setting could not be put on the session ``/query`` created."""

    def __init__(self, event: Dict[str, Any]):
        super().__init__(event["content"])
        self.event = event


def _send_internet_switch(
    handler: SSEOutputHandler,
    proxy: Any,
    profile: RelayProfile,
    session_id: str,
    internet_off: bool,
) -> None:
    """Tell a turn that just started of a switch flipped while it was starting.

    Raises:
        _SettingNotSet: When it should be offline and couldn't be told.
    """
    try:
        proxy.set_internet(session_id, internet_off)
    except SidecarError as exc:
        if internet_off:
            raise _SettingNotSet(
                {
                    "type": "agent_error",
                    "content": (
                        f"Internet was turned off as this message started, but "
                        f"the {profile.display_name} agent couldn't be told "
                        f"({plain_error(exc)}), so the Agent UI ended this turn. Send the "
                        "message again."
                    ),
                    "fatal": True,
                }
            ) from exc
        handler.print_warning(
            f"Internet was turned on as this message started, but the "
            f"{profile.display_name} agent couldn't be told ({exc}), so "
            "Internet stays off for this turn. It is on from the next message."
        )


def _best_effort_cancel(proxy: Any, rid: str) -> Optional[int]:
    """Cancel run *rid*; how many attached documents it left unloaded, when it says."""
    try:
        left = proxy.cancel_query(rid)
    except SidecarError as exc:
        logger.info(
            "%s relay: cancel_query for run_id=%s: %s",
            getattr(proxy, "agent_id", "sidecar"),
            rid,
            exc,
        )
        return None
    if isinstance(left, int) and not isinstance(left, bool) and left > 0:
        return left
    return None


def _emit_documents_left(handler: Any, left: int, profile: RelayProfile) -> None:
    """Close the open document-loading step with how many Stop left unloaded.

    Stop closes the stream before the sidecar's own closing line can arrive.
    When they load depends on whether the index filled, which a count can't say.
    """
    noun = "1 document was" if left == 1 else f"{left} documents were"
    message = f"Stopped: {noun} not loaded."
    _dispatch_one(
        handler,
        {
            "type": "tool_result",
            "tool": "index_documents",
            "data": {"status": "stopped", "message": message, "success": False},
        },
        profile,
        False,
        False,
    )


def relay_query(
    handler: Any,
    proxy: Any,
    *,
    query: str,
    context: List[Dict[str, str]],
    model_id: Optional[str] = None,
    run_id: Optional[str] = None,
    max_steps: Optional[int] = None,
    read_timeout: float = 300.0,
    full_access: Optional[bool] = None,
    workspace_folders: Optional[List[str]] = None,
    profile: RelayProfile = GAIA_PROFILE,
    session_id: Optional[str] = None,
    answers_confirmations: bool = False,
    offers_always: bool = False,
    documents: Optional[List[str]] = None,
    document_status: Optional[List[Dict[str, str]]] = None,
    allowed_paths: Optional[List[str]] = None,
    working_directory: Optional[str] = None,
    memory: Optional[str] = None,
    internet_off: Optional[bool] = None,
    hold_internet_off: Optional[Callable[[], ContextManager[bool]]] = None,
    hold_skill_levels: Optional[Callable[[], ContextManager[Dict[str, str]]]] = None,
    changes_turn_id: Optional[str] = None,
    surface: Optional[str] = None,
    turns: Optional[List[List[Dict[str, Any]]]] = None,
    turns_complete: bool = False,
    reasoning: bool = False,
    vision_model: Optional[str] = None,
    vision_unavailable: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    sampling: Optional[dict] = None,
    ctx_size: Optional[int] = None,
    browser_pane_file: Optional[str] = None,
    scripted_declines: Optional[List[str]] = None,
    on_followup_taken: Optional[Callable[[str], None]] = None,
) -> None:
    """Drive one ``/query`` run and relay it as UI-vocabulary SSE events.

    *changes_turn_id* — the undo-history turn the sidecar records this run's
    file changes under, for a sidecar the caller has established takes it
    (``profiles.changes_supported``).

    *allowed_paths* — the chat's file scope, for a sidecar the caller has
    established takes it (``profiles.scope_supported``); ``None`` leaves the
    sidecar on its own default.

    *browser_pane_file* — where this window's browser pane says how to reach it,
    for a sidecar that lists ``capabilities.browser_pane_file``.

    *scripted_declines*: the eval scripted user's commands for this turn, for
    a sidecar that lists ``capabilities.scripted_declines``. ``None`` omits the
    field; a missing or null field clears that chat's script.

    *working_directory* — the chat workspace for relative file paths; sent only
    when the sidecar contract advertises support.

    *memory* — the chat's memory mode (``on`` / ``private`` / ``off``), for a
    sidecar the caller has established takes it (``profiles.memory_supported``).

    *internet_off* — whether the chat has the internet switched off, for a
    sidecar the caller has established takes it (``profiles.internet_supported``).

    *hold_internet_off* — enters a block holding the chat's switch still and
    yields its saved value. Read once the sidecar has applied the turn's body, so
    a switch flipped while the turn was starting reaches it; from then on a
    switch reaches it through ``active_relay_internet_session``. ``None`` leaves
    a running turn on *internet_off*.

    *surface* — the front-end this turn comes from, for a sidecar the caller
    has established takes it (``profiles.surface_supported``).

    *turns* — the session's earlier turns as the model recorded them, for a
    sidecar the caller has established takes them (``profiles.turns_supported``);
    they replace *context*.
    *reasoning* — ask the sidecar to stream the model's reasoning, for a
    sidecar the caller has established takes it (``profiles.reasoning_supported``).
    *vision_model* — the model that reads pictures this turn, and
    *vision_unavailable* — why none can, for a sidecar that lists
    ``capabilities.vision_model`` (gaiacpp). At most one is set.
    *sampling* — explicit local chat overrides after per-model defaults.

    *reasoning_effort* — how hard the model thinks this turn, for a sidecar
    that lists ``capabilities.reasoning_effort`` (gaiacpp).

    *ctx_size* — the context window the turn's model is loaded with, for a
    sidecar that lists ``capabilities.ctx_size`` (gaiacpp).

    *documents* — absolute paths of the chat's attached files, for a sidecar
    the caller has established takes them (``profiles.documents_supported``).

    *answers_confirmations* — the caller has established that this sidecar
    takes ``tool_decision`` answers (``profiles.confirmations_supported``), so
    a ``needs_confirmation`` becomes an Allow once / Deny prompt.

    *offers_always* — the caller has established that this sidecar lists and
    revokes its "always" grants (``profiles.grants_supported``), so a prompt
    with a scope also offers Always allow.

    Runs synchronously on the caller's thread — the UI backend already runs
    the whole per-turn producer off the event loop in a worker/daemon thread
    (``_chat_helpers._run_agent``), so a blocking HTTP read here is safe.

    Every exception this function's dependencies can raise (a dropped
    connection, a read timeout, a malformed SSE line) is caught HERE and
    translated into a terminal SSE event — nothing propagates to the caller.
    This matters: the caller's surrounding retry/reload logic
    (``_classify_chat_exception``) is tuned for local-Lemonade failure
    substrings and would misclassify a sidecar connection error as a
    Lemonade error and show the wrong remedy. Sidecar
    exceptions must never reach it.

    Never calls ``handler.signal_done()`` — the turn-level done sentinel is
    owned by the caller (``_run_agent``'s outer ``finally``), exactly as for
    every other agent branch. Relay-level signalling would push a second
    ``None`` sentinel per turn, violating the queue's exactly-once contract.

    *full_access* is the chat's permission mode, for a sidecar that takes it
    (``profiles.full_access_supported``); ``None`` leaves the sidecar alone.
    It is set on the sidecar session before the run starts, and a turn whose
    mode could not be set is stopped rather than run on a mode the user did
    not pick.

    *workspace_folders* is the chat's Workspace mode, for a sidecar that takes
    it (``profiles.workspace_supported``): its folders when the chat is in
    Workspace, ``[]`` to turn it off, ``None`` to leave the sidecar alone. It
    rides on ``/query`` itself, which the sidecar applies before the turn runs,
    so there is no window where the chat says Workspace and the agent asks;
    folders the sidecar refuses fail the request like any bad field.
    """
    # A proxy pointed at one agent driven with another's profile would send
    # that agent's body shape to the wrong /v1/<agent> prefix and label its
    # tools with the wrong names. ``profile`` has a default, so check rather
    # than trust it.
    proxy_agent = getattr(proxy, "agent_id", None)
    if proxy_agent is not None and proxy_agent != profile.agent_id:
        raise ValueError(
            f"relay_query got a '{proxy_agent}' proxy with the "
            f"'{profile.agent_id}' profile; pass the profile that matches the "
            "sidecar being relayed."
        )

    rid = run_id or str(uuid.uuid4())
    # Taken before this turn can approve anything, so a `session_created`
    # later in the SAME turn only erases what is stale from before it — not
    # what this turn's own prompt just approved.
    approved_before: List[str] = []
    if session_id:
        from gaia.ui import session_environment

        approved_before = session_environment.begin_turn(session_id)
    # Only foreground chats can answer a needs_input card. A scheduled turn
    # must not park the model waiting for somebody to open the chat.
    body: Dict[str, Any] = {
        "query": query,
        "run_id": rid,
        "context": context,
        "can_answer_questions": getattr(handler, "background_mode", False) is not True,
    }
    if model_id:
        body["model"] = model_id
    if max_steps is not None:
        body["max_steps"] = max_steps
    if profile.min_session_id_api_version is not None and session_id:
        # Without it the sidecar builds a fresh agent per turn, so what turn 1
        # surfaced is gone by turn 2. The caller passes it only to a contract
        # that takes it (profiles.session_id_supported); the request models
        # are extra="forbid".
        body["session_id"] = session_id
    if documents is not None:
        body["documents"] = list(documents)
    if document_status:
        body["document_status"] = document_status
    if allowed_paths is not None:
        body["allowed_paths"] = list(allowed_paths)
    if working_directory is not None:
        body["working_directory"] = working_directory
    if memory is not None:
        body["memory"] = memory
    if internet_off is not None:
        body["internet_off"] = internet_off
    skill_levels: Dict[str, str] = {}
    if hold_skill_levels is not None:
        with hold_skill_levels() as skill_levels:
            body["skill_levels"] = skill_levels
    if workspace_folders is not None and "session_id" in body:
        # On the turn itself, so its first gated tool is already covered: the
        # sidecar applies it before the turn starts, session new or not.
        body["workspace_folders"] = list(workspace_folders)
    if changes_turn_id is not None:
        body["changes_turn_id"] = changes_turn_id
    if surface is not None:
        body["surface"] = surface
    if browser_pane_file:
        body["browser_pane_file"] = browser_pane_file
    if turns is not None:
        body["turns"] = turns
        body["context"] = []
        if turns_complete:
            body["turns_complete"] = True
    if reasoning:
        body["reasoning"] = True
    if vision_model is not None:
        body["vision_model"] = vision_model
    if vision_unavailable is not None:
        body["vision_unavailable"] = vision_unavailable
    if sampling:
        body["sampling"] = sampling
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort
    if ctx_size is not None:
        body["ctx_size"] = ctx_size
    if scripted_declines is not None:
        # Sent on turns where a script is active. A missing or null field
        # clears the sidecar's list for that chat (#8851).
        body["scripted_declines"] = list(scripted_declines)

    syncs_mode = full_access is not None and bool(session_id)
    enable_after_start = False
    if syncs_mode:
        try:
            proxy.set_bypass(session_id, full_access)
        except SidecarHTTPError as exc:
            if exc.status_code != 404:
                handler._emit(_full_access_error(profile, full_access, exc))
                return
            # No sidecar session yet. /query creates it in ask, so only
            # "on" has anything left to do.
            enable_after_start = full_access
        except SidecarError as exc:
            handler._emit(_full_access_error(profile, full_access, exc))
            return

    syncs_workspace = "workspace_folders" in body

    # So a later POST /api/chat/user-input can find where to deliver the
    # answer (#2595) — mirrors active_relay_response's lifetime exactly.
    handler.active_relay_proxy = proxy
    handler.active_relay_run_id = rid
    # Lets a mid-run switch of the chat's mode reach this sidecar session too.
    handler.active_relay_mode_session = session_id if syncs_mode else None
    handler.active_relay_workspace_session = session_id if syncs_workspace else None
    syncs_internet = (
        internet_off is not None
        and "session_id" in body
        and hold_internet_off is not None
    )

    def _register_response(resp: Any) -> None:
        handler.active_relay_response = resp
        if handler.cancelled.is_set():
            # A cancel raced ahead of this registration: the router's forced
            # close was a no-op (active_relay_response was still None), so
            # close the just-registered response HERE — otherwise the next
            # socket read parks for the full read_timeout with nothing left
            # to interrupt it.
            try:
                resp.close()
            except Exception:  # noqa: BLE001 - best-effort, mirrors router close
                logger.debug(
                    "%s relay: failed to close raced-cancel response",
                    profile.agent_id,
                    exc_info=True,
                )

    terminated = False
    crashed = False
    crash_message = profile.stream_ended_text()
    # Gave the chat's model slot up while the sidecar waits on the user.
    stepped_away = False
    asked = False
    try:
        events = proxy.query_stream(
            body, read_timeout=read_timeout, on_response=_register_response
        )
        if enable_after_start:
            # /query has created the sidecar session, so it can take the mode.
            try:
                proxy.set_bypass(session_id, True)
            except SidecarError as exc:
                raise _SettingNotSet(_full_access_error(profile, True, exc)) from exc
        if syncs_internet:
            # The sidecar answers only after applying the body, so a switch
            # read from here on can no longer be overwritten by it.
            with hold_internet_off() as internet_off_now:
                if internet_off_now != internet_off:
                    _send_internet_switch(
                        handler, proxy, profile, session_id, internet_off_now
                    )
                handler.active_relay_internet_session = session_id
        if hold_skill_levels is not None and "session_id" in body:
            # As for the switch above: a level set while the turn started still lands.
            with hold_skill_levels() as levels_now:
                if levels_now != skill_levels:
                    proxy.set_skill_levels(session_id, levels_now)
                handler.active_relay_skill_session = session_id
        for event in events:
            if handler.cancelled.is_set():
                break
            if asked:
                # Any event after a question means the sidecar stopped waiting.
                handler.set_relay_question(None)
                asked = False
            if stepped_away:
                stepped_away = False
                # The user answered or the sidecar's wait ended. A last event
                # needs no model, so the turn ends without waiting in line.
                if event.get("type") not in ("final", "error"):
                    retake = handler.come_back_to_model()
                    if retake is not True:
                        # ``False`` means the handler emitted the named fatal
                        # retake error; ``None`` is an ordinary user Stop. Keep
                        # those terminal paths distinct (#6019).
                        if retake is False:
                            terminated = True
                        break
            if _dispatch_one(
                handler,
                event,
                profile,
                answers_confirmations,
                offers_always,
                session_id,
                approved_before,
                on_followup_taken=on_followup_taken,
                model_id=model_id,
            ):
                terminated = True
                break
            waiting_on = _user_wait(event, answers_confirmations, handler)
            if waiting_on is not None:
                if event.get("type") == "needs_input":
                    handler.set_relay_question(waiting_on)
                    asked = True
                # The sidecar run stays parked; only this chat's slot is freed.
                stepped_away = handler.step_away_from_model()
    except _SettingNotSet as exc:
        crashed = True
        crash_message = exc.event["content"]
        resp = handler.active_relay_response
        if resp is not None:
            resp.close()
    except _NobodyToApprove as exc:
        crashed = True
        crash_message = str(exc)
        logger.info(
            "%s relay: unattended run_id=%s stopped at a step needing approval",
            profile.agent_id,
            rid,
        )
        resp = handler.active_relay_response
        if resp is not None:
            resp.close()
    except SidecarHTTPError as exc:
        if handler.cancelled.is_set():
            logger.info(
                "%s relay: stream closed for cancel (run_id=%s): %s",
                profile.agent_id,
                rid,
                exc,
            )
        else:
            crashed = True
            detail = (exc.detail or "").strip()
            if exc.status_code == 404 and _is_query_route(exc.path, profile):
                # Backstop for the pre-flight version gate (#2109 Design 3):
                # a pre-2.4 binary that somehow passed pre-flight (a stale or
                # missing manager.api_version) 404s here instead — same
                # actionable message either way. A 404 from any other route
                # (a run that already ended) says nothing about the version.
                crash_message = profile.version_upgrade_message
            elif detail:
                # Surface the sidecar's own actionable detail (e.g. the
                # zero-connector 502) instead of masking it as a generic
                # crash — #2419. Bodyless transport failures still fall
                # through to profile.stream_ended_text().
                crash_message = _augment_error_detail(detail, profile)
            logger.warning(
                "%s relay: stream failed for run_id=%s: %s",
                profile.agent_id,
                rid,
                exc,
            )
    except Exception as exc:  # noqa: BLE001 - boundary: translate, never raise
        if handler.cancelled.is_set():
            logger.info(
                "%s relay: stream closed for cancel (run_id=%s): %s",
                profile.agent_id,
                rid,
                exc,
            )
        else:
            crashed = True
            logger.warning(
                "%s relay: stream failed for run_id=%s: %s",
                profile.agent_id,
                rid,
                exc,
            )
    finally:
        if answers_confirmations:
            handler.set_relay_confirmation(None)
        handler.set_relay_question(None)
        handler.active_relay_response = None
        handler.active_relay_proxy = None
        handler.active_relay_run_id = None
        handler.active_relay_mode_session = None
        handler.active_relay_workspace_session = None
        handler.active_relay_internet_session = None

    if handler.cancelled.is_set():
        left = _best_effort_cancel(proxy, rid)
        if left:
            _emit_documents_left(handler, left, profile)
        if not terminated:
            handler._emit({"type": "status", "message": "Cancelled."})
    elif crashed or not terminated:
        # No terminal event arrived — the sidecar generation is still decoding
        # on the single GPU slot; stop it or later queries death-spiral.
        _best_effort_cancel(proxy, rid)
        handler._emit(
            {
                "type": "agent_error",
                "content": crash_message,
                "fatal": True,
                "failure": AGENT_FAILED,
                "unexpected": True,
            }
        )


__all__ = [
    "relay_query",
    "RelayProfile",
]
