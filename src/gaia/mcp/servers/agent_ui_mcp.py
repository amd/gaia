# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""MCP server that wraps the GAIA Agent UI REST API.

Allows MCP clients (like Claude Code) to interact with the GAIA Chat Agent
through the same backend that powers the webapp, so conversations and tool
activity are visible in the browser UI in real time.

Usage:
    uv run python -m gaia.mcp.servers.agent_ui_mcp
    uv run python -m gaia.mcp.servers.agent_ui_mcp --port 8766
"""

import argparse
import json
import logging
import os
import sys
import tempfile
import time
import webbrowser
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

import requests

from gaia.credential_shapes import redact_file_content
from gaia.logger import route_console_logging_to_stderr
from gaia.mcp.ports import AGENT_UI_MCP_PORT
from gaia.mcp.servers.agent_ui_control import (
    LOCAL_TOKEN_FILE,
    REMOTE_TOKEN_ENV,
    RemoteBindError,
    TurnRegistry,
    guarded_loopback_app,
    is_loopback_host,
    local_bearer_token,
    print_token_hint,
    remote_app,
    remote_token,
)
from gaia.ports import AGENT_UI_PORT
from gaia.this_pc import DIRECT, proxies_for
from gaia.ui.api_token import UITokenError, auth_headers
from gaia.ui.sse_handler import (
    _RAG_RESULT_JSON_SUB_RE,
    _THINK_TAG_SUB_RE,
    _THOUGHT_JSON_SUB_RE,
    _TOOL_CALL_JSON_SUB_RE,
    _TRAILING_CODE_FENCE_RE,
)

if TYPE_CHECKING:  # import only for type checking; runtime import is lazy (#1750)
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

# Default GAIA Agent UI backend URL
DEFAULT_BACKEND = f"http://localhost:{AGENT_UI_PORT}"


_screenshot_dir: Optional[str] = None


def _private_screenshot_dir() -> str:
    """This process's own owner-only folder for screenshots, made on first use.

    A fixed folder in the shared temp directory could be made in advance by
    another account on the PC, which could then read the captures.
    """
    global _screenshot_dir
    if _screenshot_dir is None or not os.path.isdir(_screenshot_dir):
        _screenshot_dir = tempfile.mkdtemp(prefix="gaia_screenshots_")
    return _screenshot_dir


def _screenshot_window_titles(backend_url: str) -> List[str]:
    """Fallback browser window title substrings matching *backend_url*."""
    parsed = urlsplit(backend_url)
    host_port = parsed.netloc or f"localhost:{AGENT_UI_PORT}"
    titles = ["GAIA", host_port]
    if parsed.port is not None:
        local_port = f"localhost:{parsed.port}"
        if local_port not in titles:
            titles.append(local_port)
    titles.extend(["Chrome", "Edge", "Firefox"])
    return titles


# Every /api request carries the X-Gaia-UI CSRF header and the Agent UI API
# token (see gaia/ui/security.py and gaia/ui/api_token.py). ``auth_headers``
# reads the token per request, since the backend may create it after we start.
MCP_DEFAULT_PORT = AGENT_UI_MCP_PORT
MCP_DEFAULT_HOST = "localhost"


def _detail_text(detail: Any) -> str:
    """FastAPI's ``detail`` as text: a 422 sends a list, some routes an object."""
    if isinstance(detail, list):
        return "; ".join(_detail_text(item) for item in detail)
    if isinstance(detail, dict):
        text = detail.get("msg") or detail.get("message")
        if not text:
            return json.dumps(detail, default=str)
        # loc starts with where the value was sent, like "body".
        field = ".".join(str(part) for part in (detail.get("loc") or [])[1:])
        return f"{field}: {text}" if field else str(text)
    return str(detail or "")


def _normalize_error(
    e: Exception, base_url: str, status_code: Optional[int] = None
) -> Dict[str, Any]:
    """Normalize an exception into a structured error dict without leaking URLs.

    Returns {"status": "error", "detail": "<clean message>"}.
    """
    if isinstance(e, UITokenError):
        return {"status": "error", "detail": str(e)}

    if isinstance(e, requests.exceptions.ConnectionError):
        return {
            "status": "error",
            "detail": "Cannot connect to GAIA backend. Is it running?",
        }

    if isinstance(e, requests.exceptions.HTTPError):
        resp = e.response
        code = resp.status_code if resp is not None else (status_code or 0)
        detail = ""
        if resp is not None:
            try:
                body = resp.json()
                detail = _detail_text(
                    body.get("detail") if isinstance(body, dict) else ""
                )
            except (ValueError, KeyError):
                detail = resp.text[:200] if resp.text else ""
        if not detail:
            detail = f"HTTP {code}"
        detail = detail.replace(base_url, "")
        return {"status": "error", "detail": detail}

    msg = str(e)[:200].replace(base_url, "")
    return {"status": "error", "detail": msg}


def _seg(value: str) -> str:
    """Escape *value* as one URL path segment so it cannot reach another route."""
    # The server unquotes %2F before routing, so a slash can't be escaped away.
    if value in (".", "..") or "/" in value:
        raise ValueError(f"{value!r} is not a valid id")
    return quote(value, safe="")


def _api(
    base_url: str, method: str, path: str, timeout: float = 120, **kwargs
) -> Dict[str, Any]:
    """Make an API request to the GAIA Agent UI backend."""
    url = f"{base_url}/api{path}"
    extra_headers = kwargs.pop("headers", {})
    try:
        headers = {**auth_headers(), **extra_headers}
        r = getattr(requests, method)(url, timeout=timeout, headers=headers, **kwargs)
        r.raise_for_status()
        return r.json()
    except requests.exceptions.ConnectionError as e:
        return _normalize_error(e, base_url)
    except requests.exceptions.HTTPError as e:
        return _normalize_error(e, base_url)
    except Exception as e:
        return _normalize_error(e, base_url)


#: Indexing a large PDF takes minutes; a shorter wait made the driver retry,
#: and every retry re-embedded the document from scratch.
INDEX_DOCUMENT_TIMEOUT_S = 900
INDEX_DOCUMENT_POLL_S = 1.0


#: Longest card text a transcript carries; a full 100-item list fits.
CARD_TEXT_MAX_CHARS = 8000

#: A folder of large documents indexes for a long while; the tool waits this
#: long for the job before handing back its state so far.
INDEX_FOLDER_TIMEOUT_S = 4 * 3600.0
INDEX_FOLDER_POLL_S = 1.0

_GUIDE_SECTIONS = {
    "recipe": ("Ingredients", "Steps"),
    "workout": ("Equipment", "Exercises"),
    "howto": ("Materials", "Steps"),
    "checklist": ("Items", "Steps"),
    "itinerary": ("Packing", "Days"),
}


def _lines(value: Any) -> list:
    return [str(v) for v in value] if isinstance(value, list) else []


def card_text(render: Any, data: Any) -> Optional[str]:
    """Plain text of a card a tool step showed the user, or ``None`` if none.

    The reply beside a card is often just a tip, so whoever reads the
    transcript instead of the screen needs the card's own content.
    """
    if not render:
        return None
    if render == "guide" and isinstance(data, dict):
        guide_type = str(data.get("guideType") or "guide")
        items_label, steps_label = _GUIDE_SECTIONS.get(guide_type, ("Items", "Steps"))
        out = [f"[{guide_type} card shown to the user] {data.get('title') or ''}"]
        for key in ("description", "notes"):
            if data.get(key):
                out.append(f"{key.capitalize()}: {data[key]}")
        if data.get("servings") is not None:
            out.append(f"Servings: {data['servings']}")
        if _lines(data.get("items")):
            out.append(f"{items_label}:")
            out.extend(f"- {line}" for line in _lines(data.get("items")))
        if _lines(data.get("steps")):
            out.append(f"{steps_label}:")
            out.extend(
                f"{n}. {line}" for n, line in enumerate(_lines(data.get("steps")), 1)
            )
        text = "\n".join(out)
    else:
        text = f"[{render} card shown to the user] " + json.dumps(
            data, ensure_ascii=False, default=str
        )
    if len(text) > CARD_TEXT_MAX_CHARS:
        text = (
            text[:CARD_TEXT_MAX_CHARS]
            + f"\n... (card text cut at {CARD_TEXT_MAX_CHARS} characters)"
        )
    return text


def _stream_chat(
    base_url: str, session_id: str, message: str, reply_style: str = "text"
) -> Dict[str, Any]:
    """Send a message via SSE stream and collect the full response."""
    url = f"{base_url}/api/chat/send"
    payload = {
        "session_id": session_id,
        "message": message,
        "stream": True,
    }
    if reply_style != "text":
        payload["reply_style"] = reply_style

    try:
        r = requests.post(
            url,
            json=payload,
            stream=True,
            timeout=180,
            headers=auth_headers(),
            proxies=proxies_for(url),
        )
        r.raise_for_status()
    except requests.exceptions.ConnectionError as e:
        return _normalize_error(e, base_url)
    except requests.exceptions.HTTPError as e:
        return _normalize_error(e, base_url)
    except Exception as e:
        return _normalize_error(e, base_url)

    full_content = ""
    agent_steps = []
    event_log = []
    current_tool = None
    inference_stats = None
    turn_error = None
    last_agent_error = None

    for line in r.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data: "):
            continue
        data_str = line[6:]
        if data_str == "[DONE]":
            break

        try:
            event = json.loads(data_str)
        except json.JSONDecodeError:
            continue

        etype = event.get("type", "")

        if etype == "chunk":
            full_content += event.get("content", "")

        elif etype == "thinking":
            if event.get("retracts_answer"):
                full_content = ""
            event_log.append(f"[thinking] {event.get('content', '')[:150]}")

        elif etype == "tool_start":
            tool = event.get("tool", "?")
            current_tool = tool
            event_log.append(f"[tool] {tool}")

        elif etype == "tool_args":
            detail = event.get("detail", "")[:200]
            # A no-argument call's detail is the tool's label, not its arguments.
            if detail and event.get("args"):
                event_log.append(f"  args: {detail}")

        elif etype == "tool_result":
            summary = event.get("summary", "")[:300]
            success = event.get("success", True)
            cmd = event.get("command_output")
            step_info = {
                "tool": current_tool,
                "success": success,
                "summary": summary,
            }
            if cmd:
                step_info["command"] = cmd.get("command", "")
                if cmd.get("stdout"):
                    step_info["stdout"] = cmd["stdout"][:500]
                if cmd.get("stderr"):
                    step_info["stderr"] = cmd["stderr"][:300]
                if cmd.get("return_code", 0) != 0:
                    step_info["exit_code"] = cmd["return_code"]
            card = card_text(event.get("render"), event.get("data"))
            if card:
                step_info["card"] = card
            agent_steps.append(step_info)
            icon = "OK" if success else "ERR"
            event_log.append(f"  result [{icon}]: {summary[:150]}")

        elif etype == "plan":
            steps = event.get("steps", [])
            event_log.append(f"[plan] {len(steps)} steps: {', '.join(steps[:5])}")

        elif etype == "answer":
            # Use the answer event content to override accumulated dirty chunks.
            # print_final_answer fires at the end with the clean extracted
            # text, so the last non-empty answer wins over whatever chunk
            # accumulation happened.
            answer_content = event.get("content", "")
            if answer_content:
                full_content = answer_content

        elif etype == "agent_error":
            event_log.append(f"[error] {event.get('content', '')}")
            last_agent_error = event.get("content") or last_agent_error
            if event.get("fatal"):
                turn_error = last_agent_error or "The agent turn failed."

        elif etype == "error":
            turn_error = event.get("content") or "The agent turn failed."
            event_log.append(f"[error] {turn_error}")

        # A judge scoring what the agent did after a "no" has to see the no,
        # and any question the agent put to the user.
        elif etype == "tool_confirm_denied":
            event_log.append(
                f"[denied] {event.get('tool', '?')}: {event.get('message', '')[:200]}"
            )

        elif etype == "permission_request":
            event_log.append(
                f"[permission prompt] {event.get('tool', '?')}: "
                f"{json.dumps(event.get('args') or {}, default=str)[:200]}"
            )

        elif etype == "needs_input":
            event_log.append(f"[question to user] {event.get('question', '')[:500]}")

        elif etype == "done":
            stats = event.get("stats")
            if stats:
                inference_stats = stats
                event_log.append(
                    f"[perf] {stats.get('tokens_per_second') or 0} tok/s | "
                    f"{(stats.get('time_to_first_token') or 0)*1000:.0f}ms TTFT | "
                    f"{stats.get('input_tokens') or 0} → "
                    f"{stats.get('output_tokens') or 0} tokens"
                )
            # done content takes final priority over answer/chunk accumulation
            done_content = event.get("content", "")
            if done_content:
                full_content = done_content
            if event.get("failed") and not event.get("cancelled"):
                turn_error = (
                    turn_error
                    or done_content
                    or last_agent_error
                    or "The agent turn failed."
                )

        elif etype == "status":
            if event.get("retracts_answer"):
                full_content = ""
            msg = event.get("message", "")
            if msg:
                event_log.append(f"[status] {msg}")

    # Clean LLM noise from content using shared patterns from sse_handler.
    # The SSE handler already filters these during streaming, but the MCP
    # server reads the raw SSE stream so it needs to clean up as well.
    full_content = _TOOL_CALL_JSON_SUB_RE.sub("", full_content)
    full_content = _THOUGHT_JSON_SUB_RE.sub("", full_content)
    full_content = _RAG_RESULT_JSON_SUB_RE.sub("", full_content)
    full_content = _TRAILING_CODE_FENCE_RE.sub("", full_content)
    full_content = _THINK_TAG_SUB_RE.sub("", full_content)
    import re as _re

    full_content = _re.sub(r"^[}\s`]+", "", full_content)
    full_content = full_content.strip()

    result = {
        "content": full_content,
        "agent_steps": agent_steps,
        "event_log": event_log,
    }
    if turn_error:
        result = {"status": "error", "detail": turn_error, **result}
    if inference_stats:
        result["stats"] = inference_stats
    return result


def create_agent_ui_mcp(backend_url: str = DEFAULT_BACKEND) -> "MCPServer":
    """Create the MCP server with tools for interacting with GAIA Agent UI."""
    # Imported lazily so the pure helpers above (_normalize_error, _api,
    # _stream_chat) stay importable without the optional ``mcp`` dependency,
    # which the unit-test job does not install (issue #1750).
    from mcp.server import MCPServer

    mcp = MCPServer(name="GAIA Agent UI")

    # ── System ─────────────────────────────────────────────────────

    @mcp.tool()
    def system_status() -> Dict[str, Any]:
        """Check the GAIA system status (LLM server, model, memory, etc.)."""
        return _api(backend_url, "get", "/system/status")

    # ── Sessions ───────────────────────────────────────────────────

    @mcp.tool()
    def list_sessions() -> Dict[str, Any]:
        """List all chat sessions. Returns session IDs, titles, and message counts."""
        return _api(backend_url, "get", "/sessions")

    @mcp.tool()
    def create_session(
        title: str = "New Chat", agent_type: Optional[str] = None
    ) -> Dict[str, Any]:
        """Create a new chat session. Returns the session object with its ID.

        Args:
            title: Display title for the session.
            agent_type: Optional agent registration ID (e.g. "chat", "gaia-lite").
                When omitted, the backend's default agent is used. Pass the
                desired agent ID here to route this session through a specific
                registered agent (matches the IDs returned by GET /api/agents).
        """
        payload: Dict[str, Any] = {"title": title}
        if agent_type:
            payload["agent_type"] = agent_type
        return _api(backend_url, "post", "/sessions", json=payload)

    @mcp.tool()
    def get_session(session_id: str) -> Dict[str, Any]:
        """Get details of a specific chat session."""
        return _api(backend_url, "get", f"/sessions/{_seg(session_id)}")

    @mcp.tool()
    def delete_session(session_id: str) -> Dict[str, Any]:
        """Delete a chat session and all its messages."""
        url = f"{backend_url}/api/sessions/{_seg(session_id)}"
        try:
            r = requests.delete(
                url, timeout=30, headers=auth_headers(), proxies=proxies_for(url)
            )
            r.raise_for_status()
            return {"deleted": True, "session_id": session_id}
        except Exception as e:
            return _normalize_error(e, backend_url)

    # ── Messages ───────────────────────────────────────────────────

    @mcp.tool()
    def get_messages(session_id: str, full_replies: bool = False) -> Dict[str, Any]:
        """Get all messages in a session (with agent steps and tool outputs).

        Message text is cut to 2000 characters. Pass full_replies=True to get
        assistant replies whole, e.g. to judge a long answer.
        """
        raw_messages = []
        total = None
        while total is None or len(raw_messages) < total:
            offset = len(raw_messages)
            limit = 100 if total is None else min(100, total - offset)
            data = _api(
                backend_url,
                "get",
                f"/sessions/{_seg(session_id)}/messages",
                params={"limit": limit, "offset": offset},
            )
            if data.get("status") == "error":
                return data
            page = data.get("messages", [])
            if total is None:
                # Freeze the initial count so active chats cannot extend this
                # request forever. A later call can retrieve newly added rows.
                total = data.get("total", len(page))
                if not isinstance(total, int) or total < 0:
                    return {
                        "status": "error",
                        "detail": "Invalid message total from backend. Retry get_messages.",
                    }
            if not page and offset < total:
                return {
                    "status": "error",
                    "detail": "The transcript changed or ended before all messages "
                    "were retrieved. Retry get_messages to retrieve the current session.",
                }
            raw_messages.extend(page[: total - offset])
        # Simplify for readability
        messages = []
        for m in raw_messages:
            msg = {
                "role": m["role"],
                "content": (
                    m["content"]
                    if full_replies and m["role"] == "assistant"
                    else m["content"][:2000]
                ),
            }
            steps = m.get("agent_steps") or []
            if steps:
                msg["agent_steps"] = []
                for s in steps:
                    step = {
                        "type": s.get("type"),
                        "tool": s.get("tool"),
                        "label": s.get("label"),
                        "result": (s.get("result") or "")[:300],
                        "success": s.get("success"),
                    }
                    card = card_text(s.get("render"), s.get("data"))
                    if card:
                        step["card"] = card
                    msg["agent_steps"].append(step)
            stats = m.get("stats")
            if stats:
                msg["stats"] = stats
            messages.append(msg)
        return {"messages": messages, "total": total}

    @mcp.tool()
    def send_message(
        session_id: str, message: str, reply_style: str = "text"
    ) -> Dict[str, Any]:
        """Send a message to the GAIA agent in a session and wait for the response.
        The conversation is stored and will be visible when the session is viewed.
        Returns the agent's response, tool outputs, and an event log. A turn
        that failed also carries status "error" and the reason in "detail".

        Use list_sessions() first to get a session ID, or create_session() to make one.
        To make the session visible in the browser, call open_session_in_browser() first.
        Pass reply_style="voice" to send it as a voice-mode turn, whose answer opens
        with a <spoken>...</spoken> summary.
        """
        if reply_style not in ("text", "voice"):
            return {"error": "reply_style must be 'text' or 'voice'."}
        return _stream_chat(backend_url, session_id, message, reply_style)

    # ── Turn control (drive a turn without blocking) ───────────────

    turns = TurnRegistry(backend_url, auth_headers)

    @mcp.tool()
    def start_message(session_id: str, message: str) -> Dict[str, Any]:
        """Send a message and return as soon as the backend accepts the turn.

        The turn runs on while you poll turn_status or block on
        wait_for_turn. It uses the model the Agent UI uses (see
        get_settings / set_model). One turn per session at a time.

        Returns {session_id, turn_id, accepted, state}, or an error when the
        session does not exist or is already busy.
        """
        return turns.start(session_id, message)

    @mcp.tool()
    def turn_status(session_id: str) -> Dict[str, Any]:
        """What the session's turn is doing right now.

        state is "streaming", "awaiting_permission", "awaiting_input" or
        "idle". pending_prompt carries the prompt to answer: confirm_id, tool,
        args, args_summary, risk, always_scope (present only when "always" is
        offered) and expires_in_s. Also current_step, elapsed_s and outcome
        ("completed", "cancelled", "error", "disconnected") once idle.

        A turn started in the browser is attached to and reported too. An
        unknown session_id is an error.
        """
        return turns.status(session_id)

    @mcp.tool()
    def wait_for_turn(
        session_id: str,
        until: str = "idle",
        text: str = "",
        timeout_ms: int = 60000,
    ) -> Dict[str, Any]:
        """Block until the turn reaches a condition, instead of polling.

        Args:
            session_id: The session to watch.
            until: "idle" (turn over), "prompt" (a permission prompt waits),
                "question" (the agent asked the user something), "attention"
                (any of those three), or "text" (the answer contains `text`).
            text: Substring to wait for when until="text".
            timeout_ms: 1 to 600000 (10 minutes). Call again to wait longer.

        Returns the turn status with matched=true, or an error with
        timed_out=true (still running) or ended=true (the turn finished
        without reaching the condition), carrying the status it had.
        """
        return turns.wait(session_id, until=until, text=text, timeout_ms=timeout_ms)

    @mcp.tool()
    def answer_prompt(
        session_id: str,
        confirm_id: str,
        decision: str,
        always_scope: str = "",
    ) -> Dict[str, Any]:
        """Answer the pending tool permission prompt, as the user's click would.

        Args:
            session_id: The session whose prompt this is.
            confirm_id: pending_prompt.confirm_id from turn_status. Required.
            decision: "allow_once", "always" or "deny".
            always_scope: For "always", repeat pending_prompt.always_scope
                exactly. The grant covers only that scope.

        Refused without calling the backend when the prompt was already
        answered, has expired or been replaced, belongs to another session,
        or "always" names a different scope. The reply's ``refused`` field
        names the reason.
        """
        return turns.answer_prompt(session_id, confirm_id, decision, always_scope)

    @mcp.tool()
    def answer_question(session_id: str, request_id: str, value: str) -> Dict[str, Any]:
        """Answer a question the agent asked mid-turn (pending_question).

        Args:
            session_id: The session whose question this is.
            request_id: pending_question.request_id from turn_status.
            value: The answer -- one of the options' values, or free text when
                allow_free_text is true.
        """
        return turns.answer_question(session_id, request_id, value)

    @mcp.tool()
    def stop_turn(session_id: str) -> Dict[str, Any]:
        """Stop the running turn, like the UI's Stop button.

        The run ends at its next check; wait_for_turn(until="idle") then
        returns, and turn_view reports stopped=true if the stop ended it.
        """
        return turns.stop(session_id)

    @mcp.tool()
    def turn_view(session_id: str) -> Dict[str, Any]:
        """The turn as the user sees it in the Agent UI.

        content is the answer text. steps is the activity list (thinking,
        tools with their arguments and results, status lines, errors) folded
        the way the UI folds them. footer is the stats line under the answer
        (latency, tok/s, TTFT, input -> output tokens), present once idle.
        Works while the turn runs and after it ends.
        """
        return turns.view(session_id)

    @mcp.tool()
    def turn_metrics(session_id: str) -> Dict[str, Any]:
        """Per-turn numbers: steps, tool_calls, tokens_in, tokens_out, time.

        steps, tool_calls and agent_elapsed_s come from the agent's answer
        event; tokens_in, tokens_out, tokens_per_second and
        time_to_first_token_s from the done event (the numbers the UI footer
        shows; time_to_first_token_s is the turn's first model call);
        turn_output_tokens and
        turn_input_tokens sum the whole turn. wall_s is measured here. A
        value nobody reported is null, never a made-up zero.
        """
        return turns.metrics(session_id)

    # ── Settings a test needs ──────────────────────────────────────

    @mcp.tool()
    def get_settings() -> Dict[str, Any]:
        """The active model and provider, and which Lemonade Server GAIA uses."""
        active = _api(backend_url, "get", "/providers/active")
        if active.get("status") == "error":
            return active
        target = _api(backend_url, "get", "/lemonade/target")
        if target.get("status") == "error":
            return target
        return {"active_model": active, "model_server": target}

    @mcp.tool()
    def list_models(provider: str = "local") -> Dict[str, Any]:
        """Chat models a provider offers ("local", "fireworks" or "amd")."""
        return _api(backend_url, "get", f"/providers/{_seg(provider)}/models")

    @mcp.tool()
    def set_model(model: str) -> Dict[str, Any]:
        """Make `model` the one new turns run (the UI's model picker).

        The backend refuses a model that is not available.
        """
        return _api(backend_url, "post", "/providers/select", json={"model": model})

    @mcp.tool()
    def set_model_server(
        mode: str, base_url: str = "", api_key: str = ""
    ) -> Dict[str, Any]:
        """Switch which Lemonade Server GAIA uses (Settings > Advanced > Model server).

        Args:
            mode: "gaia" for GAIA's own server, or "external" for yours.
            base_url: The external server, e.g. http://localhost:13305.
            api_key: The external server's key, if it has one.

        Nothing is saved unless the external server checks out.
        """
        body: Dict[str, Any] = {"mode": mode}
        if base_url:
            body["base_url"] = base_url
        if api_key:
            body["api_key"] = api_key
        return _api(backend_url, "post", "/lemonade/target", json=body)

    # ── Documents ──────────────────────────────────────────────────

    @mcp.tool()
    def list_documents() -> Dict[str, Any]:
        """List all indexed documents in the document library."""
        return _api(backend_url, "get", "/documents")

    @mcp.tool()
    def index_document(filepath: str, session_id: str = "") -> Dict[str, Any]:
        """Index a document file for RAG (supports PDF, TXT, CSV, XLSX, etc.).

        If session_id is provided, the document is also linked to that session so
        the agent automatically loads it as a session document on every turn.
        Without session_id the document is indexed globally (library mode) but the
        agent won't treat it as session-specific.
        """
        result = _api(
            backend_url,
            "post",
            "/documents/upload-path",
            timeout=INDEX_DOCUMENT_TIMEOUT_S,
            json={"filepath": filepath},
        )
        # The server answers early for a file that takes a while; callers ask
        # about it next, so wait for the outcome.
        deadline = time.monotonic() + INDEX_DOCUMENT_TIMEOUT_S
        while result.get("indexing_status") in ("pending", "indexing"):
            if time.monotonic() > deadline:
                result["error"] = (
                    f"{filepath} was still being read after "
                    f"{INDEX_DOCUMENT_TIMEOUT_S} s. It carries on in the "
                    "background; list_documents shows when it is complete."
                )
                break
            time.sleep(INDEX_DOCUMENT_POLL_S)
            listed = _api(backend_url, "get", "/documents")
            if listed.get("status") == "error":
                return listed
            row = next(
                (d for d in listed["documents"] if d["id"] == result["id"]), None
            )
            if row is None:
                return {
                    "status": "error",
                    "detail": f"{filepath} was removed while it was being read.",
                }
            result = row
        # If a session was specified, link the newly-indexed document to it so
        # the agent sees it as a session document (not just a library document).
        # Use POST /sessions/{id}/documents (attach_document endpoint) which
        # correctly writes to the session_documents join table.
        if session_id and isinstance(result, dict):
            doc_id = result.get("id") or result.get("result", {}).get("id")
            if doc_id:
                attach_result = _api(
                    backend_url,
                    "post",
                    f"/sessions/{_seg(session_id)}/documents",
                    json={"document_id": doc_id},
                )
                if attach_result.get("status") != "error":
                    result["linked_to_session"] = session_id
                else:
                    logger.warning(
                        "Failed to link doc %s to session %s: %s",
                        doc_id,
                        session_id,
                        attach_result.get("detail"),
                    )
        return result

    @mcp.tool()
    def index_folder(folder_path: str, recursive: bool = True) -> Dict[str, Any]:
        """Index all supported documents in a folder for RAG.

        The server adds the files one at a time as a background job; this
        waits for it to end and returns its report, with each file's state.
        """
        job = _api(
            backend_url,
            "post",
            "/documents/index-folder",
            json={"folder_path": folder_path, "recursive": recursive},
        )
        job_id = job.get("job_id")
        if not job_id:
            return job
        deadline = time.monotonic() + INDEX_FOLDER_TIMEOUT_S
        while job.get("state") == "running":
            if time.monotonic() > deadline:
                job["error"] = (
                    f"Folder job {job_id} was still running after "
                    f"{INDEX_FOLDER_TIMEOUT_S:g} s; it goes on in the Agent UI, "
                    "whose Documents dialog shows its progress."
                )
                return job
            time.sleep(INDEX_FOLDER_POLL_S)
            job = _api(backend_url, "get", f"/documents/index-jobs/{job_id}")
            if job.get("status") == "error":
                return job
        return job

    # ── File Browsing ──────────────────────────────────────────────

    @mcp.tool()
    def browse_files(path: str = "") -> Dict[str, Any]:
        """Browse files and folders at the given path. Returns entries with
        name, path, type (file/folder), size, and quick links."""
        params = {"path": path} if path else {}
        return _api(backend_url, "get", "/files/browse", params=params)

    @mcp.tool()
    def search_files(
        query: str, file_types: str = "", max_results: int = 20
    ) -> Dict[str, Any]:
        """Search for files across the filesystem by name pattern.
        file_types: comma-separated extensions (e.g. 'pdf,csv,xlsx').
        """
        payload: Dict[str, Any] = {"query": query, "max_results": max_results}
        if file_types:
            payload["file_types"] = file_types
        return _api(backend_url, "get", "/files/search", params=payload)

    @mcp.tool()
    def preview_file(filepath: str) -> Dict[str, Any]:
        """Preview the contents of a file (first lines for text, metadata for binary)."""
        preview = _api(backend_url, "get", "/files/preview", params={"path": filepath})
        return redact_file_content(preview)

    # ── Screenshot ──────────────────────────────────────────────

    def _find_browser_window(title_substring: str = "GAIA Agent UI"):
        """Find a browser window containing the given title text."""
        try:
            import win32gui
        except ImportError:
            return None

        result = []

        def enum_cb(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if title_substring.lower() in title.lower():
                    result.append(hwnd)

        win32gui.EnumWindows(enum_cb, None)
        return result[0] if result else None

    @mcp.tool()
    def take_screenshot(
        output_path: str = "",
        max_width: int = 1280,
        quality: int = 55,
        full_screen: bool = False,
    ) -> Dict[str, Any]:
        """Take a screenshot of the GAIA Agent UI browser window.
        Automatically finds the browser window by title, captures it,
        resizes for efficiency, and compresses as JPEG to minimize tokens.

        After calling this, use the Read tool on the returned path to view it.

        Args:
            output_path: Where to save the image. Defaults to a temp file.
            max_width: Max pixel width to resize to (default 1280). Smaller = fewer tokens.
            quality: JPEG quality 1-95 (default 55). Lower = smaller file.
            full_screen: If True, capture the entire screen instead of just the browser.

        Returns:
            path: Absolute path to the saved screenshot.
            size: Image dimensions as [width, height].
            file_size_kb: File size in KB.
        """
        try:
            from PIL import Image, ImageGrab
        except ImportError:
            from gaia.agents.install_hints import missing_package_hint

            return {
                "status": "error",
                "detail": f"Pillow not installed. {missing_package_hint('Pillow')}",
            }

        try:
            bbox = None

            if not full_screen:
                hwnd = _find_browser_window("GAIA Agent UI")
                if not hwnd:
                    # Fallback: try common browser titles
                    for title in _screenshot_window_titles(backend_url):
                        hwnd = _find_browser_window(title)
                        if hwnd:
                            break

                if hwnd:
                    import win32gui

                    # Bring window to front so it's not occluded
                    try:
                        win32gui.SetForegroundWindow(hwnd)
                    except Exception as e:
                        # Fails when the window is minimized; the capture still runs.
                        logger.debug("Could not bring browser window forward: %s", e)

                    rect = win32gui.GetWindowRect(hwnd)
                    # rect = (left, top, right, bottom)
                    bbox = rect
                    logger.info(f"Found browser window at {rect}")
                else:
                    logger.warning("Browser window not found, capturing full screen")

            img = ImageGrab.grab(bbox=bbox, all_screens=False)

            # Resize to max_width maintaining aspect ratio
            w, h = img.size
            if w > max_width:
                ratio = max_width / w
                new_size = (max_width, int(h * ratio))
                img = img.resize(new_size, Image.LANCZOS)

            # Save as compressed JPEG
            if not output_path:
                output_path = os.path.join(_private_screenshot_dir(), "screenshot.jpg")

            img.save(output_path, format="JPEG", quality=quality, optimize=True)
            final_w, final_h = img.size
            file_size_kb = round(os.path.getsize(output_path) / 1024, 1)

            return {
                "path": os.path.abspath(output_path),
                "size": [final_w, final_h],
                "file_size_kb": file_size_kb,
            }
        except Exception as e:
            return {"status": "error", "detail": f"Screenshot failed: {e}"}

    # ── Memory ────────────────────────────────────────────────────────
    #
    # Read tools register when EITHER:
    #   * env GAIA_MEMORY_MCP_ALWAYS=1   (eval runner sets this), OR
    #   * UI setting mcp_memory_enabled=True  (Memory Dashboard toggle)
    #
    # Admin tools (memory_clear, memory_seed) ALSO require env
    # GAIA_MEMORY_ADMIN=1, mirroring the REST router gate.  Without that env
    # var on the backend process, the admin REST endpoints return 403 even
    # if the MCP tool is registered.  We register the tool anyway so the
    # error surfaces to the eval simulator with an actionable message.

    _mcp_always = os.environ.get("GAIA_MEMORY_MCP_ALWAYS") == "1"
    _admin_enabled = os.environ.get("GAIA_MEMORY_ADMIN") == "1"
    _ui_settings_enabled = False
    if not _mcp_always:
        _mem_settings = _api(backend_url, "get", "/memory/settings")
        _ui_settings_enabled = isinstance(_mem_settings, dict) and _mem_settings.get(
            "mcp_memory_enabled"
        )
    _memory_read_enabled = _mcp_always or _ui_settings_enabled

    if _memory_read_enabled:

        @mcp.tool()
        def memory_stats() -> Dict[str, Any]:
            """Return aggregate statistics for the agent's persistent memory store.

            Shows knowledge counts (total, by category), retrieval counts,
            embedding coverage, and conversation session counts.  Use this as
            a quick sanity check during eval — total_items=0 after a clear,
            >0 after a seed/remember, etc.
            """
            return _api(backend_url, "get", "/memory/stats")

        @mcp.tool()
        def memory_list(
            category: str = "",
            context: str = "",
            entity: str = "",
            search: str = "",
            include_sensitive: bool = False,
            include_superseded: bool = False,
            limit: int = 20,
        ) -> Dict[str, Any]:
            """Browse stored memories. All parameters are optional filters.

            Args:
                category: Filter by category (fact, preference, skill, error,
                    note, reminder).
                context: Filter by context scope (global, work, personal, or
                    custom).
                entity: Filter by linked entity (e.g. ``person:alice``,
                    ``app:chrome``).  Use to verify entity-tagged storage.
                search: Full-text search query.
                include_sensitive: Include items with ``sensitive=true``.
                    Default False to mirror the dashboard.
                include_superseded: Include items replaced by newer knowledge.
                    Default False; set True to inspect supersession chains
                    (used by adversarial-poisoning eval scenarios).
                limit: Max results to return (default 20, max 200).
            """
            params: Dict[str, Any] = {
                "limit": limit,
                "order": "desc",
                "sort_by": "updated_at",
                "include_sensitive": str(bool(include_sensitive)).lower(),
                "include_superseded": str(bool(include_superseded)).lower(),
            }
            if category:
                params["category"] = category
            if context:
                params["context"] = context
            if entity:
                params["entity"] = entity
            if search:
                params["search"] = search
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            return _api(backend_url, "get", f"/memory/knowledge?{qs}")

        @mcp.tool()
        def memory_recall(query: str, limit: int = 10) -> Dict[str, Any]:
            """Search the agent's memory by keyword or concept.

            Hybrid keyword + semantic search via the dashboard's
            ``/memory/knowledge?search=...`` endpoint.  Returns the same
            shape as ``memory_list``.

            Args:
                query: Search query (supports natural language).
                limit: Max results (default 10).
            """
            import urllib.parse

            qs = f"search={urllib.parse.quote(query)}&limit={limit}&order=desc"
            return _api(backend_url, "get", f"/memory/knowledge?{qs}")

        @mcp.tool()
        def memory_get(knowledge_id: str) -> Dict[str, Any]:
            """Fetch one knowledge entry by ID, including superseded rows.

            Critical for adversarial / contradiction scenarios where the
            judge needs to inspect ``superseded_by``, ``sensitive``, or
            ``confidence`` on a specific row.  Unlike ``memory_list``, this
            does NOT hide superseded items.

            Args:
                knowledge_id: UUID returned by an earlier remember / seed call.

            Returns the full knowledge dict, or ``{"error": "..."}`` on 404.
            """
            return _api(backend_url, "get", f"/memory/knowledge/{_seg(knowledge_id)}")

        @mcp.tool()
        def memory_get_by_entity(entity: str, limit: int = 20) -> Dict[str, Any]:
            """List all active knowledge linked to one entity.

            Wrapper around ``GET /api/memory/entities/{entity}``.  Use this
            to verify that the agent's ``remember()`` call wrote the right
            ``entity=person:name`` / ``entity=app:name`` tag.  Returns a list
            of knowledge dicts (excludes superseded rows).

            Args:
                entity: The exact entity tag, e.g. ``person:alice``.
                limit: Max rows to return (default 20).
            """
            return _api(
                backend_url,
                "get",
                f"/memory/entities/{_seg(entity)}?limit={limit}",
            )

        @mcp.tool()
        def memory_get_conversation_turns(
            session_id: str, limit: int = 50
        ) -> Dict[str, Any]:
            """List conversation turns persisted for a session.

            Wraps ``GET /api/memory/conversations/{session_id}``.  Used to
            verify that the agent's ``_after_process_query`` hook stored
            user/assistant turns correctly — important for journaling and
            session-continuity scenarios.

            Args:
                session_id: Memory session ID (different from the chat
                    session ID returned by ``create_session``).  Read this
                    from ``memory_stats()`` if you don't already have it.
                limit: Max turns to return (default 50).
            """
            return _api(
                backend_url,
                "get",
                f"/memory/conversations/{_seg(session_id)}?limit={limit}",
            )

    if _admin_enabled:

        @mcp.tool()
        def memory_clear(scope: str = "all") -> Dict[str, Any]:
            """**EVAL ONLY.** Wipe memory for a clean scenario start.

            Calls ``POST /api/memory/admin/clear`` which is disabled in
            production unless the backend is started with
            ``GAIA_MEMORY_ADMIN=1``.

            Args:
                scope: ``"all"`` (default), ``"knowledge"``, or
                    ``"conversations"``.  ``"all"`` wipes everything;
                    the partials let cross-session-persistence tests keep
                    knowledge while clearing conversations or vice versa.

            Returns ``{"scope": ..., "cleared": {<table>: <rows>}}`` on
            success or ``{"error": "..."}`` if the backend rejects.
            """
            return _api(
                backend_url,
                "post",
                "/memory/admin/clear",
                json={"scope": scope},
            )

        @mcp.tool()
        def memory_seed(items: list) -> Dict[str, Any]:
            """**EVAL ONLY.** Bulk-insert known knowledge rows for stress tests.

            Bypasses dedup so two near-identical items become two rows —
            the whole point is to plant a known cluttered state.  Calls
            ``POST /api/memory/admin/seed`` which requires
            ``GAIA_MEMORY_ADMIN=1`` on the backend.

            Args:
                items: List of dicts.  Each must have ``content`` (non-empty
                    string) and may include ``category``, ``context``,
                    ``domain``, ``entity``, ``sensitive``, ``confidence``,
                    ``source``, ``due_at``.  Validation is whole-batch — a
                    malformed item rejects all of them.

            Returns ``{"count": N, "ids": [...]}`` on success or
            ``{"error": "..."}`` on validation failure.
            """
            return _api(
                backend_url,
                "post",
                "/memory/admin/seed",
                json={"items": items},
            )

    # ── Browser Navigation ────────────────────────────────────────

    # Track last opened URL to avoid duplicate tabs
    _last_opened_url = {"url": ""}

    @mcp.tool()
    def open_session_in_browser(session_id: str) -> Dict[str, Any]:
        """Open a chat session in the user's default browser.
        This navigates the browser to the GAIA Agent UI with the session selected
        and signals the frontend to switch to that session via the activate endpoint.
        Won't open a duplicate tab if the same session is already open.

        Args:
            session_id: The session ID to open.
        """
        # Try dev server first (5174/5173), fall back to backend URL.
        # Use hash-based navigation so the SPA router picks up the session.
        dev_ports = [5174, 5173]
        base = None
        for port in dev_ports:
            try:
                r = requests.get(f"http://localhost:{port}/", timeout=2, proxies=DIRECT)
                if r.status_code == 200:
                    base = f"http://localhost:{port}"
                    break
            except requests.RequestException as e:
                logger.debug("No dev server on port %d: %s", port, e)

        if not base:
            base = backend_url

        target_url = f"{base}/#{session_id}"

        # Skip re-opening (and re-activating) when this exact session is already
        # the one we last opened — avoids emitting a redundant switch event that
        # would wipe the visible messages for a session the user is already on.
        if _last_opened_url["url"] == target_url:
            return {
                "opened": False,
                "url": target_url,
                "note": "Already open in browser",
            }

        # Signal the frontend to switch to this session via the activate endpoint
        # (emits a set_active_session SSE event App.tsx consumes). Surface an
        # activate failure rather than swallowing it.
        activate = _api(backend_url, "post", f"/sessions/{_seg(session_id)}/activate")
        if isinstance(activate, dict) and activate.get("status") == "error":
            return {
                "opened": False,
                "url": target_url,
                "status": "error",
                "detail": activate.get("detail", "activate failed"),
            }

        open_url = target_url
        if base == backend_url:
            # A browser without the token cookie signs in through a single-use link.
            launch = _api(backend_url, "post", "/auth/launch-code")
            if launch.get("status") == "error" or "path" not in launch:
                return {
                    "opened": False,
                    "url": target_url,
                    "status": "error",
                    "detail": launch.get("detail", "could not mint a sign-in link"),
                }
            open_url = f"{base}{launch['path']}#{session_id}"

        try:
            webbrowser.open(open_url)
            _last_opened_url["url"] = target_url
            return {"opened": True, "url": target_url}
        except Exception as e:
            return {
                "opened": False,
                "url": target_url,
                "status": "error",
                "detail": f"Failed to open browser: {e}",
            }

    return mcp


def http_bind_token(host: str, allow_remote: bool) -> Tuple[str, str]:
    """Check an HTTP bind up front; the bearer token it requires, and its source.

    Every HTTP bind needs a token, since any local process can reach loopback.
    A loopback bind uses ``GAIA_AGENT_UI_MCP_TOKEN`` when set, else a token
    GAIA generates owner-only in its home folder. A non-loopback bind raises
    :class:`RemoteBindError` unless ``--allow-remote`` is given and that
    variable holds the token.
    """
    if is_loopback_host(host):
        return local_bearer_token(REMOTE_TOKEN_ENV, LOCAL_TOKEN_FILE)
    return (
        remote_token(host, allow_remote, os.environ.get(REMOTE_TOKEN_ENV)),
        f"${REMOTE_TOKEN_ENV}",
    )


def run_http(mcp: "MCPServer", host: str, port: int, token: str) -> None:
    """Serve over streamable HTTP, token-guarded, refusing any web page.

    This server can answer permission prompts, so the SDK's default -- which
    trusts any ``http://localhost:*`` origin and any local caller -- is too
    loose. A non-loopback bind additionally drops the Host pin, because LAN
    clients address the machine by its own name.
    """
    import uvicorn

    if not token:
        raise RemoteBindError(
            "Refusing to serve HTTP without a bearer token: any local process "
            "could drive the Agent UI. Get one from http_bind_token()."
        )
    # Not mcp.run(): its own uvicorn can't arm the listener guard.
    if is_loopback_host(host):
        uvicorn.run(guarded_loopback_app(mcp, host, token), host=host, port=port)
    else:
        uvicorn.run(remote_app(mcp, host, token), host=host, port=port)


def main():
    from gaia.logger import configure

    configure()
    parser = argparse.ArgumentParser(description="GAIA Agent UI MCP Server")
    parser.add_argument(
        "--port",
        type=int,
        default=MCP_DEFAULT_PORT,
        help=f"MCP server port (default: {MCP_DEFAULT_PORT})",
    )
    parser.add_argument(
        "--host",
        default=MCP_DEFAULT_HOST,
        help=f"MCP server host (default: {MCP_DEFAULT_HOST})",
    )
    parser.add_argument(
        "--backend",
        default=DEFAULT_BACKEND,
        help=f"GAIA Agent UI backend URL (default: {DEFAULT_BACKEND})",
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="Use stdio transport instead of HTTP (for Claude Code integration)",
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help=f"Allow a non-loopback --host; requires a token in {REMOTE_TOKEN_ENV}",
    )
    args = parser.parse_args()

    token = source = None
    if not args.stdio:
        try:
            token, source = http_bind_token(args.host, args.allow_remote)
        except RemoteBindError as e:
            print(f"Error: {e}", file=sys.stderr)
            raise SystemExit(2) from e

    mcp = create_agent_ui_mcp(backend_url=args.backend)

    if args.stdio:
        # stdout carries JSON-RPC framing in stdio mode; keep logs off it.
        route_console_logging_to_stderr()
        print("Starting GAIA Agent UI MCP Server (stdio mode)...", file=sys.stderr)
        mcp.run(transport="stdio")
    else:
        print("\n🚀 GAIA Agent UI MCP Server")
        print(f"   Backend: {args.backend}")
        print(f"   MCP: http://{args.host}:{args.port}/mcp")
        print_token_hint(source)
        try:
            tool_count = len(
                mcp._tool_manager._tools
            )  # pylint: disable=protected-access
            print(f"   Tools: {tool_count} registered\n")
        except AttributeError:
            logger.debug("MCPServer tool registry layout changed; skipping tool count")
        run_http(mcp, args.host, args.port, token)


if __name__ == "__main__":
    main()
