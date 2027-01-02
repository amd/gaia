# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Per-agent knobs for the shared sidecar ``/query`` relay (#4161).

Everything about relaying a sidecar run is identical between agents except a
handful of values: the contract floor to refuse below, the copy the user sees,
which tool names deserve a friendly label, and which tools change durable state
and so warrant a visible status line. Those live here, one :class:`RelayProfile`
per agent, so :mod:`gaia.ui.sidecar.relay` stays agent-agnostic and adding
the next sidecar is a profile, not another branch.

Deliberately NOT in ``gaia.daemon.sidecars.spec``: that spec describes what the
daemon must do to *supervise* a sidecar (binaries, tokens, modes, connector
scopes). This is presentation — what the Agent UI shows while relaying one.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Dict, FrozenSet, Mapping, Optional, Tuple

from gaia.config import gaia_agents_dir
from gaia.daemon import paths as daemon_paths
from gaia.daemon.sidecars.errors import (
    KIND_CAPACITY,
    KIND_HARNESS_UNAVAILABLE,
    KIND_MODE_CONFLICT,
    KIND_NOT_INSTALLED,
    KIND_OUT_OF_DATE,
    KIND_SERVICE_OUTDATED,
    KIND_SERVICE_UNREACHABLE,
)
from gaia.harnesses import Harness, harness
from gaia.llm.failure_record import RECORD_ID_RE, record_note

#: The last output the agent left before it died: the log tail a daemon start
#: failure ends with, or the quoted output of ``gaiacpp --version``.
_LOG_TAIL_RE = re.compile(r"(?:Last log output|Sidecar log):\s*(?P<tail>.*)\Z", re.S)
_VERSION_OUTPUT_RE = re.compile(
    r"\(exit -?\d+\): (?P<quoted>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
)
_RECORD_NOTE_RE = re.compile(r"\n?A problem report for this was saved[^\n]*")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_CAUSE_MAX_CHARS = 200


def start_failure_cause(detail: str) -> str:
    """The agent's own last line from a start failure's *detail*, or ``""``.

    The daemon's text names its internals; only what the agent itself printed
    is safe and useful to show.
    """
    text = _RECORD_NOTE_RE.sub("", detail)
    tail = _LOG_TAIL_RE.search(text)
    if tail:
        output = tail.group("tail")
    else:
        quoted = _VERSION_OUTPUT_RE.search(text)
        if not quoted:
            return ""
        try:
            output = ast.literal_eval(quoted.group("quoted"))
        except (ValueError, SyntaxError):
            return ""
    lines = [_ANSI_RE.sub("", line).strip() for line in output.splitlines()]
    last = next((line for line in reversed(lines) if line), "")
    return last[:_CAUSE_MAX_CHARS]


def _agent_ran(detail: str) -> bool:
    """Whether a start failure's *detail* carries output the agent printed."""
    return bool(_LOG_TAIL_RE.search(detail) or _VERSION_OUTPUT_RE.search(detail))


def _chosen_program(agent_id: str) -> Optional[Harness]:
    """The selected engine for the flagship, or ``None`` for a different agent.

    A terminal's pin wins over the saved choice, as it does when the daemon starts it.
    """
    from gaia.daemon.sidecars import fetch
    from gaia.daemon.sidecars.errors import SidecarError

    if agent_id != fetch.FLAGSHIP_AGENT_ID:
        return None
    try:
        pinned = fetch.pinned_flagship()
    except SidecarError:
        # The start failure itself names the unreadable pin; this only names a program.
        pinned = None
    return harness(pinned or fetch.saved_flagship())


#: The saved agent program is one this version can't run; retrying won't help.
HARNESS_UNAVAILABLE_MESSAGE = (
    "This version of GAIA can't run the selected agent. "
    "Set flagship_agent to gaiacpp in your GAIA config.json file, then send your message again."
)

#: A turn's cause (``done.failure``) when the agent declines a voice turn:
#: nothing broke, so the UI shows the reason as a notice, not an error.
VOICE_UNAVAILABLE = "voice_unavailable"

#: Voice mode on Fast and light: spoken replies are Full-featured's alone, so
#: updating doesn't help. The Agent UI matches this text to translate it.
VOICE_NEEDS_FULL_FEATURED_MESSAGE = (
    "Voice mode needs the Full-featured agent: Fast and light doesn't give "
    "spoken replies yet. Switch to Full-featured in Settings › Models › Agent, "
    "then try again."
)

#: Voice mode on a Full-featured agent older than ``reply_style``.
VOICE_NEEDS_NEWER_AGENT_MESSAGE = (
    "Voice mode needs a newer GAIA agent. Update GAIA to the latest version, "
    "then try again."
)

#: What to tell the user when the agent can't start for a reason of GAIA's own,
#: not the agent's, keyed by :attr:`SidecarError.kind`. These name GAIA's
#: service log, because the agent never ran and its own log says nothing.
_SERVICE_START_FAILED_MESSAGES: Mapping[str, str] = MappingProxyType(
    {
        KIND_CAPACITY: (
            "GAIA is already running as many agents as it can at once, so it "
            "couldn't start another one. Restart your PC to stop them, then send "
            "your message again."
        ),
        KIND_MODE_CONFLICT: (
            "GAIA's agent is already running from another copy of GAIA on this "
            "PC. Close that copy, or restart your PC, then send your message again."
        ),
        KIND_NOT_INSTALLED: (
            "This agent isn't installed with your copy of GAIA. Update GAIA to "
            "the latest version or reinstall it, then send your message again."
        ),
        KIND_SERVICE_UNREACHABLE: (
            "GAIA's background service isn't responding, so the agent couldn't "
            "start. Restart GAIA, then send your message again. If it still "
            "fails, restart your PC."
        ),
        KIND_SERVICE_OUTDATED: (
            "GAIA's background service is from a different version of GAIA than "
            "this app. Update GAIA to the latest version, then restart your PC."
        ),
    }
)


@dataclass(frozen=True)
class RelayProfile:
    """The agent-specific half of one ``/query`` relay."""

    agent_id: str
    #: How the agent is named in user-facing copy, mid-sentence ("the GAIA
    #: agent isn't ready yet"). Lower-case except for proper nouns.
    display_name: str
    #: Terminal error when the stream closes without a ``final``/``error``.
    #: Shown through :meth:`stream_ended_text`, which adds the log folder.
    stream_ended_message: str
    #: Contract floor, as ``(major, minor)``. A sidecar below this 404s or
    #: mis-speaks the relay's request shape, so it is refused BEFORE the first
    #: POST with :attr:`version_upgrade_message` rather than failing obscurely
    #: mid-stream. The daemon's own handshake only pins MAJOR.
    min_api_version: Tuple[int, int]
    #: Shown when :attr:`min_api_version` is not met — at pre-flight and again
    #: as the 404 backstop in the relay, so both read identically.
    version_upgrade_message: str
    #: ``tool_call`` name -> friendly label. The relay has no in-process tool
    #: registry for a sidecar's tools, so each agent owns its own map; anything
    #: unlisted is humanized from the tool name.
    tool_labels: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    #: Tools that change durable state without passing a confirmation gate.
    #: The relay emits a visible status line for these rather than burying
    #: them in the collapsed activity panel.
    mutating_tools: FrozenSet[str] = frozenset()
    #: What that status line calls the change ("✎ <change_noun>: <tool>"), so
    #: it names what was actually touched instead of a generic "change".
    change_noun: str = "change"
    #: Appended — never substituted — to a connection-shaped terminal error,
    #: because the sidecar emits ``str(exc)`` verbatim and its commonest
    #: failure otherwise reaches the user as a raw urllib3 repr.
    lemonade_hint: str = ""
    #: Whether a not-ready ``/init`` (503) STOPS the turn.
    #:
    #: False for the flagship, whose ``/init`` is only a read-only probe —
    #: and an imperfect one. Observed: against a Lemonade that requires
    #: auth, its probe reports unreachable while ``/query`` answers normally.
    #: Halting on that turns a working agent into a dead one, so the hint is
    #: shown and the turn proceeds; if the backend really is down, the query's
    #: own error says so with the remedy already appended.
    #:
    #: Narrow by design: only the UNREACHABLE cause is treated this way (see
    #: ``_chat_helpers._probe_is_only_unreachable``). A 503 that says the
    #: model is missing, or that Lemonade is below the required version, is
    #: the server answering accurately and still blocks — unless the missing
    #: model is not the one the turn uses (a cloud turn never loads the
    #: sidecar's local default; ``_probe_misses_only_another_model``).
    readiness_is_blocking: bool = True
    #: Contract version from which ``/sessions/{id}/bypass`` exists, so the
    #: chat's Full access mode can reach the agent. ``None`` means it never does.
    min_full_access_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/sessions/{id}/workspace`` exists, so the
    #: chat's Workspace mode can reach the agent. ``None`` means it never does.
    min_workspace_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes ``session_id``, so every
    #: turn of a chat reaches the same sidecar agent and what one turn surfaced
    #: (a thread id, an indexed document) is there on the next. ``None`` means
    #: never. Gated because the request model is ``extra="forbid"`` on both
    #: sidecars: an unexpected field is a 422, not a shrug.
    min_session_id_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which this agent waits on a ``needs_confirmation``
    #: and takes the answer over ``/query/{run_id}/tool_decision``. ``None``
    #: means it never does: the confirmation ends the run, and the relay shows
    #: it as an informational card with nothing to approve.
    min_confirm_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes the chat's attached
    #: ``documents``. ``None`` means the agent never reads them, and the relay
    #: leaves them out of the body.
    min_documents_api_version: Optional[Tuple[int, int]] = None
    #: Shown instead of running a turn on a chat with attached documents when
    #: the installed agent is below :attr:`min_documents_api_version` — it
    #: would answer as if the files were not there.
    documents_upgrade_message: str = ""
    #: Contract version from which ``GET /v1/<agent>/skills`` lists the skills
    #: the agent can load. ``None`` means the agent has no such route.
    min_skills_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes the chat's ``allowed_paths``,
    #: so the agent works in the same scope the Agent UI shows. ``None`` means
    #: it never does, and keeps its own default scope.
    min_scope_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes the chat workspace used for
    #: resolving relative file paths.
    min_working_directory_api_version: Optional[Tuple[int, int]] = None
    #: Shown in the Skills settings when the installed agent is below
    #: :attr:`min_skills_api_version`.
    skills_upgrade_message: str = ""
    #: Contract version from which ``/query`` takes ``memory`` (on / private /
    #: off). ``None`` means the relay never sends it.
    min_memory_api_version: Optional[Tuple[int, int]] = None
    #: Shown instead of running a private or memory-off turn when the installed
    #: agent can't take ``memory`` — it is below :attr:`min_memory_api_version`,
    #: or that floor is ``None`` — so it would save to memory.
    memory_upgrade_message: str = ""
    #: Contract version from which ``/query/{run_id}/followup`` hands a running
    #: turn a message sent mid-turn. ``None`` means it never does.
    min_followup_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/sessions/{id}/grants`` lists and revokes
    #: the session's "always allow" grants, so the chat may offer "always".
    #: ``None`` means it never does, and only allow once / deny are offered.
    min_grants_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes ``internet_off``. ``None``
    #: means the relay never sends it: the agent keeps its own network rules.
    min_internet_api_version: Optional[Tuple[int, int]] = None
    #: Shown instead of running an internet-off turn when the installed agent is
    #: below :attr:`min_internet_api_version` — it could go online.
    internet_upgrade_message: str = ""
    #: Contract version from which ``/query`` takes ``changes_turn_id`` and
    #: records the run's file changes for undo. ``None`` means never sent.
    min_changes_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query``'s ``final`` event carries
    #: ``context``, what fills the model's window. ``None`` means it never does.
    min_context_api_version: Optional[Tuple[int, int]] = None
    #: Shown in the Context panel when the installed agent is below
    #: :attr:`min_context_api_version`.
    context_upgrade_message: str = ""
    #: Contract version from which ``/query`` takes ``surface``, the front-end
    #: the turn comes from. ``None`` means the relay never sends it.
    min_surface_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes ``turns`` (earlier turns
    #: with their tool calls) and a ``final`` carries ``model_messages``.
    #: ``None`` means the relay sends text ``context`` only.
    min_turns_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes ``turns_complete``: the
    #: relay sends the whole chat so the agent can summarize older turns.
    min_complete_turns_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes ``reasoning`` and streams the
    #: model's reasoning as ``reasoning`` events. ``None`` means the relay never asks.
    min_reasoning_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``GET /sessions/{id}/tools`` lists the tools
    #: the session's agent has. ``None`` means the agent has no such route.
    min_tools_api_version: Optional[Tuple[int, int]] = None
    #: Contract version from which ``/query`` takes ``reply_style`` for voice
    #: turns. ``None`` means voice turns can't be relayed to this agent.
    min_reply_style_api_version: Optional[Tuple[int, int]] = None
    #: Shown in Agent info when the installed agent can't list its tools.
    tools_upgrade_message: str = ""
    #: Contract version from which ``DELETE /sessions/{id}`` ends a session and
    #: stops its MCP servers. ``None`` means deleting a chat leaves it to idle out.
    min_end_session_api_version: Optional[Tuple[int, int]] = None
    #: Shown when the agent itself fails to start (it crashed or never got
    #: healthy). Shown through :meth:`start_failed_text`, which adds the log folder.
    start_failed_message: str = ""
    #: :attr:`start_failed_message` when the agent program is not the Python
    #: one; ``{program}`` is its name.
    program_start_failed_message: str = ""

    def stream_ended_text(self) -> str:
        """:attr:`stream_ended_message`, plus the agent's log folder once it exists."""
        return self._with_log_folder(self.stream_ended_message)

    def start_failed_text(self, kind: str = "", detail: str = "") -> str:
        """What to tell the user when the agent can't start, for failure *kind*.

        *kind* is a :attr:`SidecarError.kind`. A crash, or a kind with no
        specific next step, gets :attr:`start_failed_message`, the last line
        the agent printed (from *detail*, the daemon's text), the agent's log
        folder and the saved problem report's name.
        """
        if kind == KIND_OUT_OF_DATE:
            return self.version_upgrade_message
        if kind == KIND_HARNESS_UNAVAILABLE:
            return HARNESS_UNAVAILABLE_MESSAGE
        message = _SERVICE_START_FAILED_MESSAGES.get(kind)
        if message is None:
            return self._start_failed_with_detail(detail)
        log_path = daemon_paths.log_path()
        if not log_path.is_file():
            return message
        return f"{message} The details are in this log: {log_path}"

    def _start_failed_with_detail(self, detail: str) -> str:
        message = self._start_failed_message()
        cause = start_failure_cause(detail)
        if cause:
            message = f'{message} The agent said: "{cause}".'
        if detail and not _agent_ran(detail):
            # Never launched, so its log folder holds nothing on this failure.
            text = message
        else:
            # A first run's folder may not exist yet, but the button needs its name.
            text = self._with_log_folder(message, always=bool(detail))
        record = RECORD_ID_RE.search(detail)
        return f"{text}\n\n{record_note(record.group())}" if record else text

    def _start_failed_message(self) -> str:
        """:attr:`start_failed_message`, naming the agent program the user chose."""
        program = _chosen_program(self.agent_id)
        if program is None or not self.program_start_failed_message:
            return self.start_failed_message
        return self.program_start_failed_message.format(program=program.label)

    def _with_log_folder(self, message: str, always: bool = False) -> str:
        # Resolved per call so it names the real folder under the current GAIA home.
        if not self.agent_id:
            return message
        log_dir = gaia_agents_dir() / self.agent_id / "logs"
        if not always and not log_dir.is_dir():
            return message
        return f"{message} The details are in this log folder: {log_dir}"


# --- gaia (the flagship) ----------------------------------------------------

#: Flagship tools that write something the user keeps — files, indexes, the
#: skill library, memory — or execute code. Read-only tools (search, fetch,
#: read, list) are not here. Every name is drift-guarded against the real
#: registry by tests/unit/chat/ui/test_sidecar_relay_profiles.py.
_GAIA_MUTATING_TOOLS = frozenset(
    {
        "run_shell_command",
        "wait_for_condition",
        "write_file",
        "edit_file",
        "remember",
        "forget",
        "forget_everything",
        "update_memory",
        "execute_python_file",
        "run_python",
        "download_file",
        "install_skill",
        "install_cli",
        "sign_in_cli",
        "remove_skill",
        "run_skill_tool",
        "capture_skill",
        "remember_skill_lesson",
        "add_watch_directory",
        "create_table",
        "drop_table",
        "insert_data",
        "index_codebase",
        "clear_code_index",
        "index_document",
        "index_directory",
        "generate_3d_model",
        "generate_image",
        "edit_image",
        "upscale_image",
        "generate_music",
        "text_to_speech",
        "dictate_document",
        "transcribe_media",
        "refine_transcript",
        "analyze_transcript",
        "export_transcript",
        "browser_login",
        "browser_click",
        "browser_type",
        "browser_upload",
        "generate_sound_effect",
        "write_clipboard",
        "share_engineering_context",
        "append_engineering_context",
        "approve_engineering_code",
        "open_engineering_app",
        "revoke_engineering_context",
        "start_gaia_fix",
        "notify_desktop",
        "bookmark",
    }
)

_GAIA_TOOL_LABELS: Dict[str, str] = {
    # Documents / RAG
    "index_document": "Indexing document",
    "index_directory": "Indexing folder",
    "query_documents": "Searching documents",
    "query_specific_file": "Reading document",
    "search_indexed_chunks": "Searching documents",
    "list_indexed_documents": "Listing indexed documents",
    "summarize_document": "Summarizing document",
    "dump_document": "Exporting document",
    "rag_status": "Checking the document index",
    "evaluate_retrieval": "Checking retrieval quality",
    "analyze_data_file": "Analyzing data file",
    # Files
    "read_file": "Reading file",
    "write_file": "Writing file",
    "edit_file": "Editing file",
    "execute_python_file": "Running script",
    "run_python": "Running Python",
    "run_shell_command": "Running a shell command",
    "wait_for_condition": "Waiting for a condition",
    "get_shell_state": "Checking the shell session",
    "reset_shell_session": "Resetting the shell session",
    "sleep": "Waiting",
    "app_help": "Checking the app guide",
    "get_file_info": "Inspecting file",
    "list_recent_files": "Listing recent files",
    "search_file": "Searching files",
    "search_file_content": "Searching file contents",
    "search_directory": "Searching folder",
    "find_files": "Finding files",
    "list_files": "Listing files",
    "file_info": "Inspecting file",
    "browse_directory": "Browsing folder",
    "tree": "Listing folder tree",
    "add_watch_directory": "Watching folder",
    # Web
    "search_web": "Searching the web",
    "search_documentation": "Searching documentation",
    "fetch_page": "Reading web page",
    "fetch_webpage": "Reading web page",
    "open_url": "Opening link",
    "download_file": "Downloading file",
    "bookmark": "Saving bookmark",
    # Live browser
    "browser_open": "Opening a page in the browser",
    "browser_snapshot": "Looking at the page",
    "browser_click": "Clicking on the page",
    "browser_type": "Typing on the page",
    "browser_upload": "Uploading files to the page",
    "browser_find": "Searching the page",
    "browser_back": "Going back a page",
    "browser_login": "Waiting for you to sign in",
    "browser_sessions": "Listing saved sign-ins",
    # Code
    "index_codebase": "Indexing codebase",
    "search_code_index": "Searching code index",
    "get_index_status": "Checking index status",
    "clear_code_index": "Clearing code index",
    # Data
    "create_table": "Creating table",
    "insert_data": "Adding rows",
    "query_data": "Querying data",
    "list_tables": "Listing tables",
    "drop_table": "Dropping table",
    # Skills
    "list_skills": "Listing skills",
    "search_skill_hub": "Searching skills",
    "install_skill": "Installing skill",
    "remove_skill": "Removing skill",
    "load_skill": "Loading skill",
    "unload_skill": "Unloading skill",
    "skill_status": "Checking skills",
    "capture_skill": "Saving skill",
    "run_skill_tool": "Running skill tool",
    "remember_skill_lesson": "Remembering a lesson",
    "check_cli_setup": "Checking a CLI's setup",
    "install_cli": "Installing a CLI",
    "sign_in_cli": "Signing in to a CLI",
    "search_tools": "Searching for a tool",
    "request_user_input": "Asking you a question",
    "update_plan": "Updating the plan",
    # Media / desktop
    "transcribe_media": "Transcribing recording",
    "refine_transcript": "Refining transcript",
    "analyze_transcript": "Analyzing transcript",
    "export_transcript": "Exporting transcript",
    "take_screenshot": "Taking screenshot",
    "generate_3d_model": "Creating a 3D model",
    "generate_image": "Generating image",
    "edit_image": "Editing image",
    "upscale_image": "Upscaling image",
    "generate_music": "Generating music",
    "generate_sound_effect": "Generating sound effect",
    "list_audio_generation_models": "Listing audio models",
    "analyze_image": "Looking at image",
    "answer_question_about_image": "Reading image",
    "list_sd_models": "Listing image models",
    "get_generation_history": "Listing generated images",
    "text_to_speech": "Speaking",
    "dictate_document": "Dictating",
    "set_voice_setting": "Changing voice settings",
    "list_windows": "Listing windows",
    "share_engineering_context": "Sharing an engineering snapshot",
    "append_engineering_context": "Sharing an update with the coding app",
    "approve_engineering_code": "Approving code changes in a worktree",
    "open_engineering_app": "Opening the coding app",
    "revoke_engineering_context": "Revoking access to the snapshot",
    "start_gaia_fix": "Starting a GAIA fix",
    "engineering_status": "Checking the engineering handoff",
    "gaia_fix_status": "Checking the GAIA fix",
    "notify_desktop": "Sending a notification",
    "read_clipboard": "Reading clipboard",
    "write_clipboard": "Writing clipboard",
    "get_system_info": "Checking this machine",
    # Mail (the read-only subset the flagship carries)
    "list_inbox": "Listing inbox",
    "search_email": "Searching mail",
    "read_email": "Reading message",
    "list_mail_folders": "Listing mail folders",
    "check_mailbox_access": "Checking mailbox access",
    "get_thread": "Reading conversation",
    "list_connected_mailboxes": "Checking connected mailboxes",
    "list_waiting_on_you": "Finding mail waiting on you",
    # Memory — the agent's own long-term store
    "remember": "Saving to memory",
    "forget": "Deleting from memory",
    "forget_everything": "Erasing all memory",
    "update_memory": "Updating memory",
    "recall": "Recalling from memory",
    "search_past_conversations": "Searching past conversations",
    # Cards drawn by the guides and calculators skills
    "guides/show_recipe": "Showing recipe",
    "guides/show_workout": "Showing workout",
    "guides/show_how_to": "Showing how-to",
    "guides/show_checklist": "Showing checklist",
    "guides/show_itinerary": "Showing itinerary",
    "calculators/show_tip_calculator": "Showing tip calculator",
    "calculators/show_loan_calculator": "Showing loan calculator",
    # Agent internals the user still sees scroll past
    "read_tool_output": "Re-reading a tool result",
    "set_loop_state": "Tracking progress",
}

GAIA_PROFILE = RelayProfile(
    agent_id="gaia",
    display_name="GAIA",
    # 2.12 introduced session_id, which the Agent UI needs: without it a
    # multi-turn session forgets the documents it indexed on the turn before.
    # Every published flagship binary is 2.13, so this refuses nothing that
    # exists — it guards a downgrade, not a supported install.
    min_api_version=(2, 12),
    stream_ended_message=(
        "GAIA stopped unexpectedly while answering. Anything it had already "
        "written is kept above. Send your message again."
    ),
    start_failed_message=(
        "GAIA couldn't start its agent. Send your message again. If this keeps "
        "happening, restart GAIA. If it still fails, update GAIA to the latest "
        "version or reinstall it."
    ),
    program_start_failed_message=(
        "GAIA couldn't start its {program} agent. Send your message again. If "
        "it still fails, update or reinstall GAIA."
    ),
    version_upgrade_message=(
        "GAIA's agent is out of date and can't answer here. Update GAIA to the "
        "latest version, then try again."
    ),
    tool_labels=MappingProxyType(_GAIA_TOOL_LABELS),
    mutating_tools=_GAIA_MUTATING_TOOLS,
    change_noun="local change",
    lemonade_hint=(
        "\n\nThis usually means the local LLM backend (Lemonade Server) is "
        "not running or unreachable from the GAIA agent."
    ),
    # 2.14 added /sessions/{id}/bypass.
    min_full_access_api_version=(2, 14),
    # 2.35 added /sessions/{id}/workspace.
    min_workspace_api_version=(2, 35),
    readiness_is_blocking=False,
    min_session_id_api_version=(2, 12),
    # 2.14 added /tool_decision. Older binaries refuse a gated tool outright.
    min_confirm_api_version=(2, 14),
    # 2.16 added /query's documents field.
    min_documents_api_version=(2, 16),
    documents_upgrade_message=(
        "This chat has attached documents, but the installed GAIA agent can't "
        "read them. Update GAIA to the latest version, or remove the documents "
        "from this chat, then try again."
    ),
    # 2.17 added GET /skills.
    min_skills_api_version=(2, 17),
    # 2.18 added /query's allowed_paths field.
    min_scope_api_version=(2, 18),
    # 2.24 adds the explicit workspace for relative file paths.
    min_working_directory_api_version=(2, 24),
    skills_upgrade_message=(
        "The installed GAIA agent is too old to list its skills here. Update "
        "GAIA to the latest version, then reopen this page. Its skills still "
        "work in chat."
    ),
    # 2.18 added /query's memory field.
    min_memory_api_version=(2, 18),
    memory_upgrade_message=(
        "Memory is off for this chat, but the installed GAIA agent can't be "
        "told so and would save to memory. Update GAIA to the latest version, "
        "then try again, or turn memory back on for this chat."
    ),
    # 2.15 added /query/{run_id}/followup.
    min_followup_api_version=(2, 15),
    # 2.19 added /query's changes_turn_id field.
    min_changes_api_version=(2, 19),
    # 2.23 added /query's internet_off field.
    min_internet_api_version=(2, 23),
    internet_upgrade_message=(
        "Internet is off for this chat, but the installed GAIA agent can't be "
        "told so and could go online. Update GAIA to the latest version, then "
        "try again, or turn the internet back on for this chat."
    ),
    # 2.20 added /query's surface field.
    min_surface_api_version=(2, 20),
    # 2.22 added /query's reasoning field.
    min_reasoning_api_version=(2, 22),
    # 2.36 added /query's reply_style field.
    min_reply_style_api_version=(2, 36),
    # 2.21 added /query's final.context.
    min_context_api_version=(2, 21),
    context_upgrade_message=(
        "The installed GAIA agent is too old to report what fills its context. "
        "Update GAIA to the latest version, then send a message."
    ),
    # 2.25 added /query's turns field and final.model_messages.
    min_turns_api_version=(2, 25),
    # 2.34 added /query's turns_complete.
    min_complete_turns_api_version=(2, 34),
    # 2.26 added /sessions/{id}/grants.
    min_grants_api_version=(2, 26),
    # 2.27 added GET /sessions/{id}/tools.
    min_tools_api_version=(2, 27),
    # 2.30 added DELETE /sessions/{id}.
    min_end_session_api_version=(2, 30),
    tools_upgrade_message=(
        "The installed GAIA agent is too old to list its tools here. Update GAIA "
        "to the latest version, then reopen Agent info. Its tools still work in "
        "chat."
    ),
)


_PROFILES: Dict[str, RelayProfile] = {
    GAIA_PROFILE.agent_id: GAIA_PROFILE,
}

#: Agent ids the Agent UI can relay to a daemon sidecar. The single source of
#: truth — ``_chat_helpers._SIDECAR_AGENT_TYPES`` derives from it, so a profile
#: added here is dispatchable without touching the chat path.
SIDECAR_AGENT_IDS = frozenset(_PROFILES)


#: Stand-in for building an error message about an id with no profile, so a
#: message-formatting path can never be the thing that raises.
_NO_PROFILE = RelayProfile(
    agent_id="",
    display_name="agent",
    min_api_version=(0, 0),
    stream_ended_message="",
    version_upgrade_message="",
)


def relay_profiles() -> Tuple[RelayProfile, ...]:
    """Every relayed agent's profile."""
    return tuple(_PROFILES.values())


def profile_for(agent_id: str) -> Optional[RelayProfile]:
    """The relay profile for *agent_id*, or ``None`` if it is not a sidecar.

    A legacy id that resolves to a sidecar agent (``chat`` -> ``gaia``) gets
    that agent's profile, so a stored session relays like a new one.
    """
    from gaia.agents.registry import AgentRegistry

    profile = _PROFILES.get(agent_id)
    if profile is None:
        canonical = AgentRegistry.legacy_alias(agent_id)
        profile = _PROFILES.get(canonical) if canonical else None
    return profile


def full_access_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when the sidecar can be told the chat's Full access mode.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_full_access_api_version
    return floor is not None and api_version_supported(
        replace(profile, min_api_version=floor), api_version
    )


def workspace_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when the sidecar can be told the chat's Workspace mode.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_workspace_api_version
    return floor is not None and _meets(api_version, floor)


def api_version_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* meets *profile*'s contract floor.

    A missing or unparseable version is NOT treated as good enough: the daemon
    reports it from the sidecar's own ``/version``, so its absence means the
    handshake did not complete and the relay has no evidence the routes exist.
    """
    return _meets(api_version, profile.min_api_version)


def confirmations_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when the sidecar can be handed the user's answer to a confirmation.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_confirm_api_version
    return floor is not None and _meets(api_version, floor)


def documents_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when the sidecar takes the chat's attached documents on ``/query``.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_documents_api_version
    return floor is not None and _meets(api_version, floor)


def context_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when the sidecar's ``final`` event reports what fills its context.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_context_api_version
    return floor is not None and _meets(api_version, floor)


def skills_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when the sidecar lists its skills on ``GET /v1/<agent>/skills``.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_skills_api_version
    return floor is not None and _meets(api_version, floor)


def scope_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when the sidecar takes the chat's file scope on ``/query``.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_scope_api_version
    return floor is not None and _meets(api_version, floor)


def working_directory_supported(
    profile: RelayProfile, api_version: Optional[str]
) -> bool:
    """True when the sidecar accepts the chat workspace on ``/query``."""
    floor = profile.min_working_directory_api_version
    return floor is not None and _meets(api_version, floor)


def memory_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``memory`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_memory_api_version
    return floor is not None and _meets(api_version, floor)


def followups_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes a mid-turn message for a running ``/query``.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_followup_api_version
    return floor is not None and _meets(api_version, floor)


def grants_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* lists and revokes "always allow" grants.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_grants_api_version
    return floor is not None and _meets(api_version, floor)


def internet_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``internet_off`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_internet_api_version
    return floor is not None and _meets(api_version, floor)


def changes_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``changes_turn_id`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_changes_api_version
    return floor is not None and _meets(api_version, floor)


def surface_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``surface`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_surface_api_version
    return floor is not None and _meets(api_version, floor)


def reply_style_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``reply_style`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_reply_style_api_version
    return floor is not None and _meets(api_version, floor)


def turns_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``turns`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_turns_api_version
    return floor is not None and _meets(api_version, floor)


def session_id_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``session_id`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_session_id_api_version
    return floor is not None and _meets(api_version, floor)


def complete_turns_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``turns_complete`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_complete_turns_api_version
    return floor is not None and _meets(api_version, floor)


def reasoning_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* takes ``/query``'s ``reasoning`` field.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_reasoning_api_version
    return floor is not None and _meets(api_version, floor)


def tools_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* lists a session's tools on ``/sessions/{id}/tools``.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_tools_api_version
    return floor is not None and _meets(api_version, floor)


def end_session_supported(profile: RelayProfile, api_version: Optional[str]) -> bool:
    """True when *api_version* ends a session on ``DELETE /sessions/{id}``.

    Same evidence rule as :func:`api_version_supported`: no version, no claim.
    """
    floor = profile.min_end_session_api_version
    return floor is not None and _meets(api_version, floor)


def _meets(api_version: Optional[str], floor: Tuple[int, int]) -> bool:
    if not api_version:
        return False
    parts = str(api_version).split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except (ValueError, IndexError):
        return False
    return (major, minor) >= floor


__all__ = [
    "RelayProfile",
    "_NO_PROFILE",
    "GAIA_PROFILE",
    "SIDECAR_AGENT_IDS",
    "profile_for",
    "full_access_supported",
    "workspace_supported",
    "api_version_supported",
    "confirmations_supported",
    "documents_supported",
    "skills_supported",
    "scope_supported",
    "working_directory_supported",
    "memory_supported",
    "followups_supported",
    "grants_supported",
    "internet_supported",
    "changes_supported",
    "session_id_supported",
    "tools_supported",
    "end_session_supported",
]
