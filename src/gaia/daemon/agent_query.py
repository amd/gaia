# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Thin-client driver: run an agent's ``/query`` loop through the daemon relay
and render the canonical SSE event stream to the console (V2-8, #2152).

This is the CLI's data plane. ``gaia chat``, ``gaia -p`` and other front-doors
ensure the daemon + sidecar, then stream
``POST /v1/<agent>/query`` through the daemon relay (``ANY /v1/<agent>/*``,
#2150), presenting ONLY the daemon client token — the sidecar's port and bearer
never leave the daemon. The seven canonical event types (spec #2015/#2016) —

    status | token | tool_call | tool_result | needs_confirmation | final | error

— are parsed off the SSE wire and rendered here; the stream ends with exactly one
``final`` or ``error``.

No silent fallbacks (CLAUDE.md): a daemon that is unreachable, a relay that
refuses the query, or a stream that ends without a terminal event all surface as
a loud, actionable :class:`~gaia.daemon.errors.DaemonError` or a rendered
terminal ``error`` — never a quiet in-process fallback that masks a broken
daemon.
"""

from __future__ import annotations

import datetime
import json
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from gaia.daemon import client, paths
from gaia.daemon.constants import AUTH_SCHEME
from gaia.daemon.errors import DaemonError
from gaia.daemon.timeouts import DEFAULT_AGENT_READ_TIMEOUT, agent_read_timeout
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Canonical event types that terminate a ``/query`` stream (spec §3 — mirrors
#: the relay's own ``TERMINAL_TYPES``).
TERMINAL_TYPES = frozenset({"final", "error"})

#: Connect fast (a dead daemon should fail quickly); read generously — a single
#: upstream chunk spans a whole agent-loop step (matches the relay's read timeout).
_CONNECT_TIMEOUT = 10.0
# Historical floor retained for callers that inspect this module; run_query()
# resolves the effective value at request time with agent_read_timeout().
_READ_TIMEOUT = DEFAULT_AGENT_READ_TIMEOUT
#: Cancel POST must never wait out the read timeout.
_CANCEL_TIMEOUT = 10.0


@dataclass
class QueryOutcome:
    """The result of one relayed ``/query`` run."""

    exit_code: int
    terminal_type: Optional[str]  # "final" | "error" | None (no terminal seen)
    final_answer: Optional[str] = None
    error_detail: Optional[str] = None
    trace_path: Optional[str] = None  # set when run_query(trace=True)
    # The final answer reports a failed run (the model call failed), not an answer.
    failed: bool = False
    # The final's ``usage`` (steps, tools_used, tokens, input/cached tokens).
    usage: Optional[Dict[str, Any]] = None
    # The turn's model messages; the agent sends them only when ``turns`` was sent.
    model_messages: Optional[List[Dict[str, Any]]] = None
    # The run's time limit stopped the turn (contract >= 2.32).
    time_limit_reached: bool = False
    # Tools the run's restrictions withheld (contract >= 2.32).
    withheld_tools: Optional[List[str]] = None
    # Tools denied by unattended policy when a later tool still answered.
    skipped_tools: Optional[List[str]] = None


#: The flagship contract that applies the one-shot run fields below.
RUN_SCOPED_MIN_API = (2, 32)

#: ``run_query`` keyword -> the ``gaia -p`` flag that asks for it.
RUN_SCOPED_FLAGS = {
    "time_limit": "--time-limit",
    "disallowed_tools": "--disallowed-tools",
    "no_web": "--no-web",
    "no_skills": "--no-skills",
    "skip_permissions": "--dangerously-skip-permissions",
    "full_access": "--full-access",
}


class ConsoleRenderer:
    """Render canonical SSE events to the console.

    The agent's answer (streamed ``token`` deltas and the terminal ``final``)
    goes to **stdout** so ``gaia -p`` stays pipe-friendly — its stdout is
    the answer, matching the retired in-process path. Progress (``status`` /
    ``tool_call`` / ``tool_result`` / ``needs_confirmation``) and errors go to
    **stderr** so they never pollute a captured answer. ``--verbose`` widens the
    progress detail (tool arguments, result payloads).
    """

    def __init__(self, *, verbose: bool = False, out=None, err=None) -> None:
        self._verbose = verbose
        self._out = out if out is not None else sys.stdout
        self._err = err if err is not None else sys.stderr
        # Track whether any answer token has been streamed so the terminal
        # ``final`` does not reprint the full answer on top of the live tokens.
        self._answer_streamed = False
        self._last_task: Optional[str] = None
        self.final_answer: Optional[str] = None
        self.final_failed = False
        self.final_usage: Optional[Dict[str, Any]] = None
        self.final_model_messages: Optional[List[Dict[str, Any]]] = None
        self.final_time_limit_reached = False
        self.final_withheld_tools: Optional[List[str]] = None
        self.final_skipped_tools: Optional[List[str]] = None
        self.error_detail: Optional[str] = None

    # -- dispatch ----------------------------------------------------------

    def render(self, event: Dict[str, Any]) -> None:
        etype = event.get("type")
        handler = getattr(self, f"_on_{etype}", None) if etype else None
        if handler is None:
            self._on_unknown(event)
            return
        handler(event)

    # -- per-type renderers ------------------------------------------------

    def _on_status(self, event: Dict[str, Any]) -> None:
        message = str(event.get("message", "")).strip()
        if message:
            print(f"  … {message}", file=self._err, flush=True)

    def _on_speed(self, event: Dict[str, Any]) -> None:
        """The Agent UI's live speed meter; a terminal prints the answer, not its pace."""

    def _on_token(self, event: Dict[str, Any]) -> None:
        delta = event.get("delta", "")
        if not delta:
            return
        self._answer_streamed = True
        print(delta, end="", file=self._out, flush=True)

    def _on_tool_call(self, event: Dict[str, Any]) -> None:
        tool = event.get("tool", "unknown")
        if self._verbose:
            args = event.get("args") or {}
            print(f"  🔧 {tool}({_compact(args)})", file=self._err, flush=True)
        else:
            print(f"  🔧 {tool}", file=self._err, flush=True)

    def _on_tool_result(self, event: Dict[str, Any]) -> None:
        tool = event.get("tool", "unknown")
        if self._verbose:
            data = event.get("data")
            print(f"  ✓ {tool} → {_compact(data)}", file=self._err, flush=True)
        else:
            print(f"  ✓ {tool}", file=self._err, flush=True)

    def _on_needs_confirmation(self, event: Dict[str, Any]) -> None:
        action = event.get("action", "action")
        summary = str(event.get("summary", "")).strip()
        line = f"  ⚠️  confirmation needed: {action}"
        if summary:
            line += f" — {summary}"
        print(line, file=self._err, flush=True)

    def _on_task_list(self, event: Dict[str, Any]) -> None:
        # Re-sent on every tool call; print a line only when a new step starts.
        items = event.get("items") or []
        for position, item in enumerate(items, 1):
            if not isinstance(item, dict) or item.get("status") != "in_progress":
                continue
            content = str(item.get("content", ""))
            if content != self._last_task:
                self._last_task = content
                print(
                    f"  [>] {position}/{len(items)} {content}",
                    file=self._err,
                    flush=True,
                )

    def _on_final(self, event: Dict[str, Any]) -> None:
        answer = str(event.get("answer", "") or "")
        self.final_answer = answer
        self.final_failed = bool(event.get("failed"))
        self.final_usage = event.get("usage")
        self.final_model_messages = event.get("model_messages")
        self.final_time_limit_reached = bool(event.get("time_limit_reached"))
        self.final_withheld_tools = event.get("withheld_tools")
        self.final_skipped_tools = event.get("skipped_tools")
        if self._answer_streamed:
            # Tokens already printed the answer live — just end the line cleanly.
            if answer:
                print("", file=self._out, flush=True)
        elif answer:
            print(answer, file=self._out, flush=True)
        if self._verbose:
            usage = event.get("usage")
            if usage:
                print(f"  ℹ️  {_compact(usage)}", file=self._err, flush=True)

    def _on_error(self, event: Dict[str, Any]) -> None:
        detail = str(event.get("detail", "") or "unknown agent error")
        self.error_detail = detail
        if self._answer_streamed:
            print("", file=self._out, flush=True)
        source = event.get("source")
        suffix = f" (source: {source})" if source else ""
        print(f"❌ {detail}{suffix}", file=self._err, flush=True)

    def _on_unknown(self, event: Dict[str, Any]) -> None:
        # An unknown canonical type must be visible, never silently dropped
        # (contract §7, receiving-end rule).
        print(
            f"  [unknown event: {_compact(event)}]",
            file=self._err,
            flush=True,
        )

    def on_interrupt(self) -> None:
        """Rendered when the user Ctrl-C's mid-run."""
        if self._answer_streamed:
            print("", file=self._out, flush=True)
        print("⏹  cancelled.", file=self._err, flush=True)

    def on_trace_written(self, path: str) -> None:
        """Rendered once ``--trace`` has flushed the run's events to disk."""
        print(f"  📝 trace written to {path}", file=self._err, flush=True)


def _compact(value: Any, limit: int = 200) -> str:
    """Compact one-line repr of a value for verbose/progress lines."""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _iter_sse_events(response):
    """Yield parsed JSON events from an SSE ``response`` (requests, stream=True).

    Minimal SSE framing: accumulate ``data:`` field lines until a blank line, then
    parse the joined payload as JSON. Comment lines (``:`` heartbeats) are
    ignored. A malformed ``data:`` payload is logged loudly but does not abort the
    stream — the terminal-event contract is enforced by the caller.
    """
    data_lines: List[str] = []

    def _flush():
        if not data_lines:
            return None
        payload = "\n".join(data_lines)
        data_lines.clear()
        try:
            return json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            logger.warning(
                "agent_query: unparseable SSE data payload (%.120r) — skipped",
                payload,
            )
            return None

    for raw in response.iter_lines(decode_unicode=True):
        # requests yields None for keep-alive newlines on some transports.
        if raw is None:
            continue
        if raw == "":
            event = _flush()
            if event is not None:
                yield event
            continue
        if raw.startswith(":"):  # SSE comment / heartbeat
            continue
        field, _, value = raw.partition(":")
        if field == "data":
            data_lines.append(value[1:] if value.startswith(" ") else value)
    # Flush a trailing frame with no terminating blank line (EOF mid-frame).
    event = _flush()
    if event is not None:
        yield event


def _best_effort_cancel(inst, agent_id: str, run_id: str) -> None:
    """Ask the relay to cancel the run (best-effort — the sidecar may be dead)."""
    import requests

    url = f"{inst.base_url}/v1/{agent_id}/query/{run_id}/cancel"
    try:
        requests.post(
            url,
            headers={"Authorization": f"{AUTH_SCHEME} {inst.token}"},
            timeout=_CANCEL_TIMEOUT,
        )
    except requests.exceptions.RequestException as e:
        logger.warning(
            "agent_query: best-effort cancel for '%s' run_id=%s failed: %s",
            agent_id,
            run_id,
            e,
        )


def _consume(
    response,
    renderer: ConsoleRenderer,
    sink: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    """Render each event; return the terminal type seen (``final``/``error``) or
    ``None`` if the stream ended without one.

    When *sink* is given, every event is appended to it as it arrives, so a run
    cut short by Ctrl-C or a crashed sidecar still yields the events seen so far.
    """
    terminal_type: Optional[str] = None
    for event in _iter_sse_events(response):
        if sink is not None:
            sink.append(event)
        renderer.render(event)
        if event.get("type") in TERMINAL_TYPES:
            terminal_type = event.get("type")
            break
    return terminal_type


def _write_trace(
    *,
    agent_id: str,
    payload: Dict[str, Any],
    events: List[Dict[str, Any]],
    terminal_type: Optional[str],
    renderer: ConsoleRenderer,
) -> str:
    """Write the run's request + full canonical event stream to a JSON file in
    the current working directory and return its absolute path.

    The relay path has no in-process agent to introspect, so the SSE stream *is*
    the trace: every ``status``/``token``/``tool_call``/``tool_result``/
    ``needs_confirmation`` frame the sidecar emitted, in order, plus the request
    that produced them.
    """
    stamp = datetime.datetime.now()
    run_id = str(payload.get("run_id") or "")
    # run_id in the name so two REPL turns inside the same second can't collide.
    name = f"{agent_id}_trace_{stamp.strftime('%Y%m%d_%H%M%S')}_{run_id[:8]}.json"
    path = (Path.cwd() / name).resolve()
    document = {
        "agent_id": agent_id,
        "run_id": run_id,
        "recorded_at": stamp.isoformat(timespec="seconds"),
        "request": {k: v for k, v in payload.items() if k != "run_id"},
        "terminal_type": terminal_type,
        "final_answer": renderer.final_answer,
        "error_detail": renderer.error_detail,
        "events": events,
    }
    try:
        path.write_text(
            json.dumps(document, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
    except OSError as e:
        raise DaemonError(
            f"could not write the '{agent_id}' --trace file to {path}: {e}. "
            "Re-run from a writable working directory, or drop --trace."
        ) from e
    renderer.on_trace_written(str(path))
    return str(path)


def run_query(
    agent_id: str,
    query: str,
    *,
    context: Optional[List[Dict[str, str]]] = None,
    model: Optional[str] = None,
    max_steps: Optional[int] = None,
    session_id: Optional[str] = None,
    renderer: Optional[ConsoleRenderer] = None,
    verbose: bool = False,
    trace: bool = False,
    working_directory: Optional[str] = None,
    allowed_paths: Optional[List[str]] = None,
    turns: Optional[List[List[Dict[str, Any]]]] = None,
    surface: Optional[str] = None,
    can_answer_questions: Optional[bool] = None,
    time_limit: Optional[int] = None,
    disallowed_tools: Optional[List[str]] = None,
    no_web: bool = False,
    no_skills: bool = False,
    skip_permissions: bool = False,
    full_access: bool = False,
) -> QueryOutcome:
    """Ensure the daemon + *agent_id* sidecar, stream ``POST /v1/<agent>/query``
    through the relay, and render the canonical SSE events.

    ``session_id``, when given, resolves the SAME agent across calls sharing
    it (#2829, contract 2.12) instead of a throwaway per-call agent — so a
    caller that keeps reusing one id (e.g. an interactive REPL) gets a
    conversation, not amnesia between turns. Omitted -> today's behaviour
    exactly, matching ``model``/``max_steps``: left out of the payload dict
    entirely rather than sent as ``null``, so an older sidecar's strict
    request model never sees an unknown field.

    ``trace`` records the request and every canonical event to
    ``./<agent_id>_trace_<timestamp>_<run_id>.json`` (path echoed on stderr, returned
    as ``QueryOutcome.trace_path``) — the relay-path equivalent of the in-process
    agent's ``--trace``, which has no agent object here to introspect. A run cut
    short by Ctrl-C or a dead sidecar still writes what it saw.

    ``working_directory`` and ``allowed_paths`` give the agent the caller's
    folder, as an in-process agent run from it would have; omitted, likewise.

    ``turns`` is the earlier turns as the model saw them; sent, even as ``[]``,
    it makes the ``final`` carry this turn's ``model_messages``. Omitted, likewise.

    ``surface`` names the front-end (``"cli"`` for ``gaia -p``) so the agent
    words its remedies for it; ``can_answer_questions=False`` says nobody will
    answer a mid-run question. Omitted, likewise.

    ``time_limit``, ``disallowed_tools``, ``no_web``, ``no_skills``,
    ``skip_permissions`` and ``full_access`` are the ``gaia -p`` flags, applied
    by the agent to this one run (contract >= 2.32). They need a one-shot run
    (no ``session_id``), and an agent that predates them is refused with a
    :class:`DaemonError` before the turn starts, never run without them.

    The CLI presents ONLY the daemon client token; it never learns the sidecar's
    port or bearer. Returns a :class:`QueryOutcome` whose ``exit_code`` is 0 on a
    terminal ``final``, 1 on a terminal ``error`` (or a stream that ends without
    one), and 130 on Ctrl-C. Raises :class:`DaemonError` if the daemon/relay
    cannot be reached at all — a broken daemon is loud, not masked.
    """
    import requests

    renderer = renderer or ConsoleRenderer(verbose=verbose)

    run_scoped: Dict[str, Any] = {
        key: value
        for key, value in (
            ("time_limit", time_limit),
            ("disallowed_tools", list(disallowed_tools or [])),
            ("no_web", no_web),
            ("no_skills", no_skills),
            ("skip_permissions", skip_permissions),
            ("full_access", full_access),
        )
        if value
    }
    if run_scoped and session_id:
        raise ValueError(
            f"{_flag_names(run_scoped)} apply to one run only and can't be sent "
            "with a session_id."
        )

    # Ensure the daemon is up and the sidecar is running (loud on failure).
    inst = client.ensure_agent(agent_id)
    if run_scoped:
        _require_run_scoped_support(inst, agent_id, run_scoped)

    run_id = str(uuid.uuid4())
    payload: Dict[str, Any] = {
        "query": query,
        "run_id": run_id,
        "context": context or [],
    }
    if model:
        payload["model"] = model
    if max_steps is not None:
        payload["max_steps"] = max_steps
    if session_id:
        payload["session_id"] = session_id
    if working_directory:
        payload["working_directory"] = working_directory
    if allowed_paths:
        payload["allowed_paths"] = list(allowed_paths)
    if turns is not None:
        payload["turns"] = list(turns)
    if surface:
        payload["surface"] = surface
    if can_answer_questions is not None:
        payload["can_answer_questions"] = can_answer_questions
    payload.update(run_scoped)

    url = f"{inst.base_url}/v1/{agent_id}/query"
    headers = {
        "Authorization": f"{AUTH_SCHEME} {inst.token}",
        "Accept": "text/event-stream",
    }

    trace_events: Optional[List[Dict[str, Any]]] = [] if trace else None

    def _trace(*, terminal_type: Optional[str]) -> Optional[str]:
        if trace_events is None:
            return None
        return _write_trace(
            agent_id=agent_id,
            payload=payload,
            events=trace_events,
            terminal_type=terminal_type,
            renderer=renderer,
        )

    try:
        with requests.post(
            url,
            headers=headers,
            json=payload,
            stream=True,
            timeout=(_CONNECT_TIMEOUT, agent_read_timeout()),
        ) as response:
            if response.status_code != 200:
                raise DaemonError(
                    f"the daemon relay refused the '{agent_id}' query "
                    f"(HTTP {response.status_code}): {client.error_detail(response)} "
                    f"Check `gaia daemon status` and the daemon log at "
                    f"{paths.log_path()}."
                )
            terminal_type = _consume(response, renderer, trace_events)
    except KeyboardInterrupt:
        # Closing the stream already triggers the relay's cancel propagation;
        # send an explicit cancel too so the sidecar stops between tool steps.
        _best_effort_cancel(inst, agent_id, run_id)
        renderer.on_interrupt()
        return QueryOutcome(
            exit_code=130,
            terminal_type=None,
            trace_path=_trace(terminal_type=None),
        )
    except requests.exceptions.RequestException as e:
        raise DaemonError(
            f"could not stream the '{agent_id}' query from the daemon at "
            f"{inst.base_url}: {e}. Check `gaia daemon status` and the daemon "
            f"log at {paths.log_path()}."
        ) from e

    if terminal_type is None:
        # The contract mandates exactly one terminal event — a stream that ends
        # without one is a failure, surfaced loudly rather than as a clean exit.
        detail = (
            f"the '{agent_id}' query stream ended without a terminal "
            "final/error event — the sidecar may have crashed mid-run. "
            f"Check `gaia daemon status` and the daemon log at {paths.log_path()}."
        )
        synthetic = {"type": "error", "detail": detail, "source": "cli"}
        if trace_events is not None:
            trace_events.append(synthetic)
        renderer.render(synthetic)
        return QueryOutcome(
            exit_code=1,
            terminal_type=None,
            error_detail=detail,
            trace_path=_trace(terminal_type=None),
        )

    failed = terminal_type == "final" and renderer.final_failed
    return QueryOutcome(
        exit_code=0 if terminal_type == "final" and not failed else 1,
        terminal_type=terminal_type,
        failed=failed,
        final_answer=renderer.final_answer,
        error_detail=renderer.error_detail,
        trace_path=_trace(terminal_type=terminal_type),
        usage=renderer.final_usage,
        model_messages=renderer.final_model_messages,
        time_limit_reached=renderer.final_time_limit_reached,
        withheld_tools=renderer.final_withheld_tools,
        skipped_tools=getattr(renderer, "final_skipped_tools", None),
    )


def _flag_names(run_scoped: Dict[str, Any]) -> str:
    return ", ".join(RUN_SCOPED_FLAGS[key] for key in run_scoped)


def _require_run_scoped_support(
    inst, agent_id: str, run_scoped: Dict[str, Any]
) -> None:
    """Refuse the run before it starts if *agent_id* can't apply its flags.

    An agent applies them when it speaks contract 2.32, or names them in
    ``capabilities.one_shot_fields`` (gaiacpp, whose contract is older). One
    that does neither would reject the fields or run the turn unrestricted.
    """
    import requests

    url = f"{inst.base_url}/v1/{agent_id}/version"
    try:
        response = requests.get(
            url,
            headers={"Authorization": f"{AUTH_SCHEME} {inst.token}"},
            timeout=_CONNECT_TIMEOUT,
        )
        response.raise_for_status()
        body = response.json()
        api = str(body.get("apiVersion") or "")
        capabilities = body.get("capabilities")
    except (requests.exceptions.RequestException, ValueError, AttributeError) as e:
        raise DaemonError(
            f"could not read the '{agent_id}' agent's version through the daemon "
            f"at {inst.base_url}: {e}. Check `gaia daemon status` and the daemon "
            f"log at {paths.log_path()}."
        ) from e
    try:
        have = tuple(int(part) for part in api.split(".")[:2])
    except ValueError:
        have = ()
    if len(have) == 2 and have >= RUN_SCOPED_MIN_API:
        return
    fields = (
        capabilities.get("one_shot_fields") if isinstance(capabilities, dict) else None
    )
    applied = set(fields) if isinstance(fields, list) else set()
    missing = {key: True for key in run_scoped if key not in applied}
    if not missing:
        return
    need = ".".join(str(n) for n in RUN_SCOPED_MIN_API)
    raise DaemonError(
        f"{_flag_names(missing)} needs a GAIA agent that speaks contract {need} "
        "or newer or lists the flag, and the one GAIA's background service runs "
        f"speaks {api or 'an unknown version'} and doesn't, so it would run the "
        "turn without it. Update GAIA. Or, if `flagship_agent` is `gaiacpp` in "
        "~/.gaia/config.json, run the turn on the Python agent: `gaia config set "
        "flagship_agent gaiapy`, then `gaia daemon stop-agent gaia` once nothing "
        "else is answering, and run gaia -p again."
    )


__all__ = ["run_query", "QueryOutcome", "ConsoleRenderer", "TERMINAL_TYPES"]
