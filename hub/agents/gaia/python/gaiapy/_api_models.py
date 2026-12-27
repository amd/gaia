# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Typed sidecar messages shared by the schema exporter and compatibility tests."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from gaia.agents.base import file_snapshots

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


_INTERNET_OFF = (
    "True filters out web searches, remote pages, connectors and other tool "
    "calls GAIA recognises as going online. Scripts can still use the network. "
    "False removes this filter."
)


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
            f"{_INTERNET_OFF} Send it every turn (contract >= 2.23). "
            "Omitting it leaves a retained session's last value in effect."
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
            "Seconds this one-shot run may take (contract >= 2.32). "
            "The agent wraps up before it, a stop ends the turn "
            "at it, and a model call still running a few seconds later is "
            "abandoned. `final.time_limit_reached` is true when it stopped the "
            "turn. Needs a request with no session_id."
        ),
    )
    disallowed_tools: Optional[List[str]] = Field(
        default=None,
        description=(
            "Tool-name globs this one-shot run never offers or runs (contract "
            ">= 2.32). A glob that matches no "
            "tool is a 400. `final.withheld_tools` lists what was withheld. "
            "Needs a request with no session_id."
        ),
    )
    no_web: bool = Field(
        default=False,
        description=(
            "Withhold GAIA's web search, fetch, browser and download tools for "
            "this one-shot run and tell the model web access is off (contract "
            ">= 2.32). Needs a request with no session_id."
        ),
    )
    no_skills: bool = Field(
        default=False,
        description=(
            "Run this one-shot with no skills: none suggested, found, loaded or "
            "learned, and tell the model skills are off (contract >= 2.32). "
            "Needs a request with no session_id."
        ),
    )
    skip_permissions: bool = Field(
        default=False,
        description=(
            "Run confirmation-gated tools in this one-shot run without asking "
            "(contract >= 2.32). "
            "The shell guardrails stay on and paths outside the run's scope are "
            "still refused. Applies to this run only; needs a request with no "
            "session_id."
        ),
    )
    full_access: bool = Field(
        default=False,
        description=(
            "Full access for this one-shot run (contract >= 2.32). "
            "Gated tools run without asking, the shell "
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


#: The original confirmation vocabulary. The native HTTP host can also
#: grant changes to a folder when the card explicitly offers that scope.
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

    internet_off: bool = Field(description=_INTERNET_OFF)


class InternetResponse(_Strict):
    session_id: str
    internet_off: bool = Field(description=_INTERNET_OFF)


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
            "always_scope?, always_label?, changes_scope?, full_summary?, risk?, tool_label?, "
            "mcp_server?, mcp_server_label?, mcp_tool?, args?, args_truncated?, "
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
            "{working_directory?, risk_note?, file_path?, places?, script?, new_files?, "
            "site?, shown_args?}, never in `args`. A skill's `new_files` names paths "
            "it may add or has already made in this chat. A browser's `site` and "
            "the card's `shown_args` come from the host's checks. A command's `places` "
            "lists the paths outside the chat's folders. "
            '`always_scope: "these places"` offers access to all of them for this chat. '
            'A warning status (`level: "warning"`) may carry '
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
