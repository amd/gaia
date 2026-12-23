# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``POST /v1/gaia/query`` — the flagship agent's canonical streaming surface.

Implements the frozen v2 wire contract (`docs/spec/agent-ui-query-sse-contract.md`):
a `/query` POST returning `text/event-stream`, carrying the canonical event
vocabulary and terminated by **exactly one** ``final`` or ``error``. That
guarantee is what lets the daemon relay and the Go TUI treat every agent
identically.

The event translation itself is NOT reimplemented here — it lives in
``gaia.ui.sse_translation.CanonicalTranslator``, so this sidecar cannot drift
into a private dialect of the contract.

Scope note: the surfaces here are ``/init`` (readiness preflight), ``/query``,
``/query/{run_id}/cancel``, ``/query/{run_id}/respond``,
``/query/{run_id}/followup``, ``/query/{run_id}/tool_decision`` (contract >=
2.14), ``/sessions/{session_id}/bypass``, ``/sessions/{session_id}/workspace``
(contract >= 2.35), ``/sessions/{session_id}/internet``
(contract >= 2.23), ``/sessions/{session_id}/grants`` (contract >= 2.26),
``/sessions/{session_id}/tools`` (contract >= 2.27) and
``DELETE /sessions/{session_id}`` (contract >= 2.30).
``needs_input`` is answered over
``/respond`` on the run's existing stream; ``needs_confirmation`` is answered
the same way over ``/tool_decision`` — but only when there is a session to
hold the grant AND the caller declared it can answer (``can_confirm`` in
``query()``). A one-shot request (no ``session_id``, or
``can_answer_questions: false``) still ends such a run with a refusal (the
stateless D1 stub) rather than parking a run nobody can
answer. A ``surface: "cli"`` one-shot (``gaia -p``) instead denies the call and
goes on, and its ``final`` is judged as an in-process ``gaia -p`` judges it.

:func:`main` also owns the binary's TRANSPORT DISPATCH: ``--serve`` runs this
HTTP surface, anything else delegates to :mod:`gaiapy.stdio`. One
executable serves both, so the release matrix stays one artifact per platform.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import queue
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from gaiapy import caller_auth
from gaiapy.entry import main as _entry_main
from gaiapy.memory_dump import build_memory_dump
from gaiapy.session import validate_session_id
from gaiapy.session_registry import (
    PROVIDER_CLAUDE,
    PROVIDER_LOCAL,
    SessionCapacityError,
    build_session_agent,
    close_agent,
    mcp_idle_seconds,
    pop_skill_reload_warning,
)
from gaiapy.session_registry import registry as session_registry
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.responses import StreamingResponse

from gaia.agents.base import file_snapshots
from gaia.agents.base.agent import TurnCancel
from gaia.agents.base.history import fit_pushed_history, pushed_turns
from gaia.agents.base.readiness import start_advice, version_meets_min
from gaia.agents.tools.rag_tools import (
    _forget_evicted,
    index_limit,
    not_held,
    not_loaded_summary,
)
from gaia.daemon.broker_client import interactive_turn, queue_status_event
from gaia.listener_guard import keep_listening_after_client_resets
from gaia.llm.surface_hints import surface_wording
from gaia.logger import get_logger
from gaia.print_mode import (
    HARD_STOP_GRACE_S,
    NO_SKILLS_NOTE,
    NO_WEB_NOTE,
    restrict_tools,
    with_unattended_refusal,
)
from gaia.ui.sse_translation import TERMINAL_TYPES, CanonicalTranslator
from gaia.ui.turn_insights import turn_record
from gaia.version import LEMONADE_MIN_VERSION

logger = get_logger(__name__)

AGENT_ID = "gaia"

#: Bumped when the wire surface changes. The TUI's ``negotiate.go`` gates
#: optional request fields on this, so it must reflect real capability.
#: 2.13 (#3978) added ``GET /memory`` — the daemon-transport counterpart of
#: the stdio ``MEMORY_DUMP_QUERY`` sentinel.
#: 2.14 added ``/query/{run_id}/tool_decision`` and ``/sessions/{id}/bypass``,
#: and the ``claude`` provider value.
#: 2.15 (#3620) added ``POST /query/{run_id}/followup`` for mid-turn messages.
#: 2.16 (#4166) added ``/query``'s ``documents`` field.
#: 2.17 added ``GET /skills`` for the Agent UI's Skills settings.
#: 2.18 added ``/query``'s ``allowed_paths`` and ``memory`` fields.
#: 2.19 added ``/query``'s ``changes_turn_id`` field.
#: 2.20 added ``/query``'s ``surface`` field.
#: 2.21 added ``context`` to ``/query``'s ``final`` event.
#: 2.22 added ``/query``'s ``reasoning`` field.
#: 2.23 added ``/query``'s ``internet_off`` field and ``/sessions/{id}/internet``.
#: 2.24 added ``working_directory`` to ``/query``.
#: 2.25 added ``/query``'s ``turns`` field and ``final.model_messages``.
#: 2.26 added ``GET``/``DELETE /sessions/{id}/grants`` to list and revoke a
#: session's "always" answers, and ``/skills``' ``claude-project`` source.
#: 2.27 added ``GET /sessions/{id}/tools``: the tools the session's agent has.
#: 2.28 added the non-terminal ``context_usage`` event for a caller that sends
#: ``turns``: the turn's first call is measured before the answer streams.
#: 2.29 added ``final.route``: the model a ``hybrid`` session's turn ran on.
#: 2.30 added ``DELETE /sessions/{id}``: end a session and stop its MCP servers.
#: 2.31 added ``session_created`` on ``final``/``error``: the sidecar rebuilt
#: this turn's agent (eviction, restart, or first use).
#: 2.32 added ``/query``'s one-shot ``time_limit``, ``disallowed_tools``,
#: ``no_web``, ``no_skills``, ``skip_permissions`` and ``full_access`` (the
#: ``gaia -p`` flags), and ``final.time_limit_reached`` / ``withheld_tools``.
#: 2.33 added the non-terminal ``speed`` event: how fast a local model writes.
#: 2.34 added ``/query``'s ``turns_complete``: ``turns`` is the whole chat, so
#: the agent may summarize its older turns (``history_compaction``).
#: 2.35 added ``/sessions/{id}/workspace`` and ``/query``'s
#: ``workspace_folders``: a chat's folders without asking, shell commands in
#: the OS sandbox.
#: 2.36 added ``/query``'s ``reply_style`` field for spoken voice turns.
API_VERSION = "2.36"

#: ``/query`` fields that apply to one run only, so a request with a
#: ``session_id`` may not carry them: they must never outlive that run.
RUN_SCOPED_FIELDS = frozenset(
    {
        "time_limit",
        "disallowed_tools",
        "no_web",
        "no_skills",
        "skip_permissions",
        "full_access",
    }
)

#: How long a model call still running at the time limit is waited for.
_HARD_STOP_GRACE_S = HARD_STOP_GRACE_S

#: How long the stream allows the turn's context measurement before naming the
#: failure on ``final``, and how long the loop's own fallback measurement waits.
_CONTEXT_WAIT_SECONDS = 15.0

#: Budget for counting with the model's own tokenizer before the estimate stands in,
#: so a busy model server never holds up the answer.
_EXACT_COUNT_SECONDS = 2.0

#: A run parked with nothing to say still has to reset the client's read-idle
#: watchdog, or a long tool call reads as a dead stream.
_HEARTBEAT_SECONDS = 10.0

#: Inference backends ``/query`` accepts. ``claude`` sends the conversation to
#: Anthropic's API instead of the local Lemonade server — the stdio transport
#: has always allowed that via ``--use-claude``, and refusing it here was what
#: made the daemon transport a downgrade rather than a move (see
#: docs/plans/daemon-convergence.mdx §3.2). Anything outside this set is still
#: refused loudly rather than quietly falling back to the default.
_ALLOWED_PROVIDERS = frozenset({PROVIDER_LOCAL, PROVIDER_CLAUDE})

#: Provider value that means "not local".
_CLAUDE_PROVIDER = PROVIDER_CLAUDE

_DOCS_URL = "https://amd-gaia.ai/docs/guides/gaia"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QueryContextItem(_Strict):
    role: str
    content: str

    @field_validator("role")
    @classmethod
    def _role_known(cls, v: str) -> str:
        if v not in {"user", "assistant", "system", "tool"}:
            raise ValueError(f"unknown role {v!r}")
        return v


class QueryRequest(_Strict):
    """``POST /v1/gaia/query`` body (frozen #2015 contract, spec §2.2)."""

    query: str = Field(
        min_length=1,
        description="The user's message for this turn.",
    )
    run_id: str = Field(
        description=(
            "Host-minted UUIDv4 run handle. Cancellation "
            "(POST /v1/gaia/query/{run_id}/cancel) keys off it, so the client "
            "must mint it before the request rather than learn it from the stream."
        )
    )
    context: List[QueryContextItem] = Field(
        description="Transcript slice, pushed in the body. May be empty, never absent."
    )
    model: Optional[str] = Field(
        default=None,
        description=(
            "Model id for this turn. A Claude model id implies provider "
            "'claude' when provider is omitted; otherwise it is served by the "
            "local Lemonade backend. Omit to keep a retained session's current "
            "model, or to use the backend's default on a new session."
        ),
    )
    provider: Optional[str] = Field(
        default=None,
        description=(
            "Inference backend for this turn: 'lemonade' (local) or 'claude' "
            "(Anthropic's API). Omit to leave a retained session on its "
            "current backend, or to infer it from 'model' on a new session."
        ),
    )
    max_steps: Optional[int] = Field(
        default=None,
        ge=1,
        description="Cap on agent-loop steps for this turn. Omit for the agent's default.",
    )
    session_id: Optional[str] = Field(
        default=None,
        description=(
            "Conversation handle (contract >= 2.12). Threaded to the agent as its "
            "UI session so indexed documents survive across turns — without it a "
            "document agent forgets what it just indexed."
        ),
    )
    can_answer_questions: Optional[bool] = Field(
        default=None,
        description=(
            "Whether the caller can answer a mid-run question (contract >= 2.6). "
            "False for a one-shot run: the agent must not park on needs_input "
            "with nobody there to answer, which reads as a hang."
        ),
    )
    documents: Optional[List[str]] = Field(
        default=None,
        description=(
            "Absolute paths of the files the user attached to this conversation "
            "(contract >= 2.16). Each is granted as that exact file, never its "
            "folder, and indexed before the turn runs, up to 100 documents or "
            "10,000 passages; the rest load when the agent is asked about one. "
            "Send the full set every turn, an empty list when none are attached: "
            "files already indexed in a retained session are skipped, so one "
            "attached mid-conversation is picked up on the next turn, and one "
            "sent before but left out now is removed from the session's index "
            "and can no longer be read."
        ),
    )

    allowed_paths: Optional[List[str]] = Field(
        default=None,
        description=(
            "The conversation's file scope as the caller computed it (contract "
            ">= 2.18), so the agent works where the caller's UI says it does. "
            "Absolute paths. Builds a new session with exactly this scope; a "
            "retained session gains any entry it lacks and keeps what the user "
            "granted. GAIA_ALLOWED_PATHS still narrows it. This is an access "
            "allowlist, not a relative-path working directory. Omit for the "
            "agent's default scope."
        ),
    )
    working_directory: Optional[str] = Field(
        default=None,
        description=(
            "Absolute chat workspace used to resolve relative file paths on this "
            "turn (contract >= 2.24). It is separate from allowed_paths: an "
            "allowlist grants access but does not choose which folder a bare "
            "file name belongs in."
        ),
    )

    @field_validator("working_directory")
    @classmethod
    def _working_directory_absolute(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and (not v or not Path(v).is_absolute()):
            raise ValueError(
                "working_directory must be an absolute path; the agent's working "
                "directory is not the caller's, so a relative path would name a "
                "different folder."
            )
        return v

    @field_validator("allowed_paths")
    @classmethod
    def _allowed_paths_absolute(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        relative = [p for p in v if not p or not Path(p).is_absolute()]
        if relative:
            raise ValueError(
                f"allowed_paths must be absolute paths; got {relative!r}. The "
                "agent's working directory is not the caller's, so a relative "
                "path would name a different folder."
            )
        return list(dict.fromkeys(v))

    memory: Optional[Literal["on", "private", "off"]] = Field(
        default=None,
        description=(
            "Whether this turn may save to memory (contract >= 2.18): 'on', "
            "'private' (a private chat) or 'off' (memory turned off in the "
            "caller's settings). With 'private' or 'off' nothing is written, "
            "including the errors and lessons the agent saves on its own. Send "
            "it every turn: a retained session keeps the last value. Omit it to "
            "leave memory as the agent has it."
        ),
    )

    internet_off: Optional[bool] = Field(
        default=None,
        description=(
            "Whether this turn may reach the internet (contract >= 2.23). True "
            "refuses web search, page fetches, the browser, connector, mailbox "
            "and Agent Hub tools and commands that contact another host, with a "
            "plain message the model relays; false allows them. Send it every "
            "turn: a retained session keeps the last value. Omit it to leave the "
            "agent as it is."
        ),
    )

    workspace_folders: Optional[List[str]] = Field(
        default=None,
        description=(
            "The chat's workspace (contract >= 2.35). Folders turn workspace "
            "access on for them before this turn runs: file edits there, and "
            "shell commands that start there, run without asking, the commands "
            "inside the OS sandbox that lets them write only those folders. An "
            "empty list turns it off. Needs session_id; a retained session "
            "keeps the last value, and /sessions/{id}/workspace reaches a turn "
            "already running. Omit it to leave the session as it is."
        ),
    )

    @field_validator("workspace_folders")
    @classmethod
    def _workspace_folders_absolute(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        relative = [p for p in v if not p or not Path(p).is_absolute()]
        if relative:
            raise ValueError(
                f"workspace_folders must be absolute paths; got {relative!r}. "
                "The agent's working directory is not the caller's, so a "
                "relative path would name a different folder."
            )
        return list(dict.fromkeys(v))

    changes_turn_id: Optional[str] = Field(
        default=None,
        pattern=file_snapshots.TURN_ID_PATTERN,
        description=(
            "Record this turn's file changes for undo, under this turn of the "
            "session (contract >= 2.19). Needs session_id. A copy of each file "
            "the agent writes is saved first, in the snapshot store of the "
            "agent's GAIA home, keyed by session_id and this id, and the "
            "recording is complete before the terminal event is sent. Use "
            "file_snapshots.new_turn_id() to make one. Omit it to record nothing."
        ),
    )

    reply_style: Optional[Literal["text", "voice"]] = Field(
        default=None,
        description=(
            "'voice' asks for a reply that can be spoken (contract >= 2.36): a "
            "short status line before each tool call, and an answer that opens "
            "with a <spoken>...</spoken> summary of at most 40 words, then the "
            "detail. The caller strips the tags. Send it every turn: a retained "
            "session keeps the last value. Omit it for 'text'."
        ),
    )

    surface: Optional[Literal["agent_ui", "tui", "cli"]] = Field(
        default=None,
        description=(
            "The front-end this turn comes from (contract >= 2.20). 'agent_ui' "
            "tells the agent that features like Scheduled tasks are in the "
            "caller's sidebar, and each front-end gets model-provider errors "
            "worded for its own settings. Fixed when a session is built; omit "
            "it for a headless caller, whose provider advice then points at "
            "the model server this GAIA host uses."
        ),
    )

    turns: Optional[List[List[Dict[str, Any]]]] = Field(
        default=None,
        description=(
            "Earlier turns as the model saw them, oldest first (contract >= "
            "2.25): each is that turn's `final.model_messages`, tool calls and "
            "results included, or a user/assistant text pair for a turn that "
            "recorded none. Replaces `context` when sent, and `[]` means no "
            "earlier turns and clears a retained session's history; the agent "
            "keeps the newest whole turns that fit its context window. Sent, "
            "even as `[]`, it makes `final` carry `model_messages`."
        ),
    )

    turns_complete: bool = Field(
        default=False,
        description=(
            "`turns` is the whole chat, its first turn first, not a window of "
            "it (contract >= 2.34). With chat summaries on (the default), the "
            "agent then summarizes older turns that no longer fit instead of "
            "dropping them, and keeps that summary for later turns. "
            "Needs `turns` and `session_id`, else 422."
        ),
    )

    @field_validator("turns")
    @classmethod
    def _turn_roles_known(
        cls, v: Optional[List[List[Dict[str, Any]]]]
    ) -> Optional[List[List[Dict[str, Any]]]]:
        for turn in v or []:
            for message in turn:
                if message.get("role") not in {"user", "assistant", "system", "tool"}:
                    raise ValueError(f"unknown role {message.get('role')!r} in turns")
        return v

    @model_validator(mode="after")
    def _turns_replace_context(self) -> "QueryRequest":
        if self.turns is not None and self.context:
            raise ValueError(
                "send `turns` or `context`, not both: with `turns`, `context` "
                "must be [] (contract >= 2.25)."
            )
        return self

    reasoning: bool = Field(
        default=False,
        description=(
            "Stream the model's reasoning as `reasoning` events with a `delta` "
            "(contract >= 2.22), for a client that shows it apart from status "
            "lines. Without it, reasoning folds into `status` lines as before."
        ),
    )

    @model_validator(mode="after")
    def _complete_turns_need_turns_and_a_session(self) -> "QueryRequest":
        if self.turns_complete and (self.turns is None or not self.session_id):
            raise ValueError(
                "turns_complete needs turns and session_id: the agent keeps a "
                "chat's summary under its session id, and summarizes only a chat "
                "it was sent whole"
            )
        return self

    @model_validator(mode="after")
    def _changes_need_a_session(self) -> "QueryRequest":
        if self.changes_turn_id is not None and not self.session_id:
            raise ValueError(
                "changes_turn_id needs session_id: a turn's file changes are "
                "recorded under the session they belong to."
            )
        return self

    @field_validator("documents")
    @classmethod
    def _documents_absolute(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        relative = [p for p in v if not p or not Path(p).is_absolute()]
        if relative:
            raise ValueError(
                f"documents must be absolute file paths; got {relative!r}. The "
                "agent's working directory is not the caller's, so a relative "
                "path would name a different file."
            )
        return list(dict.fromkeys(v))

    time_limit: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Seconds this one-shot run may take (contract >= 2.32), as `gaia -p "
            "--time-limit`: the agent wraps up before it, a stop ends the turn "
            "at it, and a model call still running a few seconds later is "
            "abandoned. `final.time_limit_reached` is true when it stopped the "
            "turn. Needs a request with no session_id."
        ),
    )
    disallowed_tools: Optional[List[str]] = Field(
        default=None,
        description=(
            "Tool-name globs this one-shot run never offers or runs (contract "
            ">= 2.32), as `gaia -p --disallowed-tools`. A glob that matches no "
            "tool is a 400. `final.withheld_tools` lists what was withheld. "
            "Needs a request with no session_id."
        ),
    )
    no_web: bool = Field(
        default=False,
        description=(
            "Withhold GAIA's web search, fetch, browser and download tools for "
            "this one-shot run and tell the model web access is off (contract "
            ">= 2.32), as `gaia -p --no-web`. Needs a request with no session_id."
        ),
    )
    no_skills: bool = Field(
        default=False,
        description=(
            "Run this one-shot with no skills: none suggested, found, loaded or "
            "learned, and tell the model skills are off (contract >= 2.32), as "
            "`gaia -p --no-skills`. Needs a request with no session_id."
        ),
    )
    skip_permissions: bool = Field(
        default=False,
        description=(
            "Run confirmation-gated tools in this one-shot run without asking "
            "(contract >= 2.32), as `gaia -p --dangerously-skip-permissions`. "
            "The shell guardrails stay on and paths outside the run's scope are "
            "still refused. Applies to this run only; needs a request with no "
            "session_id."
        ),
    )
    full_access: bool = Field(
        default=False,
        description=(
            "Full access for this one-shot run (contract >= 2.32), as `gaia -p "
            "--full-access`: gated tools run without asking, the shell "
            "guardrails are off, and paths outside the run's scope are granted. "
            "Applies to this run only; needs a request with no session_id. A "
            "chat's full access is /sessions/{id}/bypass."
        ),
    )

    @field_validator("disallowed_tools")
    @classmethod
    def _disallowed_tools_named(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        names = [p.strip() for p in v]
        if not all(names):
            raise ValueError("disallowed_tools entries must be non-empty tool globs.")
        return list(dict.fromkeys(names))

    @model_validator(mode="after")
    def _workspace_needs_a_session(self) -> "QueryRequest":
        if self.workspace_folders is not None and not self.session_id:
            raise ValueError(
                "workspace_folders applies to a chat, so it needs session_id. A "
                "one-shot run's permissions are skip_permissions and full_access."
            )
        return self

    @model_validator(mode="after")
    def _run_scoped_fields_are_one_shot(self) -> "QueryRequest":
        sent = sorted(f for f in RUN_SCOPED_FIELDS if getattr(self, f))
        if sent and self.session_id:
            raise ValueError(
                f"{', '.join(sent)} apply to one run only, so they need a one-shot "
                "request: drop session_id. A chat's full access is "
                "/sessions/{id}/bypass (contract >= 2.32)."
            )
        return self

    @field_validator("run_id")
    @classmethod
    def _run_id_is_uuid(cls, v: str) -> str:
        try:
            uuid.UUID(v)
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError(f"run_id must be a UUID, got {v!r}") from exc
        return v


class QueryCancelResponse(_Strict):
    run_id: str
    cancelled: bool
    documents_left: Optional[int] = Field(
        default=None,
        description=(
            "How many of the turn's attached documents the cancel left "
            "unloaded. null when the run was not loading documents or had "
            "loaded them all. The stream a host closes on cancel never carries "
            "the loading step's result, so this is where the count comes from."
        ),
    )


class QueryRespondRequest(_Strict):
    """Body of ``POST /v1/gaia/query/{run_id}/respond`` (spec §5.1)."""

    request_id: str = Field(
        description=(
            "The 'request_id' from the needs_input event being answered. An "
            "answer for a question that is no longer pending is rejected rather "
            "than silently dropped."
        )
    )
    value: Optional[str] = Field(
        default=None,
        description=(
            "The answer: an option's 'value' (or its 'label'), or free text "
            "when the question set allow_free_text. The spec §5.1 name, shared "
            "with the Agent UI and the TUI."
        ),
    )
    response: Optional[str] = Field(
        default=None,
        description="Deprecated spelling of 'value'. Send exactly one of the two.",
    )

    @model_validator(mode="after")
    def _exactly_one_answer(self) -> "QueryRespondRequest":
        if (self.value is None) == (self.response is None):
            raise ValueError(
                "send the answer in exactly one field: 'value' (preferred) or "
                "the deprecated 'response'"
            )
        return self

    @property
    def answer(self) -> str:
        return self.value if self.value is not None else self.response


class QueryRespondResponse(_Strict):
    run_id: str
    request_id: str
    delivered: bool


class QueryFollowUpRequest(_Strict):
    """Body of ``POST /v1/gaia/query/{run_id}/followup`` (contract >= 2.15)."""

    text: str = Field(
        min_length=1,
        description=(
            "What the user typed while this run was still working. The agent "
            "folds it into the running turn at its next step boundary; it does "
            "not start a new turn and does not interrupt the current one."
        ),
    )


class QueryFollowUpResponse(_Strict):
    run_id: str
    delivered: bool


#: The answers a tool confirmation accepts, matching the stdio control
#: channel's vocabulary exactly (``gaiapy.stdio.DECISION_*``). Any other
#: spelling is refused here rather than guessed at.
_TOOL_DECISIONS = ("allow", "deny", "always", "timeout")


class ToolDecisionRequest(_Strict):
    """Body of ``POST /v1/gaia/query/{run_id}/tool_decision``.

    The HTTP twin of the stdio transport's ``tool_decision`` control message —
    the seam that lets a remote surface answer a confirmation while the agent
    thread is still parked on it.
    """

    decision: str = Field(
        description=(
            "One of 'allow', 'deny', 'always', 'timeout'. 'always' grants the "
            "pending call's scope for the rest of the session. 'timeout' denies "
            "because nobody answered, and the agent reports it as a timeout."
        )
    )
    confirm_id: Optional[str] = Field(
        default=None,
        description=(
            "The 'confirm_id' from the needs_confirmation event being answered. "
            "Without it a late answer resolves whichever confirmation replaced "
            "the one it was typed against."
        ),
    )

    @field_validator("decision")
    @classmethod
    def _known_decision(cls, v: str) -> str:
        if v not in _TOOL_DECISIONS:
            raise ValueError(
                f"decision must be one of {', '.join(_TOOL_DECISIONS)}, got {v!r}"
            )
        return v


class ToolDecisionResponse(_Strict):
    run_id: str
    decision: str
    delivered: bool


class BypassRequest(_Strict):
    """Body of ``POST /v1/gaia/sessions/{session_id}/bypass``."""

    enabled: bool


class BypassResponse(_Strict):
    session_id: str
    enabled: bool


class WorkspaceRequest(_Strict):
    """Body of ``POST /v1/gaia/sessions/{session_id}/workspace``."""

    enabled: bool
    folders: List[str] = Field(
        default_factory=list,
        description="The chat's folders, absolute; required to turn it on.",
    )


class WorkspaceResponse(_Strict):
    session_id: str
    enabled: bool
    folders: List[str]
    commands_ask: Optional[str] = Field(
        default=None,
        description=(
            "Why shell commands still ask on this PC (unsupported_os, "
            "not_installed, blocked); null when they run in the sandbox."
        ),
    )


class InternetRequest(_Strict):
    """Body of ``POST /v1/gaia/sessions/{session_id}/internet``."""

    internet_off: bool


class InternetResponse(_Strict):
    session_id: str
    internet_off: bool


class GrantView(_Strict):
    key: str = Field(description="The grant's handle, for revoking it.")
    label: str = Field(description="What it allows, as the prompt worded it.")


class GrantsResponse(_Strict):
    """A session's "always" answers (contract >= 2.26)."""

    session_id: str
    grants: List[GrantView]


class SessionDeletedResponse(_Strict):
    """``DELETE /sessions/{id}`` (contract >= 2.30)."""

    session_id: str
    deleted: bool


class ToolView(_Strict):
    name: str = Field(description="The tool's registered name.")
    description: str = Field(description="What it does, as the model is told.")
    category: str = Field(
        description=(
            "Where it comes from: a KNOWN_TOOLS mixin name (rag, file_io, ...), "
            "mcp, skill, or agent for a tool the agent defines itself."
        )
    )


class ToolsResponse(_Strict):
    """The tools a session's agent can call (contract >= 2.27)."""

    session_id: str
    tools: List[ToolView]


class _DocumentLoad:
    """How far a turn's attached documents have loaded, read in step with Stop."""

    def __init__(self, total: int, cancel: Optional[threading.Event]) -> None:
        self.total = total
        self._started = 0
        self._cancel = cancel
        self._lock = threading.Lock()

    def start_next(self) -> bool:
        """Count the next document as started, unless the run was stopped."""
        with self._lock:
            if self._cancel is not None and self._cancel.is_set():
                return False
            self._started += 1
            return True

    def end_early(self) -> None:
        """Count the rest as handled: a full index, not Stop, left them unloaded."""
        with self._lock:
            self._started = self.total

    def left(self) -> int:
        """Documents not started. Final once the cancel flag is set."""
        with self._lock:
            return self.total - self._started


class _QueryRun:
    """One in-flight run: the agent, its output handler, and its cancel flag."""

    def __init__(self, run_id: str, agent: Any, handler: Any) -> None:
        self.run_id = run_id
        self.agent = agent
        self.handler = handler
        #: A stop that can say why: the time limit ends the turn with its reason.
        self.cancel_event = TurnCancel()
        #: When a turn still running is abandoned at its time limit (monotonic).
        self.hard_stop_at: Optional[float] = None
        #: Tools this run's flags withheld, reported on ``final``.
        self.withheld: List[str] = []
        #: Mid-turn follow-ups (contract >= 2.15). The agent drains this at its
        #: step boundary; see Agent._drain_followups.
        self.followups: "queue.Queue[str]" = queue.Queue()
        self.result: Optional[Dict[str, Any]] = None
        #: Records the run's file changes when the caller asked for it.
        self.recorder: Optional[file_snapshots.TurnRecorder] = None
        #: What the next model call holds, measured once the turn ends.
        self.context: Optional[Dict[str, Any]] = None
        #: Why measuring failed, when it did.
        self.context_error: Optional[str] = None
        self.context_done = threading.Event()
        #: This turn's question, and the history it was fitted to, so the stream
        #: can measure the sealed record even if the loop is still storing memory.
        self.query = ""
        self.pushed: List[Dict[str, Any]] = []
        self.received_turns: Optional[List[List[Dict[str, Any]]]] = None
        #: The turn's attached documents, while and after they load.
        self.document_load: Optional[_DocumentLoad] = None

    def documents_left(self) -> Optional[int]:
        """Attached documents a cancel left unloaded, or None when there are none."""
        load = self.document_load
        left = load.left() if load is not None else 0
        return left if left > 0 and self.cancel_event.is_set() else None


class DuplicateRunError(RuntimeError):
    """A ``run_id`` already in flight was submitted again.

    ``run_id`` is client-minted, so this is reachable from a client bug. Taking
    the newer run would make the older one uncancellable and let either stream's
    teardown drop the other's run-table entry.
    """


#: Cap on remembered cancel-before-start ids. Each is one short string, consumed
#: the moment its run registers; this only bounds cancels whose run never came.
_MAX_PRECANCELLED = 256

#: Cap on remembered just-finished ids, which is what lets ``cancel`` tell a run
#: that ended a moment ago from one that has not registered yet.
_MAX_FINISHED = 256

_MISSING = object()


def _remember_bounded(
    store: Dict[str, Optional[int]], key: str, cap: int, value: Optional[int] = None
) -> None:
    """Record ``key`` as the newest entry, dropping the oldest past ``cap``."""
    store.pop(key, None)  # re-insert at the end, so this is the newest
    store[key] = value
    while len(store) > cap:
        store.pop(next(iter(store)))


class _RunRegistry:
    """Process-local run table so ``/cancel`` can find a live run."""

    def __init__(self) -> None:
        self._runs: Dict[str, _QueryRun] = {}
        #: run_ids cancelled before their ``/query`` registered. Insertion
        #: ordered, so the oldest is the one evicted at the cap.
        self._precancelled: Dict[str, None] = {}
        #: run_ids whose run has already ended, and the reason ``cancel`` does
        #: not tombstone them. Each keeps the documents a cancel left unloaded.
        self._finished: Dict[str, Optional[int]] = {}
        self._lock = threading.Lock()

    def add(self, run: _QueryRun) -> bool:
        """Register an in-flight run; returns whether it arrives pre-cancelled.

        Raises :class:`DuplicateRunError` rather than overwriting: the run
        already under this id is live, and clobbering it strands it.
        """
        with self._lock:
            if run.run_id in self._runs:
                raise DuplicateRunError(
                    f"run_id {run.run_id} is already running on this sidecar. "
                    "run_id is minted by the caller, so mint a fresh UUID per "
                    "request — reusing one would leave the earlier run with no "
                    "way to be cancelled."
                )
            self._runs[run.run_id] = run
            return self._precancelled.pop(run.run_id, _MISSING) is not _MISSING

    def get(self, run_id: str) -> Optional[_QueryRun]:
        with self._lock:
            return self._runs.get(run_id)

    def count(self) -> int:
        """Runs in flight, a turn waiting on an approval included."""
        with self._lock:
            return len(self._runs)

    def cancel(self, run_id: str) -> bool:
        """Stop a live run, or remember the cancel for one about to register.

        Returns whether a LIVE run was stopped; an id with no live run stays
        ``False``, because a cancel racing a run's own completion should not
        claim to have stopped anything.

        Two different situations miss ``_runs``, and only one of them may be
        tombstoned. A run that ALREADY ENDED is the common, documented race, and
        arming a tombstone for it would leave an entry nothing can consume — and
        would pre-cancel the next run if the caller reused that id. A run that
        has NOT REGISTERED YET is the real ordering this exists for: the caller
        mints ``run_id`` before it POSTs ``/query``, so a cancel can genuinely
        arrive first. Only the latter is remembered, and it is consumed on use,
        so it fires at most once.
        """
        with self._lock:
            run = self._runs.get(run_id)
            if run is not None:
                run.cancel_event.set()
                run.handler.cancelled.set()
                return True
            if run_id not in self._finished:
                _remember_bounded(self._precancelled, run_id, _MAX_PRECANCELLED)
            return False

    def documents_left(self, run_id: str) -> Optional[int]:
        """Attached documents a cancel of *run_id* left unloaded, live or just ended."""
        with self._lock:
            run = self._runs.get(run_id)
            if run is not None:
                return run.documents_left()
            return self._finished.get(run_id)

    def remove(self, run_id: str) -> None:
        """Retire a finished run, remembering the id so a late cancel knows it
        ended rather than treating it as one that has yet to start."""
        with self._lock:
            run = self._runs.pop(run_id, None)
            left = run.documents_left() if run is not None else None
            _remember_bounded(self._finished, run_id, _MAX_FINISHED, left)


_registry = _RunRegistry()


def _sse(event: Dict[str, Any]) -> str:
    """Frame one canonical event as a single SSE ``data:`` line."""
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _wording_surface(request: QueryRequest) -> str:
    """The front-end *request*'s errors are worded for; a headless caller is ``service``."""
    return request.surface or "service"


def _worded(event: Dict[str, Any], surface: str) -> Dict[str, Any]:
    """*event* with the agent's TUI provider advice reworded for *surface*."""
    return {
        key: surface_wording(value, surface) if isinstance(value, str) else value
        for key, value in event.items()
    }


def _terminal_error_detail(exc: BaseException, surface: str) -> str:
    """Actionable copy for a run-killing exception.

    A model-server failure gets its classified wording, which names the fix in
    the caller's front-end. Anything else is surfaced verbatim — a generic
    'something went wrong' would hide the one detail that makes a bug
    reportable.
    """
    from gaiapy.stdio import model_server_failure, model_server_message

    typed = model_server_failure(exc)
    if typed is not None:
        return model_server_message(typed, surface)
    return f"{type(exc).__name__}: {exc}"


def _start_failure(exc: BaseException, surface: str) -> HTTPException:
    """The HTTP error for a run that failed before its loop started."""
    from gaiapy.stdio import model_server_failure, model_server_message

    typed = model_server_failure(exc)
    if typed is None:
        return HTTPException(
            status_code=500,
            detail=surface_wording(f"Failed to start the query run: {exc}", surface),
        )
    logger.warning("%s /query could not start: %s", AGENT_ID, exc)
    # Not the caller's fault and not a bug: the model server is unavailable.
    return HTTPException(
        status_code=503,
        detail=surface_wording(model_server_message(typed, surface), surface),
    )


def _terminal_from_run_result(result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Guarantee a terminal event when the loop returned without emitting one.

    The base agent handles some failures internally and returns an actionable
    message rather than raising, so a run can finish with no ``answer`` event.
    Surfacing that message beats inventing a generic error.
    """
    from gaia.llm.providers.lemonade import MODEL_SERVER_DOWN

    if isinstance(result, dict):
        if result.get("status") == "cancelled":
            # Stopped mid-generation: the loop returns no text by design, and
            # the stdio transport ends the same turn with an empty final.
            return {"type": "final", "answer": ""}
        for key in ("answer", "response", "result", "output"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                final: Dict[str, Any] = {"type": "final", "answer": value}
                if result.get("model_failed"):
                    final["failed"] = True
                    if result.get("model_server_down"):
                        final["failure"] = MODEL_SERVER_DOWN
                return final
        error = result.get("error")
        if isinstance(error, str) and error.strip():
            return {"type": "error", "detail": error, "status": 500}
    return {
        "type": "error",
        "detail": (
            "The agent finished without producing an answer. This is a bug — "
            f"please report it with the daemon log ({_DOCS_URL})."
        ),
        "status": 500,
    }


def _run_route(run: "_QueryRun") -> Optional[Dict[str, Any]]:
    """The route a ``hybrid`` session's turn took (contract >= 2.29), or None.

    Read from the agent while the run's tail is still going: the route is
    decided before the turn starts, so it is known by the time ``final`` is.
    """
    recorded = run.result.get("route") if isinstance(run.result, dict) else None
    if isinstance(recorded, dict):
        return recorded
    if getattr(run.agent, "hybrid_router", None) is None:
        return None
    route = getattr(run.agent, "last_route", None)
    return route.as_record() if route is not None else None


def _run_answer(result: Optional[Dict[str, Any]]) -> Optional[str]:
    """The answer text a finished run returned, or None when it has none."""
    if not isinstance(result, dict) or result.get("status") == "cancelled":
        return None
    if result.get("model_failed"):
        # The failure notice is not a turn the next push carries.
        return None
    for key in ("answer", "response", "result", "output"):
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _measure_turn_context(
    agent: Any,
    pushed: List[Dict[str, Any]],
    query: str,
    result: Optional[Dict[str, Any]],
    received_turns: Optional[List[List[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, Any]]:
    """What the next model call holds: the pushed history plus this turn.

    With *received_turns* (a caller that sends ``turns``), the measurement is
    over those whole turns plus this turn as recorded, tool results included:
    the same turns, in the same budget, the next ``/query`` is fitted from.
    None for a turn with no answer (stopped, or the model failed), which adds
    nothing the caller's next push would carry.
    """
    from gaia.ui.turn_insights import panel_context

    answer = _run_answer(result)
    if answer is None:
        return None
    exchange = [
        {"role": "user", "content": query},
        {"role": "assistant", "content": answer},
    ]
    if received_turns is not None:
        recorded = result.get("model_messages") if isinstance(result, dict) else None
        turns = list(received_turns) + _as_model_turns(agent, [recorded or exchange])
    else:
        turns = pushed_turns(list(pushed) + exchange)
    model_id = getattr(agent, "model_id", None)
    box: Dict[str, Any] = {}

    deadline = time.monotonic() + _EXACT_COUNT_SECONDS

    def _exact() -> None:
        try:
            box["usage"] = panel_context(agent, turns, model_id, deadline=deadline)
        except Exception as exc:  # re-raised below, on the run's thread
            box["error"] = exc

    counter = threading.Thread(target=_exact, name="context-count", daemon=True)
    counter.start()
    counter.join(_EXACT_COUNT_SECONDS)
    if "error" in box:
        raise box["error"]
    if "usage" in box:
        return box["usage"]
    logger.info(
        "Tokenizer count took over %ss; sending the estimate", _EXACT_COUNT_SECONDS
    )
    return panel_context(
        agent,
        turns,
        model_id,
        estimate_reason=(
            f"The model server didn't count tokens within {_EXACT_COUNT_SECONDS:g}s, "
            "so these are estimates."
        ),
    )


def _context_timeout_message() -> str:
    return (
        "GAIA couldn't measure this chat's context: it did not finish within "
        f"{_CONTEXT_WAIT_SECONDS:g}s."
    )


def _report_live_context(run: "_QueryRun") -> None:
    """Stream what this turn's model call holds before the answer (contract 2.28).

    The in-process path sends the same event at turn start, so a relayed chat's
    composer fills during a long turn instead of reading "-" until ``final``.
    The cheap estimate is deliberate: a live update must never hold up the turn.
    """
    from gaia.agents.base.history import context_usage

    try:
        usage = context_usage(run.agent, run.received_turns or [], run.query)
    except Exception as exc:  # noqa: BLE001 - a meter must never fail the turn
        logger.warning(
            "live context measurement failed for run_id=%s: %s", run.run_id, exc
        )
        return
    run.handler._emit({"type": "context_usage", **usage})


def _confirmation_refusal(action: str, surface: str = "service") -> Dict[str, Any]:
    """Terminal refusal for a confirmation-gated tool (the stateless D1 stub).

    ``failed``: the request was not done, so a scripted caller must not read
    it as a success. A ``cli`` caller is ``gaia -p``, whose remedy is a flag.
    """
    if surface == "cli":
        from gaia.agents.base.console import cli_refusal_message

        answer = cli_refusal_message(action)
    else:
        answer = (
            f"I stopped before running '{action}' because it needs your explicit "
            "approval, and this streaming surface cannot collect that yet. "
            "Re-run the request through a surface that supports confirmation, or "
            "perform the action directly."
        )
    return {"type": "final", "failed": True, "answer": answer}


#: Step name the attached-document indexing is reported under — the same one
#: the in-process Agent UI path uses, so both read alike.
_ATTACH_TOOL = "index_documents"


def _attach_refusal(agent: Any, path: str) -> str:
    """Why an attached *path* cannot be indexed, or ``""`` when it can."""
    target = Path(path)
    if not target.exists():
        return "file not found"
    if not target.is_file():
        return "not a file; only individual files can be attached"
    blocked, reason = agent.path_validator.is_read_blocked(path)
    return reason if blocked else ""


def _grant_unloaded(agent: Any, documents: List[str]) -> None:
    """Grant attached documents the full index can't hold, so one loads on request."""
    for doc in documents:
        if not _attach_refusal(agent, doc):
            agent.path_validator.add_allowed_path(doc)


def _granted_only_as_gaias_copy(validator: Any, doc: str) -> bool:
    """Whether *doc* is still readable only because it sits in GAIA's documents folder.

    The Agent UI grants that whole folder to every chat as its scratch space.
    An Agent UI older than 0.27 also kept its document copies there; newer ones
    keep them in its chat data, which no folder grant opens. A folder the user
    granted is any other entry, and keeps covering *doc*.
    """
    if not validator.is_path_allowed(doc, prompt_user=False):
        return False
    from gaia.ui.utils import UnsafeGaiaHomeError, managed_documents_dir

    try:
        managed = managed_documents_dir().resolve()
    except UnsafeGaiaHomeError:
        # The Agent UI refuses to run on this GAIA_HOME, so it keeps no copies.
        return False
    real = Path(os.path.realpath(doc))
    if not real.is_relative_to(managed):
        return False
    return not any(
        real.is_relative_to(Path(os.path.realpath(root)))
        for root in validator.allowed_paths
        if Path(os.path.realpath(root)) != managed
    )


def _drop_detached_documents(agent: Any, documents: List[str]) -> None:
    """Take the documents attached last turn but not this one out of the index.

    Their grants go too: a grant left behind lets ``query_specific_file``
    index the file again from disk. A copy in GAIA's documents folder is
    refused until it is attached again, since that folder stays granted.
    """
    validator = agent.path_validator
    withheld = getattr(agent, "_withheld_documents", set())
    for doc in withheld & set(documents):
        validator.release_path(doc)
    withheld -= set(documents)
    agent._withheld_documents = withheld
    attached = getattr(agent, "_attached_documents", set())
    dropped = attached - set(documents)
    agent._attached_documents = set(documents)
    if not dropped:
        return
    rag = agent.rag
    for doc in sorted(dropped):
        validator.remove_allowed_path(doc)
        if _granted_only_as_gaias_copy(validator, doc):
            validator.withhold_path(doc, document=True)
            withheld.add(doc)
        if doc not in agent.indexed_files:
            continue
        held = rag is not None and str(Path(doc).absolute()) in rag.indexed_files
        if held and not rag.remove_document(doc):
            raise RuntimeError(
                f"{Path(doc).name} was taken off this conversation but could not "
                "be removed from its document index. Start a new conversation; "
                "the GAIA log has the details."
            )
        agent.indexed_files.discard(doc)
    agent.rebuild_system_prompt()


def _index_attached_documents(
    agent: Any, documents: List[str], handler: Any, run: Optional[_QueryRun] = None
) -> None:
    """Index the documents the caller attached to this conversation (>= 2.16).

    Grants each as that exact file, never its folder: the scope an in-process
    Agent UI agent gets. Files already indexed are skipped, so a retained
    session pays only for documents attached since its last turn. Loading
    stops once the index is full; the rest stay attached and load on request.
    A document attached on an earlier turn and left out of *documents* is
    dropped. *run* is told how far the load got, so its cancel can report
    what was left.
    """
    _drop_detached_documents(agent, documents)
    agent.attached_documents = list(documents)
    indexed = agent.indexed_files
    pending = [d for d in documents if d not in indexed]
    if not pending:
        return
    if agent.rag is not None and agent.rag.is_full():
        # Already said when the index filled; the model is told every turn.
        _grant_unloaded(agent, pending)
        return
    # Set before the step opens, so a Stop that lands now still gets its count.
    load = _DocumentLoad(len(pending), getattr(agent, "_cancel_event", None))
    if run is not None:
        run.document_load = load
    handler.print_tool_usage(_ATTACH_TOOL)
    handler.pretty_print_json(
        {"documents": [Path(d).name for d in pending]}, title="Arguments"
    )
    rag = agent.rag
    lines: List[str] = []
    stopped = False
    filled = False
    left = 0
    stop_index = len(pending)
    stop_line: Optional[int] = None
    unreadable: set = set()
    loaded_line: Dict[str, int] = {}
    for position, doc in enumerate(pending):
        # Stop ends the loading here; what is left stays attached for later.
        if not load.start_next():
            left = load.left()
            stop_index = position
            stop_line = len(lines)
            lines.append(
                "Stopped: "
                + ("1 document was" if left == 1 else f"{left} documents were")
                + " not loaded. They load with your next message."
            )
            stopped = True
            break
        if rag is not None and rag.is_full():
            filled = True
            load.end_early()
            break
        name = Path(doc).name
        reason = (
            "document search is not available in this session"
            if rag is None
            else _attach_refusal(agent, doc)
        )
        if reason:
            unreadable.add(doc)
            lines.append(f"{name}: not indexed: {reason}")
            continue
        agent.path_validator.add_allowed_path(doc)
        try:
            result = rag.index_document(doc)
        except Exception as exc:  # reported in the visible step below
            logger.exception("Indexing attached document %s failed", doc)
            unreadable.add(doc)
            lines.append(f"{name}: not indexed: {exc}")
            continue
        if result.get("success") and not result.get("error"):
            filled = filled or bool(result.get("evicted"))
            _forget_evicted(indexed, result.get("evicted", []))
            indexed.add(doc)
            loaded_line[doc] = len(lines)
            lines.append(f"{name}: {result.get('num_chunks', 0)} chunks")
        else:
            unreadable.add(doc)
            error = result.get("error") or "the indexer gave no reason"
            lines.append(f"{name}: not indexed: {error}")
    # On a stop, report only what a load pushed out; the stop count covers the rest.
    unloaded = []
    if filled and rag is not None:
        missed = not_held(rag, pending, unreadable)
        if stopped:
            attempted = set(pending[:stop_index])
            unloaded = [d for d in missed if d in attempted]
        else:
            unloaded = missed
    if stopped and rag is not None and rag.is_full() and stop_line is not None:
        lines[stop_line] = (
            "Stopped: "
            + ("1 document was" if left == 1 else f"{left} documents were")
            + " not loaded. "
            + index_limit(rag).capitalize()
            + "; they load only when you ask about one by name."
        )
    for doc in unloaded:
        if doc in loaded_line:
            lines[loaded_line[doc]] += " (then pushed out to fit the index)"
    if unloaded:
        lines.append(not_loaded_summary(rag, unloaded))
        _grant_unloaded(agent, unloaded)
    not_loaded = len(unloaded)
    succeeded = sum(1 for d in pending if d in indexed)
    if succeeded:
        agent.rebuild_system_prompt()
    all_indexed = succeeded == len(pending) - not_loaded
    status = "stopped" if stopped else "indexed" if all_indexed else "not all indexed"
    handler._emit(
        {
            "type": "tool_result",
            "title": "Index Documents",
            "summary": "\n".join(lines),
            "success": all_indexed,
            # The status/message shape is what a relaying host summarizes from.
            "result_data": {
                "status": status,
                "message": "; ".join(lines),
                "success": all_indexed,
            },
        }
    )


def _declare_who_answers(handler: Any, session: Any, request: "QueryRequest") -> None:
    """Tell *handler* whether a person can answer a confirmation on this turn."""
    handler.answers_confirmations = (
        session is not None and request.can_answer_questions is not False
    )
    handler.nobody_answers = not handler.answers_confirmations
    if request.surface == "cli":
        # gaia -p: a gated call is denied and the run goes on, as in-process.
        handler.approval_surface = "cli"


def _apply_run_permissions(handler: Any, request: "QueryRequest") -> None:
    """A one-shot run's own permission override, as ``gaia -p`` applies it.

    Set on this run's handler only: a session never carries these fields (the
    request model refuses them), so no chat inherits the override.
    """
    if not (request.skip_permissions or request.full_access):
        return
    if request.session_id:
        raise RuntimeError("a permission override reached a session turn")
    handler.auto_approve_gated_tools = True
    handler.full_access = request.full_access
    from gaiapy.stdio import audit

    audit.warning(
        "%s for one-shot run %s (shell gates %s)",
        "Full access ENABLED" if request.full_access else "Gated tools pre-approved",
        request.run_id,
        "off" if request.full_access else "on",
    )


def _arm_time_limit(run: "_QueryRun", seconds: int) -> threading.Timer:
    """Stop *run* at *seconds*, as ``gaia -p --time-limit`` does in-process.

    The agent already knows the limit (``time_limit_s``) and wraps up before
    it; this stop ends a turn still busy at it. The stream abandons a model
    call still running :data:`_HARD_STOP_GRACE_S` later.
    """
    run.hard_stop_at = time.monotonic() + seconds + _HARD_STOP_GRACE_S
    timer = threading.Timer(
        seconds,
        run.cancel_event.cancel,
        args=[
            f"Stopped at the {seconds}-second time limit (--time-limit) before "
            "the turn finished."
        ],
    )
    timer.daemon = True
    timer.start()
    return timer


def _past_hard_stop(run: "_QueryRun", thread: threading.Thread) -> bool:
    """Whether *run*'s turn is still running past its time limit's grace."""
    return (
        run.hard_stop_at is not None
        and thread.is_alive()
        and time.monotonic() >= run.hard_stop_at
    )


def _abandoned_final(run: "_QueryRun") -> Dict[str, Any]:
    """The ``final`` of a turn given up on mid-call at its time limit."""
    from gaiapy.stdio import _usage_from_result

    seconds = int(run.agent.time_limit_s or 0)
    logger.warning(
        "Abandoning run_id=%s %ss past its %ss time limit",
        run.run_id,
        _HARD_STOP_GRACE_S,
        seconds,
    )
    result = run.agent.time_limit_abandoned_result(
        f"Stopped at the {seconds}-second time limit (--time-limit) while a "
        "model call was still running."
    )
    final: Dict[str, Any] = {
        "type": "final",
        "answer": result.get("result") or "",
        "time_limit_reached": True,
    }
    usage = _usage_from_result(result)
    if usage:
        final["usage"] = usage
    if run.withheld:
        final["withheld_tools"] = list(run.withheld)
    return final


async def _with_run_limits(
    final: Dict[str, Any], run: "_QueryRun", thread: threading.Thread, timed: bool
) -> Dict[str, Any]:
    """*final* saying what this run's flags did (contract >= 2.32)."""
    if final.get("type") != "final":
        return final
    if run.withheld:
        final = {**final, "withheld_tools": list(run.withheld)}
    if timed:
        # The answer is printed before the loop returns the flag with it.
        await asyncio.to_thread(thread.join, _RUN_RESULT_WAIT_SECONDS)
        if isinstance(run.result, dict) and run.result.get("time_limit_reached"):
            final = {**final, "time_limit_reached": True}
    return final


def _cli_denial_verdict(final: Dict[str, Any], handler: Any) -> Dict[str, Any]:
    """*final* judged as ``gaia -p`` judges a run that had a gated call denied.

    Recovered (a tool succeeded after the denial): the answer stands with a
    note naming the skipped step. Otherwise it ends on the refusal, failed.
    """
    if final.get("type") != "final" or final.get("failed"):
        return final
    status = "incomplete" if final.get("time_limit_reached") else "success"
    judged = with_unattended_refusal(
        {"status": status, "result": final.get("answer", "")}, handler
    )
    if judged["status"] == status:
        updated = {**final, "answer": judged["result"]}
        if judged.get("skipped_tools"):
            updated["skipped_tools"] = list(judged["skipped_tools"])
        return updated
    return {**final, "failed": True, "answer": judged["result"]}


def _apply_memory_mode(agent: Any, mode: Optional[str]) -> None:
    """Turn *agent*'s memory writes off or back on for this turn (>= 2.18).

    "on" never re-enables memory the agent itself switched off (no store, or
    ``GAIA_MEMORY_DISABLED``).
    """
    if mode is None or not hasattr(agent, "_incognito"):
        return
    if mode == "on":
        if getattr(agent, "_memory_store", None) is not None:
            agent._incognito = False
            agent._incognito_reason = None
        return
    agent._incognito = True
    agent._incognito_reason = "private" if mode == "private" else "memory_off"


def _apply_internet_switch(agent: Any, internet_off: Optional[bool]) -> None:
    """Turn *agent*'s internet guard on or off for this turn (>= 2.23)."""
    if internet_off is not None:
        agent.internet_off = internet_off


def build_query_agent(**config_kwargs: Any):
    """Construct the flagship agent for one run.

    A seam, so tests can inject a scripted agent without a model server.
    Patching ``session_registry.build_session_agent`` does not reach it: the
    name below is this module's own import.
    """
    return build_session_agent(**config_kwargs)


def _probe_lemonade() -> Dict[str, Any]:
    """Read-only probe of the local model server. Never pulls or loads."""
    import requests
    from gaiapy.agent import GaiaAgentConfig

    from gaia.llm.lemonade_client import (
        _model_ids_match,
        configured_lemonade_url,
        lemonade_auth_headers,
        resolve_default_chat_model,
        resolve_lemonade_api_key,
        resolve_lemonade_base_url,
    )

    # Already ends in /api/v1 — the requests below must not append it again.
    base = resolve_lemonade_base_url(
        configured_lemonade_url() or getattr(GaiaAgentConfig(), "base_url", None)
    ).rstrip("/")
    # GAIA's own server rejects keyless requests, which would read as "unreachable".
    headers = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base))
    model_id = resolve_default_chat_model()

    out: Dict[str, Any] = {
        "base_url": base,
        "reachable": False,
        "version": None,
        "present": False,
        "ctx_size": None,
        "model_id": model_id,
        "list_error": None,
    }
    try:
        r = requests.get(f"{base}/models", timeout=5, headers=headers)
        # Any answer means the server is up; only a failed connection is "unreachable".
        out["reachable"] = True
        if not r.ok:
            out["list_error"] = r.status_code
            logger.warning("Lemonade %s/models answered HTTP %s", base, r.status_code)
            return out
        data = r.json().get("data") or []
        for entry in data:
            if _model_ids_match(entry.get("id"), model_id) or model_id in str(
                entry.get("checkpoint", "")
            ):
                out["present"] = True
                ctx = entry.get("ctx_size") or entry.get("context_length")
                if isinstance(ctx, int):
                    out["ctx_size"] = ctx
                break
    except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
        # The caller reports "not reachable"; the log keeps the actual cause.
        logger.warning("Lemonade probe of %s/models failed: %s", base, exc)
        return out

    try:
        rv = requests.get(f"{base}/health", timeout=5, headers=headers)
        rv.raise_for_status()
        payload = rv.json()
        out["version"] = payload.get("version") or payload.get("server_version")
    except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
        # An absent version is indeterminate (rendered as unknown), not fatal.
        logger.warning("Lemonade version probe of %s/health failed: %s", base, exc)
    return out


async def require_caller_token(request: Request) -> None:
    """Reject a request that does not carry this session's bearer token.

    No-ops when auth was never configured in this process. With no token,
    every request is refused unless the developer set
    ``GAIA_SIDECAR_ALLOW_NO_TOKEN=1``; Host/Origin always apply.
    """
    config = caller_auth.get_config()
    if config is None or caller_auth.is_exempt_path(request.url.path):
        return
    if not caller_auth.token_ok(config, request.headers.get("authorization", "")):
        raise HTTPException(
            status_code=401,
            detail=(
                "Unauthorized: this sidecar requires the per-session bearer "
                "token minted by the process that spawned it. Send "
                "'Authorization: Bearer <token>'. Hosts get the token from "
                f"{caller_auth.TOKEN_FILE_ENV_VAR} (a 0600 file) or "
                f"{caller_auth.TOKEN_ENV_VAR}."
            ),
        )


router = APIRouter(
    tags=[f"{AGENT_ID}-query"], dependencies=[Depends(require_caller_token)]
)


@router.get("/init")
async def init() -> Dict[str, Any]:
    """Readiness preflight — the row data the TUI's preflight screen renders.

    Unlike ``/health`` (liveness only, never touches the model server) this
    probes Lemonade, checks its version against the floor, and confirms the
    default model is downloaded, so a host can distinguish "process up" from
    "ready to answer". Read-only: no pull, no load.
    """
    from starlette.responses import JSONResponse

    probe = await asyncio.to_thread(_probe_lemonade)
    compatible = (
        version_meets_min(probe["version"], LEMONADE_MIN_VERSION)
        if probe["reachable"]
        else None
    )

    list_error = probe.get("list_error")
    hint: Optional[str] = None
    if list_error is not None:
        hint = (
            f"Lemonade Server at {probe['base_url']} is running but answered "
            f"HTTP {list_error} for its model list. "
        )
        if list_error in (401, 403):
            hint += (
                "It needs an API key: set LEMONADE_API_KEY to the key it was "
                "started with, then re-check."
            )
        else:
            hint += "Make sure it is healthy, then re-check."
    elif not probe["reachable"]:
        # Off the event loop: start_advice() resolves the host's install, which
        # touches the filesystem.
        advice = await asyncio.to_thread(start_advice)
        hint = (
            f"Local Lemonade Server is not reachable at {probe['base_url']}. "
            f"{advice} Or set LEMONADE_BASE_URL to a running server. "
            f"See {_DOCS_URL}."
        )
    elif compatible is False:
        from gaia.llm.lemonade_launcher import describe_upgrade_hint

        upgrade = await asyncio.to_thread(describe_upgrade_hint, probe["base_url"])
        hint = (
            f"Lemonade {probe['version']} is older than the required "
            f"{LEMONADE_MIN_VERSION}. {upgrade}"
        )
    elif not probe["present"]:
        # `gaia download` takes no positional model — argparse exits 2 on it.
        from gaia.llm.lemonade_launcher import describe_client_hint

        pull = describe_client_hint("pull", probe["model_id"])
        # With no client found, the instruction already says it is not downloaded.
        hint = (
            f"The model {probe['model_id']} is not downloaded. "
            f"{pull.instruction.rstrip('.')}, then re-check."
            if pull.command
            else pull.instruction
        )

    ready = bool(
        probe["reachable"]
        and list_error is None
        and probe["present"]
        and compatible is not False
    )
    body = {
        "ready": ready,
        "lemonade": {
            "reachable": probe["reachable"],
            "base_url": probe["base_url"],
            "version": probe["version"],
            "min_version": LEMONADE_MIN_VERSION,
            "compatible": compatible,
        },
        "model": {
            "id": probe["model_id"],
            "present": probe["present"],
            "loadable": probe["present"] or None,
            "ctx_size": probe["ctx_size"],
        },
        "hint": hint,
    }
    # 503 when not ready, so clients can poll for readiness.
    return JSONResponse(body, status_code=200 if ready else 503)


@router.get("/memory")
async def memory() -> Dict[str, Any]:
    """The ``/memory`` view's snapshot, for the daemon transport.

    Same payload as the stdio ``MEMORY_DUMP_QUERY`` sentinel
    (``gaiapy.stdio._memory_dump_event`` -> ``build_memory_dump``), just
    without that path's JSON-in-a-final-event wrapping — this is a plain GET,
    so the dict is the whole response body. ``*SSEClient.FetchMemory`` decodes
    it straight into ``client.MemoryDump`` (``tui/internal/client/memory.go``).
    A one-shot agent is enough: the memory store lives at ``~/.gaia/memory.db``
    regardless of which agent instance opens it.
    """
    agent = None
    try:
        # Off the event loop: constructing the agent registers every tool and
        # loads its skills, which would stall concurrent runs' SSE heartbeats.
        agent = await asyncio.to_thread(build_query_agent)
        return await asyncio.to_thread(build_memory_dump, agent)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"Failed to build the memory dump: {exc}"
        ) from exc
    finally:
        if agent is not None:
            close_agent(agent)


@router.get("/debug/turns", include_in_schema=False)
async def debug_turns(limit: int = 20) -> Dict[str, Any]:
    """The last *limit* turn records, newest last — dev mode only.

    Off the contract on purpose: it exists only while ``GAIA_TURN_LOG`` is set,
    and its shape is the turn log's (``gaia.turn/1``), not a versioned API.
    """
    from gaia.agents.base.turn_metrics import RECENT_TURNS, TURN_LOG_ENV, turn_log_path

    if turn_log_path() is None:
        raise HTTPException(
            status_code=404,
            detail=f"Turn recording is off. Set {TURN_LOG_ENV}=<path> before "
            "starting the agent to record turns.",
        )
    if limit < 1:
        raise HTTPException(status_code=422, detail="limit must be 1 or more")
    return {"turns": list(RECENT_TURNS)[-limit:]}


@router.get("/skills")
async def skills() -> Dict[str, Any]:
    """The skills this agent can load, for the Agent UI's Skills settings.

    The bundled skills live inside the frozen binary, so a UI that does not
    have the agent package installed beside it can only list them from here.
    """
    from gaiapy.agent import ENGINEERING_SKILL, GaiaAgent

    from gaia.skills.errors import SkillError
    from gaia.skills.listing import skills_listing_for_agent

    try:
        # Off the event loop: discovery reads every skill folder.
        return await asyncio.to_thread(
            skills_listing_for_agent, GaiaAgent, (ENGINEERING_SKILL,)
        )
    except SkillError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


def _require_valid_session_id(session_id: str) -> None:
    """Reject a session_id the agent could not persist, as the caller's error."""
    try:
        validate_session_id(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _check_model_matches_provider(provider: str, model: str) -> None:
    """400 when *model* belongs to the other backend than *provider* names.

    Either reading of such a request is wrong: honouring ``model`` sends a
    conversation the caller asked to keep local to Anthropic, and honouring
    ``provider`` points a backend at an id it cannot serve.
    """
    from gaiapy.stdio import is_claude_model

    if is_claude_model(model) == (provider == PROVIDER_CLAUDE):
        return
    owner = PROVIDER_CLAUDE if is_claude_model(model) else PROVIDER_LOCAL
    raise HTTPException(
        status_code=400,
        detail=(
            f"model {model!r} is a {owner} model, but provider is {provider!r}. "
            f"Send provider {owner!r} with this model, or a {provider} model "
            f"id with provider {provider!r}."
        ),
    )


def _effective_provider(request: "QueryRequest") -> str:
    """The backend a request targets when it does not name one.

    ``provider`` is optional, so an absent one is decided by the model: a Claude
    id means Anthropic. That is already how a RETAINED session resolves it —
    ``switch_model`` reads the id and sets the session's provider from it — but a
    NEW session put the id straight into ``model_id`` and pointed the local
    client at something it cannot serve.

    Note this answers "which backend", not "did the caller ask to move". A
    retained session is left where it is unless the turn says otherwise, so
    ``_switch_target`` deliberately reads ``request.provider`` raw instead.
    """
    from gaiapy.stdio import is_claude_model

    if request.provider is not None:
        return request.provider
    if request.model and is_claude_model(request.model):
        return PROVIDER_CLAUDE
    return PROVIDER_LOCAL


def _default_model_for(provider: str) -> str:
    """The model a new session on *provider* gets when the request names none."""
    if provider == PROVIDER_CLAUDE:
        from gaiapy.agent import GaiaAgentConfig

        return GaiaAgentConfig.claude_model
    from gaia.llm.lemonade_client import resolve_default_chat_model

    return resolve_default_chat_model()


def _switch_target(session: Any, request: "QueryRequest") -> Optional[str]:
    """The model a retained session must move to this turn, or ``None``.

    An absent ``provider`` means "leave this session where it is", NOT the
    default backend — resolving it here would drag a Claude session back to
    Lemonade on every ordinary follow-up turn. A bare ``model`` still moves the
    session, and ``switch_model`` sets the provider from the id it is given.
    """
    if request.provider is not None and request.provider != session.provider:
        return request.model or _default_model_for(request.provider)
    if request.model and request.model != session.model_id:
        return request.model
    return None


#: How long a new turn waits for a stopped one to finish its in-flight model
#: call. Under the Agent UI relay's 300 s read timeout, so the wait never
#: outlives the caller.
STOPPED_TURN_WAIT_S = 240.0


async def _off_loop(
    fn: Callable[..., Any],
    *args: Any,
    on_abandon: Optional[Callable[[Any], None]] = None,
) -> Any:
    """Run blocking *fn* on a worker thread so other runs keep streaming.

    The thread can't be stopped, so if the request is cancelled while it runs,
    *on_abandon* is called once it finishes — with its result, or ``None`` if
    it raised — to release whatever the abandoned call took. It runs on a
    thread of its own: closing an agent blocks, and the loop must not.
    """
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if on_abandon is not None:

            def _release(result: Any) -> None:
                try:
                    on_abandon(result)
                except Exception:  # pylint: disable=broad-except
                    # A failed release leaks a lock or agent; leave a trace.
                    logger.exception("Releasing an abandoned /query setup failed")

            def _cleanup(done: "asyncio.Future") -> None:
                failed = done.cancelled() or done.exception() is not None
                threading.Thread(
                    target=_release,
                    args=(None if failed else done.result(),),
                    name="query-setup-cleanup",
                    daemon=True,
                ).start()

            task.add_done_callback(_cleanup)
        raise


def _checkout_turn(session_id: str, **kwargs: Any) -> Tuple[Any, bool]:
    """The session for *session_id* and whether this request took its turn.

    A turn the user already stopped still holds the lock until its model call
    returns, which for a long answer is most of a minute. Refusing the next
    message for all that time made Stop look broken, so a stopped turn is
    waited out instead. A turn that is NOT stopped is still refused at once.
    Blocking: run it with ``_off_loop``.
    """
    session, took = session_registry.checkout(session_id, **kwargs)
    if took:
        return session, True
    stopping = session.active_cancel
    if stopping is None or not stopping.is_set():
        return session, False
    # Eviction must take the lock too, so holding it means still registered.
    return session, session.run_lock.acquire(True, STOPPED_TURN_WAIT_S)


def _release_abandoned_turn(checked_out: Optional[Tuple[Any, bool]]) -> None:
    if checked_out is not None and checked_out[1]:
        checked_out[0].run_lock.release()


#: How long a ``final`` from a caller that sent ``turns`` waits for the loop's
#: timings. A caller that sent no ``turns`` does not wait: its measurement and
#: record are sealed at the answer, and its timings stay best-effort as before.
_RUN_RESULT_WAIT_SECONDS = 15.0


def _as_model_turns(
    agent: Any, turns: List[List[Dict[str, Any]]]
) -> List[List[Dict[str, Any]]]:
    """*turns* as *agent*'s model reads them: tool calls as text without native tools."""
    from gaia.agents.base.history import text_tool_history

    uses_native = getattr(agent, "_uses_native_tool_calls", None)
    if callable(uses_native) and not uses_native():
        return text_tool_history(turns)
    return turns


def _history_from_turns(
    agent: Any,
    turns: List[List[Dict[str, Any]]],
    query: str,
    handler: Any,
    complete: bool = False,
) -> List[List[Dict[str, Any]]]:
    """The newest whole *turns* that fit *agent*'s window, as its model reads them.

    When *complete* (the caller sent the whole chat), older turns are
    summarized instead of dropped if chat compaction is on.
    """
    from gaia.agents.base.history import fit_agent_turns, history_budget
    from gaia.agents.base.history_compaction import pin_turns

    model_turns = _as_model_turns(agent, turns)
    budget = history_budget(agent, query)

    def notify(cut: Any) -> None:
        handler._emit({"type": "status", "message": cut.notice})

    if not complete:
        return pin_turns(agent, model_turns, budget, notify)
    # This run's Stop, set on the agent just before: it ends a summary call.
    return fit_agent_turns(
        agent, model_turns, budget, notify, cancel=getattr(agent, "_cancel_event", None)
    )


def _prepare_next_summary(
    agent: Any,
    received_turns: List[List[Dict[str, Any]]],
    result: Optional[Dict[str, Any]],
) -> None:
    """Start folding older turns now if the next turn would come close to the budget.

    Runs in the background, so the user's next message finds the summary ready
    instead of waiting for it.
    """
    from gaia.agents.base.history import history_budget
    from gaia.agents.base.history_compaction import precompact

    recorded = result.get("model_messages") if isinstance(result, dict) else None
    if not recorded:
        return
    turns = list(received_turns) + _as_model_turns(agent, [recorded])
    precompact(agent, turns, history_budget(agent, ""))


async def _with_turn_record(
    event: Dict[str, Any], run: _QueryRun, thread: threading.Thread, wanted: bool
) -> Dict[str, Any]:
    """*event* with the turn's ``model_messages`` when it is a ``final``.

    Only a caller that sent ``turns`` (*wanted*) gets it: the record carries
    every tool result in full, so it can outgrow a reader's frame limit.
    The agent seals the record as it prints the answer, so it is read from the
    console; only a run with no sealed record waits for the loop's own copy.
    """
    if not wanted or event.get("type") != "final":
        return event
    messages = getattr(run.handler, "staged_model_messages", None)
    if messages is None:
        await asyncio.to_thread(thread.join, _RUN_RESULT_WAIT_SECONDS)
        if thread.is_alive():
            logger.warning(
                "run_id=%s: the run had not finished %.0fs after its answer; this "
                "turn is sent without its tool record, so later turns see only its "
                "text",
                run.run_id,
                _RUN_RESULT_WAIT_SECONDS,
            )
            return event
        messages = (
            run.result.get("model_messages") if isinstance(run.result, dict) else None
        )
    if messages is None:
        return event
    return {**event, "model_messages": messages}


async def _final_context(
    run: _QueryRun,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """The turn's measurement, or why it has none; never waits on the run tail.

    With a record sealed at the answer, the measurement runs here, in the
    stream's own time, over that record. Without one (a run that printed no
    answer) the loop's own measurement is all there is, and its wait is the
    only bound. A measurement that cannot finish is named in ``context_error``
    rather than left blank, because a silent "-" is what made this look broken.
    """
    staged = getattr(run.handler, "staged_model_messages", None)
    if staged is None:
        deadline = time.monotonic() + _CONTEXT_WAIT_SECONDS
        while not run.context_done.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if not run.context_done.is_set():
            logger.warning(
                "run_id=%s: no context measurement within %ss",
                run.run_id,
                _CONTEXT_WAIT_SECONDS,
            )
            return None, _context_timeout_message()
        return run.context, run.context_error
    sealed = {
        "answer": getattr(run.handler, "staged_answer", "") or "",
        "model_messages": staged,
    }
    try:
        context = await asyncio.wait_for(
            asyncio.to_thread(
                _measure_turn_context,
                run.agent,
                run.pushed,
                run.query,
                sealed,
                run.received_turns,
            ),
            timeout=_CONTEXT_WAIT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "run_id=%s: the context measurement did not finish within %ss",
            run.run_id,
            _CONTEXT_WAIT_SECONDS,
        )
        return None, _context_timeout_message()
    except Exception as exc:
        logger.exception("Context measurement failed for run_id=%s", run.run_id)
        return None, f"GAIA couldn't measure this chat's context: {exc}"
    return context, None


async def _finish_changes(run: _QueryRun) -> List[Dict[str, Any]]:
    """Complete the run's undo recording ahead of its terminal event.

    The caller reads the recording as soon as the stream ends. Returns the
    status event to send first when it could not be saved.
    """
    if run.recorder is None:
        return []
    try:
        await asyncio.to_thread(run.recorder.finish)
    except OSError as exc:
        logger.error("Undo history for run_id=%s: %s", run.run_id, exc)
        return [
            {"type": "status", "message": f"Undo may not work for this turn: {exc}"}
        ]
    return []


#: The documented stream, so the OpenAPI contract names the SSE events rather
#: than an empty application/json body.
_QUERY_SSE_RESPONSES = {
    200: {
        "description": (
            "Server-Sent Events stream (text/event-stream). Each `data:` line is "
            "one canonical event discriminated on `type`: status {message, "
            "level?, phase?, queue?, retracts_answer?, key?, params?} | token {delta} | "
            "reasoning {delta, retracts_answer?} | "
            "tool_call {tool, args} | tool_result {tool, data, render?} | "
            "context_usage {window, used, ...} | speed {tokens, ms} | "
            "needs_confirmation {run_id, action, summary, confirm_id?, "
            "always_scope?, risk?, tool_label?, args?, args_truncated?, "
            "prompt_context?, rerun_question?, needs_person?} | "
            "needs_input {run_id, request_id, question, "
            "options, allow_free_text, sensitive, respond_url, "
            "timeout_seconds?} | final {answer, usage?, failed?, failure?, "
            "performance?, context?, context_error?, model_messages?, route?, "
            "time_limit_reached?, withheld_tools?, skipped_tools?} | "
            "error {detail, status}. A needs_confirmation's `args` are exactly "
            "the arguments the model sent for the gated call, each value capped "
            "at 64,000 characters (`args_truncated: true` when one was cut); "
            "what the agent adds to its prompt is in `prompt_context` "
            "{working_directory?, risk_note?, file_path?, script?}, never in "
            '`args`. A warning status (`level: "warning"`) may carry '
            "`key` (a locale message key) and string-valued `params` so a "
            "client renders it in its own language, falling back to "
            "`message` for an unknown key. The "
            "stream ends "
            "with exactly one `final` or `error`. `:`-prefixed heartbeat "
            "comments carry no payload."
        ),
        "content": {
            "text/event-stream": {
                "schema": {
                    "type": "string",
                    "example": (
                        'data: {"type": "needs_confirmation", "run_id": "…", '
                        '"action": "run_shell_command", "summary": "git push", '
                        '"confirm_id": "…", "risk": "execute", '
                        '"args": {"command": "git push"}}\n\n'
                    ),
                }
            }
        },
    }
}


@router.post("/query", response_class=StreamingResponse, responses=_QUERY_SSE_RESPONSES)
async def query(request: QueryRequest):
    """Run the flagship agent loop for one request, streaming canonical SSE."""
    from gaia.ui.sse_handler import SSEOutputHandler

    if request.provider is not None and request.provider not in _ALLOWED_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"provider {request.provider!r} is not supported by the "
                f"{AGENT_ID} agent. Allowed: {sorted(_ALLOWED_PROVIDERS)}."
            ),
        )
    if request.provider is not None and request.model:
        _check_model_matches_provider(request.provider, request.model)
    if request.session_id:
        _require_valid_session_id(request.session_id)
    if request.skip_permissions or request.full_access:
        _require_authenticated_caller()

    handler = SSEOutputHandler()
    # A chat's full access is set through /sessions/{id}/bypass (#3373); only a
    # one-shot run's own skip_permissions/full_access, applied below, lift it.
    handler.full_access = False
    session = None
    #: Whether this turn's session handle was just built fresh (eviction,
    #: restart, or first use) rather than found live. Carried on ``final``
    #: so the client drops any state it kept past the old agent's lifetime.
    session_created = False
    #: Set only on the one-shot path. A session agent belongs to the registry
    #: and must never be closed here.
    one_shot_agent: Optional[Any] = None
    withheld: List[str] = []
    #: Whether THIS request owns the run-table entry under its run_id. A request
    #: that fails before registering must not remove that id: it may belong to
    #: the live run it collided with.
    registered = False

    def _unwind_setup() -> None:
        """Undo the setup done so far, on a path that never reaches the loop."""
        if registered:
            _registry.remove(request.run_id)
        if session is not None:
            session.active_cancel = None
            session.run_lock.release()
        if one_shot_agent is not None:
            close_agent(one_shot_agent)

    try:
        warm_up = _startup_warm_up
        if not warm_up.done.is_set():
            await asyncio.to_thread(warm_up.note_turn, _turn_model(request))
        kwargs: Dict[str, Any] = {}
        if _effective_provider(request) == _CLAUDE_PROVIDER:
            # ``model`` names a CLAUDE model here, not a Lemonade one — putting
            # it in model_id would point the local client at an id it cannot
            # serve, which fails much later and much less clearly.
            kwargs["use_claude"] = True
            if request.model:
                kwargs["claude_model"] = request.model
        elif request.model:
            kwargs["model_id"] = request.model
        if request.allowed_paths is not None:
            kwargs["allowed_paths"] = request.allowed_paths
        if request.working_directory is not None:
            kwargs["working_directory"] = request.working_directory
        if request.surface is not None:
            kwargs["surface"] = request.surface
        if request.session_id:
            # Cross-turn document retention: ChatAgent persists its indexed-doc
            # set per UI session, so dropping this makes the agent forget a
            # document between the turn that indexed it and the next question.
            kwargs["ui_session_id"] = request.session_id
            # Schema 2.12 (#2829): a session_id resolves a RETAINED agent rather
            # than a throwaway. Whatever the turn puts on the instance — most
            # visibly Agent.loaded_skills — vanishes next turn otherwise, while
            # the model goes on telling the user the skill is still loaded.
            # Building an agent takes seconds; on the loop it would freeze
            # every other run's stream, heartbeats included.
            session, took_turn = await _off_loop(
                functools.partial(_checkout_turn, request.session_id, **kwargs),
                on_abandon=_release_abandoned_turn,
            )
            if not took_turn:
                session = None  # not ours to release
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"session {request.session_id} is already running a turn. "
                        "Cancel that run or wait for it to finish, then retry."
                    ),
                )
            # The model server or MCP connectors changed in Settings since this agent was built.
            if await _off_loop(
                functools.partial(session.follow_settings, **kwargs),
                on_abandon=lambda _rebuilt: _unwind_setup(),
            ):
                logger.info(
                    "session %s rebuilt for changed settings", request.session_id
                )
            target = _switch_target(session, request)
            if target is not None:
                # Switched in place rather than refused. Rebuilding the agent
                # (or making the caller start a new session_id, which is what
                # this used to say) throws away the conversation and every
                # loaded skill — the two things a retained session exists to
                # keep. run_lock is held here, so no turn is mid-inference.
                try:
                    # Builds the new client and checks its server is reachable.
                    display = await _off_loop(
                        session.switch_model,
                        target,
                        on_abandon=lambda _display: _unwind_setup(),
                    )
                except RuntimeError as exc:
                    # The switch is all-or-nothing: the session is still on its
                    # previous model, so this is a failed request, not a broken
                    # session.
                    raise HTTPException(
                        status_code=409,
                        detail=surface_wording(
                            f"could not switch session {request.session_id} to "
                            f"{target!r}: {exc}. The session is still "
                            f"running {session.model_id or 'its previous model'}.",
                            _wording_surface(request),
                        ),
                    ) from exc
                logger.info(
                    "session %s switched to %s mid-conversation",
                    request.session_id,
                    display,
                )
            agent = session.agent
            # A vision model chosen in Settings since the last turn applies now.
            follow = getattr(agent, "follow_model_switch", None)
            if callable(follow):
                # Off the loop: it reads config.json and may ask Lemonade.
                await _off_loop(follow)
            # Skills added or removed in Settings since the catalogue was built.
            follow_skills = getattr(agent, "follow_installed_skills", None)
            if callable(follow_skills):
                await _off_loop(follow_skills)
            if request.working_directory is not None:
                config = getattr(agent, "config", None)
                if config is not None:
                    config.working_directory = request.working_directory
            if request.allowed_paths:
                # Built on an earlier turn's scope; this turn's may hold more.
                validator = getattr(agent, "path_validator", None)
                if validator is not None:
                    for path in request.allowed_paths:
                        validator.add_allowed_path(path)
            if request.workspace_folders is not None:
                # Before attach, so this turn's first gated tool already runs
                # under it — there is no window where the chat says workspace
                # and the agent still asks.
                _apply_workspace_folders(session, request.workspace_folders)
            # Hand this turn's handler the session's accumulated permission
            # state — bypass, and every "always" the user has granted. Built
            # fresh per turn, so without this both reset at every turn boundary
            # and the user is re-asked for a call they already approved.
            session.permissions.attach(handler)
            if session.freshly_built:
                # Consume once, same reason as reclaimed_after_eviction below.
                session.freshly_built = False
                session_created = True
            if session.reclaimed_after_eviction:
                # Consume once: reset before the warning reaches the caller so
                # a later turn on this same still-live session isn't re-warned.
                session.reclaimed_after_eviction = False
                logger.warning(
                    "%s session %s was evicted (LRU cap or idle timeout) and "
                    "reclaimed with a fresh agent; loaded skills and other "
                    "per-turn state did not survive",
                    AGENT_ID,
                    request.session_id,
                )
                handler.print_warning(
                    "This session was reclaimed after being idle or crowded "
                    "out by other sessions — loaded skills and other per-turn "
                    "state were reset. Reload any skill you still need."
                )
        else:
            # No session handle — a genuine one-shot. Nothing persists past this
            # turn, and the agent is told so rather than over-promising. Nothing
            # else will ever reference it either, so this run owns its teardown.
            if request.no_skills:
                kwargs["skill_discovery"] = False
                kwargs["skill_suggestions"] = False
            agent = await _off_loop(
                functools.partial(build_query_agent, **kwargs),
                on_abandon=lambda built: built is not None and close_agent(built),
            )
            one_shot_agent = agent
            try:
                # Off the loop: rebuilding the system prompt can take a while.
                withheld = await _off_loop(
                    functools.partial(
                        restrict_tools,
                        agent,
                        request.disallowed_tools or (),
                        no_web=request.no_web,
                        no_skills=request.no_skills,
                    ),
                    on_abandon=lambda _withheld: close_agent(agent),
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail=f"disallowed_tools: {exc}"
                ) from exc
            if request.time_limit:
                agent.time_limit_s = request.time_limit
        agent.console = handler
        # Streamed model calls are what put ``token`` events on this wire and let
        # Stop cut a call short. Set per turn so a retained agent can't drift.
        agent.streaming = True
        # A confirmation can only be carried when somebody is there to answer it
        # AND there is a session to hold the grant. ``can_answer_questions`` is
        # the caller's own declaration that a human is watching (spec >= 2.6); a
        # one-shot sets it False precisely so the agent never parks on a prompt.
        _declare_who_answers(handler, session, request)
        _apply_run_permissions(handler, request)
        _apply_memory_mode(agent, request.memory)
        _apply_internet_switch(agent, request.internet_off)
        # Per turn, so a voice turn's note never carries into a typed one.
        agent.reply_style = request.reply_style or "text"
        if request.can_answer_questions is False:
            # Nobody is there to answer. Let the loop know so it resolves
            # ambiguity itself instead of parking on a question forever.
            handler.answers_questions = False

        # Pushed context, never pulled (spec §2.4).
        # Recorded turns are fitted on the run's thread, with the context.
        pushed = bool(request.turns) or bool(request.context)
        if (
            request.context
            and request.turns is None
            and hasattr(agent, "conversation_history")
        ):
            agent.conversation_history = [
                {"role": c.role, "content": c.content} for c in request.context
            ]
        if pushed and hasattr(agent, "conversation_history"):
            # The caller chose this text, not the user — so it must not count as
            # the user speaking when the agent decides what it is allowed to
            # learn permanently (Agent.turn_content_provenance).
            mark = getattr(agent, "mark_external_content", None)
            if callable(mark):
                mark()

        run = _QueryRun(request.run_id, agent, handler)
        run.withheld = withheld
        precancelled = _registry.add(run)
        registered = True
        if session is not None:
            session.active_cancel = run.cancel_event
        agent._cancel_event = run.cancel_event
        agent._followup_queue = run.followups
        if precancelled:
            # A /cancel for this run_id landed before it registered. The loop
            # checks the flag at its first step boundary, so it stops without
            # ever calling the model.
            run.cancel_event.set()
            handler.cancelled.set()
    except DuplicateRunError as exc:
        _unwind_setup()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        # Already an actionable status (e.g. the 409 above) — do not relabel it
        # as a generic 500.
        _unwind_setup()
        raise
    except SessionCapacityError as exc:
        # Actionable and temporary ("N sessions are already active and none
        # are idle enough to evict") — 503, not a bug-shaped 500.
        _unwind_setup()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        _unwind_setup()
        raise _start_failure(exc, _wording_surface(request)) from exc

    def _process() -> None:
        if request.documents is not None:
            _index_attached_documents(agent, request.documents, handler, run)
        # Names the chat whose older turns a stored summary may stand in for.
        agent._history_scope = (
            f"session:{request.session_id}" if request.session_id else None
        )
        view_turns = None
        if request.turns is not None and hasattr(agent, "conversation_history"):
            # Sizing them can ask the model server for its window: never on the loop.
            view_turns = _history_from_turns(
                agent, request.turns, request.query, handler, request.turns_complete
            )
            agent.conversation_history = [m for turn in view_turns for m in turn]
        elif request.context and hasattr(agent, "conversation_history"):
            # The caller sized this without our prompt and tools; re-fit it.
            agent.conversation_history = fit_pushed_history(
                agent,
                agent.conversation_history,
                request.query,
                lambda cut: handler.print_warning(cut.notice),
            )
        pushed = list(getattr(agent, "conversation_history", None) or [])
        whole_chat = (
            _as_model_turns(agent, request.turns)
            if request.turns is not None and hasattr(agent, "conversation_history")
            else None
        )
        # With older turns summarized, the meter measures the view the model gets.
        received_turns = (
            view_turns
            if view_turns is not None
            and getattr(agent, "_history_summary_state", None) is not None
            else whole_chat
        )
        # The withheld tools only imply these rules, so the model is told them, as in gaia -p.
        turn_query = (
            request.query
            + (NO_WEB_NOTE if request.no_web else "")
            + (NO_SKILLS_NOTE if request.no_skills else "")
        )
        run.query = turn_query
        run.pushed = pushed
        run.received_turns = received_turns
        if received_turns is not None:
            # Before the answer: the same live event an in-process turn streams.
            _report_live_context(run)
        timer = _arm_time_limit(run, request.time_limit) if request.time_limit else None
        try:
            if request.max_steps is not None:
                run.result = agent.process_query(
                    turn_query, max_steps=request.max_steps
                )
            else:
                run.result = agent.process_query(turn_query)
            if whole_chat is not None and request.turns_complete:
                _prepare_next_summary(agent, whole_chat, run.result)
            if getattr(handler, "staged_model_messages", None) is None:
                # No record was sealed at the answer, so this is the only chance.
                try:
                    run.context = _measure_turn_context(
                        agent, pushed, request.query, run.result, received_turns
                    )
                except Exception as exc:  # the answer stands; the meter says why
                    logger.exception(
                        "Context measurement failed for run_id=%s", run.run_id
                    )
                    run.context_error = (
                        f"GAIA couldn't measure this chat's context: {exc}"
                    )
        finally:
            if timer is not None:
                timer.cancel()
            run.context_done.set()

    def _run_agent() -> None:
        process_error: Optional[Exception] = None
        try:
            if request.changes_turn_id is None:
                _process()
            else:
                # Tools find the recorder through a context variable set here.
                with file_snapshots.recording_turn(
                    request.session_id, request.changes_turn_id
                ) as recorder:
                    run.recorder = recorder
                    try:
                        _process()
                    except Exception as exc:
                        process_error = exc
                        raise
        except file_snapshots.SnapshotError as exc:
            logger.exception("Undo history for run_id=%s: %s", run.run_id, exc)
            handler._emit(
                {"type": "status", "message": f"Undo may not work for this turn: {exc}"}
            )
            if process_error is not None:
                logger.error(
                    "%s /query run failed for run_id=%s",
                    AGENT_ID,
                    run.run_id,
                    exc_info=(
                        type(process_error),
                        process_error,
                        process_error.__traceback__,
                    ),
                )
                handler.print_error(
                    _terminal_error_detail(process_error, _wording_surface(request))
                )
        except Exception as exc:  # surface loudly as a terminal error event
            logger.exception("%s /query run failed for run_id=%s", AGENT_ID, run.run_id)
            handler.print_error(_terminal_error_detail(exc, _wording_surface(request)))
        finally:
            run.context_done.set()
            handler.signal_done()
            # Unwire the follow-up queue the moment the loop stops draining it.
            # Left wired, a follow-up arriving in the window before the run
            # leaves the run table would be accepted with a 200 and then never
            # read by anything — the exact silent drop this route exists to
            # rule out. Guarded on identity: a retained session's NEXT turn may
            # already own the attribute, and clearing that one would disarm a
            # live run. (A narrower race survives: a POST that wins the lookup
            # microseconds before this line. The caller records a delivered
            # follow-up in its own transcript and pushes it as context on the
            # next turn, so the words stay in the conversation — they are
            # answered a turn later than asked, not lost.)
            if getattr(agent, "_followup_queue", None) is run.followups:
                agent._followup_queue = None
            # Release only after the agent is done touching the instance, so the
            # next turn on this session cannot start mid-run.
            if session is not None:
                # Collect this turn's "always" grants into the session before
                # the handler is dropped, or the next turn re-asks for them.
                session.permissions.detach(handler)
                session.active_cancel = None
                session.run_lock.release()
            # This thread is the last thing to touch a one-shot agent — the
            # stream reads only run.result and the handler — so its RAG index,
            # scratchpad DB and HTTP session go now rather than accumulating one
            # leaked agent per request for the life of the process. Covers the
            # client-disconnect path too: the stream sets the cancel flag, which
            # ends the loop, which lands here.
            if one_shot_agent is not None:
                close_agent(one_shot_agent)

    def _run_turn() -> None:
        # The user's turn: it leases ahead of background work, a wait for the
        # model reaches this stream, and /cancel ends that wait.
        with interactive_turn(
            on_wait_event=lambda event: handler._emit(queue_status_event(event)),
            cancel=run.cancel_event,
        ):
            _run_agent()

    thread = threading.Thread(target=_run_turn, daemon=True)
    try:
        thread.start()
    except Exception as exc:
        # _run_agent never got to run, so its own finally: never fires —
        # release the run_lock here or a thread-exhaustion failure leaves
        # this session_id permanently 409ing for the life of the process.
        _unwind_setup()
        raise HTTPException(
            status_code=500, detail=f"Failed to start the query run: {exc}"
        ) from exc

    can_confirm = handler.answers_confirmations

    def _emit(event: Dict[str, Any]) -> str:
        return _sse(_worded(event, _wording_surface(request)))

    async def _with_context(final: Dict[str, Any]) -> Dict[str, Any]:
        """``final`` carrying the turn's context measurement (>= 2.21), timings and route."""
        if session_created:
            # On every terminal type, not just a successful final: the agent
            # was built fresh for this turn regardless of how the turn ended.
            final = {**final, "session_created": True}
        if final.get("type") != "final":
            return final
        final = await _with_run_limits(
            final, run, thread, timed=request.time_limit is not None
        )
        if handler.approval_surface == "cli" and handler.nobody_answers:
            final = _cli_denial_verdict(final, handler)
        if run.result is None and thread.is_alive() and run.received_turns is not None:
            # Timings are sealed only when the loop returns, and only a caller
            # that sent ``turns`` is owed them: the TUI's final keeps its
            # earlier bound, because the record and the measurement no longer
            # wait on this tail either.
            await asyncio.to_thread(thread.join, _RUN_RESULT_WAIT_SECONDS)
        performance = turn_record(run.result)
        if performance is not None:
            final = {**final, "performance": performance}
        route = _run_route(run)
        if route is not None:
            # The host bills and labels the turn by the model that ran it.
            final = {**final, "route": route}
        if final.get("failed"):
            # A failure notice is not a turn the next push carries.
            return final
        context, error = await _final_context(run)
        if error is not None:
            return {**final, "context_error": error}
        if context is None:
            return final
        return {**final, "context": context}

    async def _stream():
        translator = CanonicalTranslator(
            request.run_id,
            agent_id=AGENT_ID,
            reasoning=request.reasoning,
        )
        terminated = False
        last_write = time.monotonic()
        try:
            # A rebuild can finish before a cancelled request has a stream.
            # Keep its notice pending for the next live turn in that session.
            while session is not None and not run.cancel_event.is_set():
                warning = pop_skill_reload_warning(agent)
                if warning is None:
                    break
                yield _emit(warning)
            while True:
                try:
                    event = handler.event_queue.get_nowait()
                except queue.Empty:
                    if not thread.is_alive() and handler.event_queue.empty():
                        break
                    if _past_hard_stop(run, thread):
                        # A model call already sent does not hear the stop.
                        for warning in await _finish_changes(run):
                            yield _emit(warning)
                        handler.cancelled.set()
                        yield _emit(_abandoned_final(run))
                        terminated = True
                        return
                    # `:` lines are SSE comments — every conformant reader skips
                    # them and resets its read-idle timer.
                    if time.monotonic() - last_write >= _HEARTBEAT_SECONDS:
                        last_write = time.monotonic()
                        yield ": keepalive\n\n"
                    await asyncio.sleep(0.03)
                    continue

                if event is None:  # signal_done sentinel → stream close (spec §3)
                    break

                for canonical in translator.translate(event):
                    ctype = canonical.get("type")
                    if ctype == "token" and run.cancel_event.is_set():
                        # A stopped answer's tail, e.g. a half-written JSON
                        # reply flushed at teardown, is not answer text.
                        continue
                    if ctype in TERMINAL_TYPES:
                        for warning in await _finish_changes(run):
                            yield _emit(warning)
                        canonical = await _with_context(
                            await _with_turn_record(
                                canonical, run, thread, request.turns is not None
                            )
                        )
                    yield _emit(canonical)
                    last_write = time.monotonic()
                    if ctype == "needs_input":
                        # Answerable, so the run stays alive: keep draining while
                        # the worker thread blocks waiting for /respond.
                        continue
                    if ctype == "needs_confirmation":
                        if can_confirm:
                            # Answerable, so the run stays alive: keep draining
                            # while the worker thread blocks in
                            # confirm_tool_execution waiting for
                            # /query/{run_id}/tool_decision. Same shape as
                            # needs_input above.
                            continue
                        # Nobody can answer — refusing is the honest end, and
                        # far better than parking a run on a prompt no one will
                        # ever see.
                        for warning in await _finish_changes(run):
                            yield _emit(warning)
                        handler.cancelled.set()
                        run.cancel_event.set()
                        refusal = _confirmation_refusal(
                            canonical.get("action", ""), _wording_surface(request)
                        )
                        # The steps and tokens spent before the stop are known
                        # once the cancelled loop returns.
                        await asyncio.to_thread(thread.join, _RUN_RESULT_WAIT_SECONDS)
                        if not thread.is_alive():
                            from gaiapy.stdio import _usage_from_result

                            usage = _usage_from_result(run.result)
                            if usage:
                                refusal["usage"] = usage
                        route = _run_route(run)
                        if route is not None:
                            refusal["route"] = route
                        yield _emit(refusal)
                        terminated = True
                        return
                    if ctype in TERMINAL_TYPES:
                        terminated = True
                        return

            # Queue closed. Flush any buffered tool_call, then guarantee the one
            # terminal event the contract mandates.
            for canonical in translator.flush():
                if canonical.get("type") in TERMINAL_TYPES:
                    for warning in await _finish_changes(run):
                        yield _emit(warning)
                    canonical = await _with_context(
                        await _with_turn_record(
                            canonical, run, thread, request.turns is not None
                        )
                    )
                yield _emit(canonical)
                if canonical.get("type") in TERMINAL_TYPES:
                    terminated = True
            if not terminated:
                yield _emit(
                    await _with_context(
                        await _with_turn_record(
                            _terminal_from_run_result(run.result),
                            run,
                            thread,
                            request.turns is not None,
                        )
                    )
                )
        finally:
            # A client that disconnected mid-run should not leave the loop running.
            handler.cancelled.set()
            run.cancel_event.set()
            _registry.remove(run.run_id)

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/query/{run_id}/cancel", response_model=QueryCancelResponse)
async def cancel_query(run_id: str) -> QueryCancelResponse:
    """Ask a live run to stop.

    Unknown ids report ``cancelled=False``, not 404 — a cancel racing the run's
    own completion is normal, and reporting it stopped something would be a lie.
    The id is still remembered, so a run that registers *after* this call starts
    cancelled: the caller mints ``run_id`` before it POSTs ``/query``, which
    makes cancel-arrives-first a real ordering, not a hypothetical one.
    """
    cancelled = _registry.cancel(run_id)
    return QueryCancelResponse(
        run_id=run_id,
        cancelled=cancelled,
        documents_left=_registry.documents_left(run_id),
    )


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8141  # Never 4001.


@router.post("/query/{run_id}/respond", response_model=QueryRespondResponse)
async def respond_to_query(
    run_id: str, body: QueryRespondRequest
) -> QueryRespondResponse:
    """Deliver a user's answer to a mid-run ``needs_input`` question.

    The run continues on its existing SSE stream — this does not open a new one.
    An unknown run or a question that is no longer pending is a loud 404/409
    rather than a quiet no-op: silently dropping the answer would leave the
    agent blocked until its own timeout, which the user reads as a hang.
    """
    run = _registry.get(run_id)
    if run is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No run {run_id!r} is in flight. It may have already finished or "
                "been cancelled; the answer was not delivered."
            ),
        )
    if not run.handler.resolve_user_input(body.request_id, body.answer):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Question {body.request_id!r} is not pending on run {run_id!r} — "
                "it was already answered, timed out, or never asked."
            ),
        )
    return QueryRespondResponse(
        run_id=run_id, request_id=body.request_id, delivered=True
    )


@router.post("/query/{run_id}/followup", response_model=QueryFollowUpResponse)
async def followup_to_query(
    run_id: str, body: QueryFollowUpRequest
) -> QueryFollowUpResponse:
    """Hand a live run something the user typed after it started.

    The run keeps going on its existing SSE stream — this neither interrupts it
    nor starts a second turn. The agent folds the text in at its next agent-loop
    step boundary, so a follow-up sent during a five-minute turn is answered in
    that turn instead of waiting it out.

    An unknown run is a loud 404, not a quiet accept: the caller has to know the
    message did not land so it can hold it for the next turn instead of showing
    the user a message that went nowhere.
    """
    run = _registry.get(run_id)
    if run is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No run {run_id!r} is in flight, so the follow-up was not "
                "delivered. It may have already finished or been cancelled — "
                "send it as a new query instead."
            ),
        )
    enqueue = getattr(run.agent, "queue_followup", None)
    if not callable(enqueue) or not enqueue(body.text):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Run {run_id!r} cannot take a follow-up — its agent is not "
                "accepting mid-turn input. Send it as a new query instead."
            ),
        )
    return QueryFollowUpResponse(run_id=run_id, delivered=True)


@router.post("/query/{run_id}/tool_decision", response_model=ToolDecisionResponse)
async def tool_decision(run_id: str, body: ToolDecisionRequest):
    """Answer a ``needs_confirmation`` while the agent is still parked on it.

    The HTTP twin of the stdio transport's ``tool_decision`` control message.
    Without this the daemon transport could not run a gated tool at all — the
    stream refused the confirmation and cancelled the run, because there was
    nowhere for an answer to come from.

    A decision for a prompt that is no longer pending is rejected rather than
    silently dropped: dropping it would leave the caller believing it approved
    something that never ran.
    """
    run = _registry.get(run_id)
    if run is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No run {run_id!r} is in flight. It may have already finished "
                "or been cancelled; the decision was not delivered."
            ),
        )
    approved = body.decision in ("allow", "always")
    delivered = run.handler.resolve_tool_confirmation(
        approved=approved,
        always=body.decision == "always",
        confirm_id=body.confirm_id,
        timed_out=body.decision == "timeout",
    )
    if not delivered:
        raise HTTPException(
            status_code=409,
            detail=(
                f"No tool confirmation is pending on run {run_id!r}"
                + (f" for confirm_id {body.confirm_id!r}" if body.confirm_id else "")
                + " — it was already answered, timed out, or never asked."
            ),
        )
    return ToolDecisionResponse(run_id=run_id, decision=body.decision, delivered=True)


def _require_authenticated_caller(what: str = "Full access") -> None:
    """Refuse a permission override from a caller this server can't identify."""
    auth = caller_auth.get_config()
    if auth is not None and not auth.token:
        # Full access is an unrestricted shell: never hand it to a caller this
        # server cannot tell apart from any other local process.
        raise HTTPException(
            status_code=403,
            detail=(
                f"{what} needs caller authentication, and this sidecar was "
                "started without a token. Start it through the GAIA daemon or "
                f"the Agent UI, or set {caller_auth.TOKEN_FILE_ENV_VAR} (or "
                f"{caller_auth.TOKEN_ENV_VAR}) before starting it."
            ),
        )


@router.post("/sessions/{session_id}/bypass", response_model=BypassResponse)
async def set_bypass(session_id: str, body: BypassRequest):
    """Turn full access on or off for a session.

    On, gated tools run unasked, the shell runs any command and Python runs any
    code, as with the stdio transport's ``--full-access``.

    Session-scoped rather than run-scoped because it must outlive any one turn —
    that is the whole point of bypass — and it takes effect on the very next
    gated tool, including one in a turn already running.

    Only an EXISTING session is accepted: creating one here would build a whole
    agent as a side effect of a settings toggle, and would silently succeed
    against a typo'd session id.
    """
    _require_valid_session_id(session_id)
    if body.enabled:
        _require_authenticated_caller()
    session = session_registry.get(session_id)
    if session is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No session {session_id!r} exists. Send a query on that "
                "session first; bypass applies to a conversation, not to the "
                "server."
            ),
        )
    session.permissions.set_full_access(body.enabled)
    return BypassResponse(session_id=session_id, enabled=body.enabled)


def _workspace_folders(folders: List[str]) -> List[str]:
    """*folders* resolved, when each is a folder workspace access may cover."""
    from gaia.agents.base.write_safety import is_too_broad_folder

    if not folders:
        raise HTTPException(
            status_code=422,
            detail="Workspace access needs the chat's folders: folders is empty.",
        )
    resolved = []
    for folder in folders:
        if not os.path.isabs(folder) or not os.path.isdir(folder):
            raise HTTPException(
                status_code=422,
                detail=f"{folder!r} is not an absolute path to a folder on this PC.",
            )
        if is_too_broad_folder(folder):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{folder} is a home folder or a drive root, which holds "
                    "everything you own; workspace access can't cover it."
                ),
            )
        resolved.append(os.path.realpath(folder))
    return resolved


def _apply_workspace_folders(session: Any, folders: List[str]) -> List[str]:
    """Put *session* in workspace access over *folders*, or out of it when empty.

    Turning it on needs the caller who may grant access, as for bypass; turning
    it off never does.
    """
    resolved: List[str] = []
    if folders:
        _require_authenticated_caller("Workspace access")
        resolved = _workspace_folders(folders)
    session.permissions.set_workspace_access(
        bool(resolved), tuple(resolved) if resolved else None
    )
    return resolved


@router.post("/sessions/{session_id}/workspace", response_model=WorkspaceResponse)
async def set_workspace(session_id: str, body: WorkspaceRequest):
    """Turn workspace access on or off for a session.

    On, file edits in *folders* run unasked, and so do shell commands that start
    there, inside the OS sandbox that lets them write only those folders.
    Everything else asks. Like bypass, it outlives the turn and takes effect on
    the very next gated tool; only an existing session is accepted.
    """
    from gaia.agents.base import workspace_sandbox

    _require_valid_session_id(session_id)
    if body.enabled:
        # Checked before the session lookup, so a bad request says what is
        # wrong with it rather than that the session is unknown.
        _require_authenticated_caller("Workspace access")
        _workspace_folders(body.folders)
    session = session_registry.get(session_id)
    if session is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No session {session_id!r} exists. Send a query on that "
                "session first, or carry the folders on /query's "
                "workspace_folders; workspace access applies to a conversation, "
                "not to the server."
            ),
        )
    folders = _apply_workspace_folders(
        session, list(body.folders) if body.enabled else []
    )
    return WorkspaceResponse(
        session_id=session_id,
        enabled=body.enabled,
        folders=folders,
        commands_ask=workspace_sandbox.unavailable_code() if body.enabled else None,
    )


@router.post("/sessions/{session_id}/internet", response_model=InternetResponse)
async def set_internet(session_id: str, body: InternetRequest):
    """Turn a session's internet on or off from its agent's next tool call.

    ``/query``'s ``internet_off`` covers the turns that start after a change;
    this reaches a turn already running, so a switch flipped mid-turn stops the
    next web search rather than the one after the turn ends. An unknown session
    is a 404, as for bypass.
    """
    _require_valid_session_id(session_id)
    session = session_registry.get(session_id)
    if session is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No session {session_id!r} exists. Send a query on that "
                "session first; the internet switch applies to a conversation, "
                "not to the server."
            ),
        )
    session.agent.internet_off = body.internet_off
    return InternetResponse(session_id=session_id, internet_off=body.internet_off)


def _existing_session(session_id: str) -> Any:
    _require_valid_session_id(session_id)
    session = session_registry.get(session_id)
    if session is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No session {session_id!r} exists, so it holds no grants. It "
                "may have ended or been evicted; its grants went with it."
            ),
        )
    return session


@router.get("/sessions/{session_id}/grants", response_model=GrantsResponse)
async def list_grants(session_id: str) -> GrantsResponse:
    """The calls the user answered "always" to in this session, so far.

    Includes answers given in a turn still running, which is where a caller
    shows the user what it may now do without asking.
    """
    session = _existing_session(session_id)
    return GrantsResponse(session_id=session_id, grants=session.permissions.grants())


@router.get("/sessions/{session_id}/tools", response_model=ToolsResponse)
async def list_tools(session_id: str) -> ToolsResponse:
    """The tools the session's agent can call now, skills loaded so far included.

    Read from the session's own agent, so it is what the next turn is offered.
    An unknown session is a 404: building an agent just to list tools would
    describe a different agent than the one the chat talks to.
    """
    _require_valid_session_id(session_id)
    session = session_registry.get(session_id)
    if session is None:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No session {session_id!r} exists, so it has no agent to list "
                "tools for. Send a query on that session first."
            ),
        )
    tools = await asyncio.to_thread(session.agent.describe_tools)
    return ToolsResponse(session_id=session_id, tools=tools)


@router.delete("/sessions/{session_id}", response_model=SessionDeletedResponse)
async def delete_session(session_id: str) -> SessionDeletedResponse:
    """End a session and close its agent, stopping its MCP servers.

    A session running a turn is a 409, not a quiet success: its agent and
    servers are still alive, so the caller must not believe they are gone.
    """
    _require_valid_session_id(session_id)
    if not await asyncio.to_thread(session_registry.delete, session_id):
        # delete() is False for both; only a session still present is busy.
        if session_registry.get(session_id) is None:
            await asyncio.to_thread(_forget_chat_summaries, session_id)
            raise HTTPException(
                status_code=404,
                detail=f"No session {session_id!r} exists; it may have ended already.",
            )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Session {session_id!r} is running a turn. Cancel it, then "
                "delete the session again."
            ),
        )
    await asyncio.to_thread(_forget_chat_summaries, session_id)
    return SessionDeletedResponse(session_id=session_id, deleted=True)


def _forget_chat_summaries(session_id: str) -> None:
    """Delete the summaries of an ended chat's older turns, which quote it."""
    from gaia.agents.base.history_compaction import forget_chat

    try:
        forget_chat(f"session:{session_id}")
    except OSError as exc:
        logger.error("Could not delete the chat summary of %s: %s", session_id, exc)


@router.delete("/sessions/{session_id}/grants", response_model=GrantsResponse)
async def revoke_grants(session_id: str, key: Optional[str] = None) -> GrantsResponse:
    """Revoke one "always" answer (``?key=``), or all of them.

    Applies from the very next gated call, including one in a running turn.
    An unknown key is a 404 rather than a quiet success: a caller that thinks
    it revoked something must not be left believing it.
    """
    session = _existing_session(session_id)
    removed = session.permissions.revoke(key)
    if key is not None and removed == 0:
        raise HTTPException(
            status_code=404,
            detail=f"Session {session_id!r} has no grant {key!r}.",
        )
    return GrantsResponse(session_id=session_id, grants=session.permissions.grants())


def _log_caller_auth_state(auth_config: Any) -> None:
    """Refuse to serve without a token, else report the caller-auth channel.

    Runs from the app's LIFESPAN, not from ``build_app``: importing this module
    is also how the frozen binary reaches the stdio transport, which needs no
    token and whose stdout is the event wire — a line logged at import time
    lands in the middle of the JSON stream as a malformed event.
    """
    caller_auth.check_startup(auth_config)
    if not auth_config.token:
        return
    channel = (
        f"0600 secret file ({caller_auth.TOKEN_FILE_ENV_VAR})"
        if os.environ.get(caller_auth.TOKEN_FILE_ENV_VAR)
        else f"{caller_auth.TOKEN_ENV_VAR} env var (legacy delivery)"
    )
    logger.info(
        "GAIA sidecar: caller authentication ENABLED via %s "
        "(per-session bearer token required on /v1/%s/* requests).",
        channel,
        AGENT_ID,
    )


def build_app() -> FastAPI:
    """The sidecar ASGI app.

    Three surfaces, each with a different consumer:

    - ``GET /health``  — liveness.
    - ``GET /version`` — the DAEMON's contract probe. It reads ``apiVersion``
      and ``agentVersion`` from here and refuses to attach on a major mismatch,
      so the key names are a contract, not a convention.
    - ``GET /v1/gaia/version`` — the TUI's ``negotiate.go`` probe, which gates
      optional request fields on ``apiVersion``.
    """
    from gaiapy import __version__

    # Loopback is not access control: without this, any page the user visits can
    # drive an agent that has shell and file tools. Wired ONLY here, on the
    # sidecar app the frozen binary serves.
    auth_config = caller_auth.config_from_environment()
    caller_auth.configure(auth_config)

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI):
        """Load the model before the first question instead of during it.

        Without this the first turn pays the model load *and* the first pass
        over a large system prompt, which reads as a 60-90s "Getting started"
        hang on a freshly opened chat. Backgrounded so readiness is not
        delayed, and never fatal — a cold first turn is slow, not broken. A
        turn on another model stops it (:class:`_StartupWarmUp`).
        """
        _log_caller_auth_state(auth_config)
        # A client resetting a queued connection must not close the listener.
        keep_listening_after_client_resets(asyncio.get_running_loop())
        global _startup_warm_up
        _startup_warm_up = _StartupWarmUp()
        task = asyncio.create_task(asyncio.to_thread(_warmup_blocking))
        # Held so it is not garbage-collected while in flight.
        _app.state.warmup_task = task
        stop_sweep = threading.Event()
        threading.Thread(
            target=session_registry.sweep_until,
            args=(stop_sweep, mcp_idle_seconds()),
            name="idle-chats",
            daemon=True,
        ).start()
        try:
            yield
        finally:
            stop_sweep.set()
            task.cancel()

    app = FastAPI(
        title="GAIA Agent",
        version=__version__,
        lifespan=_lifespan,
        # Swagger UI loads its JS from a CDN — an unexpected outbound network
        # call for an embedder running this sidecar offline. /openapi.json
        # stays served; only the interactive /docs page is disabled.
        docs_url=None,
    )
    app.add_middleware(caller_auth.HostOriginMiddleware)

    @app.get("/health", include_in_schema=True)
    async def health() -> Dict[str, Any]:
        # active_runs lets the daemon refuse to restart this agent mid-answer.
        return {
            "status": "ok",
            "service": f"gaia-agent-{AGENT_ID}",
            "active_runs": _registry.count(),
        }

    @app.get("/version", include_in_schema=True)
    async def version() -> Dict[str, str]:
        return {"apiVersion": API_VERSION, "agentVersion": __version__}

    @app.get(f"/v1/{AGENT_ID}/version", include_in_schema=True)
    async def agent_version() -> Dict[str, str]:
        return {"apiVersion": API_VERSION, "version": __version__, "agent": AGENT_ID}

    app.include_router(router, prefix=f"/v1/{AGENT_ID}")

    # require_caller_token is a plain Request dependency (not a
    # fastapi.security class), so FastAPI never emits securitySchemes for it
    # (#4605) — overlay the real, conditional (bearer-or-none) posture.
    caller_auth.install_openapi_security(app)
    return app


def _model_to_warm() -> Optional[str]:
    """The model the first turn runs on, or None when the warm-up should skip.

    That is the model chat reopens on (``last_model``, else ``default_model``),
    as in the Agent UI and TUI: warming any other one makes Lemonade, which
    keeps one chat model loaded, evict the user's pick for it. Skipped like the
    Agent UI's own warm-up on a PC small enough to load on the first message,
    for Claude, and for a model not downloaded: Lemonade downloads a missing
    one on load, gigabytes the user never asked for.
    """
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        cloud_model_provider,
        resolve_chat_model,
    )
    from gaia.ui.warmup import preload_skip_reason

    low_memory = preload_skip_reason()
    if low_memory:
        logger.info("GAIA sidecar: warm-up skipped (%s)", low_memory)
        return None
    model = resolve_chat_model()
    if model.startswith("claude-"):
        logger.info("GAIA sidecar: warm-up skipped (chat runs on Claude, %s)", model)
        return None
    if cloud_model_provider(model):
        return model
    if not LemonadeClient(verbose=False).get_model_info(model)["downloaded"]:
        logger.info(
            "GAIA sidecar: warm-up skipped (%s is not downloaded; a turn that "
            "uses it downloads it)",
            model,
        )
        return None
    return model


class _StartupWarmUp:
    """The start-up warm-up's model, and the switch that stops it for a turn
    on any other model.

    The model server reads one prompt at a time, so a turn on a cloud or other
    local model would wait out the whole warm-up, and a warm-up that then loads
    its model would evict the one that turn uses. A turn on the warmed model
    leaves it running and reads the prefix it caches.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._model: Optional[str] = None
        self._turn_models: List[str] = []
        self.cancel = threading.Event()
        self.done = threading.Event()

    def aim(self, model: str) -> None:
        """Record the model the warm-up loads."""
        with self._lock:
            self._model = model
            self._stop_for_another_model()

    def note_turn(self, model: Optional[str]) -> None:
        """A turn starts on *model*; None runs ``default_model``, which need not
        be the warm-up's (that follows the user's last pick)."""
        if self.done.is_set():
            return
        if model is None:
            from gaia.llm.lemonade_client import resolve_default_chat_model

            model = resolve_default_chat_model()
        from gaia.llm.hybrid import start_model

        model = start_model(model)
        with self._lock:
            self._turn_models.append(model)
            self._stop_for_another_model()

    def _stop_for_another_model(self) -> None:
        from gaia.llm.lemonade_client import _model_ids_match

        if self._model is None or self.cancel.is_set():
            return
        for model in self._turn_models:
            if not _model_ids_match(model, self._model):
                logger.info(
                    "GAIA sidecar: stopping the warm-up of %s; a turn uses %s",
                    self._model,
                    model,
                )
                self.cancel.set()
                return


_startup_warm_up = _StartupWarmUp()


def _turn_model(request: "QueryRequest") -> Optional[str]:
    """The model *request* runs on, or None for the sidecar's default."""
    if _effective_provider(request) == _CLAUDE_PROVIDER:
        return f"{_CLAUDE_PROVIDER}:{request.model or ''}"
    return request.model or None


def _warmup_blocking() -> None:
    """Make the first real question cheap.

    Three costs move off the first turn: importing the agent stack (numpy,
    RAG, tool mixins), loading the model into its Lemonade slot, and the
    first pass over the ~20K-token prompt prefix. The agent's own
    :meth:`warm_up` sends that prefix exactly as a turn would (composed system
    prompt and tool schemas), and every session agent renders the same one, so
    the first question in any session reads it from Lemonade's cache.

    Never fatal — a cold first turn is slow, not broken — but a failure is
    logged as a warning with its cause, not hidden. Stops as soon as a turn
    starts on another model (:class:`_StartupWarmUp`).
    """
    state = _startup_warm_up
    try:
        _warm_chat_model(state)
    finally:
        state.done.set()


def _warm_chat_model(state: _StartupWarmUp) -> None:
    from gaiapy.session_registry import build_session_agent

    from gaia.chat.sdk import LLMCallCancelled
    from gaia.llm.lemonade_client import cloud_model_provider

    try:
        model = _model_to_warm()
        if model is None:
            return
        state.aim(model)
        if state.cancel.is_set():
            return
        # No preload while building: only warm_up's load can be stopped by a turn.
        agent = build_session_agent(
            model_id=model, skip_lemonade=not cloud_model_provider(model)
        )
    except Exception as e:  # noqa: BLE001 - reported, and chat still works
        logger.warning(
            "GAIA sidecar: warm-up failed before the model was reached (%s). "
            "Chat still works, but the first answer will take longer; check "
            "that Lemonade is running and the model is downloaded.",
            e,
            exc_info=True,
        )
        return
    try:
        result = agent.warm_up(cancel=state.cancel)
        if result.get("primed") is False:
            logger.info(
                "GAIA sidecar: loaded %s in %ss (its prompt is read by the first "
                "turn: FastFlowLM keeps no cache a new chat can reuse)",
                getattr(agent, "model_id", "?"),
                result.get("seconds"),
            )
            return
        logger.info(
            "GAIA sidecar: warmed %s in %ss (%s of %s prompt tokens cached)",
            getattr(agent, "model_id", "?"),
            result.get("seconds"),
            result.get("cached_tokens", "?"),
            result.get("prompt_tokens", "?"),
        )
    except LLMCallCancelled as e:
        logger.info(
            "GAIA sidecar: warm-up of %s stopped for a turn on another model (%s)",
            getattr(agent, "model_id", "?"),
            e,
        )
    except Exception as e:  # noqa: BLE001 - reported, and chat still works
        logger.warning(
            "GAIA sidecar: warm-up request to %s failed (%s). Chat still works, "
            "but the first answer will take longer; check the Lemonade log.",
            getattr(agent, "model_id", "?"),
            e,
            exc_info=True,
        )
    finally:
        close_agent(agent)


app = build_app()


def _add_serve_args(parser) -> None:
    """The flags the daemon passes when it spawns this sidecar."""
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Serve the HTTP sidecar (implied by --host/--port).",
    )
    parser.add_argument(
        "--host", default=DEFAULT_HOST, help="Bind host (loopback only)."
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port.")


def _is_loopback_host(host: str) -> bool:
    """Whether binding *host* keeps the sidecar on this machine."""
    import ipaddress

    host = (host or "").strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def serve_http(argv: List[str]) -> int:
    """Run the sidecar over HTTP. Bound to loopback by default — this speaks for
    the user's documents and memory and has no business on a LAN interface."""
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(
        prog="gaia-agent --serve", description="GAIA flagship agent HTTP sidecar"
    )
    _add_serve_args(parser)
    args = parser.parse_args(argv)
    if not _is_loopback_host(args.host):
        print(
            f"gaia-agent: refusing --host {args.host!r}: the sidecar only binds "
            "loopback (127.0.0.1, ::1 or localhost). Reach it from another "
            "device through the GAIA daemon or Agent UI instead.",
            file=sys.stderr,
        )
        return 2

    # The warm-up swallows agent-build errors, so a stale GAIA_SKILL_SET or a
    # bad GAIA_ALLOWED_PATHS would otherwise leave a healthy-looking sidecar.
    from gaiapy.agent import check_skill_set_selection

    from gaia.security import AllowedPathsEnvError, env_allowed_paths
    from gaia.skills.errors import SkillSetError

    try:
        check_skill_set_selection()
        env_allowed_paths()
    except (SkillSetError, AllowedPathsEnvError) as exc:
        print(f"gaia-agent: {exc}", file=sys.stderr)
        return 2

    # The lifespan refuses too; checking here gives a clean message, not a trace.
    auth_config = caller_auth.config_from_environment()
    if not auth_config.token and not auth_config.allow_no_token:
        try:
            caller_auth.check_startup(auth_config)
        except RuntimeError as exc:
            print(f"gaia-agent: {exc}", file=sys.stderr)
            return 2

    try:
        from gaia.sidecar import parent_watch
    except ImportError:  # amd-gaia older than the daemon watch; the pin allows it
        print(
            "WARNING: this amd-gaia cannot watch the GAIA daemon, so this agent "
            "keeps running if the daemon is killed. "
            "Fix: pip install --upgrade amd-gaia",
            file=sys.stderr,
        )
    else:
        try:
            parent_watch.start()
        except ValueError as exc:
            print(f"gaia-agent: {exc}", file=sys.stderr)
            return 2

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


# The transport split lives in ``gaiapy.entry`` so the stdio wire never has
# to import FastAPI to find out it was not selected. Re-exported here because
# the frozen binary's entry point (packaging/server.py) reaches ``main`` through
# this module — one implementation, two names, rather than two dispatchers that
# can disagree.
main = _entry_main


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "app",
    "build_app",
    "main",
    "router",
    "build_query_agent",
    "API_VERSION",
    "AGENT_ID",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
]
