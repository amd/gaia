# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
SSE Output Handler - Bridges agent console events to Server-Sent Events.

Maps OutputHandler method calls (thinking, tool calls, steps, etc.)
to JSON events that the streaming endpoint sends to the frontend.
"""

import json
import logging
import math
import os
import queue
import re
import socket
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, Iterator, List, Optional, Tuple

from gaia.agents.base.call_risk import (
    NEEDS_PERSON_ARG,
    RERUN_QUESTION_ARG,
    call_risk,
)
from gaia.agents.base.console import (
    Denial,
    OutputHandler,
    timeout_denial_message,
    unattended_denial_message,
    user_denial_message,
)
from gaia.agents.base.live_output import COMMAND_OUTPUT_PHASE
from gaia.agents.base.tool_grants import PATH_ACCESS_PROMPT_TOOL, grant_scope
from gaia.agents.base.tool_outcome import FAILED_STATUSES
from gaia.agents.base.tool_outcome import tool_result_failed as _tool_result_failed
from gaia.agents.base.tools import (
    REASONING_LINE,
    get_tool_display_label,
    get_tool_metadata,
    reasoning_progress_message,
    tool_call_progress_message,
)
from gaia.agents.base.turn_metrics import turn_log_path
from gaia.agents.base.verification import EXECUTED_KEY, split_verification_scope
from gaia.agents.tools.app_help import (
    APP_HELP_CARD_KIND,
    APP_HELP_TOOL,
    app_card_in,
)
from gaia.agents.tools.connect_card import (
    CONNECT_CARD_KIND,
    chat_connect_card,
)
from gaia.agents.tools.plan_tools import PLAN_TOOL, check_stages
from gaia.llm.providers.lemonade import (
    NATIVE_TOOL_CALLS_PREFIX,
    TOOL_CALL_PROGRESS_INTERVAL_S,
    TOOL_CALL_PROGRESS_MIN_CHARS,
)
from gaia.llm.reasoning import THINK_CLOSE, THINK_OPEN, has_lone_close
from gaia.ui import scripted_user
from gaia.ui.error_wording import plain_error
from gaia.ui.event_narration import (
    DEBUG_CHANNEL,
    derive_narration,
    format_count,
    grant_phrase,
    is_private_memory_write,
    memory_result_narration,
    private_memory_detail,
    private_memory_summary,
    sanitize_memory_args,
    sanitize_memory_result,
    step_reason,
    tool_phrase,
    unasked_notice,
)
from gaia.ui.generated_media import is_remote_or_device_path
from gaia.ui.run_activity import AUTO_CHECK_PHASE, AUTO_CHECKED_PHASE
from gaia.ui.sidecar.native_tools import changes_label
from gaia.ui.turn_summary import TurnLedger, search_hits
from gaia.upload_names import display_file_name, upload_original_name
from gaia.utils.json_string import (
    JsonStringStreamDecoder,
    extract_json_string_field,
    json_string_field_start,
)

logger = logging.getLogger(__name__)

_SUMMARY_CHAR_CAP = 300
#: How much of an MCP tool's text output a tool row carries.
_MCP_OUTPUT_CHAR_CAP = 16_000
#: Most diff lines an edit's ``diff`` card carries; the rest is counted, not sent.
_DIFF_CARD_MAX_LINES = 400
#: Most characters it carries, so one huge line (a minified file) stays bounded.
_DIFF_CARD_MAX_CHARS = 64_000

#: Result keys naming a file the tool wrote; kept on the summary view a
#: relayed result is reduced to.
RESULT_PATH_KEYS = ("file_path", "image_path", "audio_path")

#: What a speech tool reports beside ``audio_path``: the recording's length,
#: and where the user's copy and the listening script went. The audio card
#: shows them as text.
RESULT_AUDIO_KEYS = ("duration_seconds", "saved_to", "script_path")

#: Generated media file types that a client may later open through an explicit
#: card action.  Keep this intentionally narrow: a successful tool result is
#: not enough to turn an arbitrary local file into a launchable UI payload.
MEDIA_OUTPUT_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".wav", ".mp3", ".ogg", ".flac"}
)

#: A tool result with one of these statuses did not do its job.
FAILED_TOOL_STATUSES = FAILED_STATUSES


def tool_result_failed(data: Any) -> bool:
    """Whether a tool result reports a failure, refusals included."""
    return _tool_result_failed(data, FAILED_TOOL_STATUSES)


#: Seconds the agent thread waits for a tool-confirm response before denying.
#: Matches the TUI's ``DeliverableConfirmationTimeout`` so a prompt waits as
#: long on every surface.
TOOL_CONFIRM_TIMEOUT_SECONDS = 10 * 60

#: Terminal text for the rare race where a relayed approval is answered but
#: the chat cannot retake the model before the sidecar sends its next event.
#: Keep this named so the relay can distinguish it from an ordinary Stop and
#: avoid replacing the terminal error with a misleading "Cancelled" status.
MODEL_RETAKE_FAILED_MESSAGE = (
    "This chat ended while your approved step was waiting for the model, "
    "so it didn't run. Send your message again to retry."
)

#: Sentinel for "the caller did not pass a timeout". Distinct from ``None``,
#: which is a caller explicitly asking to wait for the human indefinitely.
_USE_HANDLER_TIMEOUT = object()

# ``DEBUG_CHANNEL`` marks an event as harness bookkeeping rather than a
# description of the user's work (#2804). The emitter is the only layer that
# knows which it is, so it tags at the source; downstream
# (:mod:`gaia.ui.sse_translation`) decides whether to forward it.

#: Phase of the status that takes back a draft answer an answer check replaces.
ANSWER_CHECK_PHASE = "answer_check"

#: ``start_progress`` labels the agent loop uses to say "I am alive" rather than
#: "here is what I am doing". Compared lower-cased and stripped of trailing
#: punctuation. Anything else — a goal, a real narration — passes through.
_HARNESS_PROGRESS_LABELS = frozenset(
    {"thinking", "working", "processing", "generating", "generating response"}
)

# ── Shared LLM output cleaning patterns ─────────────────────────────────
# These regexes are the canonical definitions for filtering LLM noise.
# Other consumers (MCP server, frontend safety nets) should import from here
# rather than duplicating the patterns.

# Regex to detect raw tool-call JSON that LLMs sometimes emit as text content.
# Matches patterns like:
#   {"tool": "search_file", "tool_args": {...}}
#   {"thought": "...", "goal": "...", "tool": "search_file", "tool_args": {...}}
# The leading .* allows optional fields (thought, goal, plan) before "tool".
_TOOL_CALL_JSON_RE = re.compile(
    r'^\s*\{.*["\s]*tool["\s]*:\s*"[^"]+"\s*,\s*["\s]*tool_args["\s]*:\s*\{.*\}\s*\}\s*$',
    re.DOTALL,
)

# Regex for use with re.sub() to strip tool-call JSON from mixed content.
# Unlike _TOOL_CALL_JSON_RE (which matches whole strings), this variant
# matches tool-call JSON embedded anywhere within larger text and uses
# [^}]* for inner args to avoid over-matching past the closing braces.
# Also handles unquoted tool names (malformed JSON from some LLM quantizations).
_TOOL_CALL_JSON_SUB_RE = re.compile(
    r'\s*\{\s*"?tool"?\s*:\s*"[^"]+"\s*,\s*"?tool_args"?\s*:\s*\{'
    r"[^{}]*(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}[^{}]*)*"
    r"\}\s*\}",
    re.DOTALL,
)

# Regex to remove {"thought": "..."} JSON blocks from LLM output.
_THOUGHT_JSON_SUB_RE = re.compile(r'\s*\{\s*"thought"\s*:\s*"[^"]*"[^}]*\}\s*')

# Regex to detect {"answer": "..."} JSON blocks from LLM output.
# These duplicate the already-streamed text content and should be stripped.
_ANSWER_JSON_RE = re.compile(r'\s*\{\s*"answer"\s*:\s*"', re.DOTALL)

# Regex for use with re.sub() to strip {"answer": "..."} JSON blobs embedded
# in content.  Used in print_final_answer to remove trailing JSON wrappers
# that some models append after their plain-text response.
# Handles escaped quotes (\") inside the answer string value.
_ANSWER_JSON_SUB_RE = re.compile(
    r'\s*\{\s*"answer"\s*:\s*"(?:[^"\\]|\\.)*"\s*\}', re.DOTALL
)

# Regex to remove <think>...</think> tags that some models output.
_THINK_TAG_SUB_RE = re.compile(r"<think>[\s\S]*?</think>")

# Regex to strip RAG/tool result JSON blobs that Qwen3 sometimes leaks into
# its text output. Pattern: {"status": "success", ..., "chunks": [...], ...}
# or {"chunks": [...], "scores": [...]} — these are tool results, not LLM prose.
# We strip them to avoid corrupting the DB-stored assistant message with raw
# JSON that downstream turns will misread as factual content.
# Note: chunks array contains nested objects like [{"text":"...", "score":...}]
# so we use [\s\S]*? with a lookahead to stop at the outer closing brace.
_RAG_RESULT_JSON_SUB_RE = re.compile(
    r'[}\s`]*\{[^{}]*"chunks"\s*:\s*\[[\s\S]*?\][^{}]*\}[}\s`]*',
    re.DOTALL,
)

# Regex to remove trailing unclosed code fences (``` at end of response).
_TRAILING_CODE_FENCE_RE = re.compile(r"\n?```\s*$")


def _strip_balanced_json_blobs(text: str, needle: "re.Pattern") -> str:
    """Remove every top-level ``{...}`` JSON object whose body matches *needle*.

    Brace- and string-aware: it walks the text tracking quote/escape state so a
    ``{`` or ``}`` inside a JSON string never miscounts depth, and it only
    removes *complete* balanced objects. This is why it is safe to run against
    arbitrary LLM prose — an unbalanced or non-matching object is left intact.
    """
    if not text:
        return text
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != "{":
            out.append(text[i])
            i += 1
            continue
        depth, j, in_str, esc = 0, i, False, False
        while j < n:
            c = text[j]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    j += 1
                    break
            j += 1
        blob = text[i:j]
        if depth == 0 and needle.search(blob):
            i = j  # drop a complete, matching object
            continue
        out.append(blob)
        i = j
    return "".join(out)


# The agent's response protocol: {"thought", "goal", "plan", "tool",
# "tool_args", "answer"}. A streamed reply in this shape is the model talking to
# the harness, not to the user, and must never reach the transcript raw.
# The provider's native tool-call envelope ({"__tool_calls__": [...],
# "finish_reason": ..., "content": ...}) is the same kind of control frame:
# it carries the call, not the answer, so it is filtered the same way.
_ENVELOPE_KEYS = frozenset(
    {"thought", "goal", "plan", "tool", "tool_args", "answer", "__tool_calls__"}
)
# Keys only the protocol uses: one of them makes an object an envelope even
# when the model adds a key of its own.
_ENVELOPE_MARKER_KEYS = frozenset({"thought", "tool_args", "answer", "__tool_calls__"})
_ENVELOPE_LEAD_RE = re.compile(r'\{\s*"(\w+)"\s*:')
_AFTER_NEWLINE = re.compile(r"\n[^\S\n]*(?=\{)")
_TOOL_FENCE_END = re.compile(r"`{3,}[ \t]*(?:\r?\n)?")
# Agent.embedded_tool_candidates pairs literal triples, regardless of indentation.
_BACKTICKS = re.compile(r"```")
_OBJECT_START = re.compile(r'\{\s*"')
_TOOL_KEY = re.compile(r'"tool"\s*:')
_AFTER_PROLOGUE = re.compile(r"(?:</think>|\n)[ \t]*(?=\{)")
_ENVELOPE_LEAD_PARTIAL_RE = re.compile(r'\{\s*(?:"\w*(?:"\s*)?)?')
_FENCE_OPEN_RE = re.compile(r"```[ \t]*(?:json|JSON)?[ \t]*\r?\n")
_FENCE_OPEN_PARTIAL_RE = re.compile(
    r"`{1,3}[ \t]*(?:j(?:s(?:o(?:n)?)?)?|J(?:S(?:O(?:N)?)?)?)?[ \t]*\r?"
)
_FENCE_CLOSE_RE = re.compile(r"\s*```")
_FENCE_CLOSE_PARTIAL_RE = re.compile(r"\s*`{0,2}")

_ENV_NONE = "none"  # the buffer does not open with an envelope
_ENV_PENDING = "pending"  # too short to tell yet
_ENV_OPEN = "open"  # an envelope has started and not closed
_ENV_COMPLETE = "complete"


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _json_object_end(
    text: str, start: int, resume: Optional[tuple] = None, *, depth: int = 0
) -> tuple:
    """Index just past the ``{...}`` opening at *start*, or None if unclosed.

    Start at depth one to scan just the fields after a streamed answer.
    String-aware, so a brace or an escaped quote inside a value never ends it.
    Also returns the scan state, so a caller whose text only grew can pass it
    back as *resume* instead of rescanning a long envelope on every token. The
    state's last item is where a top-level ``"answer"`` string value begins
    (just past its opening quote), unless a ``tool`` key came before it.
    """
    if resume:
        pos, depth, in_str, esc, expect_key, key_start, last_key, tool_seen, ans = (
            resume
        )
    else:
        pos, in_str, esc = start, False, False
        expect_key, key_start, last_key, tool_seen, ans = False, 0, "", False, None
    for j in range(pos, len(text)):
        c = text[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
                if depth == 1 and expect_key:
                    last_key = text[key_start:j]
                    expect_key = False
                    tool_seen = tool_seen or last_key in ("tool", "tool_args")
        elif c == '"':
            in_str = True
            if depth == 1:
                if expect_key:
                    key_start = j + 1
                elif last_key == "answer" and not tool_seen and ans is None:
                    ans = j + 1
        elif c == "{":
            depth += 1
            expect_key = depth == 1
        elif c == "," and depth == 1:
            expect_key = True
        elif c == "}":
            depth -= 1
            if depth == 0:
                state = (j + 1, depth, in_str, esc, expect_key, key_start)
                return j + 1, state + (last_key, tool_seen, ans)
    state = (len(text), depth, in_str, esc, expect_key, key_start)
    return None, state + (last_key, tool_seen, ans)


def _leading_envelope(
    text: str, end_of_stream: bool, resume: Optional[tuple] = None
) -> "tuple[str, int, int, int, Optional[tuple]]":
    """Classify the head of a stream buffer against the response envelope.

    Returns ``(state, obj_start, obj_end, consumed, scan)``; the offsets are set
    only for ``_ENV_COMPLETE`` and *scan* only for ``_ENV_OPEN`` (pass it back
    as *resume* once more text is appended). An optional ```` ```json ````
    fence around the object is part of what is consumed.
    """
    none = (_ENV_NONE, 0, 0, 0, None)
    pending = (_ENV_PENDING, 0, 0, 0, None)
    i = _skip_ws(text, 0)
    fenced = False
    if text.startswith("`", i):
        fence = _FENCE_OPEN_RE.match(text, i)
        if fence is None:
            if _FENCE_OPEN_PARTIAL_RE.fullmatch(text, i):
                return pending
            return none
        fenced = True
        i = _skip_ws(text, fence.end())
    if i >= len(text):
        return pending
    if text[i] != "{":
        return none
    lead = _ENVELOPE_LEAD_RE.match(text, i)
    if lead is None:
        if _ENVELOPE_LEAD_PARTIAL_RE.fullmatch(text, i):
            return pending
        return none
    if lead.group(1) not in _ENVELOPE_KEYS:
        return none
    if resume is not None and resume[0] != i:
        resume = None
    end, scan = _json_object_end(text, i, resume[1] if resume else None)
    if end is None:
        return (_ENV_OPEN, 0, 0, 0, (i, scan))
    consumed = _after_envelope(text, end, fenced, end_of_stream)
    if consumed is None:
        return pending
    return (_ENV_COMPLETE, i, end, consumed, None)


def _after_envelope(
    text: str, end: int, fenced: bool, end_of_stream: bool
) -> Optional[int]:
    """Skip a closing fence, waiting if only part of it arrived."""
    if fenced:
        close = _FENCE_CLOSE_RE.match(text, end)
        if close is not None:
            return close.end()
        if not end_of_stream and _FENCE_CLOSE_PARTIAL_RE.fullmatch(text, end):
            return None
    return end


def _parse_envelope(obj_text: str) -> Optional[Dict[str, Any]]:
    """The envelope as a dict, or None when *obj_text* is ordinary JSON/text."""
    try:
        # strict=False: models put literal newlines inside string values.
        parsed = json.loads(obj_text, strict=False)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or not parsed:
        return None
    keys = set(parsed)
    if keys <= _ENVELOPE_KEYS or keys & _ENVELOPE_MARKER_KEYS:
        return parsed
    return None


# Native tool-call markup some models write as text instead of a call (DeepSeek
# DSML and its older special tokens, Claude/Qwen-style XML, harmony channels).
# Each opener maps to the closer that ends the call; everything between is the
# call and never reaches the transcript.
_BAR = r"[|｜]"
_SEP = r"[▁_]"
_MARKUP_FAMILIES: tuple = (
    (
        re.compile(
            rf"<\s*{_BAR}\s*DSML\s*{_BAR}\s*(calls|function_calls|tool_calls)\s*>"
        ),
        lambda m: re.compile(
            rf"<\s*/\s*{_BAR}\s*DSML\s*{_BAR}\s*{re.escape(m.group(1))}\s*>"
        ),
    ),
    (
        re.compile(rf"<\s*{_BAR}\s*DSML\s*{_BAR}\s*invoke\s+name\s*="),
        lambda m: re.compile(rf"<\s*/\s*{_BAR}\s*DSML\s*{_BAR}\s*invoke\s*>"),
    ),
    (
        re.compile(rf"<{_BAR}tool{_SEP}calls{_SEP}begin{_BAR}>"),
        lambda m: re.compile(rf"<{_BAR}tool{_SEP}calls{_SEP}end{_BAR}>"),
    ),
    (
        re.compile(rf"<{_BAR}tool{_SEP}call{_SEP}begin{_BAR}>"),
        lambda m: re.compile(rf"<{_BAR}tool{_SEP}call{_SEP}end{_BAR}>"),
    ),
    # Plain-XML openers are ordinary words in prose ("wrap it in <tool_call>"),
    # so they count only at the start of a line; the token forms above do not.
    (re.compile(r"<tool_call>"), lambda m: re.compile(r"</tool_call>")),
    (re.compile(r"<function_calls>"), lambda m: re.compile(r"</function_calls>")),
    (re.compile(r"<invoke\s+name\s*="), lambda m: re.compile(r"</invoke>")),
    (
        re.compile(r"(?:<\|start\|>assistant)?<\|channel\|>\s*commentary\s+to="),
        lambda m: re.compile(r"<\|call\|>"),
    ),
)
_MARKUP_OPEN_RE = re.compile("|".join(f"(?:{o.pattern})" for o, _ in _MARKUP_FAMILIES))
_LINE_START_OPENERS = frozenset(o.pattern for o, _ in _MARKUP_FAMILIES[4:7])
# Match the same indented backticks whether spaces and tabs arrive with
# the marker or in a preceding chunk. Tildes keep Markdown's indent rule.
_FENCE_MARK_RE = re.compile(r"[ \t]*(`{3,})| {0,3}(~{3,})")
# One tag of a call written as Qwen-style XML. An opener cut off before its ">"
# runs to the end; <function_calls> and <parameters> are other words.
_CALL_TAG_RE = re.compile(
    r"(</(?:tool_call|function|parameter)>)"
    r"|<tool_call>|<(?:function|parameter)(?=[\s=>]|\Z)[^>]*(?:>|\Z)"
)


def strip_tool_call_markup(text: str) -> str:
    """*text* without tool-call markup (``<tool_call>``, ``<function…>``,
    ``<parameter…>``, their closing tags and what they hold), prose kept.

    Text without such markup comes back unchanged. Mirrors gaiacpp's
    ``stripToolCallMarkup``.
    """
    kept: List[str] = []
    depth = 0
    start = 0
    found = False
    for tag in _CALL_TAG_RE.finditer(text):
        found = True
        if depth == 0:
            kept.append(text[start : tag.start()])
        depth = max(0, depth - 1) if tag.group(1) else depth + 1
        start = tag.end()
    if not found:
        return text
    if depth == 0:
        kept.append(text[start:])
    return "".join(kept).strip(" \t\r\n")


class _FencedReply:
    """Keep a possible call for the parser while ordinary script lines stream."""

    def __init__(self, text: str, closed: bool, shown: int = 0):
        self.parts = [text]
        self.tail = None if closed else text[max(3, len(text) - 2) :]
        self.shown = shown
        self._line: List[str] = []
        self._pending: List[str] = []
        self._brace = False
        self._depth = 0
        self._hold = False

    @staticmethod
    def may_call(block: str) -> bool:
        """Check a closed block once before releasing it as an example."""
        if "{" not in block:
            return False
        # The apparent close can be backticks inside a quoted argument,
        # even before the tool name. JSON strings cannot span raw newlines.
        last = block[block.rfind("\n") + 1 :]
        if re.sub(r"\\.", "", last).count('"') % 2:
            return True
        if '"tool"' not in block:
            return False
        from gaia.agents.base.agent import Agent

        calls = Agent.embedded_tool_candidates(block)
        return bool(calls.fenced or calls.cut_off)

    def _scan_objects(self, line: str) -> bool:
        """Return whether an object is still open after this complete line."""
        # A lone brace can also start a function. Only a quoted key on
        # the next nonblank line makes it a possible JSON object.
        if not self._depth and self._brace and line.startswith('"'):
            self._depth = 1
        self._brace = line.endswith("{")
        pos = 0
        while True:
            if not self._depth:
                lead = _OBJECT_START.search(line, pos)
                if not lead:
                    return self._brace
                pos = lead.start()
            # A JSON string cannot span raw newlines. Only the depth
            # carries over. Check for more objects after each closing brace.
            end, scan = _json_object_end(line, pos, depth=self._depth)
            self._depth = scan[1]
            if end is None:
                return True
            pos = end

    def progress(self, text: str) -> str:
        """Scan each complete line once, including lines split between tokens."""
        if self._hold:
            return ""
        ready = []
        *lines, last = text.split("\n")
        for piece in lines:
            self._line.append(piece)
            line = "".join(self._line)
            self._line.clear()
            self._pending.append(line + "\n")
            body = line.strip()
            if not body or self._scan_objects(body):
                continue
            if body.endswith(("=", "(", "[", ":", ",", "\\")):
                continue
            # Do not show the opening fence, comments or a wrapper alone.
            if not self.shown and body.startswith(("```", "#", "//", "/*", "*")):
                continue
            pending = "".join(self._pending)
            self._pending.clear()
            if "{" in pending and _TOOL_KEY.search(pending):
                self._hold = True
                return "".join(ready)
            self.shown += len(pending)
            ready.append(pending)
        if last:
            self._line.append(last)
        return "".join(ready)


def _fence_after(
    text: str, fence: Optional[str], line_start: bool
) -> "tuple[Optional[str], bool]":
    """Markdown fence state and line-start state after *text*.

    *fence* is the open fence's marker (e.g. "```"), or None outside one. Only a
    marker at the start of a line opens or closes a fence, as in Markdown.
    """
    for k, line in enumerate(text.split("\n")):
        if k:
            line_start = True
        if line_start:
            mark = _FENCE_MARK_RE.match(line)
            if mark is not None:
                run = mark[1] or mark[2]
                if fence is None:
                    fence = run
                elif run[0] == fence[0] and len(run) >= len(fence):
                    fence = None
            line_start = not line.strip(" \t")
    return fence, line_start


def _strip_json_artifact(pattern: "re.Pattern", text: str) -> str:
    """Keep JSON examples in Markdown when cleaning a final or saved reply."""
    # A response wrapped in a leading JSON fence can itself be protocol.
    if ("```" not in text and "~~~" not in text) or _FENCE_OPEN_RE.match(
        text, _skip_ws(text, 0)
    ):
        return pattern.sub("", text)

    fence, line_start, pos = None, True, 0

    def replace(match: "re.Match") -> str:
        nonlocal fence, line_start, pos
        # Some patterns also match whitespace and backticks before the object.
        brace = text.index("{", match.start(), match.end())
        fence, line_start = _fence_after(text[pos:brace], fence, line_start)
        pos = brace
        return match[0] if fence is not None else ""

    return pattern.sub(replace, text)


# Leftover tags of a call whose opener streamed before this filter saw it.
_MARKUP_STRAY_RE = re.compile(
    rf"<\s*/?\s*{_BAR}\s*DSML\s*{_BAR}[^>\n]{{0,80}}>"
    rf"|<{_BAR}tool{_SEP}(?:calls?{_SEP}(?:begin|end)|sep){_BAR}>"
)
_MARKUP_TOOL_NAME_RE = re.compile(r'name\s*=\s*"([\w.-]+)"')
# The tool an opener that ends in ``name=`` names.
_MARKUP_INVOKED_NAME_RE = re.compile(r'\s*"([\w.-]+)"')
_ENVELOPE_TOOL_NAME_RE = re.compile(r'"tool"\s*:\s*"([\w.-]+)"')
# The tool a native envelope names, nested under ``__tool_calls__``.
_NATIVE_ENVELOPE_TOOL_NAME_RE = re.compile(
    r'"function"\s*:\s*\{\s*"name"\s*:\s*"([\w.-]+)"'
)
# Opener of a native tool-call envelope, wherever it sits in the buffer.
_NATIVE_ENVELOPE_OPEN_RE = re.compile(r'\{\s*"__tool_calls__"\s*:')
# The opener, for recognising one split across chunks. Shared with the
# provider's sentinel so the two cannot drift if it ever changes.
_NATIVE_OPENER = NATIVE_TOOL_CALLS_PREFIX


def _partial_native_opener_start(text: str) -> Optional[int]:
    """Start of a trailing partial native-envelope opener, if any.

    A chunk can end mid-opener (``Then {"__to``): the ``{`` is already out
    of the buffer by the time the rest arrives, so hold the partial opener
    back instead of showing it as prose. The next chunk decides whether it
    is an envelope or ordinary text. Only the last ``{`` can start one, and
    only a strict prefix of the opener counts; a full opener is handled by
    the regex above, and anything else is prose.
    """
    i = text.rfind("{")
    if i < 0:
        return None
    if len(text) - i > len(_NATIVE_OPENER) + 8:
        # A partial opener is short; a longer tail is ordinary text.
        return None
    tail = re.sub(r"\s+", "", text[i:])
    if len(tail) >= len(_NATIVE_OPENER):
        return None
    if _NATIVE_OPENER.startswith(tail):
        return i
    return None


# Longest opener/closer, so a tag split across two tokens is still recognised.
_MARKUP_TAIL = 64


def _strip_native_envelope(text: str) -> str:
    """A native tool-call envelope reduced to the text beside the call.

    The provider's ``{"__tool_calls__": [...], "finish_reason": ...,
    "content": ...}`` envelope is a control frame, never the answer. Its
    ``content`` is the model's own words alongside the call, so that text is
    kept; anything else (no content, or not an envelope at all) passes through
    unchanged. Prose that merely quotes the envelope's first characters is not
    an envelope and is left alone.

    The envelope is dropped wherever it sits, not only when it is the whole
    text: prose before it is kept, the same split the streaming path makes,
    so the final answer and the saved reply agree with what streamed. The
    opener must sit outside a fence, and the object after it must be a
    balanced envelope that parses with a ``__tool_calls__`` list; anything
    else (a quoted prefix, a truncated opener, JSON in a code block) is
    ordinary text and is left alone.
    """
    if not text:
        return text
    result = text.strip()
    while True:
        native = _NATIVE_ENVELOPE_OPEN_RE.search(result)
        if native is None:
            break
        i = native.start()
        if _fence_after(result[:i], None, True)[0] is not None:
            break
        state, start, end, consumed, _scan = _leading_envelope(result[i:], True)
        if state != _ENV_COMPLETE:
            break
        parsed = _parse_envelope(result[i + start : i + end])
        if parsed is None:
            break
        calls = parsed.get("__tool_calls__")
        if not isinstance(calls, list):
            break
        content = parsed.get("content")
        kept = content if isinstance(content, str) else ""
        result = result[:i] + kept + result[i + consumed :]
    if result == text.strip():
        return text
    return result


def _partial_markup_start(text: str) -> Optional[int]:
    """Where a tag that may still grow into a tool-call opener starts, if any.

    Generous on purpose: holding plain text with a "<" costs at most
    ``_MARKUP_TAIL`` characters of latency, and leaking an opener costs the call.
    """
    window = max(0, len(text) - _MARKUP_TAIL)
    for lt in range(window, len(text)):
        if text[lt] != "<":
            continue
        tail = text[lt:]
        if "\n" in tail:
            continue
        # Harmony and DeepSeek special tokens carry a '>' before the deciding part.
        if ">" not in tail or tail.startswith(("<|", "<｜")):
            return lt
    return None


# Keys that make a reply the agent's protocol: a reply led by one of them that
# will not parse is a malformed envelope, not prose. "answer" is left out so a
# broken answer still reaches the old answer-extraction path.
_PROTOCOL_LEAD_KEYS = frozenset({"thought", "goal", "plan", "tool", "tool_args"})


def _is_malformed_envelope(obj_text: str, lead: "Optional[re.Match]") -> bool:
    if lead is None or lead.group(1) not in _PROTOCOL_LEAD_KEYS:
        return False
    try:
        json.loads(obj_text, strict=False)
    except ValueError:
        return True
    return False  # valid JSON that is not an envelope is the user's content


def _peel_response_socket(resp: Any) -> Optional[socket.socket]:
    """Dig the live TCP socket out of a ``requests`` streamed response.

    Needed by the email-relay cancel path (#2109): only ``socket.shutdown()``
    can wake a reader thread parked in a blocking ``recv`` — ``resp.close()``
    waits on the buffered reader's lock, which that parked read holds.

    Tries the known attribute chains across urllib3 v1/v2; returns ``None``
    for anything that isn't a real socket-backed response (mocks, already
    -released connections), letting the caller fall back to ``close()``.
    """
    raw = getattr(resp, "raw", None)
    if raw is None:
        return None
    for conn_attr in ("connection", "_connection"):
        sock = getattr(getattr(raw, conn_attr, None), "sock", None)
        if isinstance(sock, socket.socket):
            return sock
    # http.client.HTTPResponse -> BufferedReader -> SocketIO -> socket
    rawio = getattr(getattr(getattr(raw, "_fp", None), "fp", None), "raw", None)
    sock = getattr(rawio, "_sock", None)
    return sock if isinstance(sock, socket.socket) else None


# An envelope whose first key is "answer".
_ANSWER_FIRST_RE = re.compile(r'\s*\{\s*"answer"\s*:')


#: Longest string argument a plan item carries; a plan is re-sent every step.
_PLAN_ARG_MAX = 300


def _plan_item(step: Any) -> Dict[str, Any]:
    """One plan step as ``{tool, description, args}`` for a client to narrate."""
    if not isinstance(step, dict):
        return {"description": str(step)}
    item: Dict[str, Any] = {}
    if step.get("tool"):
        item["tool"] = str(step["tool"])
    if step.get("description"):
        item["description"] = str(step["description"])
    args = step.get("tool_args")
    if isinstance(args, dict) and args:
        item["args"] = {
            k: (v[:_PLAN_ARG_MAX] if isinstance(v, str) else v) for k, v in args.items()
        }
    return item


class SSEOutputHandler(OutputHandler):
    """
    OutputHandler that queues agent events as JSON for SSE streaming.

    Each console method call becomes a typed event pushed to a queue.
    The streaming endpoint reads from this queue and yields SSE events.
    """

    blocking_confirmation = True
    asks_past_preapproval = True

    #: Keep a finite deadline so an unanswered prompt cannot stall a turn
    #: indefinitely. The sidecar relay also uses this value to tell the UI
    #: when a pending confirmation expires.
    #:
    #: Class-level so a handler built with ``__new__`` — which callers that only
    #: need the confirmation gate do, to skip the queue setup — still has a
    #: usable value.
    confirm_timeout_seconds: Optional[float] = TOOL_CONFIRM_TIMEOUT_SECONDS

    #: The tool the live prompt is for, so an "always" answer grants the right
    #: one without the responder having to name it.
    _confirm_tool: Optional[str] = None

    #: The arguments of the live prompt, so an "always" answer grants the scope
    #: the user was actually shown rather than the whole tool.
    _confirm_args: Optional[Dict[str, Any]] = None
    #: The live prompt is a re-run of a declined call: no "always" answer.
    _confirm_once_only: bool = False

    #: Set when the client denied the live prompt because nobody answered.
    _confirm_timed_out: bool = False

    #: The arguments the model sent for the call about to be confirmed, when
    #: the prompt shows more than that (see :meth:`note_call_args`).
    _noted_call: Optional["tuple[str, Dict[str, Any]]"] = None

    #: Auto mode is on for this chat (:mod:`gaia.ui.permissions`): GAIA decides
    #: which gated calls need the person. Read per call, so switching applies
    #: to the next one.
    auto_mode: bool = False

    #: Decides this turn's gated calls while Auto is on
    #: (:class:`gaia.ui.auto_mode.AutoReviewer`); set when the turn starts.
    auto_reviewer: Any = None

    #: The sidecar prompt a relayed run is parked on (see __init__).
    _relay_confirm_id: Optional[str] = None

    #: What "always" would grant on that prompt; ``None`` when not offered.
    _relay_always_scope: Optional[str] = None

    #: The wider "changes to files in <folder>" that prompt also offers.
    _relay_changes_scope: Optional[str] = None

    #: Whether that prompt carries a risk note, which no saved grant answers.
    _relay_warned: bool = False

    #: The paths that prompt asks to open, when it is a path-access prompt.
    _relay_path_access: Tuple[str, ...] = ()

    #: The sidecar's tool name on that prompt, and the wording of its "always".
    _relay_tool: Optional[str] = None
    _relay_always_label: Optional[str] = None

    #: The scope a saved grant is matched on where the wording can't name the call.
    _relay_always_key: Optional[str] = None

    #: The added skill whose command that prompt is about, as the sidecar sent it.
    _relay_skill: Optional[Dict[str, Any]] = None

    #: Answers that prompt "timeout" when the confirm window runs out.
    _relay_confirm_timer: Optional[threading.Timer] = None

    #: The sidecar question a relayed run is parked on, until it is answered.
    _relay_question_id: Optional[str] = None

    #: Outcome of the last ``tool_result``, echoed by the ``tool_end`` after it.
    _last_tool_success: bool = True

    #: The sidecar session a relayed run keeps in step with the chat's
    #: permission mode; ``None`` when no relayed run is doing so.
    active_relay_mode_session: Optional[str] = None

    #: The sidecar session a relayed run keeps in step with the chat's
    #: Workspace mode and folders; ``None`` when no relayed run is doing so.
    active_relay_workspace_session: Optional[str] = None

    #: Set by a transport that knows no person can answer a confirmation on
    #: this run (an unattended sidecar query), so nothing offers to ask one.
    nobody_answers: bool = False

    #: The sidecar session a relayed run keeps in step with the chat's Internet
    #: switch; ``None`` when no relayed run is doing so.
    active_relay_internet_session: Optional[str] = None

    #: The sidecar session a mid-turn change to the chat's skill levels is sent to.
    active_relay_skill_session: Optional[str] = None

    #: A relayed run is going whose agent is too old to be told the Internet
    #: switch, so turning it off has to end the run instead.
    relay_ignores_internet: bool = False

    def __init__(self, background_mode: bool = False):
        self.event_queue: queue.Queue = queue.Queue()
        self.cancelled = threading.Event()
        self._start_time: Optional[float] = None
        self._step_count = 0
        self._tool_count = 0
        self._last_tool_name: Optional[str] = None
        self._ran_tool_name: Optional[str] = None
        self._last_tool_label = ""
        self._stream_buffer = ""  # Buffer to detect and filter tool-call JSON
        self._in_thinking = False  # True while inside a <think>...</think> block
        # Part of the open <think> block already went out.
        self._thinking_streamed = False
        # This reply has shown a think tag, so a later </think> is not lone.
        self._reply_saw_think = False
        self._json_filtered = False  # True after a JSON block was suppressed; used to eat trailing } artifacts
        # Where the brace scan of a still-open envelope stopped, and the head of
        # the buffer it scanned: a long tool call is scanned once, not per token.
        self._envelope_scan: Optional[tuple] = None
        self._envelope_head = ""
        # Head of a reply held whole because its envelope will not parse.
        self._broken_envelope_head = ""
        # Native tool-call markup in flight: the closer that ends it, the tail
        # held back in case a tag is split across tokens, and what it calls.
        self._markup_close: Optional["re.Pattern"] = None
        self._markup_pending = ""
        self._markup_tool: Optional[str] = None
        self._markup_chars = 0
        self._call_progress_next = 0.0
        # JSON after narration could be a tool call or part of an example.
        self._fenced_json: Optional[_FencedReply] = None
        self._unfenced_tool_seen = False
        # Code-fence and line-start state of the text shown so far this reply.
        self._shown_fence: Optional[str] = None
        self._shown_line_start = True
        # Line-start state of the raw stream, thinking included.
        self._raw_line_start = True
        # Text streamed since the last tool call; becomes commentary if a call follows.
        self._text_since_tool = ""
        # Set while streaming the value of a {"answer": "..."} reply.
        self._answer_stream: Optional[JsonStringStreamDecoder] = None
        self._answer_fenced = False
        self._answer_tail_scan: Optional[tuple] = None
        # The first line after a complete answer may contain a duplicate.
        self._answer_line: Optional[str] = None
        # The answer field and the visible text from this model call, for
        # matching the parsed answer before final checks replace the stream.
        self.streamed_json_answer: Optional[Tuple[str, str]] = None
        self._reply_chunks: List[str] = []
        self._answer_start: Optional[int] = None
        self._answer_end: Optional[int] = None
        self._answer_gap = ""
        # Tool confirmation state (blocking until frontend responds)
        self._confirm_lock = threading.Lock()
        self._confirm_event: Optional[threading.Event] = None
        self._confirm_result: bool = False
        self._confirm_timed_out: bool = False
        self._confirm_id: Optional[str] = None
        self._confirm_tool = None
        self._confirm_args = None
        self._confirm_once_only = False
        self._tool_start_time: Optional[float] = None
        self._last_tool_sensitive: bool = False
        # The turn's place on the model (``turn_queue.TurnSlot``); given up
        # while a prompt or question waits on the user. None outside a chat run.
        self.turn_slot = None
        # Re-checks the model once the turn has its place back: another chat
        # may have unloaded or reloaded it meanwhile. Raises when it can't.
        self.on_model_regained = None
        # Autonomous loop support
        # background_mode=True: nobody can confirm. In process a gated tool is
        # denied; on the sidecar relay the run ends at that step.
        self.background_mode: bool = background_mode
        # False on a transport with no route back for an answer (the stdio
        # agent): a question there would hang the turn, so none is asked.
        self.answers_questions: bool = True
        # Directive written by set_loop_state tool; read by AgentLoop after the run.
        self.loop_state_directive: Optional[Dict[str, Any]] = None
        # User input request queue (ordered, multi-slot keyed by request_id).
        self._user_input_queue: deque = deque()
        self._user_input_events: Dict[str, threading.Event] = {}
        self._user_input_results: Dict[str, str] = {}
        # Guards the three maps above. resolve_user_input() runs on a request
        # thread while the agent thread is timing out on the same request_id;
        # unsynchronized, that window lets a caller be told "accepted" for an
        # answer the run has already stopped waiting for.
        self._user_input_lock = threading.Lock()
        # Live response for an in-flight email /query relay (#2109), so the
        # cancel path can force a blocked read to error out by closing it from
        # another thread. None outside an active email-relay turn.
        self.active_relay_response: Optional[Any] = None
        # Proxy + run_id for that same in-flight email /query relay (#2595), so
        # a needs_input answer posted to /api/chat/user-input can be delivered
        # to the run that's actually waiting on it. None outside an active
        # email-relay turn, in lockstep with active_relay_response.
        self.active_relay_proxy: Optional[Any] = None
        self.active_relay_run_id: Optional[str] = None
        # True only while an in-process agent is executing its query. A handler
        # is registered before it contacts the daemon, so counting every
        # handler would make the request that asks for a restart block itself.
        self.in_process_turn_active = False
        # True from registration until the stream is cleaned up, covering the
        # pre-query phases (agent construction, model load) where a turn can
        # park before the query starts. The turn performing a daemon check
        # excludes itself; every other starting turn counts (#6002).
        self.turn_starting = False
        # Only this id may be answered, so a late click cannot approve a newer one.
        self._relay_confirm_id = None
        self._relay_always_scope = None
        self._relay_path_access = ()
        self._relay_tool = None
        self._relay_always_label = None
        self._relay_changes_scope = None
        self._relay_warned = False
        self._relay_always_key = None
        self._relay_skill = None
        # A relayed needs_input question the sidecar run is parked on.
        self._relay_question_id: Optional[str] = None
        # What the sidecar measured fills its context, from its ``final`` event.
        self.relay_context: Optional[Dict[str, Any]] = None
        # Turns this relay left out to fit; the sidecar never sees them.
        self.relay_hidden_turns = 0
        self.relay_context_error: Optional[str] = None
        self.relay_performance: Optional[Dict[str, Any]] = None
        # The route a relayed hybrid turn took, from the sidecar's ``final``.
        self.relayed_route: Optional[Dict[str, Any]] = None
        # Sealed turn record for the turn in flight, stashed by
        # print_turn_metrics and consumed by the next print_final_answer.
        self._turn_metrics: Optional[Dict[str, Any]] = None
        # The turn's answer and record for later turns, sealed when the answer
        # prints so a daemon's final event need not wait on the run thread's tail.
        self.staged_answer: Optional[str] = None
        self.staged_model_messages: Optional[List[Dict[str, Any]]] = None
        # Set by mark_turn_failed; the next answer event carries ``failed``.
        self._turn_failed = False
        self._turn_failure: Optional[str] = None
        # The answer this turn already put on the wire. A transport that ends
        # the turn on it cancels the run, so the run reads it back from here.
        self.delivered_answer: str = ""
        # What this turn's tools used, wrote and contacted, for the side rail.
        self.turn_ledger = TurnLedger()
        # The relay finishes before library registration. Keep only this turn's callback.
        self.report_unlisted_documents: Optional[Callable[[List[str]], None]] = None
        # The diff print_diff drew for the call in flight; its result carries it.
        self._pending_diff_card: Optional[Dict[str, Any]] = None
        # Live line for a draft answer a check is replacing; the draft is taken
        # back when the next reply or tool call starts. None when none is.
        self._superseded_answer: Optional[str] = None
        # The call in flight is update_plan, whose events become the checklist.
        self._stage_call = False

    def _emit(self, event: Dict[str, Any]):
        """Push an event to the queue for SSE delivery."""
        etype = event.get("type") if event else None
        if self._superseded_answer is not None and etype in (
            "chunk",
            "tool_start",
            "answer",
        ):
            message, self._superseded_answer = self._superseded_answer, None
            # The final answer replaces the draft by itself.
            if etype != "answer":
                self.delivered_answer = ""
                self._emit(
                    {
                        "type": "status",
                        "status": "working",
                        "phase": ANSWER_CHECK_PHASE,
                        "message": message,
                        "retracts_answer": True,
                    }
                )
        if etype in ("tool_start", "tool_args", "tool_result", "tool_end"):
            if etype == "tool_start":
                self._stage_call = event.get("tool") == PLAN_TOOL
            if self._stage_call:
                # The stage list is the turn's checklist, never a step of its own.
                if etype == "tool_start":
                    self._flush_commentary()
                elif etype == "tool_args":
                    self._emit_stages(event.get("args"))
                return
        if etype == "chunk":
            if self._answer_gap:
                event["content"] = self._answer_gap + event["content"].lstrip()
                self._answer_gap = ""
            self._reply_chunks.append(event.get("content") or "")
            self._shown_fence, self._shown_line_start = _fence_after(
                event.get("content") or "", self._shown_fence, self._shown_line_start
            )
            self._text_since_tool += event.get("content") or ""
        elif etype in ("tool_start", "plan"):
            # gaiacpp sends its checklist call as the plan alone, with no tool_start.
            self._flush_commentary()
        elif etype == "answer":
            if event.get("streamed"):
                self._reply_chunks.append(event["content"])
            self._text_since_tool = ""
        elif etype in ("thinking", "status") and event.get("retracts_answer"):
            # The text shown since the last tool was reasoning, or a reply that
            # was cut off; either way it is not commentary.
            self._text_since_tool = ""
            self._reply_chunks.clear()
            self._shown_fence, self._shown_line_start = None, True
        if etype == "context_usage":
            # Streamed reports carry the panel's rows too, so it can follow them.
            from gaia.ui.turn_insights import with_categories

            event = with_categories(event)
        self.event_queue.put(event)

    def _flush_commentary(self) -> None:
        """Text written just before a call narrates the work; it is not the answer."""
        raw = self._text_since_tool.strip()
        # A hand-written copy of the call is no note; an empty one still
        # takes the streamed text back off the answer.
        note = strip_tool_call_markup(raw)
        if note != raw:
            logger.debug(
                "Dropped %d chars of tool-call markup beside a call",
                len(raw) - len(note),
            )
        if raw:
            self.event_queue.put({"type": "commentary", "content": note})
        self._text_since_tool = ""

    def _emit_stages(self, args: Any) -> None:
        """Send update_plan's list as the turn's checklist; a bad list waits for the model's retry."""
        try:
            stages = check_stages(
                (args or {}).get("items") if isinstance(args, dict) else None
            )
        except ValueError as e:
            logger.info("update_plan list not shown: %s", e)
            return
        texts = [s["content"] for s in stages]
        self.event_queue.put(
            {
                "type": "plan",
                "steps": texts,
                "step_narrations": texts,
                "stage_statuses": [s["status"] for s in stages],
            }
        )

    def _fence_at(self, unshown: str) -> "tuple[Optional[str], bool]":
        """Fence and line-start state at the end of *unshown*, after what was shown."""
        return _fence_after(unshown, self._shown_fence, self._shown_line_start)

    def _reset_reply_state(self) -> None:
        """Forget per-reply stream state; the next model call starts afresh."""
        self._shown_fence = None
        self._shown_line_start = True
        self._raw_line_start = True
        self._call_progress_next = 0.0
        self._reply_saw_think = False
        self._reply_chunks.clear()
        self._fenced_json = None
        self._unfenced_tool_seen = False
        self._answer_start = None
        self._answer_end = None
        self._answer_gap = ""

    def _elapsed(self) -> float:
        if self._start_time is None:
            return 0.0
        return round(time.time() - self._start_time, 2)

    # === Core Progress/State Methods ===

    def print_processing_start(self, query: str, max_steps: int, model_id: str = None):
        self._start_time = time.time()
        self._step_count = 0
        self._tool_count = 0
        self.delivered_answer = ""
        self._superseded_answer = None
        model_label = model_id or "LLM"
        self._emit(
            {
                "type": "status",
                "status": "working",
                "message": f"Processing with {model_label}...",
                "channel": DEBUG_CHANNEL,
            }
        )

    def print_step_header(self, step_num: int, step_limit: int):
        self._step_count = step_num
        self._emit(
            {
                "type": "step",
                "step": step_num,
                "total": step_limit,
                "status": "started",
                "channel": DEBUG_CHANNEL,
            }
        )

    def print_state_info(self, state_message: str):
        # Suppress internal agent state labels (PLANNING, DIRECT EXECUTION, etc.)
        # — they duplicate the thinking step that immediately follows.
        pass

    def print_thought(self, thought: str):
        # Live thinking pieces are joined with no separator; end a whole thought on a newline.
        if thought and not thought.endswith("\n"):
            thought += "\n"
        self._emit(
            {
                "type": "thinking",
                "content": thought,
            }
        )

    def print_goal(self, goal: str):
        # Goals are less important than thoughts - emit as status
        # so they don't create redundant "thinking" steps in the UI.
        if goal:
            self._emit(
                {
                    "type": "status",
                    "status": "working",
                    "message": goal,
                }
            )

    def print_plan(self, plan: List[Any], current_step: int = None):
        # The stage list shows as its own checklist, never as a step of this one.
        kept = [
            i
            for i, step in enumerate(plan)
            if not (isinstance(step, dict) and step.get("tool") == PLAN_TOOL)
        ]
        if not kept:
            return
        if current_step is not None:
            current_step = kept.index(current_step) if current_step in kept else None
        plan = [plan[i] for i in kept]
        # Convert plan items to strings for JSON serialization
        plan_strs = []
        narrations = []
        for step in plan:
            if isinstance(step, dict):
                if "tool" in step:
                    args_str = ""
                    if step.get("tool_args"):
                        args_str = " — " + ", ".join(
                            f"{k}={v!r}" for k, v in step["tool_args"].items()
                        )
                    plan_strs.append(f"{step['tool']}{args_str}")
                    narrations.append(
                        derive_narration(step["tool"], step.get("tool_args"))
                    )
                else:
                    plan_strs.append(json.dumps(step))
                    text = (
                        step.get("description") or step.get("goal") or step.get("step")
                    )
                    narrations.append(str(text) if text else plan_strs[-1])
            else:
                plan_strs.append(str(step))
                narrations.append(plan_strs[-1])

        self._emit(
            {
                "type": "plan",
                "steps": plan_strs,
                "step_narrations": narrations,
                "current_step": current_step,
                "items": [_plan_item(step) for step in plan],
            }
        )

    # === Tool Execution Methods ===

    def report_indexed_document(self, path: str, chunks: int) -> None:
        """Deliver the background result as a complete call on this stream."""
        self.print_tool_usage("index_document")
        self.pretty_print_json({"file_path": path}, "Arguments")
        self.pretty_print_json(
            {"status": "success", "file_path": path, "num_chunks": chunks}, "Result"
        )
        self.print_tool_complete()

    def record_tool_started(self, tool_name: str) -> None:
        """Note a tool starting in the turn's ledger and start its timer."""
        self._tool_count += 1
        self._last_tool_name = tool_name
        self._tool_start_time = time.monotonic()
        self.turn_ledger.tool_started(tool_name)

    def record_tool_args(self, args: Dict[str, Any]) -> None:
        """Note the running tool's arguments in the turn's ledger."""
        self.turn_ledger.tool_args(args)

    def record_tool_result(self, data: Any, success: bool) -> Optional[float]:
        """Note the running tool's result and stop its timer.

        Returns the tool's latency in milliseconds, or None when no start was
        recorded.
        """
        self._last_tool_success = success
        self.turn_ledger.tool_result(data, success)
        if self._tool_start_time is None:
            return None
        latency_ms = round((time.monotonic() - self._tool_start_time) * 1000, 1)
        self._tool_start_time = None
        return latency_ms

    def print_tool_usage(self, tool_name: str):
        self.record_tool_started(tool_name)
        self._ran_tool_name = None
        self._last_tool_sensitive = False
        self._pending_diff_card = None
        # Prefer an explicit display label from the tool registry; fall back
        # to the legacy description map in this module when none is provided.
        detail_label = get_tool_display_label(tool_name) or _tool_description(tool_name)
        self._last_tool_label = detail_label
        event = {
            "type": "tool_start",
            "tool": tool_name,
            "detail": detail_label,
            "narration": derive_narration(tool_name),
        }
        event.update(_mcp_identity(tool_name))
        self._emit(event)

    def note_tool_ran(self, tool_name: str):
        self._ran_tool_name = tool_name

    def print_skill_use(self, name: str, loaded: List[str], how: str):
        self._emit({"type": "skill_use", "skill": name, "how": how, "loaded": loaded})

    def print_tool_complete(self):
        self._tool_start_time = None  # Reset in case tool_result was skipped
        self._last_tool_sensitive = False
        success, self._last_tool_success = self._last_tool_success, True
        self._emit(
            {
                "type": "tool_end",
                "success": success,
            }
        )

    def pretty_print_json(self, data: Dict[str, Any], title: str = None):
        # When title is "Arguments", emit tool args as a detail update
        # so the frontend can show what the tool was called with. Sent for an
        # empty call too: the translator holds tool_start until this arrives.
        if title == "Arguments":
            if not isinstance(data, dict):
                # The wire carries an object; log what the model really sent.
                logger.warning(
                    "Tool %s was called with %s arguments, not an object: %.200r",
                    self._last_tool_name,
                    type(data).__name__,
                    data,
                )
                data = {}
            self._last_tool_sensitive = is_private_memory_write(
                self._last_tool_name, data
            )
            safe_args = sanitize_memory_args(self._last_tool_name, data)
            # A call with no arguments keeps the tool_start label, not a blank.
            detail = (
                _format_tool_args(self._last_tool_name, safe_args)
                if safe_args
                else self._last_tool_label
            )
            self.record_tool_args(safe_args)
            event = {
                "type": "tool_args",
                "tool": self._last_tool_name,
                "args": safe_args,
                "detail": detail,
                "narration": derive_narration(self._last_tool_name, data),
            }
            if step_reason(self._last_tool_name, data):
                # The model's own words: the UI shows them as written, untranslated.
                event["model_title"] = True
            self._emit(event)
            return

        # Render-map fix (#2109): for tools registered in _RENDER_TOOL_TO_LANG,
        # carry the card payload as result_data — the /query canonical
        # translator forwards result_data verbatim as tool_result.data, so the
        # frontend renders the typed card straight from the event instead of
        # depending on the LLM echoing it into the final answer (the former
        # fence-injection hack, #1000, removed here).
        render_card = self._render_card_payload(data)

        was_private = self._last_tool_sensitive
        private_summary = private_memory_summary(
            self._last_tool_name, data, was_private
        )
        data = sanitize_memory_result(self._last_tool_name, data, was_private)

        # For tool results, provide a detailed summary
        summary = private_summary or _summarize_tool_result(data)
        success = not tool_result_failed(data)
        latency_ms = self.record_tool_result(data, success)
        event = {
            "type": "tool_result",
            # Which call this answers, so a client can follow one tool's results.
            "tool": self._last_tool_name,
            "title": title,
            "summary": summary,
            "success": success,
        }
        # Only the result says which memory forget removed, or that one is private.
        finished = memory_result_narration(self._last_tool_name, data)
        if finished:
            event["narration"] = finished
        if masked := private_memory_detail(self._last_tool_name, data):
            event["detail"] = _format_tool_args(self._last_tool_name, masked)
        # A relayed write needs the stored flag too. Masking an edit's
        # arguments as a precaution doesn't make the stored entry private.
        if success and private_summary and data.get("sensitive") is True:
            event["sensitive"] = True
        # A relayed result is reduced to this event, and a "skipped" save
        # must not reach the chat's Outputs as made.
        if isinstance(data, dict) and isinstance(data.get("status"), str):
            event["status"] = data["status"]
        # A model the call needed and didn't find, so the UI can offer it.
        if isinstance(data, dict) and isinstance(data.get("needs_model"), str):
            event["needs_model"] = data["needs_model"]
        # A "denied" call nobody answered is not one the user declined.
        if isinstance(data, dict) and data.get("timed_out") is True:
            event["timed_out"] = True
        # Nor is one GAIA's own rule stopped.
        if isinstance(data, dict) and data.get("denied_by") == "policy":
            event["denied_by"] = "policy"
        # Nor is one GAIA turned down itself without showing a prompt.
        if isinstance(data, dict) and data.get("declined_by") == "agent":
            event["declined_by"] = "agent"
        # A refusal must not read as a site contacted, relayed or not.
        if isinstance(data, dict) and data.get(EXECUTED_KEY) is False:
            event[EXECUTED_KEY] = False
        # String-returning tools (notably email envelopes) are summarized by a
        # hard character cap. Tell downstream classifiers that an unparsable
        # summary may be incomplete instead of making them infer truncation.
        if not isinstance(data, dict) and len(str(data)) > _SUMMARY_CHAR_CAP:
            event["summary_truncated"] = True
        # The file a tool wrote, so a client can offer to open it.
        if isinstance(data, dict) and isinstance(data.get("path"), str):
            event["path"] = data["path"]
        # Where the tool wrote, resolved: a relayed turn's Outputs need it.
        if isinstance(data, dict):
            for key in RESULT_PATH_KEYS:
                if isinstance(data.get(key), str):
                    event[key] = data[key]
            if isinstance(data.get("audio_path"), str):
                for key in RESULT_AUDIO_KEYS:
                    if isinstance(data.get(key), (str, int, float)):
                        event[key] = data[key]
            if isinstance(data.get("num_chunks"), int):
                event["num_chunks"] = data["num_chunks"]
        # The summary drops the hits a relayed turn's sources are made of.
        if self._last_tool_name == "search_web" and isinstance(data, str):
            event["sources"] = search_hits(data)

        if success and (get_tool_metadata(self._last_tool_name) or {}).get(
            "_mcp_server"
        ):
            output = _mcp_output_text(data)
            if output:
                event["summary"] = _first_line_summary(output)
                event["mcp_output"] = {
                    "text": output[:_MCP_OUTPUT_CHAR_CAP],
                    "truncated": len(output) > _MCP_OUTPUT_CHAR_CAP,
                }

        if latency_ms is not None:
            event["latency_ms"] = latency_ms

        # For command execution results, include structured output data
        # so the frontend can render a proper terminal view
        if (
            isinstance(data, dict)
            and "command" in data
            and ("stdout" in data or "stderr" in data)
        ):
            event["command_output"] = {
                "command": data.get("command", ""),
                "stdout": data.get("stdout", ""),
                "stderr": data.get("stderr", ""),
                "return_code": data.get("return_code", 0),
                "expected_exit": data.get("expected_exit"),
                "cwd": data.get("cwd", ""),
                "duration_seconds": data.get("duration_seconds"),
                "truncated": data.get("output_truncated", False),
            }

        # For file search results, include structured file list
        if isinstance(data, dict) and ("files" in data or "file_list" in data):
            files = data.get("file_list", data.get("files", []))
            folders = data.get("directories")
            if isinstance(files, list):
                # Keep the UI contract honest: "total" should never claim more accessible
                # files than we actually include in the event payload.
                # list_files reports bare names; the UI renders entries.
                entries = [
                    {"name": _entry_name(d), "kind": "folder"}
                    for d in (folders if isinstance(folders, list) else [])
                ] + [{"name": f} if isinstance(f, str) else f for f in files]
                limited_files = entries[:20]
                event["result_data"] = {
                    "type": "file_list",
                    "files": limited_files,  # Limit to 20 files
                    "total": len(limited_files),
                }

        # For search results with chunks, include structured chunk data
        # so the frontend can render expandable chunk cards
        if isinstance(data, dict) and "chunks" in data:
            chunks = data.get("chunks", [])
            if isinstance(chunks, list):
                structured_chunks = []
                for c in chunks[:8]:  # Limit to 8 chunks max
                    if isinstance(c, dict):
                        structured_chunks.append(
                            {
                                "id": c.get("chunk_id", 0),
                                "source": (
                                    display_file_name(c["source_file"])
                                    if c.get("source_file")
                                    else None
                                ),
                                "sourcePath": c.get("source_file", ""),
                                "page": c.get("page"),
                                "score": (
                                    round(c.get("relevance_score", 0), 2)
                                    if c.get("relevance_score")
                                    else None
                                ),
                                "preview": (c.get("content", "") or "")[:150],
                                "content": (c.get("content", "") or "")[:800],
                            }
                        )
                    else:
                        structured_chunks.append(
                            {
                                "id": len(structured_chunks) + 1,
                                "preview": str(c)[:150],
                                "content": str(c)[:800],
                            }
                        )
                event["result_data"] = {
                    "type": "search_results",
                    "count": len(chunks),
                    "source_files": data.get("source_files", []),
                    "chunks": structured_chunks,
                }

        connect = chat_connect_card(self._ran_tool_name, data, success)
        if connect is not None:
            # A relaying host reads the outcome and the summary off this payload.
            event["summary"] = connect["display_message"]
            event["result_data"] = connect
            event["render"] = CONNECT_CARD_KIND
            event["data"] = connect
        # Only GAIA's own help tool may put app controls in the chat.
        elif self._last_tool_name == APP_HELP_TOOL and (app_card := app_card_in(data)):
            app_card = {
                **app_card,
                "success": success,
                "status": "ok" if success else "error",
                "display_message": event.get("summary") or "",
            }
            event["result_data"] = app_card
            event["render"] = APP_HELP_CARD_KIND
            event["data"] = app_card
        # The render-map card (if any) is authoritative for a registered tool —
        # set last so it always wins over the generic result_data shapes above.
        elif render_card is not None:
            event["result_data"] = render_card
            event["render"] = self._RENDER_TOOL_TO_LANG[self._last_tool_name]
            event["data"] = render_card
        elif self._pending_diff_card is not None:
            # ChatView and step persistence read a card from ``data``.
            event["result_data"] = self._pending_diff_card
            event["data"] = self._pending_diff_card
            event["render"] = "diff"
        self._pending_diff_card = None

        self._emit(event)

    def print_diff(self, diff: str, filename: str) -> None:
        """Attach a ``diff`` card to the result of the call that made the change.

        Called by the write tools after the bytes are on disk; the card rides
        the call's own ``tool_result`` so it lands under that tool row.
        """
        lines = diff.splitlines()
        card: Dict[str, Any] = {"title": filename, "unified": diff}
        if len(lines) > _DIFF_CARD_MAX_LINES:
            card["unified"] = "\n".join(lines[:_DIFF_CARD_MAX_LINES])
            card["note"] = (
                f"Showing the first {_DIFF_CARD_MAX_LINES} of {len(lines)} diff lines."
            )
        if len(card["unified"]) > _DIFF_CARD_MAX_CHARS:
            card["unified"] = card["unified"][:_DIFF_CARD_MAX_CHARS]
            card["note"] = (
                f"Showing the first {_DIFF_CARD_MAX_CHARS:,} characters of the diff."
            )
        self._pending_diff_card = card

    # === Status Messages ===

    def print_error(self, error_message: str, recoverable: bool = False):
        event: Dict[str, Any] = {
            "type": "agent_error",
            "content": str(error_message) if error_message else "Unknown error",
        }
        # Only set when True: keeps the wire shape unchanged for every
        # existing (fatal) caller, and lets a downstream translator treat a
        # missing/False flag as the pre-#2515 terminal default.
        if recoverable:
            event["recoverable"] = True
        self._emit(event)

    def print_warning(self, warning_message: str, key=None, params=None):
        event: Dict[str, Any] = {
            "type": "status",
            "status": "warning",
            "message": warning_message,
        }
        if key:
            event["key"] = key
            if params:
                event["params"] = params
        self._emit(event)

    def print_info(self, message: str):
        self._emit(
            {
                "type": "status",
                "status": "info",
                "message": message,
            }
        )

    # === Progress Indicators ===

    def start_progress(self, message: str):
        # Filter redundant "Executing <tool_name>" progress messages -
        # these just echo the tool name which the frontend already shows.
        if message and message.lower().startswith("executing "):
            return
        # Emit as status (not thinking — thinking is reserved for LLM reasoning)
        text = message or "Working"
        event: Dict[str, Any] = {
            "type": "status",
            "status": "working",
            "message": text,
        }
        if text.strip().lower().rstrip(".…") in _HARNESS_PROGRESS_LABELS:
            event["channel"] = DEBUG_CHANNEL
        self._emit(event)

    def stop_progress(self):
        pass  # No-op for SSE - frontend manages its own spinners

    def report_progress(self, message: str):
        self._emit({"type": "status", "status": "working", "message": message})

    def restart_answer(self, message: str) -> None:
        # A retry can interrupt an escape, a thought or a tool tag mid-token.
        self._reset_reply_state()
        self.streamed_json_answer = None
        self._answer_stream = None
        self._answer_tail_scan = None
        self._answer_line = None
        self._stream_buffer = ""
        self._envelope_scan = None
        self._broken_envelope_head = ""
        self._json_filtered = False
        self._in_thinking = False
        self._thinking_streamed = False
        self._markup_close = None
        self._markup_pending = ""
        self.delivered_answer = ""
        self._emit(
            {
                "type": "status",
                "status": "warning",
                "phase": "answer_restart",
                "message": message,
                "retracts_answer": True,
            }
        )

    def supersede_answer(self, message: str) -> None:
        # Only text still on screen as the answer is a draft to take back.
        if self._text_since_tool.strip():
            self._superseded_answer = message

    def report_phase(self, phase: str, message: str, **counts: int):
        self._emit(
            {
                "type": "status",
                "status": "working",
                "message": message,
                "phase": phase,
                **counts,
            }
        )

    def report_draft(self, tool: str, text: str, target: str = ""):
        event = {"type": "draft", "tool": tool, "text": text}
        if target:
            event["target"] = target
        self._emit(event)

    def report_tool_output(self, lines: List[str]):
        self._emit(
            {
                "type": "status",
                "status": "working",
                "message": lines[-1],
                "phase": COMMAND_OUTPUT_PHASE,
                "lines": list(lines),
            }
        )

    def report_speed(self, tokens: int, ms: int):
        self._emit({"type": "speed", "tokens": tokens, "ms": ms})

    def report_context(self, usage: Dict[str, Any]):
        self._emit({"type": "context_usage", **usage})

    # === Structured-render map (#2109) ===

    # Mapping from tool name to the card "kind" the frontend's render-card
    # registry draws (spec §4.2).
    _RENDER_TOOL_TO_LANG: ClassVar[Dict[str, str]] = {
        # #2765: a generic ``table`` card (no new client code) so the thread
        # view renders straight from tool data instead of model prose.
        "get_thread": "table",
        # Bundled skills: hub/skills/guides and hub/skills/calculators.
        "guides/show_recipe": "guide",
        "guides/show_workout": "guide",
        "guides/show_how_to": "guide",
        "guides/show_checklist": "guide",
        "guides/show_itinerary": "guide",
        "calculators/show_tip_calculator": "calculator",
        "calculators/show_loan_calculator": "calculator",
        # Media-producing tools return a verified local path.  The client gets
        # it through a typed card rather than scraping a model-written path out
        # of prose, so opening it cannot become an agent-output execution sink.
        "generate_3d_model": "media",
        "generate_image": "media",
        "edit_image": "media",
        "upscale_image": "media",
        "generate_music": "media",
        "generate_sound_effect": "media",
        "text_to_speech": "media",
        "dictate_document": "media",
    }

    def _render_card_payload(self, data: Any) -> Optional[Dict[str, Any]]:
        """Return the render-map card payload for the last-called tool, if any.

        ``@tool``-decorated functions return JSON strings (the dispatch in
        ``Agent._execute_tool`` returns them verbatim), so both string and
        dict envelope shapes are accepted here. Returns ``None`` — never
        raises — on any non-matching or malformed payload: a foreign tool, a
        failed (``ok=false``) envelope, or a ``kind`` that doesn't match the
        registered tool.
        """
        tool = self._last_tool_name or ""
        lang = self._RENDER_TOOL_TO_LANG.get(tool)
        if not lang:
            return None
        envelope: Dict[str, Any]
        if isinstance(data, dict):
            envelope = data
        elif isinstance(data, str):
            try:
                parsed = json.loads(data)
            except (ValueError, TypeError):
                return None
            if not isinstance(parsed, dict):
                return None
            envelope = parsed
        else:
            return None
        if lang == "media":
            return self._media_card_payload(envelope)
        if not envelope.get("ok"):
            return None
        inner = envelope.get("data")
        if not isinstance(inner, dict) or inner.get("kind") != lang:
            return None
        return inner

    @staticmethod
    def _media_card_payload(envelope: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Return a typed card only for a verified media file this tool wrote.

        The terminal must never open a path copied from model prose or from an
        unrelated tool's payload.  The render map admits only media producers;
        this second check requires their successful, absolute, regular-file
        output before the path crosses the wire as an actionable card.
        """
        if envelope.get("status") != "success":
            return None
        path_key = next(
            (
                key
                for key in ("image_path", "audio_path", "file_path")
                if isinstance(envelope.get(key), str) and envelope[key].strip()
            ),
            None,
        )
        if path_key is None:
            return None
        # Judged on the string first: stat-ing a UNC path reaches out to the share.
        if is_remote_or_device_path(envelope[path_key]):
            return None
        path = Path(envelope[path_key]).expanduser()
        if not path.is_absolute() or path.suffix.lower() not in MEDIA_OUTPUT_EXTENSIONS:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        if not path.is_file():
            return None
        image = path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
        media_type = "image" if image else "audio"
        payload: Dict[str, Any] = {
            "kind": "media",
            "path": str(path),
            "media_type": media_type,
            "size_bytes": stat.st_size,
            # A relayed turn reaches the Agent UI as this payload alone; its
            # inline image/audio card and Outputs read the tool's own keys.
            "status": "success",
            path_key: str(path),
        }
        for key in (
            "model",
            "size",
            "steps",
            "voice",
            "format",
            "duration_seconds",
            "duration_requested",
            "generation_time_s",
            "saved_to",
            "script_path",
            "form",
        ):
            if envelope.get(key) is not None:
                payload[key] = envelope[key]
        return payload

    # === Completion Methods ===

    def print_turn_metrics(self, record: Dict[str, Any]):
        """Stash the sealed turn record for the answer event that follows."""
        self._turn_metrics = record

    def stage_final_model_messages(
        self, answer: str, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Keep the turn's answer and record sealed at the answer for ``final``.

        The agent seals them before ``print_final_answer``; the daemon reads them
        from here so ``final`` carries the measurement and what later turns
        replay without waiting on the run thread (which may still be storing
        memory or writing a trace).
        """
        self.staged_answer = answer
        self.staged_model_messages = messages
        return messages

    def mark_turn_failed(self, failure: Optional[str] = None) -> None:
        """The answer that follows ends a turn a model failure cut short."""
        self._turn_failed = True
        self._turn_failure = failure

    def print_final_answer(
        self,
        answer: str,
        streaming: bool = True,  # pylint: disable=unused-argument
        total_tokens: Optional[int] = None,
        ttft_seconds: Optional[float] = None,
        tok_per_s: Optional[float] = None,
        input_tokens: Optional[int] = None,
        cached_tokens: Optional[int] = None,
        steps_taken: Optional[int] = None,
    ):
        if answer:
            # A native tool-call envelope is a control frame, never the
            # answer: reduce it to the text beside the call before the other
            # cleaners run, so it cannot reach the transcript as raw JSON.
            answer = _strip_native_envelope(answer)
            # Set aside the verification-scope line before the cleaners run: an
            # answer they strip to nothing (a card-echo) must stay empty, not
            # arrive as a message consisting only of the scope line (#3376).
            answer, scope_line = split_verification_scope(answer)
            answer = _THINK_TAG_SUB_RE.sub("", answer)
            # Extract answer text from {"thought":..., "answer":...} JSON before
            # the regex cleaners run.  _THOUGHT_JSON_SUB_RE would otherwise strip
            # the entire blob (including the answer value) leaving an empty string.
            answer = _clean_answer_json(answer.strip())
            # Strip any trailing {"answer": "..."} JSON blob that some models
            # append to their plain-text response.
            answer = _strip_json_artifact(_ANSWER_JSON_SUB_RE, answer)
            answer = _strip_json_artifact(_RAG_RESULT_JSON_SUB_RE, answer)
            answer = _strip_json_artifact(_TOOL_CALL_JSON_SUB_RE, answer)
            answer = _strip_json_artifact(_THOUGHT_JSON_SUB_RE, answer)
            answer = answer.strip()
            if answer and scope_line:
                answer = f"{answer}\n\n{scope_line}"
        # The header count drops a closing call made past the last header;
        # the agent's own count includes it, so the footer never goes below it.
        if (
            isinstance(steps_taken, int)
            and not isinstance(steps_taken, bool)
            and steps_taken > self._step_count
        ):
            self._step_count = steps_taken
        event: Dict[str, Any] = {
            "type": "answer",
            "content": _fix_double_escaped(answer) if answer else answer,
            "elapsed": self._elapsed(),
            "steps": self._step_count,
            "tools_used": self._tool_count,
        }
        # Omit entirely when no real count exists — never emit a fake zero.
        # `_sum_conversation_tokens` returns 0 both when a real turn generated
        # zero output tokens (never happens for a completed answer) and when
        # no per-step stats were collected at all (the common "no real count"
        # case) — it can't tell the two apart, so treat <= 0 as unavailable,
        # same as the ttft guard below.
        if total_tokens is not None and total_tokens > 0:
            event["tokens"] = total_tokens
        # Same omit-don't-fake rule for ttft: real value from Lemonade's own
        # generation timing, or nothing.
        if (
            ttft_seconds is not None
            and math.isfinite(ttft_seconds)
            and ttft_seconds > 0
        ):
            event["ttft"] = round(ttft_seconds, 3)
        # And for the generation rate: the backend's own measurement or
        # nothing. A rate derived from the turn's wall clock would count tool
        # time as generation time and read an order of magnitude low.
        if tok_per_s is not None and math.isfinite(tok_per_s) and tok_per_s > 0:
            event["tok_per_s"] = round(tok_per_s, 1)
        # Input and cached counts ride the same omit-don't-fake rule. Cached is
        # reported at 0 rather than omitted when the turn had input tokens: a
        # backend that counted the prompt and cached none of it is telling us
        # zero, which is a different statement from "nobody counted".
        if input_tokens is not None and input_tokens > 0:
            event["input_tokens"] = input_tokens
            if cached_tokens is not None and cached_tokens >= 0:
                event["cached_tokens"] = cached_tokens
        # Dev-mode only. Gated on the same env var that produced the record, so
        # an ordinary turn's payload stays byte-identical to before this existed.
        record, self._turn_metrics = self._turn_metrics, None
        if record is not None and turn_log_path() is not None:
            event["metrics"] = record
        if self._turn_failed:
            self._turn_failed = False
            event["failed"] = True
            if self._turn_failure:
                event["failure"] = self._turn_failure
            self._turn_failure = None
        self.delivered_answer = event["content"] or ""
        self._emit(event)

    def print_repeated_tool_warning(self):
        self._emit(
            {
                "type": "status",
                "status": "warning",
                "message": "Detected repetitive tool call pattern. Execution paused.",
            }
        )

    def print_completion(self, steps_taken: int, steps_limit: int):
        self._emit(
            {
                "type": "status",
                "status": "complete",
                "message": f"Completed in {steps_taken} steps",
                "steps": steps_taken,
                "elapsed": self._elapsed(),
            }
        )

    # === Optional Methods (with SSE-friendly implementations) ===

    def _take_leading_envelopes(self, end_of_stream: bool) -> bool:
        """Consume response envelopes at the head of the stream buffer.

        Stream the answer string as soon as it starts. Hold other envelopes
        until their closing brace, even for a long file write. The thought, goal and
        plan reach the user through ``print_thought``/``print_goal``/
        ``print_plan`` once the agent parses the full reply.

        Returns True when the caller must keep buffering.
        """
        if self._json_filtered:
            # A hidden block may have separated the answer from its next line.
            if self._answer_end == len(self._reply_chunks) and not self._answer_gap:
                if self._stream_buffer.isspace() and not end_of_stream:
                    return True
                self._answer_gap = self._stream_buffer[
                    : _skip_ws(self._stream_buffer, 0)
                ]
            self._stream_buffer = self._stream_buffer.lstrip()
        if self._broken_envelope_head:
            if not self._stream_buffer.startswith(self._broken_envelope_head):
                self._broken_envelope_head = ""  # a cancelled stream left it behind
            elif end_of_stream:
                logger.debug(
                    "Dropped malformed envelope: %s", self._stream_buffer[:100]
                )
                self._broken_envelope_head = ""
                self._stream_buffer = ""
                self._json_filtered = True
                return False
            else:
                self._report_envelope_progress()
                return True
        while self._stream_buffer:
            if self._envelope_scan is None and self._is_code_example(
                self._stream_buffer
            ):
                # A real envelope may follow the closing fence in this token.
                if self._split_inline_envelope(end_of_stream):
                    continue
                return False
            # A later tool envelope can share this token with the answer.
            if self._answer_end is None and _ANSWER_FIRST_RE.match(self._stream_buffer):
                start = json_string_field_start(self._stream_buffer, "answer")
                if start is not None:
                    self._start_answer_stream(start)
                    return True
                self._envelope_scan = None
                return False
            resume = self._envelope_scan
            if resume is not None and (
                len(self._stream_buffer) < resume[1][0]
                or not self._stream_buffer.startswith(self._envelope_head)
            ):
                resume = None
            state, start, end, consumed, scan = _leading_envelope(
                self._stream_buffer, end_of_stream, resume
            )
            self._envelope_scan = None
            if state == _ENV_OPEN and not end_of_stream:
                self._envelope_scan = scan
                self._envelope_head = self._stream_buffer[:256]
            if state == _ENV_NONE:
                if self._split_inline_envelope(end_of_stream):
                    continue
                return False
            if state == _ENV_PENDING:
                if (
                    end_of_stream
                    and self._answer_end is not None
                    and self._stream_buffer.strip() == "```"
                ):
                    self._stream_buffer = ""
                    return True
                return not end_of_stream
            if state == _ENV_OPEN:
                answer_start = scan[1][-1] if scan else None
                if answer_start is not None and self._answer_end is None:
                    # The answer streams as it arrives; the thought before it
                    # is dropped and the structure after it is the decoder's tail.
                    self._start_answer_stream(answer_start)
                    return True
                if not end_of_stream:
                    self._report_envelope_progress()
                    return True
                # Truncated mid-envelope (e.g. max tokens): still protocol.
                logger.debug(
                    "Dropped unterminated envelope: %s", self._stream_buffer[:100]
                )
                self._stream_buffer = ""
                self._json_filtered = True
                return False
            envelope = _parse_envelope(self._stream_buffer[start:end])
            if envelope is None:
                lead = _ENVELOPE_LEAD_RE.match(self._stream_buffer, start)
                if not _is_malformed_envelope(self._stream_buffer[start:end], lead):
                    return False
                # An unescaped quote in a long thought: the scan cannot be
                # trusted to have found its end, so the reply is held whole.
                self._broken_envelope_head = self._stream_buffer[:256]
                return self._take_leading_envelopes(end_of_stream)
            if "tool" in envelope and not self._stream_buffer[:start].strip():
                self._unfenced_tool_seen = True
            # The parser keeps the first answer. Treat another as a duplicate.
            answer = envelope.get("answer") if self._answer_end is None else None
            has_answer = isinstance(answer, str) and bool(answer.strip())
            if not has_answer:
                if self._reply_chunks and not self._answer_gap:
                    # Keep the gap before a hidden block for the next visible text.
                    self._answer_gap = self._stream_buffer[
                        : _skip_ws(self._stream_buffer, 0)
                    ]
                # A native envelope carries the model's own words beside the
                # call in "content"; dropping them would lose the framing of
                # why it called a tool, so they are the answer here.
                if isinstance(envelope.get("__tool_calls__"), list):
                    content = envelope.get("content")
                    answer = content if isinstance(content, str) else None
            if has_answer:
                self._begin_json_answer()
            if isinstance(answer, str) and answer.strip():
                # Mid-turn text, not the printed answer: streamed so the
                # canonical translator folds it to a token instead of ending
                # the turn here without the printed answer's usage.
                if has_answer and self._answer_start:
                    # An answer event would replace the prose already shown.
                    self._emit_answer_text(answer)
                else:
                    self._emit({"type": "answer", "content": answer, "streamed": True})
            logger.debug("Filtered response envelope: %s", self._stream_buffer[:100])
            rest = self._stream_buffer[consumed:]
            self._stream_buffer = ""
            self._json_filtered = True
            if has_answer:
                # A whole envelope gets the same duplicate check as a split one.
                self._answer_line = rest
                return True
            # Text that arrived in the envelope's last token skipped the markup filter.
            self._stream_buffer = self._filter_tool_markup(rest, end_of_stream).lstrip()
        return False

    def _split_inline_envelope(self, end_of_stream: bool) -> bool:
        """Emit the prose before an envelope that opens on a line of its own.

        Models narrate a line, then write the call; the envelope is then not at
        the head of the buffer. True when the buffer now starts with it.
        """
        buf = self._stream_buffer
        # Carry the fence state forward. A long code block can contain a
        # brace on every line, and rescanning the prefix each time is quadratic.
        fence, line_start, pos = self._shown_fence, self._shown_line_start, 0
        for match in _AFTER_NEWLINE.finditer(buf):
            i = match.end()
            fence, line_start = _fence_after(buf[pos:i], fence, line_start)
            pos = i
            if fence is not None:
                continue  # a JSON line in a code block is the answer's content
            if _leading_envelope(buf[i:], end_of_stream)[0] == _ENV_NONE:
                continue
            prose = buf[:i]
            if prose.strip():
                self._json_filtered = False
                self._emit({"type": "chunk", "content": prose})
            self._stream_buffer = buf[i:]
            return True
        # No envelope on a line of its own. A native envelope needs no line:
        # its opener is distinctive, so it splits wherever it appears, even
        # glued to the prose before it. A fence still wins: JSON in a code
        # block is the answer's own content. Checked only after the lines
        # above, so a protocol envelope earlier in the buffer still splits
        # first instead of being emitted as prose.
        native = _NATIVE_ENVELOPE_OPEN_RE.search(buf)
        if native is not None:
            i = native.start()
            if (
                self._fence_at(buf[:i])[0] is None
                and _leading_envelope(buf[i:], end_of_stream)[0] != _ENV_NONE
            ):
                prose = buf[:i]
                if prose.strip():
                    self._json_filtered = False
                    self._emit({"type": "chunk", "content": prose})
                self._stream_buffer = buf[i:]
                return True
        # A chunk can end mid-opener ("Then {"__to"): hold the partial
        # opener back the same way, so the next chunk decides what it is
        # instead of the fragment leaking as prose. Hold it only when the
        # head would really be classified as an envelope: a tail that merely
        # looks like the opener's start ({" followed by a space, or a
        # truncated key such as {"__tool_ calls) is ordinary text, and
        # holding it would loop forever, the buffer never shrinking while
        # _take_leading_envelopes keeps asking for the same head.
        partial = _partial_native_opener_start(buf)
        if (
            partial is not None
            and self._fence_at(buf[:partial])[0] is None
            and _leading_envelope(buf[partial:], end_of_stream)[0] != _ENV_NONE
        ):
            prose = buf[:partial]
            if prose.strip():
                self._json_filtered = False
                self._emit({"type": "chunk", "content": prose})
            self._stream_buffer = buf[partial:]
            return True
        return False

    def _report_envelope_progress(self) -> None:
        if self._call_progress_due(len(self._stream_buffer)):
            named = _ENVELOPE_TOOL_NAME_RE.search(self._stream_buffer)
            if named is None:
                named = _NATIVE_ENVELOPE_TOOL_NAME_RE.search(self._stream_buffer)
            self._report_call_progress(
                len(self._stream_buffer),
                self._stream_buffer,
                named.group(1) if named else None,
            )

    def _call_progress_due(self, chars: int) -> bool:
        """Whether a held-back call is long enough, and it is time, to report it."""
        if chars < TOOL_CALL_PROGRESS_MIN_CHARS:
            return False
        now = time.monotonic()
        if now < self._call_progress_next:
            return False
        self._call_progress_next = now + TOOL_CALL_PROGRESS_INTERVAL_S
        return True

    def _report_call_progress(self, chars: int, held: str, tool: Optional[str]) -> None:
        """Say a held-back tool call is still being written, and how big it is.

        Only its size and the tool's kind are reported, never its content. An
        envelope that has not named a tool yet is still its "thought".
        """
        if tool is None and held:
            words = len(held.split())
            self.report_phase(
                "reasoning", reasoning_progress_message(words), words=words
            )
            return
        self.report_phase(
            "tool_call", tool_call_progress_message(tool, chars), chars=chars
        )

    def _filter_tool_markup(self, text: str, end_of_stream: bool) -> str:
        """*text* with any native tool-call markup removed, as it streams.

        A call is held from its opener to its closer however long it runs, then
        dropped; the agent parses calls from the full reply. Markup inside a fenced
        code block is an example, not a call, and passes through.
        """
        text = self._markup_pending + text
        self._markup_pending = ""
        if self._markup_close is None and self._in_open_envelope(text):
            # Markup inside an envelope is string content; what follows the
            # envelope is filtered once the envelope is consumed.
            _, self._raw_line_start = _fence_after(text, None, self._raw_line_start)
            return text
        out: List[str] = []
        # Line-start state of the raw stream (thinking included) since the last call.
        line_base, line_from = self._raw_line_start, 0
        while text:
            if self._markup_close is not None:
                close = self._markup_close.search(text)
                if close is None:
                    keep = "" if end_of_stream else text[-_MARKUP_TAIL:]
                    self._markup_chars += len(text) - len(keep)
                    if self._markup_tool is None:
                        named = _MARKUP_TOOL_NAME_RE.search(text)
                        if named:
                            self._markup_tool = named.group(1)
                    self._markup_pending = keep
                    if not end_of_stream and self._call_progress_due(
                        self._markup_chars
                    ):
                        self._report_call_progress(
                            self._markup_chars, "", self._markup_tool
                        )
                    break
                if self._markup_tool is None:
                    named = _MARKUP_TOOL_NAME_RE.search(text, 0, close.start())
                    if named:
                        self._markup_tool = named.group(1)
                logger.debug(
                    "Filtered %s tool-call markup (%d chars)",
                    self._markup_tool,
                    self._markup_chars + close.end(),
                )
                text = text[close.end() :]
                self._markup_close = None
                self._json_filtered = True
                line_base, line_from = True, len(out)
                continue
            unshown = self._stream_buffer + "".join(out)
            line_prefix = "".join(out[line_from:])
            opener = self._next_markup_opener(unshown, text, line_base, line_prefix)
            if opener is None:
                cut = None if end_of_stream else _partial_markup_start(text)
                if cut is None and not end_of_stream and text.endswith(("`", "~")):
                    cut = len(text.rstrip("`~"))  # a fence may be half-written
                safe = text if cut is None else text[:cut]
                self._markup_pending = "" if cut is None else text[cut:]
                out.append(self._strip_stray_tags(unshown, safe))
                break
            start, end, closer = opener
            out.append(self._strip_stray_tags(unshown, text[:start]))
            self._markup_close = closer
            self._markup_tool = None
            self._markup_chars = end - start
            named = _MARKUP_INVOKED_NAME_RE.match(text, end)
            if named:
                self._markup_tool = named.group(1)
            text = text[end:]
        if end_of_stream and self._markup_close is not None:
            logger.debug("Dropped unterminated tool-call markup")
            self._markup_close = None
            self._json_filtered = True
        _, self._raw_line_start = _fence_after(
            "".join(out[line_from:]), None, line_base
        )
        return "".join(out)

    def _is_code_example(self, text: str) -> bool:
        # A leading fenced envelope can be protocol. After visible prose
        # the executable call has already been removed before streaming.
        # Immediately after a JSON answer it may still close the wrapper.
        return self._shown_fence is not None or (
            bool(self._reply_chunks)
            and self._answer_end != len(self._reply_chunks)
            and text.lstrip().startswith("```")
        )

    def _in_open_envelope(self, text: str) -> bool:
        """Filter a token that opens an envelope only after consuming the envelope."""
        if self._envelope_scan is not None:
            return True
        buf = self._stream_buffer or text
        if self._is_code_example(buf) or not buf.lstrip().startswith(("{", "```")):
            return False
        state = _leading_envelope(buf, False)[0]
        if self._stream_buffer:
            return state in (_ENV_PENDING, _ENV_OPEN)
        # Filtering twice reorders a partial markup tag held after the JSON.
        return state in (_ENV_OPEN, _ENV_COMPLETE)

    def _strip_stray_tags(self, unshown: str, text: str) -> str:
        """*text* minus leftover markup tags, except inside a code block."""
        out: List[str] = []
        last = 0
        for m in _MARKUP_STRAY_RE.finditer(text):
            if self._fence_at(unshown + text[: m.start()])[0] is None:
                out.append(text[last : m.start()])
                last = m.end()
        out.append(text[last:])
        return "".join(out)

    def _next_markup_opener(
        self, unshown: str, text: str, line_base: bool, line_prefix: str
    ) -> "Optional[tuple]":
        """``(start, end, closer)`` of the first tool-call opener outside code."""
        pos = 0
        while True:
            m = _MARKUP_OPEN_RE.search(text, pos)
            if m is None:
                return None
            pos = m.end()
            if self._fence_at(unshown + text[: m.start()])[0] is not None:
                continue
            _, line_start = _fence_after(
                line_prefix + text[: m.start()], None, line_base
            )
            for open_re, make_close in _MARKUP_FAMILIES:
                fam = open_re.match(text, m.start())
                if fam is None:
                    continue
                if open_re.pattern in _LINE_START_OPENERS and not line_start:
                    break
                return m.start(), fam.end(), make_close(fam)

    def _begin_json_answer(self) -> None:
        if self._reply_chunks:
            gap = (
                self._answer_gap
                or self._stream_buffer[: _skip_ws(self._stream_buffer, 0)]
            )
            if gap:
                self._emit({"type": "chunk", "content": gap})
        self._answer_start = len(self._reply_chunks)

    def _start_answer_stream(self, start: int) -> None:
        self._begin_json_answer()
        self._answer_fenced = self._stream_buffer.lstrip().startswith("`")
        self._answer_tail_scan = None
        self._answer_stream = JsonStringStreamDecoder()
        raw = self._stream_buffer[start:]
        self._stream_buffer = ""
        self._envelope_scan = None
        self._json_filtered = True
        self._emit_answer_text(self._answer_stream.feed(raw))

    def _consume_answer_tail(self, end_of_stream: bool) -> None:
        """Resume after the outer brace and optional fence, never inside a later field."""
        while True:
            if self._answer_stream is not None and self._answer_stream.closed:
                tail = self._answer_stream.tail
                end, scan = _json_object_end(tail, 0, self._answer_tail_scan, depth=1)
                if end is None:
                    self._answer_tail_scan = scan
                    return
                consumed = _after_envelope(
                    tail, end, self._answer_fenced, end_of_stream
                )
                if consumed is None:
                    return
                self._answer_line = tail[consumed:]
                self._answer_stream = None
                self._answer_tail_scan = None
            if self._answer_line is None:
                return
            rest = self._answer_line
            first, newline, following = rest.partition("\n")
            if not newline and not end_of_stream:
                return
            self._answer_line = None
            if _ANSWER_JSON_RE.search(first):
                # Drop only the duplicate line. A later line may share this token.
                rest = newline + following
            if not rest.strip() and not end_of_stream:
                self._answer_line = rest
                return
            self._answer_end = len(self._reply_chunks)
            if rest.strip():
                # Only restore the separator if something visible follows.
                self._answer_gap = rest[: _skip_ws(rest, 0)]
                self._print_streaming_text(rest, end_of_stream)

    def print_streaming_text(self, text_chunk: str, end_of_stream: bool = False):
        try:
            if self._answer_line is not None:
                self._answer_line += text_chunk or ""
            elif self._answer_stream is None:
                self._print_streaming_text(text_chunk, end_of_stream)
            else:
                self._emit_answer_text(self._answer_stream.feed(text_chunk or ""))

            # An inline second answer is a duplicate, so wait for the end
            # of that line. Prose on a fresh line can stream immediately.
            if end_of_stream or "\n" in (self._answer_line or text_chunk or ""):
                self._consume_answer_tail(end_of_stream)
        finally:
            if end_of_stream:
                self._answer_stream = None
                self._answer_tail_scan = None
                self._answer_line = None
                self.streamed_json_answer = None
                if self._answer_start is not None and self._answer_end is not None:
                    body = "".join(
                        self._reply_chunks[self._answer_start : self._answer_end]
                    )
                    self.delivered_answer = "".join(self._reply_chunks)
                    self.streamed_json_answer = (body, self.delivered_answer)
                self._reset_reply_state()

    def _hold_fenced_json(self, text: str, end_of_stream: bool) -> str:
        """A second call can turn the first into an example. Wait for that choice."""
        held = self._fenced_json
        shown = 0
        if held:
            held.parts.append(text)
            if not end_of_stream:
                if held.tail is None:
                    return ""  # A complete call still needs the parser's final choice.
                probe = held.tail + text
                if "```" not in probe:
                    held.tail = probe[-2:]
                    return held.progress(text)
            text = raw = "".join(held.parts)
            self._fenced_json = None
            shown = held.shown
        else:
            raw = self._markup_pending + text
            if (
                "```" not in raw
                or self._markup_close
                or self._unfenced_tool_seen
                or self._answer_end == len(self._reply_chunks)
            ):
                return text
        if not held or not end_of_stream:
            pos = 0
            narrated = bool(self._reply_chunks)
            thinking = self._in_thinking
            fence, line_start = self._fence_at(self._answer_gap + self._stream_buffer)
            # Markup filtering may have delayed a complete closing marker.
            # Only a partial marker can open a new block on the next token.
            skip = 3 if not held and self._markup_pending.startswith("```") else 0
            for marker in _BACKTICKS.finditer(raw, skip):
                start = marker.start()
                if start < pos:
                    continue
                prefix = raw[pos:start]
                narrated = narrated or bool(prefix.strip())
                thinking = thinking and THINK_CLOSE not in prefix
                fence, line_start = _fence_after(prefix, fence, line_start)
                pos = start
                if not (held and start == 0) and (fence or thinking or not narrated):
                    continue
                close = raw.find("```", marker.end())
                if (
                    close != -1
                    and not end_of_stream
                    and not _FencedReply.may_call(raw[start : close + 3])
                ):
                    pos = close + 3
                    fence, line_start = None, False
                    continue
                self._markup_pending = ""
                text = raw[start:]
                if start:
                    # We already matched these fences, including the close
                    # of a script whose opening lines may have been emitted.
                    self._emit_streaming_chunk(raw[shown:start], False)
                    shown = 0
                    if self._answer_stream is not None or self._answer_line is not None:
                        self.print_streaming_text(text)
                        return ""
                    if self._unfenced_tool_seen or self._answer_end == len(
                        self._reply_chunks
                    ):
                        return text
                if not end_of_stream:
                    self._fenced_json = _FencedReply(text, close != -1, shown)
                    return "" if close != -1 else self._fenced_json.progress(text)
                break
            else:
                return text[shown:]
        if '"tool"' in text:
            from gaia.agents.base.agent import Agent

            span = Agent.embedded_tool_candidates(text).single_fence
            if span:
                start, brace, end = span
                # An ordinary config can have a "tool" setting. Apply the
                # same protocol checks as for JSON outside Markdown.
                obj = text[brace:end]
                if _parse_envelope(obj) is None and not _is_malformed_envelope(
                    obj, _ENVELOPE_LEAD_RE.match(obj)
                ):
                    return text[shown:]
                # The selected object may be nested. Remove through its
                # closing fence, preserving later blank lines and indentation.
                close = _TOOL_FENCE_END.search(text, end)
                # An unpaired inline mention ("Use ``` to fence.") may
                # precede a separate call. Keep the words on its own line.
                if close is None and not shown and not self._raw_line_start:
                    first_line = text.find("\n", start, brace)
                    if (
                        first_line != -1
                        and text.startswith(("``` ", "```\t"), start)
                        and "{" not in text[start:first_line]
                        and not text[first_line:brace].strip()
                    ):
                        return text[: first_line + 1] + text[end:]
                if shown > start:
                    # A script may contain a later call. Close the visible
                    # example without ever streaming the call's arguments.
                    return text[close.start() :] if close else "```"
                return text[shown:start] + text[close.end() if close else end :]
        return text[shown:]

    def _print_streaming_text(self, text_chunk: str, end_of_stream: bool) -> None:
        text_chunk = self._hold_fenced_json(text_chunk or "", end_of_stream)
        self._emit_streaming_chunk(text_chunk, end_of_stream)

    def _emit_streaming_chunk(self, text_chunk: str, end_of_stream: bool) -> None:
        # A model can send reasoning or a line of prose and an answer in one
        # token. Filter the prefix first so '<', backticks and tag examples in
        # the JSON string go straight to the decoder, even across a split.
        if (
            text_chunk
            and "{" in text_chunk
            and self._markup_close is None
            and self._envelope_scan is None
            and not self._stream_buffer.strip()
            and self._shown_fence is None
        ):
            raw = self._markup_pending + text_chunk
            boundary = _AFTER_PROLOGUE.search(raw)
            if boundary and not raw.lstrip().startswith(("{", "```")):
                start = boundary.end()
                if (
                    self._fence_at(raw[:start])[0] is None
                    and _leading_envelope(raw[start:], False)[0] != _ENV_NONE
                ):
                    self._markup_pending = ""
                    self._print_streaming_text(raw[:start], False)
                    text_chunk = raw[start:]
        if text_chunk or (
            end_of_stream and (self._markup_pending or self._markup_close is not None)
        ):
            text_chunk = self._filter_tool_markup(text_chunk or "", end_of_stream)
        if text_chunk:
            # Buffer text to detect and suppress raw tool-call JSON that
            # LLMs sometimes emit as text content before the tool is invoked.
            self._stream_buffer += text_chunk

            # A thinking block after the answer must not expose the JSON
            # before it as ordinary text when both arrive in one token.
            if (
                not self._in_thinking
                and self._stream_buffer.lstrip().startswith(("{", "`"))
                and self._take_leading_envelopes(end_of_stream)
            ):
                return

            # ── Handle <think>...</think> blocks ──────────────────────
            # Route thinking content to thinking events, keep remainder
            # in buffer for normal tool-call filtering below.
            # Inside an open envelope a "<think>" is string content, and
            # searching a long held envelope on every token is quadratic.
            if self._envelope_scan is not None and not self._stream_buffer.startswith(
                self._envelope_head
            ):
                self._envelope_scan = None  # a cancelled stream left it behind
            while self._in_thinking or (
                self._envelope_scan is None
                and (
                    THINK_OPEN in self._stream_buffer
                    or (
                        not self._reply_saw_think and THINK_CLOSE in self._stream_buffer
                    )
                )
            ):
                if self._in_thinking:
                    # We're inside a thinking block — look for closing tag
                    close_idx = self._stream_buffer.find("</think>")
                    if close_idx >= 0:
                        thinking_text = self._stream_buffer[:close_idx]
                        # A closing piece continues the streamed words; keep its leading space.
                        thinking_text = (
                            thinking_text.rstrip()
                            if self._thinking_streamed
                            else thinking_text.strip()
                        )
                        self._thinking_streamed = False
                        if thinking_text:
                            self._emit({"type": "thinking", "content": thinking_text})
                        self._stream_buffer = self._stream_buffer[
                            close_idx + len("</think>") :
                        ]
                        self._in_thinking = False
                        continue  # Check for more <think> blocks
                    else:
                        # Still inside thinking — emit partial and wait
                        piece = self._stream_buffer
                        if not self._thinking_streamed:
                            piece = piece.lstrip()
                        if piece:
                            self._emit({"type": "thinking", "content": piece})
                            self._thinking_streamed = True
                        self._stream_buffer = ""
                        return
                elif not self._reply_saw_think and has_lone_close(self._stream_buffer):
                    head, _, self._stream_buffer = self._stream_buffer.partition(
                        THINK_CLOSE
                    )
                    self._retract_as_reasoning(head)
                    continue
                else:
                    # Not in thinking — look for opening tag
                    open_idx = self._stream_buffer.find("<think>")
                    if open_idx >= 0:
                        self._reply_saw_think = True
                        # Emit any text before <think> as regular content,
                        # stripping thought/tool-call JSON artifacts that the
                        # model sometimes outputs before its think block.
                        before = self._stream_buffer[:open_idx]
                        before = _THOUGHT_JSON_SUB_RE.sub("", before)
                        before = _TOOL_CALL_JSON_SUB_RE.sub("", before)
                        if before.strip() or (
                            before and self._reply_chunks and not self._json_filtered
                        ):
                            self._json_filtered = False
                            self._emit({"type": "chunk", "content": before})
                        else:
                            self._json_filtered = True
                        self._stream_buffer = self._stream_buffer[
                            open_idx + len("<think>") :
                        ]
                        self._in_thinking = True
                        # Inline <think> carries no word count, but it does
                        # prove the model has moved on from reading the prompt.
                        self.report_phase("reasoning", REASONING_LINE)
                        continue
                    else:
                        break  # No more <think> tags

            # If buffer is empty after thinking extraction, nothing left to do
            if self._take_leading_envelopes(end_of_stream):
                return
            if not self._stream_buffer:
                return

            stripped = self._stream_buffer.strip()

            # The loose JSON checks below must respect the same fences as
            # the envelope scanner, including a fence opened in this token.
            brace = self._stream_buffer.find("{")
            if (
                brace >= 0
                and self._fence_at(self._stream_buffer[:brace])[0] is not None
            ):
                self._json_filtered = False
                self._emit({"type": "chunk", "content": self._stream_buffer})
                self._stream_buffer = ""
                return

            # Case 0: Buffer starts with "{" — hold until we can identify the
            # JSON type (tool call vs final answer).  The LLM outputs either
            # {"tool": ..., "tool_args": {...}} or {"thought": ..., "answer": ...}.
            # We MUST see "tool" or "answer" before routing to Case 1/1b.
            # Releasing early (e.g., on "thought") causes partial JSON to leak
            # as text chunks and then get stripped by _THOUGHT_JSON_SUB_RE,
            # producing an empty response.
            # Hold limit: 8 KB for proper JSON objects ({"...}), 30 bytes for
            # curly braces in plain text (e.g. "Use {var} in your code").
            _looks_like_json_obj = bool(re.match(r'^\{\s*"', stripped))
            _hold_limit = 8192 if _looks_like_json_obj else 30
            if (
                stripped.startswith("{")
                and '"tool"' not in stripped
                and '"answer"' not in stripped
                and not end_of_stream
                and len(stripped) < _hold_limit
            ):
                return  # Wait for more tokens

            # Case 1: Buffer starts with "{" and has "tool" — pure JSON accumulation
            if stripped.startswith("{") and '"tool"' in stripped:
                if len(self._stream_buffer) > 2048:
                    self._emit({"type": "chunk", "content": self._stream_buffer})
                    self._stream_buffer = ""
                    self._json_filtered = False
                    return
                if stripped.endswith("}"):
                    if _TOOL_CALL_JSON_RE.match(stripped):
                        logger.debug("Filtered tool-call JSON: %s", stripped[:100])
                        self._stream_buffer = ""
                        self._json_filtered = True
                        return
                    # Also handle compound patterns where "tool"/"tool_args" are
                    # preceded by "thought"/"goal" keys, e.g.:
                    #   {"thought": "...", "goal": "...", "tool": "x", "tool_args": {...}}
                    cleaned = _TOOL_CALL_JSON_SUB_RE.sub("", stripped)
                    cleaned = _THOUGHT_JSON_SUB_RE.sub("", cleaned).strip()
                    if not cleaned:
                        logger.debug(
                            "Filtered compound tool-call JSON: %s", stripped[:100]
                        )
                        self._stream_buffer = ""
                        return
                    self._emit({"type": "chunk", "content": cleaned})
                    self._stream_buffer = ""
                    self._json_filtered = False
                # If end_of_stream, fall through to the flush block below
                # instead of returning (otherwise the buffer is never flushed).
                if not end_of_stream:
                    return

            # Case 1b: Buffer starts with "{" and has "answer" — raw JSON answer
            # The LLM sometimes emits {"answer": "..."} as the entire response.
            # Once the value's opening quote arrives, stream the decoded value.
            elif stripped.startswith("{") and '"answer"' in stripped:
                value_start = json_string_field_start(self._stream_buffer, "answer")
                if value_start is not None:
                    self._start_answer_stream(value_start)
                    return
                if len(self._stream_buffer) > 4096:
                    # Safety: don't buffer forever
                    self._stream_buffer = ""
                    self._json_filtered = True
                    return
                if not end_of_stream:
                    return

            # Case 2: Buffer has "answer" embedded after normal text
            # e.g., "...some text. {"answer": "duplicated text..."}"
            # Strip the JSON portion, emit only the text before it.
            elif '"answer"' in stripped and '{"answer"' in self._stream_buffer:
                json_idx = self._stream_buffer.find('{"answer"')
                if json_idx >= 0:
                    text_before = self._stream_buffer[:json_idx].rstrip()
                    if text_before:
                        self._emit({"type": "chunk", "content": text_before})
                    # Buffer the JSON part — discard when complete
                    json_part = self._stream_buffer[json_idx:]
                    json_stripped = json_part.strip()
                    if json_stripped.endswith("}"):
                        logger.debug(
                            "Filtered embedded answer JSON: %s", json_stripped[:100]
                        )
                        self._stream_buffer = ""
                        self._json_filtered = True
                    else:
                        self._stream_buffer = json_part  # Keep buffering
                    return

            # Case 3: Buffer has "tool" embedded after normal text (e.g., "I'll help.\n{"tool":...")
            # Suppress the planning text before the JSON (system prompt forbids pre-tool
            # reasoning text) and discard the tool-call JSON itself.
            elif '"tool"' in stripped and '{"tool"' in self._stream_buffer:
                json_idx = self._stream_buffer.find('{"tool"')
                if json_idx > 0:
                    # Suppress text_before — it's pre-tool planning text that the system
                    # prompt explicitly forbids ("NEVER output planning text before a tool call").
                    # The tool will execute and its result will be shown instead.
                    json_part = self._stream_buffer[json_idx:]
                    self._stream_buffer = json_part
                    # Check if the JSON part is complete
                    json_stripped = json_part.strip()
                    if json_stripped.endswith("}"):
                        if _TOOL_CALL_JSON_RE.match(json_stripped):
                            logger.debug(
                                "Filtered embedded tool-call JSON (and preceding planning text): %s",
                                json_stripped[:100],
                            )
                            self._stream_buffer = ""
                            self._json_filtered = True
                            return
                        # JSON didn't match tool-call pattern — emit it as content
                        self._emit({"type": "chunk", "content": json_part})
                        self._stream_buffer = ""
                        self._json_filtered = False
                    return

            # Case 3.5: Buffer contains "chunks" — RAG tool-result JSON leaking
            # into the response stream.  Strip it out and emit the clean text.
            elif '"chunks"' in stripped:
                cleaned = _RAG_RESULT_JSON_SUB_RE.sub("", self._stream_buffer).strip()
                if cleaned:
                    self._emit({"type": "chunk", "content": cleaned})
                self._stream_buffer = ""
                return

            # Not tool-call JSON — emit the buffered content.
            # Suppress bare closing-brace artifacts (e.g. "}" or "}}") that appear
            # immediately after a JSON block was filtered — these are structural
            # remnants of JSON wrappers, not real text content.
            if self._json_filtered and re.match(r"^[\s}]+$", stripped):
                logger.debug("Suppressed JSON artifact: %r", stripped)
                self._stream_buffer = ""
                return
            self._json_filtered = False
            self._emit({"type": "chunk", "content": self._stream_buffer})
            self._stream_buffer = ""

        if end_of_stream and self._stream_buffer:
            self._take_leading_envelopes(end_of_stream=True)
        if end_of_stream and self._stream_buffer:
            # Flush any remaining buffer at end of stream
            stripped = self._stream_buffer.strip()
            is_json_fragment = bool(re.match(r"^[\s}]+$", stripped))
            if (
                not _TOOL_CALL_JSON_RE.match(stripped)
                and not _ANSWER_JSON_RE.search(stripped)
                and not is_json_fragment
            ):
                self._emit({"type": "chunk", "content": self._stream_buffer})
            self._stream_buffer = ""

    def _retract_as_reasoning(self, head: str) -> None:
        """A lone ``</think>`` ended reasoning that streamed as answer text.

        Everything shown since the last tool call, plus *head*, goes to the
        thinking step; ``retracts_answer`` tells the consumer to drop it from
        the answer it has drawn so far.
        """
        self._reply_saw_think = True
        shown = self._text_since_tool
        reasoning = (shown + head).strip()
        if not reasoning:
            return
        event: Dict[str, Any] = {"type": "thinking", "content": reasoning}
        if shown:
            event["retracts_answer"] = True
        self._emit(event)

    def _emit_answer_text(self, text: str) -> None:
        if text:
            self.delivered_answer = (self.delivered_answer or "") + text
            self._emit({"type": "chunk", "content": text})

    # === Tool Confirmation (blocking) ===

    def insists_on_asking(self, tool_name: str, tool_args: Dict[str, Any]) -> bool:
        """True when this call must reach the prompt even if a grant covers it.

        Only the eval's scripted user insists: it has to see a call to decline
        it, and a skill grant would otherwise run ``pytest`` with nobody asked.
        """
        return scripted_user.declines(tool_name, tool_args)

    def note_call_args(self, tool_name: str, call_args: Dict[str, Any]) -> None:
        """Record what the model sent for the call the next prompt asks about.

        The prompt's arguments can carry what GAIA adds for display (the folder
        a shell call runs in, a risk note), so when they differ the
        ``permission_request`` also carries these as ``call_args``. Its only
        reader is ``CanonicalTranslator`` (the ``/query`` wire's ``args``); the
        Agent UI ignores it. Consumed by the next :meth:`confirm_tool_execution`,
        and only for the same tool.
        """
        self._noted_call = (tool_name, dict(call_args))

    def confirm_tool_execution(
        self,
        tool_name: str,
        tool_args: Dict[str, Any],
        timeout: Optional[float] = _USE_HANDLER_TIMEOUT,
    ) -> bool:
        """Block the agent thread until the user approves or denies a tool call.

        Emits a ``permission_request`` SSE event so the frontend can show a modal
        and waits for ``resolve_tool_confirmation()``. Returns ``True`` if the
        user allows, ``False`` otherwise.

        *timeout* defaults to ``self.confirm_timeout_seconds``. ``None`` waits
        indefinitely and no host sets it: a prompt the user never saw then
        produces a turn nothing can end, which is worse than either answer. A
        host with a live decision channel gives itself a generous bound instead
        — long enough that reading is never a way to lose the call, finite so
        the turn always ends saying why. Expiry denies; it never approves.

        The wait is interruptible either way — ``cancelled`` breaks the loop, so
        Ctrl+C and a closed stdin both end the run before any bound is reached.
        """
        if timeout is _USE_HANDLER_TIMEOUT:
            timeout = self.confirm_timeout_seconds
        self._answered_prompt = None
        noted, self._noted_call = self._noted_call, None
        call_args = noted[1] if noted is not None and noted[0] == tool_name else None

        # A call only a person may approve: pre-approval never answers it.
        needs_person = (
            isinstance(tool_args, dict) and tool_args.get(NEEDS_PERSON_ARG) is True
        )
        if needs_person:
            tool_args = {k: v for k, v in tool_args.items() if k != NEEDS_PERSON_ARG}
            if not self.answers_confirmations:
                return self.deny_tool_execution(
                    tool_name,
                    f"'{tool_name}' needs your approval and nobody can answer on "
                    "this run. Start the request from the GAIA terminal UI or "
                    "Agent UI to approve it there.",
                    unattended=True,
                )

        # A re-run of a call the user declined (#9855). What the card says is
        # not an argument of the call, so it is lifted off ``args`` here and put
        # on the request, where the front-end shows it as the card's own text.
        # ``args`` is the caller's own dict: the agent builds it fresh for this
        # call, as every other caller does, so taking the key off it is safe.
        rerun_question: Optional[str] = None
        if isinstance(tool_args, dict) and RERUN_QUESTION_ARG in tool_args:
            rerun_question = str(tool_args.pop(RERUN_QUESTION_ARG) or "") or None

        # Before auto-approve: the eval runs with it on, and this is its only no.
        # take_decline spends a limited script's one decline; a later re-ask
        # of the same call then reaches the normal approval path below.
        if scripted_user.take_decline(tool_name, tool_args):
            self._emit(
                {
                    "type": "tool_confirm_denied",
                    "tool": tool_name,
                    "reason": "scripted_user",
                    "message": user_denial_message(tool_name),
                }
            )
            logger.info("Scripted eval user declined '%s'", tool_name)
            return self.deny_tool_execution(tool_name, user_denial_message(tool_name))

        # Full access and prior "always" grants are checked before anything is
        # emitted: neither has a question to ask, so putting a modal up would be
        # theatre. Checked per call, so toggling full access mid-run takes effect on
        # the very next gated tool.
        # Pre-approval answers tool prompts; only full access widens the file scope.
        widens_scope = tool_name == PATH_ACCESS_PROMPT_TOOL and not self.full_access
        if (
            self.auto_approve_confirmations_enabled()
            and not widens_scope
            and not needs_person
        ):
            self.log_auto_approval(tool_name)
            self._emit(
                {
                    "type": "status",
                    "status": "warning",
                    "message": unasked_notice("full_access", tool_name, tool_args),
                    # A mark on the call's own step, not a row of its own.
                    "auto_approved": {"action": tool_name, "mode": "full_access"},
                }
            )
            return True

        if self.edit_is_auto_accepted(tool_name, tool_args):
            self._last_denial = None
            mode = "Accept edits" if self.accept_edits else "Workspace access"
            notice_mode = "accept_edits" if self.accept_edits else "workspace_access"
            logger.info("%s ran '%s' inside the workspace", mode, tool_name)
            # Workspace has its own summary chip. Keep its notice in the
            # transcript instead of attaching an Accept edits shield.
            notice: Dict[str, Any] = {
                "type": "status",
                "status": "info" if self.accept_edits else "warning",
                "message": unasked_notice(notice_mode, tool_name, tool_args),
            }
            if self.accept_edits:
                notice["auto_approved"] = {"action": tool_name, "mode": notice_mode}
            self._emit(notice)
            return True

        # A grant never answers a call only a person may approve.
        if (
            not needs_person
            and rerun_question is None
            and self.call_is_granted(tool_name, tool_args)
        ):
            self._last_denial = None
            logger.info(
                "Confirmation-gated call to '%s' pre-approved for this session "
                "by the user",
                tool_name,
            )
            return True

        # Auto: run what the check clears, and say why on the prompt otherwise.
        auto_fields: Dict[str, str] = {}
        if not needs_person and rerun_question is None:
            verdict = self.auto_verdict(
                tool_name, tool_args, call_risk(tool_name, tool_args)
            )
            if verdict is not None and verdict.allow:
                self.note_auto_ran(tool_name, tool_args)
                return True
            if verdict is not None:
                auto_fields = verdict.prompt_fields()

        # gaia -p: deny and let the agent go on, as the in-process console does.
        if self.nobody_answers and self.approval_surface == "cli":
            reason = unattended_denial_message(tool_name, "cli")
            self._emit(
                {
                    "type": "tool_confirm_denied",
                    "tool": tool_name,
                    "reason": "unattended",
                    "message": reason,
                }
            )
            return self.deny_tool_execution(tool_name, reason, unattended=True)

        # Background mode: immediately deny — no semaphore hold, no waiting.
        if self.background_mode:
            unattended_message = (
                f"'{tool_name}' requires live user approval and cannot run "
                "unattended. Use request_user_input() to notify the user, "
                "then retry in a subsequent turn."
            )
            self._emit(
                {
                    "type": "tool_confirm_denied",
                    "tool": tool_name,
                    "reason": "unattended",
                    "message": unattended_message,
                }
            )
            logger.info(
                "Background mode: immediately denied confirmation for '%s'", tool_name
            )
            self._last_denial = Denial(tool_name, unattended_message, unattended=True)
            return False

        confirm_id = str(uuid.uuid4())
        with self._confirm_lock:
            self._confirm_event = threading.Event()
            self._confirm_result = False
            self._confirm_timed_out = False
            self._confirm_id = confirm_id
            self._confirm_tool = tool_name
            self._confirm_args = tool_args if isinstance(tool_args, dict) else {}
            self._confirm_once_only = rerun_question is not None
        self._last_denial = None

        request: Dict[str, Any] = {
            "type": "permission_request",
            "tool": tool_name,
            # The tool in plain words, for the question; ``tool`` stays the id.
            "tool_label": tool_phrase(tool_name),
            "args": tool_args,
            "confirm_id": confirm_id,
        }
        # Which connector an MCP tool belongs to, so the card can name it
        # rather than repeat the packed registry id.
        request.update(_mcp_identity(tool_name))
        if call_args is not None and call_args != tool_args:
            request["call_args"] = call_args
        if rerun_question is not None:
            # The card says what was declined and what is stopped, and that the
            # answer is a person's: a grant or Full access cannot give it.
            request["rerun_question"] = rerun_question
            request["needs_person"] = True
        # Present only when an "always" answer would create a grant, and it
        # names exactly what that grant covers. A front-end must not offer the
        # choice without it: an unqualified "always" is read as far broader
        # than the invocation-scoped grant actually on offer. A re-run of a
        # call the user just declined is approved once or not at all, so it
        # is never on offer there.
        scope = (
            None if rerun_question is not None else grant_scope(tool_name, tool_args)
        )
        if scope is not None:
            request["always_scope"] = scope.label
            # ``always_scope`` is matched as-is by the MCP control; this is its wording.
            always_label = scope.phrase or grant_phrase(tool_name, scope.subject)
            if always_label:
                request["always_label"] = always_label
        # What this call does — `pytest` is not `rm -rf` — so the prompt's label
        # is earned by the command, not by the tool's worst case.
        risk = call_risk(tool_name, tool_args)
        if risk is not None:
            request["risk"] = risk
        request.update(auto_fields)
        # Advertised only when it is real. A front-end told "60 s" that then
        # never expires runs a countdown to nothing; one told nothing correctly
        # renders a prompt that waits.
        if timeout is not None:
            request["timeout_seconds"] = timeout
            request["expires_at"] = time.time() + timeout
        self._emit(request)

        # Poll in short intervals so cancellation is detected promptly.
        deadline = None if timeout is None else time.monotonic() + timeout
        answered = False
        with self._away_from_model():
            while deadline is None or time.monotonic() < deadline:
                if self.cancelled.is_set():
                    break
                if self._confirm_event.wait(timeout=0.5):
                    answered = True
                    break
        if self.cancelled.is_set():
            self._clear_pending_confirmation()
            self._last_denial = Denial(
                tool_name,
                f"Confirmation for '{tool_name}' was abandoned: the run was "
                "cancelled before the user answered.",
                unattended=True,
            )
            return False

        if not answered:
            self._emit(
                {
                    "type": "permission_resolved",
                    "confirm_id": confirm_id,
                    "approved": False,
                    "timed_out": True,
                }
            )
            self._emit(
                {
                    "type": "status",
                    "status": "warning",
                    "message": f"Confirmation for '{tool_name}' timed out ({timeout:g} s). Execution denied.",
                }
            )
            logger.warning("Tool confirmation timed out for '%s'", tool_name)
            self._clear_pending_confirmation()
            self._last_denial = Denial(
                tool_name,
                timeout_denial_message(tool_name, f"{timeout:g} s"),
                timed_out=True,
            )
            return False

        result = self._confirm_result
        timed_out = self._confirm_timed_out
        self._clear_pending_confirmation()
        if not timed_out:
            self.note_prompt_answered(tool_name)
        if timed_out:
            # The client's own clock ran out and it said so: a timeout, never
            # "the user denied it".
            self._last_denial = Denial(
                tool_name,
                timeout_denial_message(tool_name, "the time allowed"),
                timed_out=True,
            )
        elif not result:
            self._last_denial = Denial(
                tool_name,
                user_denial_message(tool_name),
            )
        return result

    def auto_verdict(
        self,
        tool_name: str,
        tool_args: Any,
        risk: Optional[str] = None,
        truncated: bool = False,
    ) -> Any:
        """Auto's :class:`~gaia.ui.auto_mode.Verdict` on a call; None when Auto is off.

        *truncated* says the arguments were cut short before they arrived.
        """
        if not self.auto_mode:
            return None
        reviewer = self.auto_reviewer
        if reviewer is None:
            from gaia.ui.auto_mode import Verdict

            return Verdict(
                False, "Auto mode can't check actions in this run.", code="no_model"
            )
        args = tool_args if isinstance(tool_args, dict) else {}
        checking = False

        def on_check() -> None:
            nonlocal checking
            checking = True
            self.report_phase(AUTO_CHECK_PHASE, "Checking whether this needs your OK…")

        try:
            verdict = reviewer.review(
                tool_name,
                args,
                risk,
                truncated=truncated,
                on_check=on_check,
                stopped=self.cancelled.is_set,
            )
        finally:
            if checking:
                # Whatever was decided, the live line goes back to the step itself.
                self.report_phase(AUTO_CHECKED_PHASE, derive_narration(tool_name, args))
        # The check takes seconds; a switch to a mode that asks counts at once.
        return verdict if self.auto_mode or self.full_access else None

    def note_auto_ran(self, tool_name: str, tool_args: Any) -> None:
        """Say in the activity that Auto ran a gated call without asking.

        A warning, like Full access's line, so the turn's saved record keeps it.
        """
        self._last_denial = None
        self._emit(
            {
                "type": "status",
                "status": "warning",
                "message": (
                    "Auto mode is on, so GAIA didn't ask first. "
                    f"{derive_narration(tool_name, tool_args)}"
                ),
            }
        )

    def waiting_on(self) -> Optional[str]:
        """``"permission"`` or ``"question"`` while the turn is paused on the user.

        An answered prompt no longer counts, even while the turn waits in line
        to get back on the model.
        """
        with self._confirm_lock:
            unanswered = self._confirm_event is None or not self._confirm_event.is_set()
            if (
                self._confirm_id is not None and unanswered
            ) or self._relay_confirm_id is not None:
                return "permission"
        with self._user_input_lock:
            if self._relay_question_id is not None or any(
                not evt.is_set() for evt in self._user_input_events.values()
            ):
                return "question"
        return None

    @contextmanager
    def _away_from_model(self) -> Iterator[None]:
        """Let other chats use the model while this turn waits on the user.

        On the way back the turn retakes the model at the front of the line,
        and a Stop while it waits there ends the turn.
        """
        if not self.step_away_from_model():
            yield
            return
        try:
            yield
        finally:
            self.come_back_to_model()

    def step_away_from_model(self) -> bool:
        """Give the model to other chats while the turn waits on the user.

        Returns whether it was given up, i.e. whether
        :meth:`come_back_to_model` must follow once the wait ends.
        """
        slot = self.turn_slot
        try:
            return slot is not None and slot.step_away()
        except TimeoutError:
            # The hand-back may still run later; never use the model unheld.
            logger.error("Could not give the model up while waiting; stopping the turn")
            self.cancelled.set()
            return False

    def come_back_to_model(self) -> Optional[bool]:
        """Retake the model at the front of the line after a wait on the user.

        Returns ``True`` when the turn may continue, ``None`` for an ordinary
        user Stop, and ``False`` after it emitted a named terminal retake error.
        This lets a relayed sidecar preserve that error instead of overwriting
        it with ``Cancelled.``.
        """
        if self.cancelled.is_set():
            return None
        if not self.turn_slot.come_back(self.cancelled):
            if self.cancelled.is_set():
                return None
            # Not a Stop: the turn ended (cleanup or shutdown) while it waited in line.
            logger.warning(
                "Turn ended while waiting to retake the model after the user "
                "answered; the approved step did not run"
            )
            self._emit(
                {
                    "type": "agent_error",
                    "content": (MODEL_RETAKE_FAILED_MESSAGE),
                    "fatal": True,
                }
            )
            self.cancelled.set()
            return False
        elif not self.cancelled.is_set() and self.on_model_regained is not None:
            try:
                self.on_model_regained()
            except Exception as exc:  # pylint: disable=broad-except
                # The model the turn needs is gone and can't be loaded:
                # end the turn before the approved tool runs, and say why.
                logger.error("Model check after the user answered failed: %s", exc)
                self._emit(
                    {"type": "agent_error", "content": plain_error(exc), "fatal": True}
                )
                self.cancelled.set()
                return False
        return None if self.cancelled.is_set() else True

    def _clear_pending_confirmation(self) -> None:
        """Drop the live prompt's slot so a later answer cannot resolve it."""
        with self._confirm_lock:
            self._confirm_id = None
            self._confirm_event = None
            self._confirm_tool = None
            self._confirm_args = None
            self._confirm_once_only = False

    def print_policy_alert(
        self,
        tool_name: str,
        decision: str,
        reason: str,
        rule_ids: List[str],
        policy_version: str,
        receipt_id: Optional[str] = None,
    ) -> None:
        """Emit a policy alert event for a governance-blocked tool call."""
        event: Dict[str, Any] = {
            "type": "policy_alert",
            "tool": tool_name,
            "decision": decision,
            "reason": reason,
            "rule_ids": list(rule_ids),
            "policy_version": policy_version,
        }
        if receipt_id is not None:
            event["receipt_id"] = receipt_id
        self._emit(event)

    def resolve_tool_confirmation(
        self,
        approved: bool,
        always: bool = False,
        confirm_id: Optional[str] = None,
        timed_out: bool = False,
    ) -> bool:
        """Unblock the agent thread waiting in ``confirm_tool_execution()``.

        Called by the ``POST /api/chat/confirm-tool`` HTTP endpoint and by the
        TUI's stdio control channel. Returns ``False`` if there is no pending
        confirmation request.

        *always* grants the pending tool for the rest of the session, so this
        prompt and every later one for the same tool are approved — the grant
        the terminal prompt's ``[a]lways for this tool`` already makes.

        *timed_out* marks a denial the client made because nobody answered in
        time, so the agent reports a timeout rather than a refusal.

        *confirm_id*, when given, must match the live prompt. A decision typed
        against a prompt that has since expired or been replaced is dropped
        rather than applied to whatever is on screen now — the difference
        between approving what you read and approving what arrived while you
        were reading.
        """
        with self._confirm_lock:
            if confirm_id is not None and confirm_id != self._confirm_id:
                logger.warning(
                    "Dropped a tool decision for confirm_id %s: the live prompt "
                    "is %s",
                    confirm_id,
                    self._confirm_id,
                )
                return False
            if self._confirm_event is None:
                # Nothing is waiting: the next prompt starts a fresh slot, so an
                # answer recorded here would be reported delivered and then lost.
                return False
            if self._confirm_event.is_set():
                # Answered already: a second answer must not overwrite the first.
                return False
            if always and self._confirm_tool:
                self.grant_call_for_session(self._confirm_tool, self._confirm_args)
            resolved_id = self._confirm_id
            approved_result = (approved or always) and not timed_out
            self._confirm_result = approved_result
            self._confirm_timed_out = timed_out
            self._confirm_event.set()
        if resolved_id is not None:
            self._emit(
                {
                    "type": "permission_resolved",
                    "confirm_id": resolved_id,
                    "approved": approved_result,
                }
            )
        return True

    def close_active_relay_response(self) -> None:
        """Force-close a live email-relay HTTP response, if any (#2109).

        A between-events ``cancelled`` check alone cannot interrupt a relay
        worker thread parked in a blocking socket read — this is the other
        half of that seam: called from the cancel path (both the explicit
        ``/api/chat/cancel`` endpoint and the streaming generator's orphan
        cleanup) right after ``cancelled.set()``.

        The unblocking MUST go through ``socket.shutdown()``, not
        ``resp.close()``: CPython's buffered reader holds its internal lock
        for the whole blocking ``read()``, and ``close()`` waits on that same
        lock — so a cross-thread ``close()`` blocks until the read returns on
        its own (proven by the real-socket test in
        ``tests/unit/test_sidecar_proxy.py``). ``shutdown()`` bypasses
        the file-object layer entirely and wakes the parked ``recv``
        immediately; the relay's stream generator then closes the response
        itself on the way out. ``resp.close()`` remains only as the fallback
        when no underlying socket can be found (e.g. mocked responses).
        """
        resp = self.active_relay_response
        if resp is None:
            return
        sock = _peel_response_socket(resp)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
                if os.name == "nt":
                    # Windows' select() ignores a local shutdown; only closing the
                    # handle wakes it. detach() leaves the object at fd -1.
                    socket.close(sock.detach())
                return  # reader wakes promptly; the stream owner closes resp
            except OSError:
                logger.debug(
                    "email relay: socket shutdown failed; falling back to close",
                    exc_info=True,
                )
        try:
            resp.close()
        except Exception:  # noqa: BLE001 - best-effort cleanup, never fatal
            logger.debug("email relay: failed to close active response", exc_info=True)

    def tool_running(self) -> bool:
        """True from a tool's start until its result or end."""
        return self._tool_start_time is not None

    def awaiting_user_input(self) -> bool:
        """True while a question or a tool confirmation is waiting on the user."""
        if self._confirm_id is not None or self._relay_confirm_id is not None:
            return True
        with self._user_input_lock:
            return bool(self._user_input_queue) or self._relay_question_id is not None

    def request_user_input_blocking(
        self,
        message: str,
        choices: Optional[List[str]] = None,
        default_if_no_response: Optional[str] = None,
        timeout_seconds: int = 300,
        continue_if_no_response: bool = True,
        options: Optional[List[Dict[str, Any]]] = None,
        allow_free_text: bool = True,
        sensitive: bool = False,
    ) -> str:
        """Ask the user a question and block until a response arrives or timeout.

        Emits a ``user_input_request`` SSE event.  In background mode the request
        is still emitted (so it appears in the Goals dashboard), but returns
        ``"__NO_RESPONSE__"`` immediately instead of blocking.

        ``choices`` is the flat list of answer strings.  ``options`` is the
        richer form — ``[{"value", "label", "description"}, ...]`` — for surfaces
        that render a labelled picker; a bare yes/no cannot express "Gmail or
        Outlook?".  Both may be supplied; a surface that only understands
        ``choices`` keeps working unchanged.  ``sensitive`` tells the surface the
        answer is a credential, so it masks the typed characters — asking for an
        OAuth client secret with no way to say "this is a secret" is a defect,
        not a styling preference.

        Returns:
            User's response string, the chosen option, the default value on
            timeout, or ``"__NO_RESPONSE__"`` when no default is provided and
            the timeout expires.  Never returns empty string.
        """
        if not self.answers_questions:
            logger.info("Question not asked: this transport cannot return an answer")
            return (
                default_if_no_response
                if default_if_no_response is not None
                else "__NO_RESPONSE__"
            )

        request_id = str(uuid.uuid4())
        timeout_seconds = max(10, timeout_seconds)  # floor: 10 seconds

        # Register BEFORE emitting, mirroring confirm_tool_execution: a fast
        # client can answer before this thread reaches the registration, and
        # resolve_user_input would then reject a perfectly good answer.
        evt: Optional[threading.Event] = None
        if not self.background_mode:
            evt = threading.Event()
            with self._user_input_lock:
                self._user_input_events[request_id] = evt
                self._user_input_queue.append(request_id)

        self._emit(
            {
                "type": "user_input_request",
                "request_id": request_id,
                "message": message,
                "choices": choices or [],
                "options": options or [],
                "allow_free_text": bool(allow_free_text),
                "sensitive": bool(sensitive),
                "timeout_seconds": timeout_seconds,
                "continue_if_no_response": continue_if_no_response,
            }
        )

        if evt is not None and scripted_user.active():
            # The scripted eval user never answers: release the slot at once.
            with self._user_input_lock:
                self._user_input_queue = deque(
                    rid for rid in self._user_input_queue if rid != request_id
                )
                self._user_input_events.pop(request_id, None)
            evt = None

        if evt is None:
            # Background mode or the scripted user: nobody will answer.  Return
            # the sentinel so the caller can decide whether to proceed or retry.
            return (
                default_if_no_response
                if default_if_no_response is not None
                else "__NO_RESPONSE__"
            )

        # Block until resolved or timeout
        deadline = time.monotonic() + timeout_seconds
        with self._away_from_model():
            while time.monotonic() < deadline:
                if self.cancelled.is_set():
                    break
                if evt.wait(timeout=0.5):
                    break

        # Clean up. Under the lock and as one step, so a resolve landing at the
        # deadline either wins outright or is rejected — never accepted into a
        # slot this thread is about to drop.
        with self._user_input_lock:
            self._user_input_queue = deque(
                rid for rid in self._user_input_queue if rid != request_id
            )
            self._user_input_events.pop(request_id, None)
            response = self._user_input_results.pop(request_id, None)

        if response is not None:
            return response
        if default_if_no_response is not None:
            return default_if_no_response
        if not continue_if_no_response:
            # Signal loop to pause
            if self.loop_state_directive is None:
                self.loop_state_directive = {
                    "directive": "paused",
                    "reason": "User input timed out and continue_if_no_response=False",
                    "wake_in_seconds": 0,
                }
        return "__NO_RESPONSE__"

    def resolve_user_input(self, request_id: str, response: str) -> bool:
        """Unblock a pending ``request_user_input_blocking()`` call.

        Called by ``POST /api/chat/user-input`` and by a sidecar's
        ``POST /v1/<agent>/query/{run_id}/respond``.  Returns ``False`` if no
        request with that ID is pending, so the caller can answer 409 rather
        than report an accepted answer nothing will read.
        """
        with self._user_input_lock:
            evt = self._user_input_events.get(request_id)
            if evt is None:
                return False
            self._user_input_results[request_id] = response
            evt.set()
        self._heard_from_user(response)
        return True

    def resolve_relay_input(self, request_id: str, value: str) -> bool:
        """Deliver an answer to a pending ``needs_input`` question on an
        in-flight email-relay run (#2595). Returns ``False`` when there is no
        active relay run to answer (already finished, or never one) so the
        caller can 404 rather than report an accepted answer nothing reads.
        Any sidecar rejection (e.g. the question is no longer pending)
        propagates as :class:`~gaia.daemon.sidecars.errors.SidecarError` —
        never swallowed.
        """
        proxy = self.active_relay_proxy
        run_id = self.active_relay_run_id
        if proxy is None or run_id is None:
            return False
        proxy.respond_query(run_id, request_id, value)
        with self._user_input_lock:
            # A newer question may already be pending; only this one is answered.
            if self._relay_question_id == request_id:
                self._relay_question_id = None
        self._heard_from_user(value)
        return True

    def _heard_from_user(self, text: Any) -> None:
        # An answer mid-turn is the user's own words: Auto's check reads it too.
        reviewer = self.auto_reviewer
        if reviewer is not None and isinstance(text, str):
            reviewer.heard(text)

    def set_relay_question(self, request_id: Optional[str]) -> None:
        """Record (or clear, with ``None``) the relayed question now pending."""
        with self._user_input_lock:
            self._relay_question_id = request_id

    def set_relay_confirmation(
        self,
        confirm_id: Optional[str],
        always_scope: Optional[str] = None,
        path_access: Optional[List[str]] = None,
        tool: Optional[str] = None,
        always_label: Optional[str] = None,
        changes_scope: Optional[str] = None,
        warned: bool = False,
        always_key: Optional[str] = None,
        skill: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Record (or clear, with ``None``) the sidecar prompt now pending.

        *always_scope* is what an "always" answer grants, when one is offered,
        and *always_label* its wording. *tool* is the sidecar's own name for the
        call, which a grant saved for every chat is matched on.
        *path_access* is the paths a path-access prompt asks to open, and
        *changes_scope* the wider "always" the same prompt offers, if any.
        *warned* says it carries a risk note, so no saved grant answers it.
        *always_key* names the call exactly where *always_scope* is only wording,
        and *skill* is the added skill the command belongs to.
        """
        with self._confirm_lock:
            self._relay_confirm_id = confirm_id
            self._relay_always_scope = always_scope if confirm_id else None
            self._relay_path_access = tuple(path_access or ()) if confirm_id else ()
            self._relay_tool = tool if confirm_id else None
            self._relay_always_label = always_label if confirm_id else None
            self._relay_changes_scope = changes_scope if confirm_id else None
            self._relay_warned = warned if confirm_id else False
            self._relay_always_key = always_key if confirm_id else None
            self._relay_skill = skill if confirm_id else None
            if self._relay_confirm_timer is not None:
                self._relay_confirm_timer.cancel()
                self._relay_confirm_timer = None
            # The sidecar's own bound is only a backstop; this is the one the card shows.
            timeout = self.confirm_timeout_seconds
            if confirm_id and timeout is not None:
                timer = threading.Timer(
                    timeout, self._expire_relay_confirmation, args=(confirm_id,)
                )
                timer.daemon = True
                timer.start()
                self._relay_confirm_timer = timer

    def _expire_relay_confirmation(self, confirm_id: str) -> None:
        """Tell the sidecar nobody answered *confirm_id* in time."""
        from gaia.daemon.sidecars.errors import SidecarError

        try:
            self.resolve_relay_confirmation(False, confirm_id, timed_out=True)
        except SidecarError as exc:
            logger.warning(
                "Could not tell the sidecar that prompt %s timed out: %s",
                confirm_id,
                exc,
            )

    def relay_confirmation_pending(self, confirm_id: Optional[str] = None) -> bool:
        """Whether a sidecar prompt is pending; *confirm_id* must be that one."""
        with self._confirm_lock:
            if confirm_id is not None:
                return confirm_id == self._relay_confirm_id
            return self._relay_confirm_id is not None

    def relay_always_scope(
        self, confirm_id: Optional[str], changes: bool = False
    ) -> Optional[str]:
        """What "always" grants on the pending prompt *confirm_id*, or None.

        *changes* asks for the wider answer the prompt also offers.
        """
        with self._confirm_lock:
            if not confirm_id or confirm_id != self._relay_confirm_id:
                return None
            return self._relay_changes_scope if changes else self._relay_always_scope

    def relay_saved_grant(
        self, confirm_id: Optional[str], changes: bool = False
    ) -> Optional[Tuple[str, str, str]]:
        """``(tool, scope, label)`` a grant for every chat would keep, or None.

        None unless *confirm_id* is the pending prompt and it offered "always".
        """
        with self._confirm_lock:
            if not confirm_id or confirm_id != self._relay_confirm_id:
                return None
            tool, scope = self._relay_tool, self._relay_always_scope
            if changes:
                scope = self._relay_changes_scope
            if not tool or not scope:
                return None
            if changes:
                return tool, scope, changes_label(scope)
            label = self._relay_always_label or scope
            return tool, self._relay_always_key or scope, label

    def relay_skill(self, confirm_id: Optional[str] = None) -> Dict[str, Any]:
        """The added skill the pending prompt is about, or ``{}``."""
        with self._confirm_lock:
            if self._relay_confirm_id is None or (
                confirm_id is not None and confirm_id != self._relay_confirm_id
            ):
                return {}
            return dict(self._relay_skill or {})

    def deny_relay_for_skill(self, name: str) -> bool:
        """Deny the pending prompt if it is about skill *name*."""
        with self._confirm_lock:
            confirm_id = self._relay_confirm_id
            if not confirm_id or (self._relay_skill or {}).get("name") != name:
                return False
        return self.resolve_relay_confirmation(False, confirm_id)

    def relay_warned(self, confirm_id: Optional[str]) -> bool:
        """Whether the pending prompt *confirm_id* carries a risk note."""
        with self._confirm_lock:
            return (
                bool(confirm_id)
                and confirm_id == self._relay_confirm_id
                and self._relay_warned
            )

    def relay_path_access(self, confirm_id: Optional[str]) -> List[str]:
        """The paths the pending prompt *confirm_id* asks to open."""
        with self._confirm_lock:
            if not confirm_id or confirm_id != self._relay_confirm_id:
                return []
            return list(self._relay_path_access)

    def allow_relay_without_asking(self, confirm_id: str) -> bool:
        """Allow a sidecar prompt a grant saved for every chat covers; no card shows.

        False when no relayed run is live to answer. A sidecar rejection raises
        ``SidecarError``.
        """
        with self._confirm_lock:
            proxy = self.active_relay_proxy
            run_id = self.active_relay_run_id
        if not confirm_id or proxy is None or run_id is None:
            return False
        proxy.tool_decision(run_id, "allow", confirm_id)
        logger.info("Relayed prompt %s allowed by a saved always-allow", confirm_id)
        return True

    def resolve_relay_confirmation(
        self,
        approved: bool,
        confirm_id: str,
        always: bool = False,
        timed_out: bool = False,
        changes: bool = False,
    ) -> bool:
        """Hand the user's answer to the sidecar run parked on it.

        Returns ``False`` when *confirm_id* is not the prompt pending on a live
        relayed run, or when *always* was not offered on it. *timed_out* says
        nobody answered in time. Claimed under the lock before the POST, so a
        double click cannot send two answers; a sidecar rejection raises
        ``SidecarError``.
        """
        with self._confirm_lock:
            proxy = self.active_relay_proxy
            run_id = self.active_relay_run_id
            if (
                not confirm_id
                or confirm_id != self._relay_confirm_id
                or proxy is None
                or run_id is None
                or (always and self._relay_always_scope is None)
                or (always and changes and self._relay_changes_scope is None)
            ):
                return False
            self._relay_confirm_id = None
            self._relay_always_scope = None
            self._relay_path_access = ()
            self._relay_tool = None
            self._relay_always_label = None
            self._relay_changes_scope = None
        if timed_out:
            decision = "timeout"
        elif always:
            decision = "always_changes" if changes else "always"
        else:
            decision = "allow" if approved else "deny"
        proxy.tool_decision(run_id, decision, confirm_id)
        self._emit(
            {
                "type": "permission_resolved",
                "confirm_id": confirm_id,
                "approved": bool(approved or always) and not timed_out,
            }
        )
        return True

    def signal_done(self):
        """Signal that the agent has finished processing."""
        if (
            self._answer_stream is not None
            or self._answer_line is not None
            or self._answer_end is not None
            or self._fenced_json
        ):
            self.print_streaming_text("", end_of_stream=True)
        # Flush any pending thinking content
        if self._in_thinking and self._stream_buffer:
            self._emit({"type": "thinking", "content": self._stream_buffer})
            self._stream_buffer = ""
            self._in_thinking = False
        self._thinking_streamed = False

        # A stopped stream can leave a call open or a tag tail held back.
        if self._markup_close is not None or self._markup_pending:
            self._stream_buffer += self._filter_tool_markup("", end_of_stream=True)

        # Flush any remaining stream buffer before signaling done
        if self._stream_buffer:
            self._take_leading_envelopes(end_of_stream=True)
        if self._stream_buffer:
            stripped = self._stream_buffer.strip()
            if not _TOOL_CALL_JSON_RE.match(stripped) and not _ANSWER_JSON_RE.search(
                stripped
            ):
                self._emit({"type": "chunk", "content": self._stream_buffer})
            self._stream_buffer = ""
        self._reset_reply_state()
        self._answer_stream = None
        self._emit(None)  # Sentinel value


# The Agent UI shows a shell command whole when its step is opened.
_WHOLE_ARGS = {("run_shell_command", "command")}
_ARG_CHARS = 150
_WHOLE_ARG_CHARS = 4000


def _format_tool_args(tool_name: str, args: Dict[str, Any]) -> str:
    """Format tool arguments into a human-readable string."""
    if not args:
        return ""
    args = sanitize_memory_args(tool_name, args)

    parts = []
    for key, value in args.items():
        if value is None or value == "" or value is False:
            continue
        limit = _WHOLE_ARG_CHARS if (tool_name, key) in _WHOLE_ARGS else _ARG_CHARS
        if value is True:
            parts.append(key)
        elif isinstance(value, (list, tuple)):
            parts.append(f"{key}: {', '.join(str(v) for v in value)}")
        elif isinstance(value, str) and len(value) > limit:
            parts.append(f"{key}: {value[:limit]}...".replace("\n", "\n  "))
        else:
            parts.append(f"{key}: {value}".replace("\n", "\n  "))

    # A value that itself holds ", " would be split into fake rows by the UI.
    one_line = len(parts) <= 2 and not any(", " in p or "\n" in p for p in parts)
    return ", ".join(parts) if one_line else "\n".join(parts)


def _count_summary(data: Dict[str, Any]) -> Optional[str]:
    """``{"status": "success", "skills": [...]}`` -> ``"18 skills"``.

    Returns ``None`` when nothing countable is present, so the caller keeps its
    own wording rather than inventing a number.
    """
    for key, value in data.items():
        if key == "status" or not isinstance(value, list) or not value:
            continue
        return format_count(len(value), key)
    return None


def mcp_server_label(server: str) -> str:
    """The name people know a connector by."""
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY

    # A server added by hand to mcp_servers.json has no catalog entry; its
    # config name is the only name it has.
    return REGISTRY.get(server).display_name if server in REGISTRY else server


def _mcp_identity(tool_name: Optional[str]) -> Dict[str, str]:
    """The connector an MCP tool belongs to, as tool-row fields; {} for other tools."""
    meta = get_tool_metadata(tool_name) if tool_name else None
    server = (meta or {}).get("_mcp_server")
    if not server:
        return {}
    identity = {"mcp_server": server, "mcp_server_label": mcp_server_label(server)}
    if meta.get("_mcp_tool"):
        identity["mcp_tool"] = meta["_mcp_tool"]
    return identity


def _mcp_output_text(data: Any) -> Optional[str]:
    """The text an MCP tool returned, from its wrapped ``tools/call`` result."""
    result = data.get("data") if isinstance(data, dict) else data
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        result = "\n".join(
            item["text"]
            for item in result["content"]
            if isinstance(item, dict)
            and item.get("type", "text") == "text"
            and isinstance(item.get("text"), str)
        )
    if not isinstance(result, str) or not result.strip():
        return None
    return result.strip("\n")


def _first_line_summary(text: str) -> str:
    """``"a\\nb\\nc"`` -> ``"a (+2 more lines)"``."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    first = lines[0][:_SUMMARY_CHAR_CAP] if lines else ""
    return f"{first} (+{len(lines) - 1} more lines)" if len(lines) > 1 else first


def _entry_name(entry: Any) -> str:
    """A listed file's display name: ``{"name": "a.py", "directory": "/src"}`` -> ``"a.py (/src)"``."""
    if not isinstance(entry, dict):
        return str(entry)
    name = entry.get("name", entry.get("filename", entry.get("file_name", "")))
    if not name and entry.get("file_path"):
        name = str(entry["file_path"]).replace("\\", "/").rsplit("/", 1)[-1]
    directory = entry.get("directory", "")
    if directory and name:
        return f"{name} ({directory})"
    return str(name or directory)


def _listing_summary(data: Dict[str, Any]) -> str:
    """``{"files": [...], "directories": [...]}`` -> ``"Found 3 files and 2 folders: ..."``."""
    files = data.get("file_list", data.get("files"))
    files = files if isinstance(files, list) else []
    folders = data.get("directories")
    folders = folders if isinstance(folders, list) else []
    count = data.get("count")
    # "count" is the files a search matched, which may exceed the names it returned.
    file_count = (
        max(count, len(files))
        if isinstance(count, int) and not isinstance(count, bool)
        else len(files)
    )
    folder_count = len(folders)
    total = data.get("total")
    other = (
        total - file_count - folder_count
        if isinstance(total, int) and not isinstance(total, bool)
        else 0
    )
    parts = [
        format_count(n, noun)
        for n, noun in (
            (file_count, "files"),
            (folder_count, "folders"),
            (other, "other entries"),
        )
        if n > 0
    ]
    if not parts:
        found = "no files or folders" if "directories" in data else "no files"
    elif len(parts) == 1:
        found = parts[0]
    else:
        found = ", ".join(parts[:-1]) + f" and {parts[-1]}"

    names = [f"{_entry_name(d)}/" for d in folders[:5]]
    names += [_entry_name(f) for f in files[: 5 - len(names)]]
    names = [n for n in names if n and n != "/"]
    display_msg = data.get("display_message", "")
    if not names:
        return display_msg or f"Found {found}"
    listed = "\n".join(f"  {name}" for name in names)
    hidden = file_count + folder_count - len(names)
    if hidden > 0:
        listed += f"\n  ... +{hidden} more"
    return f"{display_msg}\n{listed}" if display_msg else f"Found {found}:\n{listed}"


def _truncate_summary(text: str, limit: int = 200) -> str:
    """Shorten *text* to at most *limit* chars on a word boundary with an ellipsis."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut and text[limit - 1] != " ":
        head = cut.rsplit(" ", 1)[0].rstrip()
        if head:
            cut = head
    return f"{cut}…"


def _seen_text_summary(data: Dict[str, Any]) -> Optional[str]:
    """Read the native image tool's ``answer`` or a legacy ``description``."""
    for key in ("answer", "description"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return _truncate_summary(" ".join(value.split()), _SUMMARY_CHAR_CAP)
    return None


def _summarize_tool_result(data: Dict[str, Any]) -> str:
    """Create a detailed human-readable summary of a tool result."""
    if not isinstance(data, dict):
        return str(data)[:_SUMMARY_CHAR_CAP]

    # Command execution results
    if "command" in data and "stdout" in data:
        stdout = data.get("stdout", "")
        rc = data.get("return_code", 0)
        lines = stdout.strip().split("\n") if stdout.strip() else []
        if rc != 0 and data.get("expected_exit"):
            return f"{data['expected_exit']} (exit {rc})"
        if rc != 0 and isinstance(data.get("exit_code_meaning"), str):
            # winget reports failure as a bare number and prints to stdout.
            return f"{data['exit_code_meaning']} (exit {rc})"
        if rc != 0:
            stderr = data.get("stderr", "")
            return f"Command failed (exit {rc})" + (
                f": {stderr[:150]}" if stderr else ""
            )
        if lines:
            # Show first few lines of output
            preview = "\n".join(lines[:5])
            if len(lines) > 5:
                preview += f"\n... ({len(lines)} lines total)"
            return preview
        return "Command completed (no output)"

    # File search and folder listing results
    if "files" in data or "file_list" in data:
        return _listing_summary(data)

    # Search/query results with chunks
    if "chunks" in data:
        chunks = data["chunks"]
        if isinstance(chunks, list):
            scores = data.get("scores", [])
            result = f"Found {len(chunks)} relevant chunk(s)"
            if scores:
                result += f" (best score: {max(scores):.2f})"
            # Show brief preview of top chunk
            if chunks and isinstance(chunks[0], str):
                preview = chunks[0][:120].replace("\n", " ")
                result += f'\n  Top match: "{preview}..."'
            return result

    # Search/query results generic
    if "results" in data:
        results = data["results"]
        if isinstance(results, list):
            return f"Found {len(results)} result(s)"
        return str(results)[:200]

    # Document indexing results
    if "num_chunks" in data or "chunk_count" in data:
        chunks = data.get("num_chunks", data.get("chunk_count", 0))
        filename = data.get("filename", data.get("file_path", ""))
        if data.get("already_indexed"):
            return f"Already indexed ({chunks} chunks)"
        if filename:
            shown = upload_original_name(filename) or filename
            return f"Indexed {shown} ({chunks} chunks)"
        return f"Indexed document ({chunks} chunks)"

    # File read results
    if "content" in data and "filepath" in data:
        content = data["content"]
        lines = content.split("\n") if isinstance(content, str) else []
        return f"Read {len(lines)} lines from {data.get('filename', data.get('filepath', 'file'))}"

    # list_indexed_documents results — has "documents" list + "count" + "total_chunks"
    if "documents" in data and "count" in data and "total_chunks" in data:
        count = data.get("count", 0)
        if count == 0:
            return "No documents indexed"
        docs = data.get("documents", [])
        names = [d.get("name", "?") for d in docs[:5] if isinstance(d, dict)]
        result = f"{count} document(s) indexed: {', '.join(names)}"
        if count > 5:
            result += f" (+{count - 5} more)"
        return result

    # Tabular analysis: what was counted, not how many columns the file has.
    row_count = data.get("row_count")
    if (
        isinstance(row_count, int)
        and row_count > 0
        and isinstance(data.get("columns"), list)
        and data.get("status") != "error"
    ):
        rows = format_count(row_count, "rows")
        groups = data.get("group_by_results")
        if isinstance(groups, list) and groups and data.get("group_by"):
            # The tool keeps only the 25 largest groups.
            top = "top " if len(groups) >= 25 else ""
            return f"{top}{format_count(len(groups), 'groups')} by {data['group_by']} · {rows}"
        return f"{rows} · {format_count(len(data['columns']), 'columns')}"

    # Status-based results
    if "status" in data:
        status = data["status"]
        # Written for the user; message may be written for the model.
        if data.get("display_message"):
            return _truncate_summary(str(data["display_message"]))
        msg = data.get("message", data.get("error", ""))
        if msg:
            return f"{status}: {_truncate_summary(str(msg))}"
        # A bare "success" tells the user nothing. Report what came back
        # instead, when the payload carries a countable collection (#2804).
        return _count_summary(data) or _seen_text_summary(data) or str(status)

    # Never the fields themselves: a person can't read them.
    return _count_summary(data) or "Done"


def _tool_description(tool_name: str) -> str:
    """Return a human-readable description for known agent tools."""
    descriptions = {
        "query_documents": "Searching indexed documents for relevant content",
        "query_specific_file": "Searching a specific document for relevant content",
        "search_indexed_chunks": "Searching document chunks by keyword",
        "search_documents": "Searching indexed documents for relevant content",
        "search_file": "Searching for files matching a pattern",
        "read_file": "Reading file contents",
        "list_directory": "Listing directory contents",
        "run_shell_command": "Executing a shell command",
        "write_file": "Writing to a file",
        "create_file": "Creating a new file",
        "get_file_preview": "Previewing file contents",
        "index_document": "Indexing a document for retrieval",
        "evaluate_retrieval": "Evaluating document retrieval quality",
        # Registered per agent, so the global label lookup cannot see it.
        "set_reasoning_effort": "Setting reasoning effort",
    }
    return descriptions.get(tool_name, "")


def _clean_answer_json(text: str) -> str:
    """Strip {"answer": "..."} JSON wrapping from LLM output.

    LLMs sometimes wrap their entire response in a JSON envelope like
    ``{"answer": "the actual text..."}``.  This function detects that
    pattern and extracts only the answer content.  It handles valid JSON,
    JSON whose string contains literal newlines, and an envelope cut off
    before its closing quote (a stopped or truncated reply), in which case
    everything received is kept.
    """
    if not text:
        return text
    stripped = text.strip()
    if not (stripped.startswith("{") and '"answer"' in stripped):
        return text
    try:
        parsed = json.loads(stripped, strict=False)
        if isinstance(parsed, dict) and isinstance(parsed.get("answer"), str):
            return parsed["answer"]
        return text
    except (json.JSONDecodeError, ValueError) as exc:
        logger.debug("Answer envelope is not valid JSON, decoding leniently: %s", exc)
    field = extract_json_string_field(stripped, "answer")
    if field is None:
        return text
    return field[0]


def _fix_double_escaped(text: str) -> str:
    """Fix double-escaped newlines/tabs from LLM output.

    Some models output literal '\\n' (two chars) instead of actual newlines,
    which breaks markdown rendering. Only unescape when there are significantly
    more literal \\n sequences than real newlines.
    """
    if not text:
        return text
    literal_count = text.count("\\n")
    real_count = text.count("\n")
    if literal_count > 2 and literal_count > real_count * 2:
        text = text.replace("\\n", "\n")
        text = text.replace("\\t", "\t")
        text = text.replace('\\"', '"')
    return text


_CODE_FENCE_RE = re.compile(r"^[ \t]*`{3,}", re.MULTILINE)


def clean_reply_text(text: str) -> str:
    """Strip the LLM output artifacts a reply must not be stored with."""
    if not text:
        return text
    original = text
    text = _strip_native_envelope(text)
    text = _strip_json_artifact(_TOOL_CALL_JSON_SUB_RE, text)
    # _clean_answer_json MUST run before _THOUGHT_JSON_SUB_RE, or a leaked
    # {"thought":..., "answer":...} blob is stripped whole, answer included.
    text = _clean_answer_json(text)
    text = _strip_json_artifact(_THOUGHT_JSON_SUB_RE, text)
    text = _strip_json_artifact(_RAG_RESULT_JSON_SUB_RE, text)
    # Mixed content: plain text followed by a duplicate {"answer": "..."} wrapper.
    text = _strip_json_artifact(_ANSWER_JSON_SUB_RE, text)
    text = _fix_double_escaped(text)
    # 3+ closing braces at the end are a leaked nested tool result.
    text = re.sub(r"\}{3,}\s*$", "", text).strip()
    # A fence left by a removed JSON envelope, e.g. "}\n```"; a balanced one is the reply's own.
    if text != original.strip() and len(_CODE_FENCE_RE.findall(text)) % 2:
        text = re.sub(r"[\n\s]*`{3,}\s*$", "", text).strip()
    return text
