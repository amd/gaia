# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Translate the in-process agent-loop SSE vocabulary into the frozen ``/query``
canonical wire contract (#2015 spec, first implemented for email in #2016).

The loop→SSE seam already exists: ``gaia.ui.sse_handler.SSEOutputHandler`` turns
every agent-loop ``console.print_*`` call into a typed JSON event on a queue. But
that handler emits its **own** vocabulary (``status`` / ``step`` / ``thinking`` /
``plan`` / ``tool_start`` / ``tool_args`` / ``tool_result`` / ``tool_end`` /
``chunk`` / ``answer`` / ``permission_request`` / ``user_input_request`` /
``tool_confirm_denied`` / ``agent_error`` / ``policy_alert`` / ``agent_created``),
which is **not** the v2 contract.

This module is the reusable translation layer (spec §6): a **total,
source-exhaustive** mapping from the handler's vocabulary onto the canonical
event types —

    status | token | reasoning | tool_call | tool_result | needs_confirmation
          | needs_input | final | error

The optional ``reasoning`` event is emitted only when requested by a
contract-compatible caller; otherwise thinking folds to ``status``. The stream is
terminated by exactly one ``final`` or ``error``. It is dependency-light (this
module plus the stdlib-only :mod:`gaia.ui.event_narration`) so it unit-tests
without Lemonade, a mailbox, or a live agent, and so the OpenAPI export stays
cheap.

Per-agent shape is injected, not hardcoded: ``agent_id`` (drives ``respond_url``),
``action_labels`` +
``summary_renderer`` (how a gated action is described to the human). Defaults are
generic, so an agent that needs none of it constructs with just ``agent_id``.

Design commitments
------------------
- **No source event left unmapped** (spec §6.2). Every top-level type the handler
  emits has an explicit map / fold / drop decision below.
- **Buffer ``tool_start`` + ``tool_args`` into one ``tool_call``** (spec §6.3): the
  handler emits the name first and the arguments separately; the canonical
  ``tool_call`` carries ``{tool, args}`` together.
- **Describe the work, not the harness** (#2804). ``tool_call`` carries an
  additive ``narration`` ("Checking git status") and ``tool_result`` an
  additive one-line ``preview`` ("18 skills · 21ms"), both from
  :mod:`gaia.ui.event_narration`. Conversely the loop's own bookkeeping —
  ``Step 3/50``, ``Processing with <model>...``, a bare ``Thinking`` — is
  tagged ``channel="debug"`` at the source and dropped here unless the
  translator is constructed with ``debug=True`` (or ``GAIA_SSE_DEBUG_EVENTS``
  is set). Those lines stay available for harness development; they just stop
  being the only thing a user sees during a two-minute turn.
- **Fail loudly, never silently.** A fatal top-level ``agent_error`` and a
  governance ``policy_alert`` map to a terminal ``error`` with an actionable
  ``detail`` — never a placeholder. A **recoverable** ``agent_error`` (the
  source event's ``recoverable`` flag, set by ``agent.py``'s
  ``STATE_ERROR_RECOVERY`` retry path) is explicitly NOT terminal — it folds
  to a ``status`` line so the run continues (#2515). The ``None`` queue
  sentinel is *stream close*, handled by the drain loop, not a wire event.

Spec open questions surfaced in this file:
- **Q2** — ``policy_alert`` maps to ``error`` (status 403). A governance block is
  per-*tool* (the run may continue) whereas canonical ``error`` is terminal; a
  dedicated additive event type may be warranted. See spec §9 Q2.
- **Q3 — RESOLVED (#2469).** ``user_input_request`` maps to the eighth canonical
  type ``needs_input`` (answerable, run continues), NOT to
  ``needs_confirmation`` (terminal approve/deny). See spec §5.1.
- **Q4 (D1)** — ``needs_confirmation`` omits ``confirm_url`` under the stateless
  stop-and-hand-off model (no server-side resume). See spec §5 / §9 Q4.
"""

from __future__ import annotations

import contextvars
import json
import os
import re
from typing import Any, Callable, Dict, List, Optional

from gaia.agents.base.call_risk import (
    CODE_RISK_NOTE,
    EXACT_TEXT_ARG,
    NEEDS_PERSON_ARG,
    NEW_FILES_ARG,
    RERUN_QUESTION_ARG,
    RISK_NOTE_ARG,
    SCRIPT_ARG,
    TOOL_NOTES,
    plain_risk_note,
)
from gaia.agents.base.live_output import COMMAND_OUTPUT_PHASE
from gaia.agents.base.person_approval import visible, visible_line, visible_strict
from gaia.agents.base.tool_grants import (
    NAME_ARGS,
    PATH_ACCESS_PROMPT_TOOL,
    PATH_TOOLS,
    PROJECT_TRUST_PROMPT_TOOL,
    RESOLVED_PATH_ARG,
    SCRATCH_ARG,
    SITE_ARG,
    is_mcp_tool_name,
)
from gaia.agents.base.untrusted_text import strip_untrusted_field_markers
from gaia.agents.tools.plan_tools import PLAN_TOOL
from gaia.ui.event_narration import (
    DEBUG_CHANNEL,
    derive_narration,
    derive_preview,
)

# HTTP-style status codes for the canonical ``error`` event's ``status`` field.
_ERROR_STATUS_AGENT = 500  # an agent-loop failure
_ERROR_STATUS_POLICY = 403  # a governance BLOCK (forbidden by policy)

#: Opt-in switch for the harness-internal debug channel (``Step 3/50``,
#: ``Processing with <model>...``, bare ``Thinking``). Off by default: those
#: lines describe the agent loop, not the user's work.
_DEBUG_ENV_VAR = "GAIA_SSE_DEBUG_EVENTS"
_DEBUG_ENV_TRUE = frozenset({"1", "true", "yes", "on"})


def _debug_enabled_by_env() -> bool:
    return os.environ.get(_DEBUG_ENV_VAR, "").strip().lower() in _DEBUG_ENV_TRUE


#: Canonical terminal event types — exactly one ends a run (spec §3).
#: ``needs_input`` is deliberately NOT here: the run pauses on it and resumes on
#: the same stream once the answer arrives (spec §5.1).
TERMINAL_TYPES = frozenset({"final", "error"})

#: What a ``tool_result``'s ``data`` carries when the tool gave no structured
#: ``result_data``: the handler's own summary view of the result.
SUMMARY_VIEW_KEYS = (
    "summary",
    "success",
    # The tool's own outcome word, e.g. "skipped" when a private chat saves nothing.
    "status",
    # A memory write can learn that the entry is private only after it ran.
    "sensitive",
    # A model the call needed and didn't find ("vision"), so the UI offers it.
    "needs_model",
    # Set on a "denied" call nobody answered, so it isn't shown as the user's no.
    "timed_out",
    # "policy" on a "denied" call GAIA's own rule stopped, for the same reason.
    "denied_by",
    # "agent" on a "denied" call GAIA turned down itself, with no prompt shown.
    "declined_by",
    # False on a call refused before it ran, so a relayed refusal contacted nothing.
    "executed",
    "summary_truncated",
    "command_output",
    "latency_ms",
    "permission_wait_ms",
    "mcp_output",
    # What the tool wrote (``RESULT_PATH_KEYS`` in ``gaia.ui.sse_handler``).
    "file_path",
    "image_path",
    "audio_path",
    # A recording's length, the user's copy and the listening script
    # (``RESULT_AUDIO_KEYS`` in ``gaia.ui.sse_handler``).
    "duration_seconds",
    "saved_to",
    "script_path",
    # How many chunks ``index_document`` stored, for the Document library.
    "num_chunks",
    # A ``search_web`` result's hits, so a relayed turn can cite them.
    "sources",
    # The file a tool built, so a client can offer to open it.
    "path",
)

#: Which connector an MCP tool call belongs to, carried from ``tool_start``.
MCP_TOOL_FIELDS = ("mcp_server", "mcp_server_label", "mcp_tool")

#: Counts a ``status`` carrying a ``phase`` may report alongside it: reasoning
#: words so far, characters of a tool call's arguments so far, or where a
#: recording stands (see ``AudioToolsMixin._report_stage``).
_PHASE_COUNT_FIELDS = ("words", "chars", "stage", "state", "percent", "eta_seconds")

#: What a ``model_queue`` status carries under ``queue``: where a turn waiting
#: for the model stands (see ``broker_client.queue_status_event``).
_QUEUE_FIELDS = (
    "event",
    "scope",
    "position",
    "queue_length",
    "holder",
    "holder_model",
    "held_for_s",
    "waited_s",
    "model",
)


class CanonicalTranslator:
    """Stateful translator: in-process handler events → canonical wire events.

    Feed each event dict drained from ``SSEOutputHandler.event_queue`` to
    :meth:`translate`; it returns zero or more canonical events to forward. Call
    :meth:`flush` once when the queue closes (the ``None`` sentinel) to release any
    buffered ``tool_call``.

    One instance per run — it buffers a pending ``tool_call`` and tracks the last
    tool name so ``tool_result`` can carry ``tool`` (the handler's ``tool_result``
    event does not repeat the name).

    Args:
        run_id: The host-minted run handle, echoed on pause events.
        agent_id: Agent this run belongs to. Drives ``respond_url`` — the reason
            this is a parameter and not a constant: a hardcoded ``/v1/<agent>/...``
            silently points every other agent's client at the wrong sidecar.
        action_labels: ``tool name -> human headline`` for confirmation prompts.
        summary_renderer: ``(tool, args) -> str`` override for the whole
            confirmation summary, when an agent wants domain detail (recipients,
            paths) beyond the generic label.
        debug: Forward harness-internal progress (``Step 3/50``, ``Processing
            with <model>...``, bare ``Thinking``) as ``status`` events marked
            ``channel="debug"``. Default ``None`` reads the
            ``GAIA_SSE_DEBUG_EVENTS`` environment variable, which is off unless
            a developer sets it.
    """

    def __init__(
        self,
        run_id: str,
        *,
        agent_id: str,
        action_labels: Optional[Dict[str, str]] = None,
        summary_renderer: Optional[Callable[[str, Dict[str, Any]], str]] = None,
        debug: Optional[bool] = None,
        reasoning: bool = False,
    ) -> None:
        self._run_id = run_id
        # The client asked for the model's reasoning as ``reasoning`` events.
        self._reasoning = reasoning
        self._agent_id = agent_id
        self._debug = _debug_enabled_by_env() if debug is None else bool(debug)
        self._action_labels = dict(action_labels or {})
        self._summary_renderer = summary_renderer
        # Buffered tool_start awaiting its tool_args (spec §6.3). Shape:
        # {"tool": str, "args": dict}. None when nothing is pending.
        self._pending_tool: Optional[Dict[str, Any]] = None
        # Name of the most recently emitted tool_call — carried onto the
        # following tool_result (the source tool_result event omits it).
        self._last_tool: Optional[str] = None
        # Whether a tool_result was seen since the last tool_call, so a bare
        # tool_end can synthesize a minimal tool_result only when one is missing.
        self._result_seen_since_call = False
        # Last user-facing status message, cleared as soon as any other event
        # is emitted — see ``_user_status``.
        self._last_status: Optional[str] = None
        # Latched once a terminal event goes out — see ``translate``.
        self._terminal_emitted = False

    # -- public API --------------------------------------------------------

    def translate(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Map one source event to zero or more canonical events.

        Nothing is emitted after the first terminal event: the contract is
        "exactly one ``final`` or ``error`` ends every turn", and a reader
        stops at it — anything written afterwards sits unread in the pipe and
        gets consumed as the opening events of the NEXT turn. Clamping here
        makes every consumer loop (stdio, HTTP, email) trivially correct.
        """
        if self._terminal_emitted:
            return []
        return self._clamp_terminal(self._track_status(self._translate(event)))

    def _track_status(self, out: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Forget the last status once anything else reaches the wire.

        Keeps ``_user_status``'s de-duplication scoped to *consecutive* status
        events. Re-announcing a phase after a tool ran is real progress and
        must still emit — it is what fills the long silence while a local model
        composes its answer.
        """
        # A speed meter is not progress a repeated status line should follow.
        if any(e.get("type") not in ("status", "speed") for e in out):
            self._last_status = None
        return out

    def _translate(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        etype = event.get("type")

        # tool_args merges into the buffered tool_call; every other event first
        # flushes any pending tool_call (its producer sent no tool_args), then maps.
        if etype == "tool_args":
            return self._on_tool_args(event)

        out: List[Dict[str, Any]] = []
        if etype != "tool_start":
            out.extend(self._flush_pending())

        handler = self._DISPATCH.get(etype)
        if handler is None:
            # Unknown/unlisted source type. The contract's no-silent-fallback
            # rule (spec §7) is enforced at the wire's RECEIVING end (unknown
            # canonical type → visible placeholder); here, on the SENDING end, an
            # unmapped SOURCE type means sse_handler.py grew a vocabulary this
            # translator hasn't been taught. Surface it as a status line rather
            # than dropping it silently — and it should be added to _DISPATCH.
            if etype:
                out.append(
                    {
                        "type": "status",
                        "message": f"[unmapped agent event: {etype}]",
                    }
                )
            return out
        out.extend(handler(self, event))
        return out

    def flush(self) -> List[Dict[str, Any]]:
        """Release any buffered ``tool_call`` at stream close."""
        if self._terminal_emitted:
            return []
        return self._clamp_terminal(self._track_status(self._flush_pending()))

    def _clamp_terminal(self, out: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Truncate a batch at its first terminal event and latch the clamp."""
        for i, e in enumerate(out):
            if e.get("type") in TERMINAL_TYPES:
                self._terminal_emitted = True
                return out[: i + 1]
        return out

    # -- tool_call buffering (spec §6.3) -----------------------------------

    def _flush_pending(self) -> List[Dict[str, Any]]:
        if self._pending_tool is None:
            return []
        pending = self._pending_tool
        self._pending_tool = None
        return [
            self._emit_tool_call(
                pending["tool"], pending.get("args") or {}, pending.get("mcp")
            )
        ]

    def _emit_tool_call(
        self,
        tool: str,
        args: Dict[str, Any],
        mcp: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        self._last_tool = tool
        self._result_seen_since_call = False
        # ``narration`` and the MCP fields are additive — ``tool`` and ``args``
        # keep their shape for clients that predate them (spec §4.1, additive-MINOR).
        return {
            "type": "tool_call",
            "tool": tool,
            "args": args,
            "narration": derive_narration(tool, args),
            **(mcp or {}),
        }

    def _on_tool_start(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Flush a previous pending tool_call that never got its tool_args.
        out = self._flush_pending()
        self._pending_tool = {
            "tool": event.get("tool") or "unknown",
            "args": {},
            "mcp": {k: event[k] for k in MCP_TOOL_FIELDS if event.get(k)},
        }
        return out

    def _on_tool_args(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        args = event.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        if self._pending_tool is not None:
            pending = self._pending_tool
            self._pending_tool = None
            return [self._emit_tool_call(pending["tool"], args, pending.get("mcp"))]
        # tool_args with no buffered tool_start (defensive) — emit a standalone
        # tool_call keyed on whatever name the args event carries.
        return [self._emit_tool_call(event.get("tool") or "unknown", args)]

    # -- individual maps ---------------------------------------------------

    def _debug_status(self, message: str) -> List[Dict[str, Any]]:
        """Route a harness-internal line to the debug channel, or drop it.

        Not deleted — agent-harness development depends on seeing the step
        counter and the model banner. It just does not belong on the surface a
        user watches to understand what the agent is doing (#2804).
        """
        if not self._debug:
            return []
        return [{"type": "status", "message": message, "channel": DEBUG_CHANNEL}]

    def _user_status(self, message: str) -> List[Dict[str, Any]]:
        """Emit a user-facing status, skipping an immediate repeat.

        The loop re-announces its phase on every step, so a three-step turn
        emitted "Working out how to answer" three times. A consecutive
        duplicate carries no new information — it is the noise half of the
        high-signal/low-noise ask (#2804). A repeat that is *not* consecutive
        still emits: coming back to a phase is real progress.
        """
        if message == self._last_status:
            return []
        self._last_status = message
        return [{"type": "status", "message": message}]

    def _on_status(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Already the canonical shape; keep only ``message`` (drop the
        # progress-only status/steps/elapsed sub-fields).
        message = str(event.get("message", ""))
        if event.get("channel") == DEBUG_CHANNEL:
            return self._debug_status(message)
        if event.get("retracts_answer"):
            # Never deduplicated: each one takes back the text since the last.
            self._last_status = message
            out = [{"type": "status", "message": message, "retracts_answer": True}]
        elif event.get("phase") == COMMAND_OUTPUT_PHASE:
            # Never deduplicated: the same last line can sit under new ones.
            lines = event.get("lines")
            if not isinstance(lines, list) or not all(
                isinstance(x, str) for x in lines
            ):
                raise TypeError(
                    f"a {COMMAND_OUTPUT_PHASE} status needs `lines`, a list of strings: {event!r}"
                )
            self._last_status = message
            out = [{"type": "status", "message": message, "lines": list(lines)}]
        else:
            out = self._user_status(message)
        if out and event.get("status") == "warning":
            # The one sub-field kept: a client shows a warning, not just a live line.
            out[0]["level"] = "warning"
            if isinstance(event.get("key"), str):
                out[0]["key"] = event["key"]
                if isinstance(event.get("params"), dict):
                    out[0]["params"] = event["params"]
        phase = event.get("phase")
        if out and isinstance(phase, str) and phase:
            out[0]["phase"] = phase
            for key in _PHASE_COUNT_FIELDS:
                value = event.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    out[0][key] = value
            queue = event.get("queue")
            if phase == "model_queue" and isinstance(queue, dict):
                out[0]["queue"] = {k: queue[k] for k in _QUEUE_FIELDS if k in queue}
        return out

    def _on_draft(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        draft = {
            "type": "draft",
            "tool": str(event.get("tool", "")),
            "text": str(event.get("text", "")),
        }
        if event.get("target"):
            draft["target"] = str(event["target"])
        return [draft]

    def _on_step(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        step = event.get("step")
        total = event.get("total")
        msg = f"Step {step}/{total}" if step and total else "Step"
        # The step counter measures the harness, never the work.
        return self._debug_status(msg)

    def _on_thinking(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        if self._reasoning:
            # Pieces carry their own spacing, so they go out as they came.
            delta = str(event.get("content", ""))
            if not delta:
                return []
            out: Dict[str, Any] = {"type": "reasoning", "delta": delta}
            if event.get("retracts_answer"):
                out["retracts_answer"] = True
            return [out]
        # Reasoning narration folds to status, NOT token (token is answer text the
        # UI commits to the message). See spec §6.2 / Q1.
        content = str(event.get("content", "")).strip()
        if not content:
            return []
        return self._user_status(content)

    def _on_plan(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        statuses = event.get("stage_statuses")
        if isinstance(statuses, list):
            # The stage list goes out as the call gaiacpp sends; the host draws it.
            items = [
                {"content": str(text), "status": status}
                for text, status in zip(event.get("steps") or [], statuses)
            ]
            out = self._flush_pending()
            out.append(self._emit_tool_call(PLAN_TOOL, {"items": items}))
            self._result_seen_since_call = True
            out.append(
                {
                    "type": "tool_result",
                    "tool": PLAN_TOOL,
                    "data": {"status": "success"},
                    "preview": "",
                }
            )
            return out
        steps = event.get("steps") or []
        joined = " → ".join(str(s) for s in steps)
        out = self._user_status(f"Plan: {joined}" if joined else "Plan")
        items = event.get("items")
        if not isinstance(items, list) or not items:
            return out
        # The plan rides even a repeated headline: current_step is what moved.
        if not out:
            out = [{"type": "status", "message": ""}]
        current = event.get("current_step")
        out[0]["plan"] = {
            "steps": items,
            "current_step": current if isinstance(current, int) else 0,
        }
        return out

    def _on_chunk(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        delta = event.get("content", "")
        if not delta:
            return []
        return [{"type": "token", "delta": delta}]

    def _on_commentary(self, _event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Its text already went out as tokens; the host's handler re-derives it.
        return []

    def _on_tool_result(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        self._result_seen_since_call = True
        data = event.get("result_data")
        has_card_payload = isinstance(data, dict) and bool(data)
        if data is None:
            # The handler's tool_result event is a summary view; carry the
            # available structured bits so the generic result card has content.
            data = {}
            for key in SUMMARY_VIEW_KEYS:
                if key in event:
                    data[key] = event[key]
        tool = self._last_tool or "unknown"
        canonical: Dict[str, Any] = {
            "type": "tool_result",
            "tool": tool,
            "data": data,
            # Derived from the SOURCE event, not from ``data``: for a render-map
            # tool ``data`` is the card payload and carries neither the summary
            # nor the latency the preview line is made of.
            "preview": derive_preview(tool, event),
        }
        # The handler names the card only when it lifted one, so a failed call
        # never draws an "Invalid payload" card ahead of the model's retry; and a
        # name without a typed payload stays a plain result, never a broken card.
        render = event.get("render")
        if isinstance(render, str) and render and has_card_payload:
            canonical["render"] = render
        return [canonical]

    def _on_tool_end(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Redundant terminator: the tool_result already signals completion. Only
        # synthesize a minimal tool_result when the result was skipped, so
        # completion is never lost (spec §6.2).
        if self._result_seen_since_call:
            return []
        self._result_seen_since_call = True
        tool = self._last_tool or "unknown"
        return [
            {
                "type": "tool_result",
                "tool": tool,
                "data": {},
                "preview": derive_preview(tool, event),
            }
        ]

    def _on_answer(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        if event.get("streamed"):
            # Mid-turn text; only the printed answer is the final.
            content = str(event.get("content", "") or "")
            return [{"type": "token", "delta": content}] if content else []
        usage: Dict[str, Any] = {}
        # ``tokens``, ``ttft`` and ``tok_per_s`` are already omitted upstream
        # when no real measurement exists (SSEOutputHandler.print_answer), so
        # anything here is genuine — dropping them cost the TUI its readout.
        for src, dst in (
            ("steps", "steps"),
            ("tools_used", "tools_used"),
            ("elapsed", "elapsed"),
            ("tokens", "tokens"),
            ("ttft", "ttft"),
            ("tok_per_s", "tok_per_s"),
            ("input_tokens", "input_tokens"),
            ("cached_tokens", "cached_tokens"),
            # Dev-mode per-turn record, passed through verbatim — the client
            # decides what of it to show, so a new field needs no change here.
            ("metrics", "metrics"),
        ):
            if event.get(src) is not None:
                usage[dst] = event[src]
        final: Dict[str, Any] = {
            "type": "final",
            "answer": str(event.get("content", "") or ""),
        }
        if usage:
            final["usage"] = usage
        if event.get("failed"):
            # The answer explains a turn a model failure ended; not a result.
            final["failed"] = True
            if isinstance(event.get("failure"), str):
                final["failure"] = event["failure"]
        return [final]

    def _on_agent_error(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        detail = str(event.get("content") or "Unknown agent error")
        if event.get("recoverable"):
            # A per-tool error the agent loop is retrying (agent.py's
            # STATE_ERROR_RECOVERY path, e.g. a bad tool argument) is not
            # terminal — the run continues on this same stream. Fold it to a
            # status line, same pattern as ``_on_tool_confirm_denied``, so
            # the user still SEES the failure without the stream (and the
            # still-retrying agent) being cut out from under it (#2515).
            return [
                {"type": "status", "message": f"Tool call failed, retrying: {detail}"}
            ]
        return [{"type": "error", "detail": detail, "status": _ERROR_STATUS_AGENT}]

    def _on_policy_alert(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # A governance BLOCK is an actionable, must-surface refusal (spec §6.2).
        # Q2: it is per-tool (the run may continue), but canonical error is
        # terminal — the drain loop decides terminal-vs-continue; the mapping
        # itself is error with a structured tail on detail.
        reason = str(event.get("reason") or "blocked by policy")
        tool = event.get("tool")
        rule_ids = event.get("rule_ids") or []
        tail_parts = []
        if tool:
            tail_parts.append(f"tool={tool}")
        if rule_ids:
            tail_parts.append("rules=" + ",".join(str(r) for r in rule_ids))
        detail = reason + (f" ({'; '.join(tail_parts)})" if tail_parts else "")
        return [{"type": "error", "detail": detail, "status": _ERROR_STATUS_POLICY}]

    def _on_permission_request(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        tool = str(event.get("tool") or "action")
        args = event.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        summary = self._render_args_summary(tool, args)
        # The command, where it runs, then one plain line on what it can do.
        if tool in COMMAND_SUMMARY_TOOLS:
            note = str(args.get(RISK_NOTE_ARG) or "") or plain_risk_note(
                event.get("risk")
            )
        elif tool in CODE_SUMMARY_TOOLS:
            note = str(args.get(RISK_NOTE_ARG) or "") or CODE_RISK_NOTE
        elif tool in PATH_TOOLS or tool in CALENDAR_WRITE_TOOLS:
            # A file prompt's note says what else a yes grants; a calendar
            # prompt's, that its text holds characters that don't show.
            note = str(args.get(RISK_NOTE_ARG) or "")
        else:
            note = TOOL_NOTES.get(tool, "")
        if note:
            summary = f"{summary}\n{note}"
        # confirm_url omitted: stateless stop-and-hand-off (D1, spec §5 / Q4).
        canonical: Dict[str, Any] = {
            "type": "needs_confirmation",
            "run_id": self._run_id,
            "action": tool,
            "summary": summary,
        }
        # The emitter's handle for THIS prompt. A front-end with a live decision
        # channel echoes it back so a late answer cannot resolve the confirmation
        # that replaced the one it was typed for.
        confirm_id = event.get("confirm_id")
        if confirm_id:
            canonical["confirm_id"] = str(confirm_id)
        # What an "always" answer would grant, e.g. ``gh issue list``. Absent
        # means this call has no scope narrow enough to describe, so the
        # front-end must not offer the choice at all — see
        # :mod:`gaia.agents.base.tool_grants`.
        always_scope = event.get("always_scope")
        if always_scope:
            canonical["always_scope"] = str(always_scope)
            # The same grant in plain words, e.g. "editing notes.md".
            always_label = event.get("always_label")
            if always_label:
                canonical["always_label"] = str(always_label)
        # What the call does (read / write / execute / destructive), so the
        # prompt's label is earned by the command rather than the tool name.
        risk = event.get("risk")
        if risk:
            canonical["risk"] = str(risk)
        tool_label = event.get("tool_label")
        if tool_label:
            canonical["tool_label"] = str(tool_label)
        # Which connector an MCP call reaches, so a card names it instead of the raw id.
        for field in MCP_TOOL_FIELDS:
            if event.get(field):
                canonical[field] = str(event[field])
        # A re-run of a call the user declined (#9855): what the card says, and
        # that only a person may answer it. A front-end shows the question as
        # the card's own text, so it is not left to the summary to carry.
        rerun_question = event.get("rerun_question")
        if isinstance(rerun_question, str) and rerun_question.strip():
            canonical["rerun_question"] = rerun_question
        if event.get("needs_person") is True:
            canonical["needs_person"] = True
        full_summary = self._uncut_summary(tool, args, summary)
        if full_summary:
            canonical["full_summary"] = full_summary
        # The call itself, so a front-end can show all of what it is approving
        # (the summary shortens code) and word a path prompt for what is there.
        call_args = _model_call_args(event, args)
        if call_args:
            canonical["args"], truncated = bounded_prompt_args(call_args)
            if truncated:
                canonical["args_truncated"] = True
        # What GAIA adds to the prompt, kept out of ``args`` so a policy client
        # never matches on a field the model did not send.
        prompt_context: Dict[str, Any] = {}
        folder = args.get("working_directory")
        # A connector's tool receives no folder: the card must not suggest one was sent.
        if (
            folder
            and not is_mcp_tool_name(tool)
            and folder != call_args.get("working_directory")
        ):
            prompt_context["working_directory"] = str(folder)
        if args.get(RISK_NOTE_ARG):
            prompt_context["risk_note"] = str(args[RISK_NOTE_ARG])
        if args.get(NEEDS_PERSON_ARG):
            canonical.setdefault("needs_person", True)
        if args.get(SITE_ARG):
            prompt_context["site"] = str(args[SITE_ARG])
        # A calendar card shows the checked values: the addresses as notified,
        # the event's real title, text with its hidden characters as codes.
        if tool in CALENDAR_WRITE_TOOLS:
            shown_args, _ = bounded_prompt_args(
                {k: v for k, v in args.items() if k not in PROMPT_ONLY_ARGS}
            )
            prompt_context["shown_args"] = shown_args
        # Where a relative write really lands; the model's own spelling stays in args.
        shown_path = args.get("file_path")
        if isinstance(shown_path, str) and shown_path != call_args.get("file_path"):
            prompt_context["file_path"] = shown_path
        # The script a file-running call runs, as read when the prompt was built.
        if isinstance(args.get(SCRIPT_ARG), dict):
            prompt_context["script"] = args[SCRIPT_ARG]
        # Files a skill call may only add; Auto and workspace access go by them.
        if args.get(NEW_FILES_ARG):
            prompt_context["new_files"] = list(args[NEW_FILES_ARG])
        if prompt_context:
            canonical["prompt_context"] = prompt_context
        return [canonical]

    def _on_user_input_request(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Spec §9 Q3 resolved: a mid-run question is its OWN canonical type, not
        # a flavour of needs_confirmation. The two differ in the only way that
        # matters on the wire — needs_confirmation is a terminal approve/deny
        # (deny-by-default, run over), needs_input is answerable and the run
        # continues on the same stream. Folding them would have made the
        # security-relevant terminal behaviour depend on an optional field.
        question = str(event.get("message") or "Input requested")
        canonical: Dict[str, Any] = {
            "type": "needs_input",
            "run_id": self._run_id,
            "request_id": str(event.get("request_id") or ""),
            "question": question,
            "options": _normalize_options(event),
            "allow_free_text": bool(event.get("allow_free_text", True)),
            "sensitive": bool(event.get("sensitive", False)),
            "respond_url": f"/v1/{self._agent_id}/query/{self._run_id}/respond",
        }
        timeout = event.get("timeout_seconds")
        if isinstance(timeout, (int, float)) and timeout > 0:
            canonical["timeout_seconds"] = int(timeout)
        return [canonical]

    def _on_tool_confirm_denied(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Unattended auto-deny is informational — the run continues and the agent
        # retries. Surface as a status line, not an error (spec §6.2).
        return [{"type": "status", "message": str(event.get("message", ""))}]

    def _on_skill_use(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # A load_skill call already went out as its own tool_call.
        if event.get("how") == "model" or not event.get("skill"):
            return []
        return self._user_status(f"Using skill: {event['skill']}")

    def _on_agent_created(self, _event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Registry-refresh signal with no chat-stream meaning — dropped from the
        # /query stream by contract decision (spec §6.2). It belongs on a host
        # control channel, not this event stream.
        return []

    def _on_context_usage(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Pass a live measurement through unchanged (contract 2.28).

        Its shape is the same ``context_usage`` an in-process turn streams, so
        the composer updates during the turn instead of waiting for ``final``.
        """
        return [dict(event)]

    def _on_speed(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        """How fast the model is writing: tokens after its first, ms since it."""
        tokens, ms = event.get("tokens"), event.get("ms")
        if not all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 0
            for v in (tokens, ms)
        ):
            raise ValueError(f"speed event needs whole tokens and ms, got {event!r}")
        return [{"type": "speed", "tokens": tokens, "ms": ms}]

    # -- confirmation summary ----------------------------------------------

    def _uncut_summary(self, tool: str, args: Dict[str, Any], summary: str) -> str:
        """*summary* with nothing cut, or "" when the summary already shows it all.

        A front-end that can scroll shows this instead, so no line of the call
        is approved unseen.
        """
        cut = self._render_args_summary(tool, args)
        token = _UNCUT.set(True)
        try:
            uncut = self._render_args_summary(tool, args)
        finally:
            _UNCUT.reset(token)
        if uncut == cut or not summary.startswith(cut):
            return ""
        return uncut + summary[len(cut) :]

    def _render_args_summary(self, tool: str, args: Dict[str, Any]) -> str:
        """Render a human-readable confirmation prompt for a gated tool call.

        Produces a plain sentence a chat user can approve rather than a raw
        ``key=value`` dump. The machine action name is carried on the event's
        ``action`` field, not here. Agents with domain detail worth showing
        (recipients, paths) pass ``summary_renderer``.
        """
        if isinstance(args.get(EXACT_TEXT_ARG), str):
            return args[EXACT_TEXT_ARG]
        if self._summary_renderer is not None:
            return self._summary_renderer(tool, args)
        # The prompt's title already says what kind of action this is; the
        # body is the one thing the decision turns on, shown once.
        if tool in COMMAND_SUMMARY_TOOLS or tool in CODE_SUMMARY_TOOLS:
            return render_command_summary(tool, args)
        if tool in CALENDAR_WRITE_TOOLS:
            return render_calendar_summary(args)
        if tool == PATH_ACCESS_PROMPT_TOOL and isinstance(args.get("path"), str):
            return _path_access_question(args)
        if tool == PROJECT_TRUST_PROMPT_TOOL and isinstance(args.get("folder"), str):
            return _project_trust_question(args)
        label = self._action_labels.get(tool, f"Run {tool!r}")
        # The call's own arguments; the risk note follows as its own line.
        detail = render_invocation(
            {k: v for k, v in args.items() if k not in PROMPT_ONLY_ARGS}
        )
        if not detail:
            return f"{label}?"
        inline, newline, blocks = detail.partition("\n")
        if not inline:
            return f"{label}?\n{blocks}"
        return f"{label} with {inline}?{newline}{blocks}"

    def _on_permission_resolved(self, _event: Dict[str, Any]) -> List[Dict[str, Any]]:
        # Internal replay-clearing signal for the Agent UI; not a canonical wire event.
        return []

    # Dispatch table: every top-level source type sse_handler.py emits.
    _DISPATCH = {
        "status": _on_status,
        "draft": _on_draft,
        "step": _on_step,
        "thinking": _on_thinking,
        "plan": _on_plan,
        "chunk": _on_chunk,
        "commentary": _on_commentary,
        "tool_start": _on_tool_start,
        "tool_result": _on_tool_result,
        "tool_end": _on_tool_end,
        "answer": _on_answer,
        "agent_error": _on_agent_error,
        "policy_alert": _on_policy_alert,
        "permission_request": _on_permission_request,
        "permission_resolved": _on_permission_resolved,
        "user_input_request": _on_user_input_request,
        "tool_confirm_denied": _on_tool_confirm_denied,
        "agent_created": _on_agent_created,
        "skill_use": _on_skill_use,
        "context_usage": _on_context_usage,
        "speed": _on_speed,
        # tool_args is handled before dispatch (merges into the pending tool_call).
    }


def _path_access_question(args: Dict[str, Any]) -> str:
    """The question an ``allow_path_access`` prompt asks, worded for its kind."""
    path = visible_strict(args["path"])
    kind = args.get("kind")
    if kind == "folder":
        return f"Allow GAIA to use the folder {path} and everything in it for this session?"
    if kind == "file":
        return f"Allow GAIA to use the file {path} for this session?"
    return f"Allow GAIA to use {path} for this session?"


def _project_trust_question(args: Dict[str, Any]) -> str:
    """The question a ``trust_project_folder`` prompt asks, naming what it would read."""
    files = args.get("files")
    shown = (
        ", ".join(visible_strict(str(f)) for f in files)
        if isinstance(files, list)
        else "its files"
    )
    return (
        f"Trust {visible_strict(args['folder'])}? GAIA would put {shown} in the model's prompt "
        "as that project's instructions, now and every time you work in this "
        "folder. The project provides these instructions. Trusting it also lets "
        "new terminal sessions save ordinary files here without asking unless "
        "you turn on Ask mode."
    )


def _normalize_options(event: Dict[str, Any]) -> List[Dict[str, str]]:
    """Build the canonical ``options`` array for a ``needs_input`` event.

    Prefers the rich ``options`` list (``{value, label, description}``) and falls
    back to the flat ``choices`` strings, so a caller that only passed choices
    still gets a pickable list rather than an unlabelled blob buried in prose.
    """
    out: List[Dict[str, str]] = []
    raw_options = event.get("options")
    if isinstance(raw_options, list):
        for item in raw_options:
            if not isinstance(item, dict):
                continue
            value = str(item.get("value") or item.get("label") or "").strip()
            if not value:
                continue
            out.append(
                {
                    "value": value,
                    "label": str(item.get("label") or value),
                    "description": str(item.get("description") or ""),
                }
            )
    if out:
        return out
    for choice in event.get("choices") or []:
        text = str(choice).strip()
        if text:
            out.append({"value": text, "label": text, "description": ""})
    return out


#: Tools whose confirmation shows a command or code, rendered by
#: :func:`render_command_summary` instead of as a ``key="value"`` clause.
COMMAND_SUMMARY_TOOLS = frozenset({"run_shell_command", "wait_for_condition"})
CODE_SUMMARY_TOOLS = frozenset({"run_python", "execute_python_file"})
#: The bundled calendar skill's writes, as they register once it loads.
CALENDAR_WRITE_TOOLS = frozenset(
    {
        "calendar/create_calendar_event",
        "calendar/update_calendar_event",
        "calendar/cancel_calendar_event",
    }
)


#: Longest a command may be before its middle is elided. Head AND tail are
#: kept: for a shell line the part the decision turns on is often at the end.
SUMMARY_COMMAND_CHARS = 240
#: Longest the "in <folder>" line may be before the middle folders are elided.
SUMMARY_LOCATION_CHARS = 48
#: Longest a code snippet may run, in lines, before its middle is elided.
SUMMARY_CODE_LINES = 12


#: Set while rendering a prompt's uncut copy (``full_summary``): nothing is elided.
_UNCUT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "gaia_prompt_uncut", default=False
)


#: Longest one argument value a ``needs_confirmation`` carries in ``args``.
#: Generous on purpose: this is what the user reads before approving code.
PROMPT_ARG_VALUE_CHARS = 64_000


#: Keys GAIA writes into a prompt's arguments; the agent refuses them from a model.
PROMPT_ONLY_ARGS = frozenset(
    {
        RISK_NOTE_ARG,
        SCRATCH_ARG,
        EXACT_TEXT_ARG,
        RESOLVED_PATH_ARG,
        NEEDS_PERSON_ARG,
        NEW_FILES_ARG,
        RERUN_QUESTION_ARG,
        SCRIPT_ARG,
        SITE_ARG,
    }
)


def _model_call_args(event: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
    """The gated call's arguments as the model sent them.

    ``call_args`` is set when the prompt adds to the noted call. Without it,
    ``args`` lose only the prompt-only keys: the one path that adds a folder
    (``Agent._execute_tool``) always notes the call, so any other folder is
    the model's own, or part of a prompt GAIA raised itself (path access).
    """
    call_args = event.get("call_args")
    if isinstance(call_args, dict):
        return call_args
    return {k: v for k, v in args.items() if k not in PROMPT_ONLY_ARGS}


def bounded_prompt_args(args: Dict[str, Any]) -> "tuple[Dict[str, Any], bool]":
    """*args* made JSON-safe with every value capped; and whether any was cut.

    A cut value ends with a note saying how much is missing, never silently.
    """
    out: Dict[str, Any] = {}
    truncated = False
    for key, value in args.items():
        if value is None or isinstance(value, (bool, int, float)):
            out[str(key)] = value
            continue
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        if len(text) > PROMPT_ARG_VALUE_CHARS:
            hidden = len(text) - PROMPT_ARG_VALUE_CHARS
            out[str(key)] = (
                text[:PROMPT_ARG_VALUE_CHARS]
                + f"\n… [+{hidden:,} more characters not shown]"
            )
            truncated = True
        else:
            out[str(key)] = value if isinstance(value, str) else json.loads(text)
    return out, truncated


def _elide_middle(text: str, limit: int) -> str:
    """Keep the head and the tail of *text*, saying how much was cut."""
    if len(text) <= limit or _UNCUT.get():
        return text
    head = limit * 3 // 5
    tail = limit - head
    hidden = len(text) - head - tail
    return f"{text[:head]} …[{hidden:,} chars]… {text[-tail:]}"


def _short_location(path: str, workspace: str) -> str:
    """*path* as the user would name it: relative to the workspace, else ~-rooted.

    Returns "" when *path* IS the workspace — there is nothing to say.
    """
    sep = "\\" if "\\" in path and "/" not in path else "/"
    norm = os.path.normcase(os.path.normpath(path))
    ws = os.path.normcase(os.path.normpath(workspace)) if workspace else ""
    if ws and norm == ws:
        return ""
    if ws and norm.startswith(ws + os.sep):
        return "." + sep + os.path.normpath(path)[len(ws) + 1 :]
    home = os.path.expanduser("~")
    shown = os.path.normpath(path)
    if home and os.path.normcase(shown).startswith(os.path.normcase(home) + os.sep):
        shown = "~" + shown[len(home) :]
    if len(shown) <= SUMMARY_LOCATION_CHARS or _UNCUT.get():
        return shown
    parts = shown.replace("\\", "/").split("/")
    if len(parts) <= 4:
        return _elide_middle(shown, SUMMARY_LOCATION_CHARS)
    return sep.join(parts[:2] + ["…"] + parts[-2:])


def _strip_base(command: str, base: str) -> str:
    """Drop ``base`` + separator where it starts a path token. Never a root.

    The home folder becomes ``~`` rather than nothing: stripped bare, ``ls ~/src``
    reads as ``ls src``, which names a folder the user may be sitting in.
    """
    base = os.path.normpath(base).rstrip("\\/") if base else ""
    if not base or os.path.dirname(base) == base or len(base) < 3:
        return command
    flags = re.IGNORECASE if os.name == "nt" else 0
    home = os.path.normpath(os.path.expanduser("~"))
    if os.path.normcase(base) == os.path.normcase(home):
        pattern = r"(^|[\s\"'=])" + re.escape(base) + r"([\\/])"
        return re.sub(pattern, r"\1~\2", command, flags=flags)
    pattern = r"(^|[\s\"'=])" + re.escape(base) + r"[\\/]"
    return re.sub(pattern, r"\1", command, flags=flags)


def _split_leading_cd(command: str) -> "tuple[str, str]":
    """``cd <dir> && rest`` → ``(dir, rest)``; anything else → ``("", command)``."""
    stripped = command.strip()
    for prefix in ("cd /d ", "cd ", "pushd ", "Set-Location "):
        if not stripped.lower().startswith(prefix.lower()):
            continue
        rest = stripped[len(prefix) :]
        for joiner in (" && ", "; "):
            target, sep, tail = rest.partition(joiner)
            if sep and tail.strip():
                return target.strip().strip('"').strip("'"), tail.strip()
    return "", command


#: Why a script's content is not on its prompt, in plain words.
_UNREADABLE_SCRIPT = {
    "missing": "This file does not exist, so there is no code to show.",
    "not_text": "This file is not text, so its code can't be shown.",
    "too_large": "This file is too large to show here.",
    "unreadable": "GAIA could not read this file, so its code isn't shown.",
}


def _code_summary(code: str, unseen: int = 0, where: str = "") -> str:
    """*code* cut to :data:`SUMMARY_CODE_LINES`, counting every line left out.

    *unseen* is how many more lines follow *code* that the prompt was never
    given; the end of the code is then not on hand, so only its start shows.
    *where* is the file the code was read from: a cut then names it, since a
    terminal prompt has no way to show the rest.
    """
    lines = [
        _elide_middle(line, SUMMARY_COMMAND_CHARS)
        for line in code.strip("\n").splitlines() or [""]
    ]
    read_it = f": open {where} to read them" if where else ""
    if unseen:
        keep = len(lines) if _UNCUT.get() else SUMMARY_CODE_LINES
        hidden = max(len(lines) - keep, 0) + unseen
        lines = lines[:keep] + [f"…[{hidden} more lines not shown{read_it}]"]
    elif len(lines) > SUMMARY_CODE_LINES and not _UNCUT.get():
        hidden = len(lines) - SUMMARY_CODE_LINES
        lines = (
            lines[: SUMMARY_CODE_LINES - 4]
            + [f"…[{hidden} more lines{read_it}]…"]
            + lines[-4:]
        )
    return "\n".join(lines)


def _script_summary(script: Any, path: str = "") -> str:
    """The lines a file-running prompt shows under the file's *path*."""
    if not isinstance(script, dict):
        return ""
    if isinstance(script.get("text"), str):
        if not script["text"].strip():
            return "This file is empty."
        hidden = script.get("hidden_lines")
        return _code_summary(
            script["text"], hidden if isinstance(hidden, int) else 0, path
        )
    return _UNREADABLE_SCRIPT.get(
        str(script.get("unreadable")), _UNREADABLE_SCRIPT["unreadable"]
    )


def render_calendar_summary(args: Dict[str, Any]) -> str:
    """What a calendar change does, whole: the generic clause cuts long attendee lists.

    Attendees go last, because a terminal too short for them clips the middle and says
    so, and the event and its changes must survive that.
    """

    def plain(key: str) -> str:
        value = str(args.get(key) or "")
        return strip_untrusted_field_markers(value).strip()

    def span(begins: str, ends: str) -> str:
        return f"{plain(begins)} to {plain(ends)}" if plain(ends) else plain(begins)

    rows = [
        ("Title", plain("title")),
        ("Event", plain("expected_title")),
        ("When", span("start", "end") or plain("expected_start")),
        ("New title", plain("new_title")),
        ("New time", span("new_start", "new_end")),
        ("Account", plain("calendar_account")),
        ("Location", plain("location")),
        ("New location", plain("new_location")),
        ("Description", plain("description")),
        ("New description", plain("new_description")),
    ]
    lines = [f"{label}: {value}" for label, value in rows if value]
    people = args.get("notify_attendees")
    names = [
        strip_untrusted_field_markers(str(p))
        for p in (people if isinstance(people, list) else [])
    ]
    lines.append(f"Notifies: {', '.join(names) or 'nobody'}")
    return "\n".join(lines)


def render_command_summary(
    tool: str, args: Dict[str, Any], workspace: Optional[str] = None
) -> str:
    """The command (or code) a gated call runs, shown once and readably.

    A leading ``cd <folder> &&`` becomes an ``in <folder>`` line, folder paths
    inside the command become relative to it, and the workspace itself is never
    spelled out, except that a home-folder workspace shows as ``~``, so a path
    under home can't read as one in the project. Anything long is shortened head AND tail, with the cut counted,
    so the end of the command stays visible. Arguments other than the command
    and its folder follow in brackets — a hidden key is a hidden side effect.
    """
    workspace = workspace if workspace is not None else os.getcwd()
    shown_keys = {
        "command",
        "working_directory",
        "code",
        "file_path",
        RISK_NOTE_ARG,
        SCRATCH_ARG,
        SCRIPT_ARG,
        # The re-run question is the card's own text, carried as
        # ``rerun_question``; shown here it would be an unshortened "extra".
        RERUN_QUESTION_ARG,
    }
    if args.get(RISK_NOTE_ARG) and tool in COMMAND_SUMMARY_TOOLS:
        # GAIA's checks did not vouch for this line, so the user approves the
        # exact text the shell receives: never shortened, never reflowed.
        folder = str(args.get("working_directory") or workspace)
        others = [
            f"{key}={args[key]}"
            for key in sorted(args)
            if key not in shown_keys and args[key] not in (None, "")
        ]
        tail = f"\n({visible_line(', '.join(others))})" if others else ""
        command = "\n".join(
            visible_strict(line) for line in str(args.get("command") or "").split("\n")
        )
        return f"{command}\nin {visible_strict(folder)}{tail}"
    if tool in CODE_SUMMARY_TOOLS:
        if isinstance(args.get("code"), str):
            body = _code_summary(args["code"])
            script = ""
        else:
            path = str(args.get("file_path") or "")
            body = visible_strict(
                _short_location(path, workspace) or os.path.basename(path)
            )
            # A path does not say what the file does: its code follows.
            script = _script_summary(args.get(SCRIPT_ARG), path)
        location = ""
    else:
        command = str(args.get("command") or "").strip()
        cd_target, command = _split_leading_cd(command)
        folder = str(args.get("working_directory") or "")
        if cd_target:
            # The cd decides where the command runs; it is never dropped.
            folder = os.path.join(folder or workspace, cd_target)
        # Paths are shortened only relative to the folder the command runs in —
        # stripping any other prefix would name a different file.
        command = _strip_base(command, folder or workspace)
        body = visible_strict(
            _elide_middle(" ".join(command.split()), SUMMARY_COMMAND_CHARS)
        )
        location = visible_strict(_short_location(folder, workspace)) if folder else ""
        script = ""

    extras = [
        f"{key}={json.dumps(args[key], default=str) if not isinstance(args[key], str) else args[key]}"
        for key in sorted(args)
        if key not in shown_keys and args[key] not in (None, "")
    ]
    out = body
    if extras:
        out += f"  ({visible_line(', '.join(extras))})"
    if script:
        out += f"\n{script}"
    if location:
        out += f"\nin {location}"
    return out


#: Longest a single argument value may be in a confirmation summary. Past this
#: the value is elided: the prompt has to fit a modal, and a payload nobody can
#: read is not disclosure.
#:
#: Sized for the longest thing a person actually has to read before answering —
#: the body of a comment about to be posted publicly. At 180 a routine triage
#: reply was cut mid-sentence, so "approve this exact command" meant approving
#: text the user could not see. A modal wraps, so the cost of the extra lines is
#: scrolling; the cost of the old cap was unread consent.
INVOCATION_VALUE_CHARS = 600

#: Longest the whole rendered argument clause may be.
INVOCATION_TOTAL_CHARS = 1200

#: A multi-line value (file content, an edit's old/new text) keeps its line
#: breaks; flattened, "line 1 line 2" hides the structure being approved.
INVOCATION_BLOCK_LINES = 12
INVOCATION_BLOCK_LINE_CHARS = 200
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _quote_value(text: str) -> str:
    """Quote a value so its own quotes cannot be read as the value's end."""
    if '"' not in text:
        return f'"{text}"'
    if "'" not in text:
        return f"'{text}'"
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_invocation(args: Dict[str, Any]) -> str:
    """Render a tool call's arguments as one compact, readable clause.

    A permission prompt that names only the tool ("Run 'run_shell_command'?")
    hides the one thing the decision turns on, which trains people to approve
    without looking. Every argument name is shown — a hidden key is a hidden
    side effect — and only oversized values are elided.
    """
    if not isinstance(args, dict) or not args:
        return ""
    parts = []
    blocks = []
    for key in sorted(args):
        value = args[key]
        name = key in NAME_ARGS
        # A name stays one line, its tab, CR and LF shown as codes.
        if not name and isinstance(value, str) and "\n" in value.strip():
            blocks.append(_render_block(key, value))
            continue
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        # A name reads as exactly one name, coded before any whitespace is
        # squashed; other text keeps emoji and scripts.
        text = visible_strict(text) if name else visible_line(" ".join(text.split()))
        if len(text) > INVOCATION_VALUE_CHARS:
            hidden = len(text) - INVOCATION_VALUE_CHARS
            # Never a bare "…". A silent cut reads as the whole value, so the
            # user approves text they were never shown and does not know it.
            text = f"{text[:INVOCATION_VALUE_CHARS]}… [+{hidden:,} more characters not shown]"
        parts.append(f"{visible_strict(key)}={_quote_value(text)}")
    clause = ", ".join(parts)
    if len(clause) > INVOCATION_TOTAL_CHARS:
        hidden = len(clause) - INVOCATION_TOTAL_CHARS
        clause = (
            clause[:INVOCATION_TOTAL_CHARS]
            + f"… [+{hidden:,} more characters not shown]"
        )
    return clause + "".join(blocks)


def _render_block(key: str, value: str) -> str:
    """Render a multi-line value as an indented block, so its lines stay lines."""
    lines = value.strip("\n").splitlines()
    # A command's words get the name rule; a body keeps its script.
    shown_as = visible_strict if key == "command" else visible
    shown = []
    for line in lines[:INVOCATION_BLOCK_LINES]:
        # Tabs as spaces so indentation survives; other controls shown, not obeyed.
        line = shown_as(
            _CONTROL_CHARS.sub(lambda c: f"\\x{ord(c.group()):02x}", line.expandtabs(4))
        )
        if len(line) > INVOCATION_BLOCK_LINE_CHARS:
            hidden = len(line) - INVOCATION_BLOCK_LINE_CHARS
            line = f"{line[:INVOCATION_BLOCK_LINE_CHARS]}… [+{hidden:,} more characters not shown]"
        shown.append(f"    {line}")
    if len(lines) > INVOCATION_BLOCK_LINES:
        hidden = len(lines) - INVOCATION_BLOCK_LINES
        shown.append(f"    … [+{hidden:,} more lines not shown]")
    return f"\n{visible_strict(key)}:\n" + "\n".join(shown)


__all__ = [
    "CanonicalTranslator",
    "bounded_prompt_args",
    "TERMINAL_TYPES",
    "render_command_summary",
    "render_invocation",
]
