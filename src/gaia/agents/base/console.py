# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from gaia.agents.base.call_risk import EXACT_TEXT_ARG, RISK_NOTE_ARG
from gaia.agents.base.person_approval import visible, visible_strict
from gaia.agents.base.tool_grants import (
    NAME_ARGS,
    PATH_ACCESS_PROMPT_TOOL,
    PATH_TOOLS,
    GrantScope,
    grant_scope,
    path_argument,
)
from gaia.agents.base.tools import get_tool_display_name
from gaia.agents.base.write_safety import (
    has_hidden_part,
    is_too_broad_folder,
    lands_where_code_runs,
)
from gaia.env import child_env
from gaia.llm.surface_hints import surface_wording
from gaia.utils.sizes import format_size
from gaia.utils.terminal_text import sanitize_terminal_text

logger = logging.getLogger(__name__)

# Import Rich library for pretty printing and syntax highlighting
try:
    from rich import print as rprint
    from rich.console import Console
    from rich.live import Live
    from rich.panel import Panel
    from rich.spinner import Spinner
    from rich.syntax import Syntax
    from rich.table import Table

    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False
    rprint = print
    Panel = None
    Console = None
    Live = None
    Spinner = None
    Syntax = None
    Table = None
    print(
        "Rich library not found. Install with 'uv pip install rich' for syntax highlighting."
    )

# Display configuration constants
MAX_DISPLAY_LINE_LENGTH = 120


# ANSI Color Codes for fallback when Rich is not available
ANSI_RESET = "\033[0m"
ANSI_BOLD = "\033[1m"
ANSI_DIM = "\033[90m"  # Dark Gray
ANSI_GREEN = "\033[92m"
ANSI_BLUE = "\033[94m"


# === Confirmation-gated tools ===
#
# Tools in ``Agent.confirmation_required_tools()`` must never execute without an
# explicit human decision. A console that cannot reach a human DENIES. The only
# ways to pre-approve them for a trusted unattended run (CI, a batch job, a host
# that already asked the user) are ``GAIA_AUTO_APPROVE_TOOLS=1`` in the real
# process environment or ``auto_approve_gated_tools=True`` on the console; every
# auto-approval is logged with the tool name.
AUTO_APPROVE_ENV_VAR = "GAIA_AUTO_APPROVE_TOOLS"

_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})

# Confirmation prompts show the literal arguments so the user approves what will
# actually happen. Individual long values are shortened head+tail — never the
# whole payload from the front, because for a shell command or a file path the
# decision-critical part is often at the end.
MAX_CONFIRMATION_VALUE_CHARS = 600

# The shell tools used to be listed here as never-offer-"always", because the
# tool name says nothing about what the next call will do and one approval
# would have handed over arbitrary execution for the rest of the session. That
# reasoning was right; the remedy was too blunt. Grants are now keyed on the
# INVOCATION (gaia.agents.base.tool_grants), so `gh issue list` can be allowed
# for the session without also allowing `rm -rf`, and a call that cannot be
# scoped that narrowly gets no "always" at all — which reproduces the old ban
# exactly where it was actually needed.


def auto_approve_env_enabled() -> bool:
    """True when the operator opted into unattended approval of gated tools.

    Reads the environment as it was at startup, before any ``.env`` was merged
    in (``gaia.pre_dotenv_env``): a project-local file must not be able to switch
    off every confirmation prompt. A library host that wants unattended approval
    passes ``auto_approve_gated_tools=True`` to its console instead. Neither
    widens the shell: see ``OutputHandler.auto_approve_gated_tools``.
    """
    import gaia  # deferred: gaia/__init__ imports this module

    reader = getattr(gaia, "pre_dotenv_env", None)
    if reader is None:  # partially-initialised package — assume no opt-in
        return False
    return (reader(AUTO_APPROVE_ENV_VAR) or "").strip().lower() in _TRUTHY_ENV_VALUES


def cli_approval_remedy(tool_name: str) -> str:
    """The ``gaia -p`` flag that lets *tool_name* run with nobody to ask."""
    if tool_name == PATH_ACCESS_PROMPT_TOOL:
        return (
            "Re-run with --full-access to grant paths outside the current folder "
            "for this run (it also turns the shell guardrails off)."
        )
    return (
        "Re-run with --dangerously-skip-permissions to let this run use "
        "gated tools without asking, or --full-access to also turn the shell "
        "guardrails off."
    )


def cli_refusal_message(tool_name: str) -> str:
    """How a ``gaia -p`` turn that stopped at an unapprovable tool ends."""
    return (
        f"I stopped before running '{tool_name}' because it needs your approval, "
        f"and gaia -p has nobody to ask. {cli_approval_remedy(tool_name)}"
    )


def cli_skipped_step_note(tool_name: str) -> str:
    """The line a ``gaia -p`` answer reached after a denied step ends with."""
    return (
        f"Note: I skipped '{tool_name}' because it needs your approval, and "
        f"gaia -p has nobody to ask. {cli_approval_remedy(tool_name)}"
    )


def unattended_denial_message(tool_name: str, surface: str = "") -> str:
    """Actionable denial text for a gated tool with no human to ask.

    *surface* ``"cli"`` is ``gaia -p``, whose remedy is a flag.
    """
    if surface == "cli":
        return (
            f"'{tool_name}' requires explicit user approval and cannot run "
            "unattended: gaia -p has nobody to ask. "
            f"{cli_approval_remedy(tool_name)}"
        )
    return (
        f"'{tool_name}' requires explicit user approval and cannot run "
        "unattended: this console has no interactive terminal to ask on. "
        "Re-run the request from an interactive terminal to approve it, or set "
        f"{AUTO_APPROVE_ENV_VAR}=1 to pre-approve confirmation-gated tools for "
        "a trusted automated run."
    )


class Denial(NamedTuple):
    """Why a gated call did not run, bound to the tool it was asked for."""

    tool: str
    reason: str
    #: Nobody answered in time: not a refusal, so the call may be offered again.
    timed_out: bool = False
    #: Nothing could put the call to a person: not a refusal either.
    unattended: bool = False


def user_denial_message(tool_name: str) -> str:
    """Denial text for a human who was asked and said no."""
    return f"Tool '{tool_name}' was denied by the user."


def timeout_denial_message(tool_name: str, waited: str) -> str:
    """Denial text for a prompt nobody answered.

    Never worded as a refusal: the user did not say no, they did not see it or
    were away. Telling them "you denied it" is false, and it teaches the model
    to stop offering something the user still wants.
    """
    return (
        f"Nobody answered the confirmation for '{tool_name}' within {waited}, "
        "so it did not run. The prompt timed out — the user did NOT refuse it. "
        "Tell the user the approval request expired and ask whether to try again. "
        "Don't ask again in this request for approval: nobody is there to "
        "answer."
    )


def unaskable_denial_message(tool_name: str) -> str:
    """Denial text for when the terminal broke mid-question.

    Approving something the user never saw — or never answered — is not an
    option, so a broken prompt denies.
    """
    return (
        f"'{tool_name}' requires explicit user approval, and this terminal could "
        "not present the request or read an answer. Nothing was executed. Retry "
        "from a working interactive terminal, or set "
        f"{AUTO_APPROVE_ENV_VAR}=1 for a trusted automated run."
    )


def edit_target(tool_args: Any) -> str:
    """Where a file-writing call lands — the same rule the file tools apply
    (``gaia.agents.tools.workspace_paths._resolve_target``): a relative
    ``file_path`` sits under ``project_dir`` when one is given, else under the
    process cwd. It does not know a session workspace, so a host that sets one
    passes args already resolved by the tool's ``target_of``. "" when the call
    names no file."""
    target = path_argument(tool_args)
    if not target:
        return ""
    target = os.path.expanduser(target)
    project_dir = tool_args.get("project_dir") if isinstance(tool_args, dict) else None
    if project_dir and not os.path.isabs(target):
        target = os.path.join(os.path.realpath(str(project_dir)), target)
    return target


def edit_is_inside(target: str, roots: Tuple[str, ...]) -> bool:
    """True when *target* resolves inside one of *roots*, and is not a place a
    write there would run code nobody approved.

    Never auto-accepted, even inside a workspace: anything under ``.git`` (a
    hook or config runs on the next git command), any hidden file or folder
    (``.bashrc``, ``.envrc``, ``.github/workflows`` run code on their own), a
    file in a folder on ``PATH``, and on Windows a file cmd.exe would run in
    place of a real program (``git.bat`` in the folder a command runs from).
    A home folder or drive root is never a workspace: started there, every
    file the user owns would be "inside".
    """
    roots = tuple(r for r in roots if not is_too_broad_folder(r))
    if not roots:
        return False
    try:
        resolved = os.path.realpath(target)
    except (OSError, ValueError):
        return False
    if lands_where_code_runs(resolved):
        return False
    for root in roots:
        real_root = os.path.realpath(root)
        try:
            if os.path.commonpath(
                [os.path.normcase(real_root), os.path.normcase(resolved)]
            ) != os.path.normcase(real_root):
                continue
        except ValueError:
            continue  # different drives on Windows
        inside = os.path.relpath(resolved, real_root).replace("\\", "/").split("/")
        return not has_hidden_part(inside)
    return False


def terminal_is_interactive() -> bool:
    """True when a human can both see a prompt and answer it.

    Both ends must be a TTY: with stdout redirected (``gaia … > log.txt``) the
    question lands in the file and the user is left staring at a blank screen
    while the agent blocks on a read. Same requirement as the Lemonade installer
    prompt in ``gaia.llm.lemonade_client``.
    """
    for stream in (sys.stdin, sys.stdout):
        try:
            if stream is None or not stream.isatty():
                return False
        except (AttributeError, ValueError):
            # ValueError: stream closed (pytest capture, detached subprocess).
            return False
    return True


def someone_can_answer(console: Any) -> bool:
    """Whether a person can answer a prompt on *console* right now.

    Never on a background run or an unattended sidecar query; always on a
    console that waits for an explicit decision; on a terminal console, only
    when the terminal is interactive. Every other console denies.
    """
    if getattr(console, "background_mode", False) is True:
        return False
    if getattr(console, "nobody_answers", False) is True:
        return False
    if getattr(console, "blocking_confirmation", False):
        return True
    return isinstance(console, TerminalConfirmationMixin) and terminal_is_interactive()


def _shorten(value: str) -> str:
    """Head+tail shortening, so the end of a command/path stays visible."""
    if len(value) <= MAX_CONFIRMATION_VALUE_CHARS:
        return value
    keep = MAX_CONFIRMATION_VALUE_CHARS // 2
    return f"{value[:keep]} …[{len(value)} chars]… {value[-keep:]}"


def format_confirmation_args(tool_args: Any) -> str:
    """Render tool arguments for a confirmation prompt.

    Every argument name is always shown — a hidden key is a hidden side effect.
    Only oversized individual values are shortened.

    Accepts whatever the model actually emitted, not just a dict: a malformed
    ``tool_args`` (a list, a bare string) must still be shown to the user rather
    than raising, because the alternative is a crash on the one code path whose
    job is to protect them.
    """
    if not tool_args:
        return "(no arguments)"
    if not isinstance(tool_args, dict):
        return visible(_shorten(str(tool_args)))
    if isinstance(tool_args.get(EXACT_TEXT_ARG), str):
        return tool_args[EXACT_TEXT_ARG]
    # A one-time call is approved on its exact text, so that is never cut.
    verbatim = {"command"} if tool_args.get(RISK_NOTE_ARG) else set()
    shortened = {
        visible_strict(str(key)): _shown_value(
            key,
            (
                _shorten(value)
                if isinstance(value, str) and key not in verbatim
                else value
            ),
        )
        for key, value in tool_args.items()
    }
    # ensure_ascii=False: the shortening marker (…) and any non-ASCII content in
    # the arguments must stay readable in the prompt, not appear as \uXXXX.
    # visible(): a hidden or reordering character anywhere reads as its code.
    return visible(
        json.dumps(shortened, indent=2, default=str, sort_keys=True, ensure_ascii=False)
    )


def _shown_value(key: Any, value: Any) -> Any:
    """A name or command argument with every joiner, mark and selector coded."""
    if not isinstance(value, str):
        return value
    if key in NAME_ARGS or key == "command":
        return "\n".join(visible_strict(line) for line in value.split("\n"))
    return value


class OutputHandler(ABC):
    """
    Abstract base class for handling agent output.

    Defines the minimal interface that agents use to report their progress.
    Each implementation handles the output differently:
    - AgentConsole: Rich console output for CLI
    - SilentConsole: Suppressed output for testing
    - SSEOutputHandler: Server-Sent Events for API streaming

    This interface focuses on WHAT agents need to report, not HOW
    each handler chooses to display it.
    """

    blocking_confirmation: bool = False
    """Whether ``confirm_tool_execution`` waits for an explicit user decision."""

    supports_stdin_prompts: bool = False
    """Whether the person driving this handler is on the *process's* stdin.

    A server-side handler shares the process stdin with the operator but not
    with the requester, so a blocking ``input()`` there hangs the request
    forever while stealing the operator's keystrokes.
    """

    auto_approve_gated_tools: bool = False
    """Explicit opt-in: approve confirmation-gated tools with no human present.

    Never default-on. A host sets this (or the operator sets
    ``GAIA_AUTO_APPROVE_TOOLS=1``) when it has already obtained consent or is a
    trusted unattended harness. Every approval taken this way is logged.

    It answers prompts; it does not widen the shell. A command outside
    ``run_shell_command``'s no-prompt list is still refused under it, exactly
    as under the environment variable. Only :attr:`full_access` runs those.
    """

    full_access: bool = False
    """A person turned on full access for this session, and can see that it is on.

    Strictly narrower in origin than ``auto_approve_gated_tools`` and wider in
    effect. Only an explicit opt-in a person names sets it — the TUI's
    ``/full-access`` via ``PermissionState`` (or the retired
    ``--bypass-permissions`` spelling), or ``gaia -p --full-access`` — never
    pre-approval: an unattended harness that merely pre-approves prompts must
    not also get an unguarded shell. In
    exchange it lifts the shell guardrails too: the operator block, the
    command policy, the path checks and the rate limit. ``run_shell_command``
    runs any program without asking, and the Python tools run their code
    unchecked. See
    ``gaia.agents.tools.shell_tools.ShellToolsMixin.full_access_active``.

    Mutable for the life of the session: the host can toggle it mid-run over the
    control channel, and the next gated call sees the new value.
    """

    accept_edits: bool = False
    """The user chose "accept edits": file edits inside :attr:`edit_roots` run
    without asking. Shell commands and code still ask, and everything outside
    the roots still asks. Set by ``PermissionState`` from the TUI's Shift+Tab
    mode toggle; mutable mid-session like :attr:`full_access`.
    """

    edit_roots: Tuple[str, ...] = ()
    """The session's workspace: the folders "accept edits" and
    :attr:`workspace_access` cover."""

    workspace_access: bool = False
    """The user chose workspace access: file edits inside :attr:`edit_roots` run
    without asking, as under "accept edits", and so do shell commands that start
    there, inside the OS sandbox (``gaia.agents.base.workspace_sandbox``), which
    lets them write the roots and nothing else. Everything else asks as in Ask.
    Set by ``gaia.ui.permissions`` for an Agent UI chat, with the chat's folders
    as the roots; mutable mid-session like :attr:`full_access`.
    """

    grants_paths: bool = False
    """The user turned on Full access: grant an out-of-scope path without asking.

    Set by ``PermissionState`` with Full access, independent of whether the
    shell guardrails are lifted. Honoured only with :attr:`answers_confirmations`,
    so an unattended run that pre-approves tools still never widens the scope.
    Paths no answer may grant (home, drive roots, secrets) stay refused.
    """

    answers_confirmations: bool = False
    """A person can answer a confirmation on this run even while tools are pre-approved.

    Set by a transport whose caller declared someone is watching (the relayed
    Agent UI). Without :attr:`full_access`, pre-approval never widens the file
    scope; this lets an out-of-scope path be asked about instead of refused.
    """

    asks_past_preapproval: bool = False
    """``confirm_tool_execution`` asks about a call marked ``NEEDS_PERSON_ARG``
    even while tools are pre-approved, and denies it when nobody can answer.

    A tool marks a call only on a console that declares this, so a console
    that would pre-approve the marked call never sees one.
    """

    approval_surface: str = ""
    """Whose remedy an unattended denial names; ``"cli"`` is ``gaia -p``."""

    _last_denial: Optional[Denial] = None
    _answered_prompt: Optional[str] = None
    """The most recent denial (#2210).

    Bound to the tool so a handler that denies without recording a reason can
    never inherit the previous tool's explanation.
    """

    _succeeded_since_denial: bool = False
    """A tool call ran and succeeded after :attr:`_last_denial` was recorded."""

    _denied_tools: Optional[List[str]] = None
    """Tool names denied during this run, in the order first denied."""

    # === Core Progress/State Methods (Required) ===

    @abstractmethod
    def print_processing_start(self, query: str, max_steps: int, model_id: str = None):
        """Print processing start message."""
        ...

    @abstractmethod
    def print_step_header(self, step_num: int, step_limit: int):
        """Print step header."""
        ...

    @abstractmethod
    def print_state_info(self, state_message: str):
        """Print current execution state."""
        ...

    @abstractmethod
    def print_thought(self, thought: str):
        """Print agent's reasoning/thought."""
        ...

    @abstractmethod
    def print_goal(self, goal: str):
        """Print agent's current goal."""
        ...

    @abstractmethod
    def print_plan(self, plan: List[Any], current_step: int = None):
        """Print agent's plan with optional current step highlight."""
        ...

    # === Tool Execution Methods (Required) ===

    @abstractmethod
    def print_tool_usage(self, tool_name: str):
        """Print tool being called."""
        ...

    @abstractmethod
    def print_tool_complete(self):
        """Print tool completion."""
        ...

    @abstractmethod
    def pretty_print_json(self, data: Dict[str, Any], title: str = None):
        """Print JSON data (tool args/results)."""
        ...

    # === Status Messages (Required) ===

    @abstractmethod
    def print_error(self, error_message: str, recoverable: bool = False):
        """Print error message.

        Args:
            error_message: The error to display.
            recoverable: True when the agent loop is retrying past this error
                (e.g. a per-tool argument-validation failure that enters
                ``STATE_ERROR_RECOVERY``), False for a genuinely fatal
                top-level failure that ends the run. Handlers that translate
                this into a downstream wire event (SSE, etc.) use the flag to
                decide terminal vs. non-terminal — see #2515.
        """
        ...

    @abstractmethod
    def print_warning(self, warning_message: str, key=None, params=None):
        """Print warning message.

        ``key``/``params`` name a frontend message for translation (see
        ``#7116``); consoles without a translated surface show the English
        ``warning_message`` as before.
        """
        ...

    @abstractmethod
    def print_info(self, message: str):
        """Print informational message."""
        ...

    # === Progress Indicators (Required) ===

    @abstractmethod
    def start_progress(self, message: str):
        """Start progress indicator."""
        ...

    @abstractmethod
    def stop_progress(self):
        """Stop progress indicator."""
        ...

    def report_progress(self, message: str) -> None:
        """A live line for long work that has nothing else to show yet. Optional."""

    def report_phase(self, phase: str, message: str, **counts: int) -> None:
        """Name what the model is doing right now (loading, reading, reasoning).

        ``phase`` is a stable id a client can phrase for itself; ``message`` is
        the same thing in words for clients that only show text. Optional.
        """

    def report_draft(self, tool: str, text: str, target: str = "") -> None:
        """The text a tool call is being written with, so far. Optional.

        ``target`` is the file the text is for, when the tool names one.
        """

    def report_speed(self, tokens: int, ms: int) -> None:
        """How fast the model is writing: *tokens* after its first, *ms* since it. Optional."""

    def report_context(self, usage: Dict[str, Any]) -> None:
        """What a model call held, in the ``context_usage`` shape, after each call. Optional."""

    def restart_answer(self, message: str) -> None:
        """The reply streamed so far was cut off and the step starts over.

        A front-end that drew the partial reply drops it and shows *message*
        in its place, so the new reply never silently replaces it. Optional.
        """

    def supersede_answer(self, message: str) -> None:
        """The reply streamed so far was a draft; an answer check replaces it.

        A front-end that drew the draft drops it when the next reply or tool
        call starts, so a turn never shows two answers. Optional.
        """

    def pause_progress(self):
        """Pause progress indicator, remembering state for later resume. Optional — default no-op."""
        ...

    def resume_progress(self):
        """Resume progress indicator with the last message. Optional — default no-op."""
        ...

    # === Completion Methods (Required) ===

    @abstractmethod
    def print_final_answer(
        self,
        answer: str,
        total_tokens: Optional[int] = None,
        ttft_seconds: Optional[float] = None,
        tok_per_s: Optional[float] = None,
        input_tokens: Optional[int] = None,
        cached_tokens: Optional[int] = None,
    ):
        """Print final answer/result.

        total_tokens: real output-token count generated across the run, if
        known (#2899). None means no real count is available — never
        substitute an estimate; the caller omits the stat instead.
        ttft_seconds: real time-to-first-token for the LLM call that produced
        this answer, if known (#2899 follow-up). None means no real value is
        available — never substitute an estimate.
        tok_per_s: the backend's own generation rate for this turn, if it
        reported one. None means unmeasured — never derive it from the turn's
        wall clock, which includes tool time and agent overhead.
        """
        ...

    def mark_turn_failed(self, failure: Optional[str] = None) -> None:
        """The next :meth:`print_final_answer` ends a turn a model failure cut
        short, so a console can report the turn as failed. Optional — no-op.

        *failure* names a cause a front-end can offer a fix for
        (``"model_server_down"``), or is None."""

    def print_turn_metrics(  # pylint: disable=unused-argument
        self, record: Dict[str, Any]
    ):
        """Receive the sealed per-turn performance record. Optional — no-op.

        Called just before :meth:`print_final_answer` so a console can put the
        record on that same event. A separate hook rather than another
        ``print_final_answer`` parameter, which every override would have to
        take.
        """
        ...

    def print_skill_use(  # pylint: disable=unused-argument
        self, name: str, loaded: List[str], how: str
    ):
        """A turn is running on skill *name*. Optional — no-op.

        *loaded* is every skill now loaded in this chat, in load order. *how*
        is ``"model"`` when the model called ``load_skill``, ``"auto"`` when
        GAIA loaded it because the model called one of its ``loads_with``
        tools, ``"user"`` when the user typed ``/<name>``, and ``"loaded"``
        when it was already loaded.
        """
        ...

    @abstractmethod
    def print_repeated_tool_warning(self):
        """Print warning about repeated tool calls (loop detection)."""
        ...

    @abstractmethod
    def print_completion(self, steps_taken: int, steps_limit: int):
        """Print completion summary."""
        ...

    @abstractmethod
    def print_step_paused(self, description: str):
        """Print step paused message."""
        ...

    @abstractmethod
    def print_command_executing(self, command: str):
        """Print command executing message."""
        ...

    # === Optional Methods (with default no-op implementations) ===

    def print_prompt(
        self, prompt: str, title: str = "Prompt"
    ):  # pylint: disable=unused-argument
        """Print prompt (for debugging). Optional - default no-op."""
        ...

    def print_response(
        self, response: str, title: str = "Response"
    ):  # pylint: disable=unused-argument
        """Print response (for debugging). Optional - default no-op."""
        ...

    def print_streaming_text(
        self, text_chunk: str, end_of_stream: bool = False
    ):  # pylint: disable=unused-argument
        """Print streaming text. Optional - default no-op."""
        ...

    def display_stats(self, stats: Dict[str, Any]):  # pylint: disable=unused-argument
        """Display performance statistics. Optional - default no-op."""
        ...

    def print_diff(  # pylint: disable=unused-argument
        self, diff: str, filename: str
    ) -> None:
        """Show a unified diff for a file the agent changed. Optional no-op.

        Declared here so no handler can be missing it: the write tools call it
        AFTER the bytes are on disk, and an AttributeError there reported a
        completed edit as a failure (#3676). The diff also rides in the tool
        result, so a handler that renders nothing loses no information.
        """
        ...

    def print_header(self, text: str):  # pylint: disable=unused-argument
        """Print header. Optional - default no-op."""
        ...

    def confirm_tool_execution(
        self,
        tool_name: str,
        tool_args: Dict[str, Any],  # pylint: disable=unused-argument
    ) -> bool:
        """Request user confirmation before executing a tool. True proceeds.

        Denies by default (#2210). A handler that cannot reach a human must not
        answer on their behalf, and denying is recoverable — the agent loop turns
        it into a ``{"status": "denied"}`` tool result the model can act on —
        whereas raising would abort runs mid-flight for every unattended host
        that inherits this default. Override to actually ask (see
        ``AgentConsole`` for the CLI prompt and ``SSEOutputHandler`` for the
        Agent UI permission modal).
        """
        if self.auto_approve_confirmations_enabled():
            self.log_auto_approval(tool_name)
            return True
        return self.deny_tool_execution(
            tool_name,
            unattended_denial_message(tool_name, self.approval_surface),
            unattended=True,
        )

    def auto_approve_confirmations_enabled(self) -> bool:
        """True when this handler may approve gated tools without asking."""
        return bool(self.auto_approve_gated_tools) or auto_approve_env_enabled()

    def edit_is_auto_accepted(self, tool_name: str, tool_args: Any) -> bool:
        """True when "accept edits" or workspace access covers this call: a file
        edit in the workspace.

        Never one carrying a risk note, such as a file a skill's command grant
        would then run (``Agent._note_grant_runs_edit``).
        """
        if not (self.accept_edits or self.workspace_access):
            return False
        if tool_name not in PATH_TOOLS:
            return False
        if isinstance(tool_args, dict) and tool_args.get(RISK_NOTE_ARG):
            return False
        target = edit_target(tool_args)
        return bool(target) and edit_is_inside(target, self.edit_roots)

    # -- "always allow" grants ---------------------------------------------
    #
    # Scoped to the INVOCATION, for the life of this console — never to the bare
    # tool name. See :mod:`gaia.agents.base.tool_grants`: a prompt shows one
    # call, so the grant it offers may not exceed that call. A tool with no
    # scope rule gets no "always" at all, and the user answers each time.
    # ``reset_tool_approvals`` ends every grant early.

    def session_grants(self) -> Set[str]:
        """Grant keys the user has answered "always" to on this console."""
        return self._lazy_tool_set("_session_grants")

    def session_grant_scopes(self) -> Dict[str, GrantScope]:
        """Each "always" answer on this console, by :attr:`GrantScope.key`.

        :meth:`session_grants` holds only the family keys a call is checked
        against; this keeps what each answer granted, so it can be listed by
        its label and revoked as a whole.
        """
        return self._lazy_attribute("_session_grant_scopes", dict)

    def call_is_granted(self, tool_name: str, tool_args: Any) -> bool:
        """True when an earlier "always" already covers THIS exact call."""
        scope = grant_scope(tool_name, tool_args)
        grants = self.session_grants()
        return scope is not None and all(key in grants for key in scope.keys)

    def grant_call_for_session(self, tool_name: str, tool_args: Any) -> Optional[str]:
        """Record an "always allow" for this call; return what was granted.

        ``None`` means the call has no scope narrow enough to describe, so
        nothing was granted — a caller must not read that as approval of
        anything beyond the single call in front of it.
        """
        scope = grant_scope(tool_name, tool_args)
        if scope is None:
            logger.warning(
                "Refused a session grant for '%s': this call has no scope "
                "narrow enough to describe, so it must be answered each time.",
                tool_name,
            )
            return None
        self.session_grants().update(scope.keys)
        self.session_grant_scopes()[scope.key] = scope
        self._last_denial = None
        logger.info("User granted '%s' for the remainder of this session", scope.label)
        return scope.label

    def reset_tool_approvals(self) -> None:
        """Forget every "always allow" answer.

        Call when the conversation the approvals were given in ends (new session,
        new user) so consent does not outlive its context.
        """
        self.session_grants().clear()
        self.session_grant_scopes().clear()

    def _lazy_tool_set(self, attribute: str) -> Set[str]:
        """Per-instance string set, created on first use.

        Never a shared class-level set, which would leak one user's approval
        into every other console in the process — so a subclass that skips
        ``super().__init__()`` still behaves.
        """
        return self._lazy_attribute(attribute, set)

    def _lazy_attribute(self, attribute: str, factory: Callable[[], Any]) -> Any:
        value = getattr(self, attribute, None)
        if value is None:
            value = factory()
            setattr(self, attribute, value)
        return value

    def note_prompt_answered(self, tool_name: str) -> None:
        """Record that a person saw this tool's prompt and answered it."""
        self._answered_prompt = tool_name

    def take_prompt_answered(self, tool_name: str) -> bool:
        """True once if a person answered a prompt for *tool_name*.

        False for anything approved or denied without a prompt: a grant,
        "accept edits", auto-approval, a timeout, or a console that never asks.
        """
        answered, self._answered_prompt = self._answered_prompt, None
        return answered == tool_name

    def log_auto_approval(self, tool_name: str) -> None:
        """Record that a gated tool ran without a human decision."""
        self._last_denial = None
        logger.warning(
            "Auto-approved confirmation-gated tool '%s' — unattended approval is "
            "enabled for this run (%s or an explicit host opt-in).",
            tool_name,
            AUTO_APPROVE_ENV_VAR,
        )

    def deny_tool_execution(
        self,
        tool_name: str,
        reason: str,
        timed_out: bool = False,
        unattended: bool = False,
    ) -> bool:
        """Record and log a denial, then return False for the caller to return."""
        self._last_denial = Denial(tool_name, reason, timed_out, unattended)
        self._succeeded_since_denial = False
        denied = self._lazy_attribute("_denied_tools", list)
        if tool_name not in denied:
            denied.append(tool_name)
        # gaia -p ends the turn on this refusal and prints it; stderr says it once.
        level = (
            logging.INFO
            if unattended and self.approval_surface == "cli"
            else logging.WARNING
        )
        logger.log(level, "Denied confirmation-gated tool '%s': %s", tool_name, reason)
        return False

    def confirmation_denied_reason(self, tool_name: str) -> str:
        """Actionable explanation for the most recent denial.

        ``Agent._execute_tool`` puts this in the ``{"status": "denied"}`` result
        so the model (and the user reading the transcript) sees *why* — a human
        said no, versus nothing could ask one. Falls back to the generic wording
        unless the recorded denial is for this exact tool.
        """
        recorded = self._last_denial
        if recorded and recorded.tool == tool_name:
            return recorded.reason
        return user_denial_message(tool_name)

    def confirmation_timed_out(self, tool_name: str) -> bool:
        """True when this tool's most recent denial was a prompt nobody answered."""
        recorded = self._last_denial
        return bool(recorded and recorded.tool == tool_name and recorded.timed_out)

    def confirmation_unattended(self, tool_name: str) -> bool:
        """True when this tool's most recent denial had no person to ask."""
        recorded = self._last_denial
        return bool(recorded and recorded.tool == tool_name and recorded.unattended)

    def unattended_denial(self) -> Optional[Denial]:
        """The most recent denial when nothing could ask a person, else None."""
        recorded = self._last_denial
        return recorded if recorded and recorded.unattended else None

    def note_tool_succeeded(self) -> None:
        """Record that a tool call ran and succeeded (after any denial so far)."""
        if self._last_denial is not None:
            self._succeeded_since_denial = True

    def recovered_from_denial(self) -> bool:
        """True when a tool call succeeded after the most recent denial."""
        return self._last_denial is not None and self._succeeded_since_denial

    def denied_tools(self) -> List[str]:
        """Tool names denied during this run, in the order first denied."""
        return list(getattr(self, "_denied_tools", None) or ())

    def print_policy_alert(
        self,
        tool_name: str,  # pylint: disable=unused-argument
        decision: str,  # pylint: disable=unused-argument
        reason: str,  # pylint: disable=unused-argument
        rule_ids: List[str],  # pylint: disable=unused-argument
        policy_version: str,  # pylint: disable=unused-argument
        receipt_id: Optional[str] = None,  # pylint: disable=unused-argument
    ) -> None:
        """Report a policy decision that blocked tool execution. Optional no-op."""
        ...

    def print_separator(self, length: int = 50):  # pylint: disable=unused-argument
        """Print separator. Optional - default no-op."""
        ...

    def print_tool_info(
        self, name: str, params_str: str, description: str
    ):  # pylint: disable=unused-argument
        """Print tool info. Optional - default no-op."""
        ...

    def print_agent_created(
        self, agent_id: str  # pylint: disable=unused-argument
    ) -> None:
        """Signal that a new agent was created and hot-loaded. Optional — default no-op."""
        ...


class ProgressIndicator:
    """A simple progress indicator that shows a spinner or dots animation with elapsed time."""

    def __init__(self, message="Processing", show_timer=False):
        """Initialize the progress indicator.

        Args:
            message: The message to display before the animation
            show_timer: If True, show elapsed time
        """
        self.message = message
        self.is_running = False
        self.thread = None
        self.spinner_chars = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        self.dot_chars = [".", "..", "..."]
        self.spinner_idx = 0
        self.dot_idx = 0
        self.rich_spinner = None
        self.show_timer = show_timer
        self.start_time = None
        self._update_timer_thread = None  # Timer update thread
        if RICH_AVAILABLE:
            self.rich_spinner = Spinner("dots", text=message)
            self.live = None

    def _animate(self):
        """Animation loop that runs in a separate thread."""
        while self.is_running:
            if RICH_AVAILABLE:
                # Rich handles the animation internally
                time.sleep(0.1)
            else:
                # Simple terminal-based animation
                self.dot_idx = (self.dot_idx + 1) % len(self.dot_chars)
                self.spinner_idx = (self.spinner_idx + 1) % len(self.spinner_chars)

                # Determine if we should use Unicode spinner or simple dots
                try:
                    # Try to print a Unicode character to see if the terminal supports it
                    print(self.spinner_chars[0], end="", flush=True)
                    print(
                        "\b", end="", flush=True
                    )  # Backspace to remove the test character

                    # If we got here, Unicode is supported
                    print(
                        f"\r{self.message} {self.spinner_chars[self.spinner_idx]}",
                        end="",
                        flush=True,
                    )
                except (UnicodeError, OSError):
                    # Fallback to simple dots
                    print(
                        f"\r{self.message}{self.dot_chars[self.dot_idx]}",
                        end="",
                        flush=True,
                    )

                time.sleep(0.1)

    def start(self, message=None, show_timer=None):
        """Start the progress indicator.

        Args:
            message: Optional new message to display
            show_timer: Optional override for showing timer
        """
        if message:
            self.message = message
        if show_timer is not None:
            self.show_timer = show_timer

        if self.is_running:
            return

        self.is_running = True
        self.start_time = time.time()

        if RICH_AVAILABLE:
            if self.rich_spinner:
                self.rich_spinner.text = self.message
                # Use transient=True to auto-clear when done
                self.live = Live(
                    self.rich_spinner, refresh_per_second=10, transient=True
                )
                self.live.start()

                # Update with timer if enabled
                if self.show_timer:
                    self._update_timer_thread = threading.Thread(
                        target=self._update_timer
                    )
                    self._update_timer_thread.daemon = True
                    self._update_timer_thread.start()
        else:
            self.thread = threading.Thread(target=self._animate)
            self.thread.daemon = True
            self.thread.start()

    def _update_timer(self):
        """Update spinner text with elapsed time."""
        while self.is_running and self.live:
            elapsed = time.time() - self.start_time
            timer_text = f"{self.message} ({int(elapsed)}s)"
            try:
                self.rich_spinner.text = timer_text
                self.live.update(self.rich_spinner)
                time.sleep(1.0)  # Update every 1 second
            except Exception as e:
                logger.debug("Progress timer stopped: %s", e)
                break

    def stop(self):
        """Stop the progress indicator."""
        if not self.is_running:
            return

        self.is_running = False

        # Stop timer thread if running
        if RICH_AVAILABLE and hasattr(self, "_update_timer_thread"):
            try:
                self._update_timer_thread.join(timeout=0.5)
            except Exception as e:
                logger.debug("Progress timer thread join failed: %s", e)

        if RICH_AVAILABLE and self.live:
            self.live.stop()
        elif self.thread:
            self.thread.join(timeout=0.2)
            # Clear the animation line
            print("\r" + " " * (len(self.message) + 5) + "\r", end="", flush=True)


class TerminalConfirmationMixin:
    """Asks the user, on the terminal, before a confirmation-gated tool runs.

    Mixed into every console that a person might be sitting in front of —
    ``AgentConsole`` and ``SilentConsole`` alike. Silent mode suppresses
    *narration*, never *consent*: `gaia chat` builds a ``SilentConsole`` for a
    real user at a real terminal, so a question it cannot ask is a tool the user
    can never approve (#2210).

    The prompt writes with plain ``print``/``input`` so it works with or without
    Rich and regardless of how quiet the host console is; ``AgentConsole``
    overrides ``_render_confirmation_request`` to draw it as a Rich panel.

    Mix in alongside ``OutputHandler``, whose ``deny_tool_execution`` /
    ``auto_approve_confirmations_enabled`` / progress hooks this relies on.
    """

    supports_stdin_prompts: bool = True

    CONFIRMATION_PROMPT = "Allow this? [y]es / [N]o / [a]lways for this tool: "
    CONFIRMATION_PROMPT_NO_ALWAYS = "Allow this? [y]es / [N]o: "

    def confirm_tool_execution(self, tool_name: str, tool_args: Dict[str, Any]) -> bool:
        """Ask the user on the terminal before running a gated tool.

        Shows the tool and its literal arguments, then reads an answer that
        defaults to **no**. With no interactive terminal (piped stdin, redirected
        stdout, CI, a subprocess host) there is nobody to ask, so the call is
        denied with an actionable message instead of silently approved (#2210).
        """
        self._answered_prompt = None
        if self.auto_approve_confirmations_enabled():
            self.log_auto_approval(tool_name)
            return True

        if self.call_is_granted(tool_name, tool_args):
            logger.info(
                "Confirmation-gated call to '%s' pre-approved for this session "
                "by the user",
                tool_name,
            )
            return True

        if not terminal_is_interactive():
            reason = unattended_denial_message(tool_name, self.approval_surface)
            # A model that keeps retrying the tool would otherwise repeat the
            # whole notice each time; the log still records every denial.
            if tool_name not in self._notified_denials():
                self._notified_denials().add(tool_name)
                self._display("denial notice", self._show_denial_notice, reason)
            return self.deny_tool_execution(tool_name, reason, unattended=True)

        # "Always" is offered only when this call has a scope narrow enough to
        # name — never for the bare tool. See tool_grants.
        scope = grant_scope(tool_name, tool_args)
        # A live spinner/preview would fight with the prompt for the terminal.
        self._display("progress pause", self.pause_progress)
        try:
            shown = self._display(
                "confirmation request",
                self._render_confirmation_request,
                tool_name,
                tool_args,
            )
            if not shown:
                # The user never saw what they would be approving.
                return self.deny_tool_execution(
                    tool_name, unaskable_denial_message(tool_name), unattended=True
                )
            answer = self._read_confirmation_answer(
                scope is not None, scope.label if scope else ""
            )
        finally:
            self._display("progress resume", self.resume_progress)

        if answer is None:
            return self.deny_tool_execution(
                tool_name, unaskable_denial_message(tool_name), unattended=True
            )
        self.note_prompt_answered(tool_name)

        if scope is not None and answer in ("a", "always"):
            self.grant_call_for_session(tool_name, tool_args)
            return True
        if answer in ("y", "yes"):
            logger.info("User approved confirmation-gated tool '%s'", tool_name)
            self._last_denial = None
            return True

        self._display("denial echo", print, f"Denied '{tool_name}'.")
        return self.deny_tool_execution(tool_name, user_denial_message(tool_name))

    def _display(self, what: str, action: Any, *args: Any) -> bool:
        """Run a terminal-display step; report whether it worked.

        Broad by design: a broken, closed, or redirected terminal must never turn
        the confirmation gate into a crash — before this gate existed the tool
        just ran, so an exception escaping here would be a new way to break a
        working session. Failures are logged with a traceback and push the
        decision toward DENY; nothing is ever approved because rendering failed.
        """
        try:
            action(*args)
            return True
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning(
                "Confirmation %s failed on this terminal: %s", what, exc, exc_info=True
            )
            return False

    def reset_tool_approvals(self) -> None:
        """Forget every "always allow" answer, and re-arm the denial notices."""
        super().reset_tool_approvals()
        self._notified_denials().clear()

    def _notified_denials(self) -> Set[str]:
        """Tools whose unattended-denial notice has already been shown."""
        return self._lazy_tool_set("_denial_notices_shown")

    def _show_denial_notice(self, reason: str) -> None:
        """Tell the user why a gated tool was refused. Quiet consoles stay quiet
        — the denial is always logged, and JSON-only output must stay parseable."""
        print(f"\n⚠️  {reason}\n")

    def _render_confirmation_request(
        self, tool_name: str, tool_args: Dict[str, Any]
    ) -> None:
        """Show the pending tool call so the user approves what will happen."""
        print(f"\n⚠️  Confirm: {get_tool_display_name(tool_name)}")
        print(format_confirmation_args(tool_args))

    def _read_confirmation_answer(
        self, allow_always: bool = True, always_scope: str = ""
    ) -> Optional[str]:
        """Read the user's answer.

        *always_scope* is what "always" would actually grant, e.g.
        ``gh issue list``. It is spelled out in the prompt because the grant is
        the part the user cannot take back by reading more carefully: an
        unqualified "always for this tool" reads as far broader than the
        invocation-scoped grant that is really on offer.

        Ctrl-C / EOF read as an explicit "no" (empty string). ``None`` means the
        terminal broke before an answer could be read (a detached or closed tty
        raises ``OSError`` from ``input()``) — the caller denies with a different
        message, because nobody actually said no.
        """
        if not allow_always:
            prompt = self.CONFIRMATION_PROMPT_NO_ALWAYS
        elif always_scope:
            prompt = f"Allow this? [y]es / [N]o / [a]lways for `{always_scope}`: "
        else:
            prompt = self.CONFIRMATION_PROMPT
        try:
            return input(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            self._display("newline after cancel", print)
            return ""
        except Exception as exc:  # pylint: disable=broad-exception-caught
            # OSError (broken/detached tty), and anything else a hostile stdin
            # raises. Never let it escape: see ``_display``.
            logger.warning(
                "Could not read a confirmation answer from this terminal: %s",
                exc,
                exc_info=True,
            )
            return None


def _terminal_safe(value: Any) -> Any:
    """Strip terminal control sequences from model or tool text before display."""
    return sanitize_terminal_text(value) if isinstance(value, str) else value


class AgentConsole(TerminalConfirmationMixin, OutputHandler):
    """
    A class to handle all display-related functionality for the agent.
    Provides rich text formatting and progress indicators when available.
    Implements OutputHandler for CLI-based output.

    Confirmation-gated tools prompt on the terminal when stdin is interactive and
    are denied otherwise (#2210) — see ``confirm_tool_execution``.
    """

    def __init__(self, auto_approve_gated_tools: bool = False):
        """Initialize the AgentConsole with appropriate display capabilities.

        Args:
            auto_approve_gated_tools: Run confirmation-gated tools without asking.
                Unattended harnesses only; every approval is logged.
        """
        self.auto_approve_gated_tools = auto_approve_gated_tools
        self.rich_available = RICH_AVAILABLE
        self.console = Console() if self.rich_available else None
        self.progress = ProgressIndicator()
        self.rprint = rprint
        self.Panel = Panel
        self.streaming_buffer = ""  # Buffer for accumulating streaming text
        self.file_preview_live: Optional[Live] = None
        self.file_preview_content = ""
        self.file_preview_filename = ""
        self.file_preview_max_lines = 15
        self._paused_preview = False  # Track if preview was paused for progress
        self._last_progress_message = ""  # Last message passed to start_progress
        self._last_preview_update_time = 0  # Throttle preview updates
        self._preview_update_interval = 0.25  # Minimum seconds between updates

    def print(self, *args, **kwargs):
        """
        Print method that delegates to Rich Console or standard print.

        This allows code to call console.print() directly on AgentConsole instances.

        Args:
            *args: Arguments to print
            **kwargs: Keyword arguments (style, etc.) for Rich Console
        """
        if self.rich_available and self.console:
            self.console.print(*args, **kwargs)
        else:
            # Fallback to standard print
            print(*args, **kwargs)

    # Implementation of OutputHandler abstract methods

    def pretty_print_json(self, data: Dict[str, Any], title: str = None) -> None:
        """
        Pretty print JSON data with syntax highlighting if Rich is available.
        If data contains a "command" field, shows it prominently.

        Args:
            data: Dictionary data to print
            title: Optional title for the panel
        """

        def _safe_default(obj: Any) -> Any:
            """
            JSON serializer fallback that handles common non-serializable types like numpy scalars/arrays.
            """
            try:
                import numpy as np  # Local import to avoid hard dependency at module import time

                if isinstance(obj, np.generic):
                    return obj.item()
                if isinstance(obj, np.ndarray):
                    return obj.tolist()
            except ImportError:
                pass

            for caster in (float, int, str):
                try:
                    return caster(obj)
                except Exception:
                    continue
            return "<non-serializable>"

        if title == "Arguments" and not data:
            return  # a call with no arguments has nothing to show

        if self.rich_available:
            # Check if this is a command execution result
            if "command" in data and "stdout" in data:
                # Show command execution in a special format
                command = data.get("command", "")
                stdout = data.get("stdout", "")
                stderr = data.get("stderr", "")
                return_code = data.get("return_code", 0)

                # Build preview text
                preview = f"$ {command}\n\n"
                if stdout:
                    preview += stdout[:500]  # First 500 chars
                    if len(stdout) > 500:
                        preview += "\n... (output truncated)"
                if stderr:
                    preview += f"\n\nSTDERR:\n{stderr[:200]}"
                if return_code != 0:
                    preview += f"\n\n[Return code: {return_code}]"

                self.console.print(
                    Panel(
                        preview,
                        title=title or "Command Output",
                        border_style="blue",
                        expand=False,
                    )
                )
            else:
                # Regular JSON output
                # Convert to formatted JSON string with safe fallback for non-serializable types (e.g., numpy.float32)
                try:
                    json_str = json.dumps(data, indent=2)
                except TypeError:
                    json_str = json.dumps(data, indent=2, default=_safe_default)

                # Create a syntax object with JSON highlighting
                syntax = Syntax(json_str, "json", theme="monokai", line_numbers=False)
                # Create a panel with a title if provided
                if title:
                    self.console.print(Panel(syntax, title=title, border_style="blue"))
                else:
                    self.console.print(syntax)
        else:
            # Fallback to standard pretty printing without highlighting
            if title:
                print(f"\n--- {title} ---")
            # Check if this is a command execution
            if "command" in data and "stdout" in data:
                print(f"\n$ {data.get('command', '')}")
                stdout = data.get("stdout", "")
                if stdout:
                    print(stdout[:500])
                    if len(stdout) > 500:
                        print("... (output truncated)")
            else:
                try:
                    print(json.dumps(data, indent=2))
                except TypeError:
                    print(json.dumps(data, indent=2, default=_safe_default))

    def print_header(self, text: str) -> None:
        """
        Print a header with appropriate styling.

        Args:
            text: The header text to display
        """
        text = _terminal_safe(text)
        if self.rich_available:
            self.console.print(f"\n[bold blue]{text}[/bold blue]")
        else:
            print(f"\n{text}")

    def print_step_paused(self, description: str) -> None:
        """
        Print step paused message.

        Args:
            description: Description of the step being paused after
        """
        description = _terminal_safe(description)
        if self.rich_available:
            self.console.print(
                f"\n[bold yellow]⏸️  Paused after step:[/bold yellow] {description}"
            )
            self.console.print("Press Enter to continue, or 'n'/'q' to stop...")
        else:
            print(f"\n⏸️  Paused after step: {description}")
            print("Press Enter to continue, or 'n'/'q' to stop...")

    def print_processing_start(
        self, query: str, max_steps: int, model_id: str = None
    ) -> None:
        """
        Print the initial processing message.

        Args:
            query: The user query being processed
            max_steps: Maximum number of steps allowed (kept for API compatibility)
            model_id: Optional model ID to display
        """
        if self.rich_available:
            self.console.print(f"\n[bold blue]🤖 Processing:[/bold blue] '{query}'")
            self.console.print("=" * 50)
            if model_id:
                self.console.print(f"[dim]Model: {model_id}[/dim]")
            self.console.print()
        else:
            print(f"\n🤖 Processing: '{query}'")
            print("=" * 50)
            if model_id:
                print(f"Model: {model_id}")
            print()

    def print_separator(self, length: int = 50) -> None:
        """
        Print a separator line.

        Args:
            length: Length of the separator line
        """
        if self.rich_available:
            self.console.print("=" * length, style="dim")
        else:
            print("=" * length)

    def print_step_header(self, step_num: int, step_limit: int) -> None:
        """
        Print a step header.

        Args:
            step_num: Current step number
            step_limit: Maximum number of steps (unused, kept for compatibility)
        """
        _ = step_limit  # Mark as intentionally unused
        if self.rich_available:
            self.console.print(
                f"\n[bold cyan]📝 Step {step_num}:[/bold cyan] Thinking...",
                highlight=False,
            )
        else:
            print(f"\n📝 Step {step_num}: Thinking...")

    def print_thought(self, thought: str) -> None:
        """
        Print the agent's thought with appropriate styling.

        Args:
            thought: The thought to display
        """
        thought = _terminal_safe(thought)
        if self.rich_available:
            self.console.print(f"[bold green]🧠 Thought:[/bold green] {thought}")
        else:
            print(f"🧠 Thought: {thought}")

    def print_goal(self, goal: str) -> None:
        """
        Print the agent's goal with appropriate styling.

        Args:
            goal: The goal to display
        """
        goal = _terminal_safe(goal)
        if self.rich_available:
            self.console.print(f"[bold yellow]🎯 Goal:[/bold yellow] {goal}")
        else:
            print(f"🎯 Goal: {goal}")

    def print_plan(self, plan: List[Any], current_step: int = None) -> None:
        """
        Print the agent's plan with appropriate styling.

        Args:
            plan: List of plan steps
            current_step: Optional index of the current step being executed (0-based)
        """
        if self.rich_available:
            self.console.print("\n[bold magenta]📋 Plan:[/bold magenta]")
            for i, step in enumerate(plan):
                step_text = step
                # Convert dict steps to string representation if needed
                if isinstance(step, dict):
                    if "tool" in step and "tool_args" in step:
                        args_str = json.dumps(step["tool_args"], sort_keys=True)
                        step_text = f"Use tool '{step['tool']}' with args: {args_str}"
                    else:
                        step_text = json.dumps(step)

                # Highlight the current step being executed
                if current_step is not None and i == current_step:
                    self.console.print(
                        f"  [dim]{i+1}.[/dim] [bold green]►[/bold green] [bold yellow]{step_text}[/bold yellow] [bold green]◄[/bold green] [cyan](current step)[/cyan]"
                    )
                else:
                    self.console.print(f"  [dim]{i+1}.[/dim] {step_text}")
            # Add an extra newline for better readability
            self.console.print("")
        else:
            print("\n📋 Plan:")
            for i, step in enumerate(plan):
                step_text = step
                # Convert dict steps to string representation if needed
                if isinstance(step, dict):
                    if "tool" in step and "tool_args" in step:
                        args_str = json.dumps(step["tool_args"], sort_keys=True)
                        step_text = f"Use tool '{step['tool']}' with args: {args_str}"
                    else:
                        step_text = json.dumps(step)

                # Highlight the current step being executed
                if current_step is not None and i == current_step:
                    print(f"  {i+1}. ► {step_text} ◄ (current step)")
                else:
                    print(f"  {i+1}. {step_text}")

    def print_checklist(self, items: List[Any], current_idx: int) -> None:
        """Print the checklist with current item highlighted.

        Args:
            items: List of checklist items (must have .description attribute)
            current_idx: Index of the item currently being executed (0-based)
        """
        if self.rich_available:
            self.console.print("\n[bold magenta]📋 EXECUTION PLAN[/bold magenta]")
            self.console.print("=" * 60, style="dim")

            for i, item in enumerate(items):
                desc = getattr(item, "description", str(item))

                if i < current_idx:
                    # Completed
                    self.console.print(f"  [green]✓ {desc}[/green]")
                elif i == current_idx:
                    # Current
                    self.console.print(f"  [bold blue]➜ {desc}[/bold blue]")
                else:
                    # Pending
                    self.console.print(f"  [dim]○ {desc}[/dim]")

            self.console.print("=" * 60, style="dim")
            self.console.print("")
        else:
            print("\n" + "=" * 60)
            print(f"{ANSI_BOLD}📋 EXECUTION PLAN{ANSI_RESET}")
            print("=" * 60)

            for i, item in enumerate(items):
                desc = getattr(item, "description", str(item))
                if i < current_idx:
                    print(f"  {ANSI_GREEN}✓ {desc}{ANSI_RESET}")
                elif i == current_idx:
                    print(f"  {ANSI_BLUE}{ANSI_BOLD}➜ {desc}{ANSI_RESET}")
                else:
                    print(f"  {ANSI_DIM}○ {desc}{ANSI_RESET}")

            print("=" * 60 + "\n")

    def print_checklist_reasoning(self, reasoning: str) -> None:
        """
        Print checklist reasoning.

        Args:
            reasoning: The reasoning text to display
        """
        reasoning = _terminal_safe(reasoning)
        if self.rich_available:
            self.console.print("\n[bold]📝 CHECKLIST REASONING[/bold]")
            self.console.print("=" * 60, style="dim")
            self.console.print(f"{reasoning}")
            self.console.print("=" * 60, style="dim")
            self.console.print("")
        else:
            print("\n" + "=" * 60)
            print(f"{ANSI_BOLD}📝 CHECKLIST REASONING{ANSI_RESET}")
            print("=" * 60)
            print(f"{reasoning}")
            print("=" * 60 + "\n")

    def print_command_executing(self, command: str) -> None:
        """
        Print command executing message.

        Args:
            command: The command being executed
        """
        command = _terminal_safe(command)
        if self.rich_available:
            self.console.print(f"\n[bold]Executing Command:[/bold] {command}")
        else:
            print(f"\nExecuting Command: {command}")

    def print_tool_usage(self, tool_name: str) -> None:
        """
        Print tool usage information with user-friendly descriptions.

        Args:
            tool_name: Name of the tool being used
        """
        # Map tool names to user-friendly action descriptions
        tool_descriptions = {
            # RAG Tools
            "list_indexed_documents": "📚 Checking which documents are currently indexed",
            "query_documents": "🔍 Searching through indexed documents for relevant information",
            "query_specific_file": "📄 Searching within a specific document",
            "search_indexed_chunks": "🔎 Performing exact text search in indexed content",
            "index_document": "📥 Adding document to the knowledge base",
            "index_directory": "📁 Indexing all documents in a directory",
            "dump_document": "📝 Exporting document content for analysis",
            "summarize_document": "📋 Creating a summary of the document",
            "rag_status": "ℹ️ Retrieving RAG system status",
            # File System Tools
            "search_file": "🔍 Searching for files on your system",
            "search_directory": "📂 Looking for directories on your system",
            "search_file_content": "📝 Searching for content within files",
            "read_file": "📖 Reading file contents",
            "write_file": "✏️ Writing content to a file",
            "add_watch_directory": "👁️ Starting to monitor a directory for changes",
            # Shell Tools
            "run_shell_command": "💻 Executing shell command",
            # Default for unknown tools
            "default": "🔧 Executing operation",
        }

        # Get the description or use the tool name if not found
        action_desc = tool_descriptions.get(tool_name, tool_descriptions["default"])

        display_name = get_tool_display_name(tool_name)
        if self.rich_available:
            self.console.print(f"\n[bold blue]{action_desc}[/bold blue]")
            if action_desc == tool_descriptions["default"]:
                # If using default, also show the tool display name
                self.console.print(f"  [dim]Tool: {display_name}[/dim]")
        else:
            print(f"\n{action_desc}")
            if action_desc == tool_descriptions["default"]:
                print(f"  Tool: {display_name}")

    def print_tool_complete(self) -> None:
        """Print that tool execution is complete."""
        if self.rich_available:
            self.console.print("[green]✅ Tool execution complete[/green]")
        else:
            print("✅ Tool execution complete")

    def print_error(self, error_message: str, recoverable: bool = False) -> None:
        """
        Print an error message with appropriate styling.

        Args:
            error_message: The error message to display
            recoverable: Unused by the CLI console (styling is the same
                either way); accepted for interface parity with SSE handlers.
        """
        error_message = _terminal_safe(error_message)
        # Handle None error messages
        if error_message is None:
            error_message = "Unknown error occurred (received None)"
        error_message = surface_wording(str(error_message), "cli")

        if self.rich_available:
            self.console.print(
                Panel(str(error_message), title="⚠️ Error", border_style="red")
            )
        else:
            print(f"\n⚠️ ERROR: {error_message}\n")

    def print_info(self, message: str) -> None:
        """
        Print an information message.

        Args:
            message: The information message to display
        """
        message = _terminal_safe(message)
        if self.rich_available:
            self.console.print()  # Add newline before
            self.console.print(Panel(message, title="ℹ️  Info", border_style="blue"))
        else:
            print(f"\nℹ️ INFO: {message}\n")

    def print_success(self, message: str) -> None:
        """
        Print a success message.

        Args:
            message: The success message to display
        """
        message = _terminal_safe(message)
        if self.rich_available:
            self.console.print()  # Add newline before
            self.console.print(Panel(message, title="✅ Success", border_style="green"))
        else:
            print(f"\n✅ SUCCESS: {message}\n")

    def _render_image_halfblock(self, image_path: str, max_width: int = 60) -> str:
        """
        Render an image as Unicode half-block characters with 24-bit ANSI colors.

        Uses U+2580 (upper half block) with foreground = top pixel color and
        background = bottom pixel color, so each character row encodes two image rows.
        Works in any terminal that supports 24-bit ANSI colors (Windows Terminal,
        gnome-terminal, etc.) with no extra dependencies beyond PIL.

        Args:
            image_path: Path to the image file
            max_width: Maximum width in terminal columns

        Returns:
            Rendered ANSI string, or empty string on failure
        """
        try:
            from pathlib import Path

            from PIL import Image

            path_obj = Path(image_path)
            if not path_obj.exists():
                return ""

            img = Image.open(path_obj).convert("RGB")
            term_w = shutil.get_terminal_size((80, 24)).columns
            width = min(max_width, term_w - 4)

            # Each terminal char covers 2 image rows, so height = rows * 2
            aspect = img.height / img.width
            height = max(2, int(width * aspect * 0.5) * 2)  # ensure even

            img = img.resize((width, height), Image.LANCZOS)
            pixels = list(img.getdata())

            lines = []
            for row in range(0, height, 2):
                line_parts = []
                for col in range(width):
                    top = pixels[row * width + col]
                    bottom_row = row + 1
                    bottom = (
                        pixels[bottom_row * width + col]
                        if bottom_row < height
                        else (0, 0, 0)
                    )
                    fg = f"\x1b[38;2;{top[0]};{top[1]};{top[2]}m"
                    bg = f"\x1b[48;2;{bottom[0]};{bottom[1]};{bottom[2]}m"
                    line_parts.append(f"{fg}{bg}\u2580")
                lines.append("".join(line_parts) + "\x1b[0m")

            return "\n".join(lines)
        except Exception as e:
            logger.debug("Half-block render of %s failed: %s", image_path, e)
            return ""

    def print_image(
        self, image_path: str, caption: str = None, prompt_to_open: bool = False
    ) -> None:
        """
        Display an image in terminal and optionally prompt to open in viewer.

        Args:
            image_path: Path to the image file
            caption: Optional caption to display
            prompt_to_open: If True, prompt user to open in default viewer after display
        """
        from pathlib import Path

        path = Path(image_path)
        if not path.exists():
            return

        if self.rich_available:
            # Tier 1: term-image (Sixel/Kitty — only if installed)
            term_image_ok = False
            try:
                from term_image.image import from_file

                img = from_file(str(path))
                img.set_size(width=60)
                # Use plain print — Rich Panel corrupts graphics protocol escape sequences
                if caption:
                    self.console.print(
                        f"[bold cyan]🖼️  {caption}[/bold cyan]", justify="center"
                    )
                print(str(img))
                self.console.print()
                term_image_ok = True
            except ImportError:
                logger.debug(
                    "term-image not installed; falling back to half-block renderer"
                )
            except Exception as exc:
                logger.debug(
                    "term-image failed (%s); falling back to half-block renderer", exc
                )

            if not term_image_ok:
                # Tier 2: PIL half-block renderer (always available when PIL is installed)
                rendered = self._render_image_halfblock(str(path))
                if rendered:
                    # Use plain print — Rich Panel processing is very slow on large ANSI strings
                    if caption:
                        self.console.print(
                            f"[bold cyan]🖼️  {caption}[/bold cyan]", justify="center"
                        )
                    print(rendered)
                    print()
                else:
                    # Tier 3: PIL metadata fallback
                    try:
                        from PIL import Image

                        img = Image.open(path)
                        info = f"[cyan]{path.name}[/cyan]\n"
                        info += f"[dim]Size: {img.width}x{img.height} | Format: {img.format} | File: {path.stat().st_size:,} bytes[/dim]"
                        if caption:
                            self.console.print(
                                Panel(
                                    info, title=f"🖼️  {caption}", border_style="cyan"
                                ),
                                justify="center",
                            )
                        else:
                            self.console.print(
                                Panel(info, border_style="cyan"), justify="center"
                            )
                    except Exception as e:
                        logger.debug("Image metadata read of %s failed: %s", path, e)
                        self.console.print(
                            f"[cyan]🖼️  Image: {path}[/cyan]", justify="center"
                        )

            # Prompt to open in default viewer
            if prompt_to_open:
                try:
                    response = (
                        input("\nOpen image in default viewer? [Y/n]: ").strip().lower()
                    )
                    if response in ("", "y", "yes"):
                        if sys.platform == "win32":
                            os.startfile(str(path))  # pylint: disable=no-member
                        elif sys.platform == "darwin":
                            subprocess.run(["open", str(path)], check=False)
                        else:
                            # Not waited on: xdg-open can run the viewer itself.
                            subprocess.Popen(
                                ["xdg-open", str(path)],
                                env=child_env(),
                                stdin=subprocess.DEVNULL,
                                start_new_session=True,
                            )
                except (KeyboardInterrupt, EOFError):
                    pass  # User cancelled
        else:
            # Text-only terminal
            print(f"\n🖼️  Image: {path}")
            if caption:
                print(f"   {caption}")

            # Prompt to open in default viewer
            if prompt_to_open:
                try:
                    response = input("\nOpen image? [Y/n]: ").strip().lower()
                    if response in ("", "y", "yes"):
                        if sys.platform == "win32":
                            os.startfile(str(path))  # pylint: disable=no-member
                        elif sys.platform == "darwin":
                            subprocess.run(["open", str(path)], check=False)
                        else:
                            # Not waited on: xdg-open can run the viewer itself.
                            subprocess.Popen(
                                ["xdg-open", str(path)],
                                env=child_env(),
                                stdin=subprocess.DEVNULL,
                                start_new_session=True,
                            )
                except (KeyboardInterrupt, EOFError):
                    pass

            print()

    def print_diff(self, diff: str, filename: str) -> None:
        """
        Print a code diff with syntax highlighting.

        Args:
            diff: The diff content to display
            filename: Name of the file being changed
        """
        diff = _terminal_safe(diff)
        filename = _terminal_safe(filename)
        if self.rich_available:
            from rich.syntax import Syntax

            self.console.print()  # Add newline before
            diff_panel = Panel(
                Syntax(diff, "diff", theme="monokai", line_numbers=True),
                title=f"🔧 Changes to {filename}",
                border_style="yellow",
            )
            self.console.print(diff_panel)
        else:
            print(f"\n🔧 DIFF for {filename}:")
            print("=" * 50)
            print(diff)
            print("=" * 50 + "\n")

    # === Tool Confirmation (Rich rendering of the mixin's prompt) ===

    def _show_denial_notice(self, reason: str) -> None:
        """Surface an unattended denial in the CLI's usual warning style."""
        self.print_warning(reason)

    def _render_confirmation_request(
        self, tool_name: str, tool_args: Dict[str, Any]
    ) -> None:
        """Show the pending tool call as a panel with its literal arguments."""
        if not self.rich_available:
            super()._render_confirmation_request(tool_name, tool_args)
            return

        body = format_confirmation_args(tool_args)
        renderable = (
            Syntax(body, "json", theme="monokai", word_wrap=True)
            if Syntax is not None and tool_args
            else body
        )
        self.console.print()
        self.console.print(
            Panel(
                renderable,
                title=f"⚠️  Confirm: {get_tool_display_name(tool_name)}",
                border_style="yellow",
                padding=(0, 1),
            )
        )

    def print_repeated_tool_warning(self) -> None:
        """Print a warning about repeated tool calls."""
        message = "Detected repetitive tool call pattern. Agent execution paused to avoid an infinite loop. Try adjusting your prompt or agent configuration if this persists."

        if self.rich_available:
            self.console.print(
                Panel(
                    f"[bold yellow]{message}[/bold yellow]",
                    title="⚠️ Warning",
                    border_style="yellow",
                    padding=(1, 2),
                    highlight=True,
                )
            )
        else:
            print(f"\n⚠️ WARNING: {message}\n")

    def print_final_answer(
        self,
        answer: str,
        streaming: bool = True,  # pylint: disable=unused-argument
        total_tokens: Optional[int] = None,  # pylint: disable=unused-argument
        ttft_seconds: Optional[float] = None,  # pylint: disable=unused-argument
        tok_per_s: Optional[float] = None,  # pylint: disable=unused-argument
        input_tokens: Optional[int] = None,  # pylint: disable=unused-argument
        cached_tokens: Optional[int] = None,  # pylint: disable=unused-argument
    ) -> None:
        """
        Print the final answer with appropriate styling.

        Args:
            answer: The final answer to display
            streaming: Not used (kept for compatibility)
            total_tokens: Not used here (CLI stats table is out of scope for #2899)
            ttft_seconds: Not used here (CLI stats table is out of scope for #2899)
            tok_per_s: Not used here (CLI stats table is out of scope for #2899)
        """
        answer = _terminal_safe(answer)
        answer = surface_wording(answer, "cli")
        if self.rich_available:
            self.console.print()  # Add newline before
            self.console.print(
                Panel(answer, title="✅ Final Answer", border_style="green")
            )
        else:
            print(f"\n✅ FINAL ANSWER: {answer}\n")

    def print_completion(self, steps_taken: int, steps_limit: int) -> None:
        """
        Print completion information.

        Args:
            steps_taken: Number of steps taken
            steps_limit: Maximum number of steps allowed
        """
        self.print_separator()

        if steps_taken < steps_limit:
            # Completed successfully before hitting limit - clean message
            message = "✨ Processing complete!"
        else:
            # Hit the limit - show ratio to indicate incomplete
            message = f"⚠️ Processing stopped after {steps_taken}/{steps_limit} steps"

        if self.rich_available:
            self.console.print(f"[bold blue]{message}[/bold blue]")
        else:
            print(message)

    def print_prompt(self, prompt: str, title: str = "Prompt") -> None:
        """
        Print a prompt with appropriate styling for debugging.

        Args:
            prompt: The prompt to display
            title: Optional title for the panel
        """
        prompt = _terminal_safe(prompt)
        if self.rich_available:
            from rich.syntax import Syntax

            # Use plain text instead of markdown to avoid any parsing issues
            # and ensure the full content is displayed
            syntax = Syntax(prompt, "text", theme="monokai", line_numbers=False)

            # Use expand=False to prevent Rich from trying to fit to terminal width
            # This ensures the full prompt is shown even if it's very long
            self.console.print(
                Panel(
                    syntax,
                    title=f"🔍 {title}",
                    border_style="cyan",
                    padding=(1, 2),
                    expand=False,
                )
            )
        else:
            print(f"\n🔍 {title}:\n{'-' * 80}\n{prompt}\n{'-' * 80}\n")

    def display_stats(self, stats: Dict[str, Any]) -> None:
        """
        Display LLM performance statistics or query execution stats.

        Args:
            stats: Dictionary containing performance statistics
                   Can include: duration, steps_taken, total_tokens (query stats)
                   Or: time_to_first_token, tokens_per_second, etc. (LLM stats)
        """
        if not stats:
            return

        # Check if we have query-level stats or LLM-level stats
        has_query_stats = any(
            key in stats for key in ["duration", "steps_taken", "total_tokens"]
        )
        has_llm_stats = any(
            key in stats for key in ["time_to_first_token", "tokens_per_second"]
        )

        # Skip if there's no meaningful stats
        if not has_query_stats and not has_llm_stats:
            return

        # Create a table for the stats
        title = "📊 Query Stats" if has_query_stats else "🚀 LLM Performance Stats"
        table = Table(
            title=title,
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("Metric", style="dim")
        table.add_column("Value", justify="right")

        # Add query-level stats (timing and steps)
        if "duration" in stats and stats["duration"] is not None:
            table.add_row("Duration", f"{stats['duration']:.2f}s")

        if "steps_taken" in stats and stats["steps_taken"] is not None:
            table.add_row("Steps", f"{stats['steps_taken']}")

        # Add LLM performance stats (timing)
        if "time_to_first_token" in stats and stats["time_to_first_token"] is not None:
            table.add_row("Time to First Token", f"{stats['time_to_first_token']:.2f}s")

        if "tokens_per_second" in stats and stats["tokens_per_second"] is not None:
            table.add_row("Tokens/Second", f"{stats['tokens_per_second']:.1f}")

        # Add token usage stats (always show in consistent format)
        if "input_tokens" in stats and stats["input_tokens"] is not None:
            table.add_row("Input Tokens", f"{stats['input_tokens']:,}")

        if "output_tokens" in stats and stats["output_tokens"] is not None:
            table.add_row("Output Tokens", f"{stats['output_tokens']:,}")

        if "total_tokens" in stats and stats["total_tokens"] is not None:
            table.add_row("Total Tokens", f"{stats['total_tokens']:,}")

        # Print the table in a panel
        self.console.print(Panel(table, border_style="blue"))

    def pause_progress(self) -> None:
        """Stop the spinner but keep _last_progress_message so resume_progress can restart it."""
        self.progress.stop()
        if self.rich_available:
            time.sleep(0.15)
            print()

    def resume_progress(self) -> None:
        """Resume the progress indicator with the last message used by start_progress."""
        if hasattr(self, "_last_progress_message") and self._last_progress_message:
            self.start_progress(self._last_progress_message)

    def start_progress(self, message: str, show_timer: bool = False) -> None:
        """
        Start the progress indicator.

        Args:
            message: Message to display with the indicator
            show_timer: If True, show elapsed time in progress message
        """
        self._last_progress_message = message
        # If file preview is active, pause it temporarily
        self._paused_preview = False
        if self.file_preview_live is not None:
            try:
                self.file_preview_live.stop()
                self._paused_preview = True
                self.file_preview_live = None
                # Small delay to ensure clean transition
                time.sleep(0.05)
            except Exception as e:
                logger.debug("Pausing file preview failed: %s", e)

        self.progress.start(message, show_timer=show_timer)

    def report_phase(self, phase: str, message: str, **counts: int) -> None:
        """A terminal shows a phase as its spinner line."""
        if message:
            self.start_progress(message)

    def stop_progress(self) -> None:
        """Stop the progress indicator."""
        self.progress.stop()

        # Ensure clean line separation after progress stops
        if self.rich_available:
            # Longer delay to ensure the transient display is FULLY cleared
            time.sleep(0.15)
            # Explicitly move to a new line
            print()  # Use print() instead of console.print() to avoid Live display conflicts

        # NOTE: Do NOT create Live display here - let update_file_preview() handle it
        # This prevents double panels from appearing when both stop_progress and update_file_preview execute

        # Reset the paused flag
        if hasattr(self, "_paused_preview"):
            self._paused_preview = False

    def print_state_info(self, state_message: str):
        """
        Print the current execution state

        Args:
            state_message: Message describing the current state
        """
        state_message = _terminal_safe(state_message)
        if self.rich_available:
            self.console.print(
                self.Panel(
                    f"🔄 [bold cyan]{state_message}[/bold cyan]",
                    border_style="cyan",
                    padding=(0, 1),
                )
            )
        else:
            print(f"🔄 STATE: {state_message}")

    def print_warning(self, warning_message: str, key=None, params=None):
        """
        Print a warning message

        Args:
            warning_message: Warning message to display
            key: Frontend message key for translation, if any
            params: Interpolation params for ``key``
        """
        warning_message = _terminal_safe(warning_message)
        if self.rich_available:
            self.console.print()  # Add newline before
            self.console.print(
                self.Panel(
                    f"⚠️ [bold yellow] {warning_message} [/bold yellow]",
                    border_style="yellow",
                    padding=(0, 1),
                )
            )
        else:
            print(f"⚠️ WARNING: {warning_message}")

    def print_streaming_text(
        self, text_chunk: str, end_of_stream: bool = False
    ) -> None:
        """
        Print text content as it streams in, without newlines between chunks.

        Args:
            text_chunk: The chunk of text from the stream
            end_of_stream: Whether this is the last chunk
        """
        # Accumulate text in the buffer
        self.streaming_buffer += text_chunk

        # Print the chunk directly to console
        print(sanitize_terminal_text(text_chunk), end="", flush=True)

        # If this is the end of the stream, add a newline
        if end_of_stream:
            print()

    def get_streaming_buffer(self) -> str:
        """
        Get the accumulated streaming text and reset buffer.

        Returns:
            The complete accumulated text from streaming
        """
        result = self.streaming_buffer
        self.streaming_buffer = ""  # Reset buffer
        return result

    def print_response(self, response: str, title: str = "Response") -> None:
        """
        Print an LLM response with appropriate styling.

        Args:
            response: The response text to display
            title: Optional title for the panel
        """
        response = _terminal_safe(response)
        if self.rich_available:
            from rich.syntax import Syntax

            syntax = Syntax(response, "markdown", theme="monokai", line_numbers=False)
            self.console.print(
                Panel(syntax, title=f"🤖 {title}", border_style="green", padding=(1, 2))
            )
        else:
            print(f"\n🤖 {title}:\n{'-' * 80}\n{response}\n{'-' * 80}\n")

    def print_tool_info(self, name: str, params_str: str, description: str) -> None:
        """
        Print information about a tool with appropriate styling.

        Args:
            name: Name of the tool
            params_str: Formatted string of parameters
            description: Tool description
        """
        name = _terminal_safe(name)
        params_str = _terminal_safe(params_str)
        description = _terminal_safe(description)
        if self.rich_available:
            self.console.print(
                f"[bold cyan]📌 {name}[/bold cyan]([italic]{params_str}[/italic])"
            )
            self.console.print(f"   [dim]{description}[/dim]")
        else:
            print(f"\n📌 {name}({params_str})")
            print(f"   {description}")

    # === File Watcher Output Methods ===

    def print_file_created(
        self, filename: str, size: int = 0, extension: str = ""
    ) -> None:
        """
        Print file created notification with styling.

        Args:
            filename: Name of the file
            size: Size in bytes
            extension: File extension
        """
        if self.rich_available:
            self.console.print(
                f"\n[bold green]📄 New file detected:[/bold green] [cyan]{filename}[/cyan]"
            )
            size_str = format_size(size)
            self.console.print(f"   [dim]Size:[/dim] {size_str}")
            self.console.print(f"   [dim]Type:[/dim] {extension or 'unknown'}")
        else:
            print(f"\n📄 New file detected: {filename}")
            print(f"   Size: {size} bytes")
            print(f"   Type: {extension or 'unknown'}")

    def print_file_modified(self, filename: str) -> None:
        """
        Print file modified notification.

        Args:
            filename: Name of the file
        """
        if self.rich_available:
            self.console.print(
                f"\n[bold yellow]✏️  File modified:[/bold yellow] [cyan]{filename}[/cyan]"
            )
        else:
            print(f"\n✏️  File modified: {filename}")

    def print_file_deleted(self, filename: str) -> None:
        """
        Print file deleted notification.

        Args:
            filename: Name of the file
        """
        if self.rich_available:
            self.console.print(
                f"\n[bold red]🗑️  File deleted:[/bold red] [cyan]{filename}[/cyan]"
            )
        else:
            print(f"\n🗑️  File deleted: {filename}")

    def print_file_moved(self, src_filename: str, dest_filename: str) -> None:
        """
        Print file moved notification.

        Args:
            src_filename: Original filename
            dest_filename: New filename
        """
        if self.rich_available:
            self.console.print(
                f"\n[bold magenta]📦 File moved:[/bold magenta] "
                f"[cyan]{src_filename}[/cyan] → [cyan]{dest_filename}[/cyan]"
            )
        else:
            print(f"\n📦 File moved: {src_filename} → {dest_filename}")

    # === VLM/Model Progress Output Methods ===

    def print_model_loading(self, model_name: str) -> None:
        """
        Print model loading progress.

        Args:
            model_name: Name of the model being loaded
        """
        if self.rich_available:
            self.console.print(
                f"[bold blue]🔄 Loading model:[/bold blue] [cyan]{model_name}[/cyan]..."
            )
        else:
            print(f"🔄 Loading model: {model_name}...")

    def print_model_ready(self, model_name: str, already_loaded: bool = False) -> None:
        """
        Print model ready notification.

        Args:
            model_name: Name of the model
            already_loaded: If True, model was already loaded
        """
        status = "ready" if already_loaded else "loaded"
        if self.rich_available:
            self.console.print(
                f"[bold green]✅ Model {status}:[/bold green] [cyan]{model_name}[/cyan]"
            )
        else:
            print(f"✅ Model {status}: {model_name}")

    # === Download Progress Methods ===

    def print_download_start(self, model_name: str) -> None:
        """
        Print download starting notification.

        Args:
            model_name: Name of the model being downloaded
        """
        if self.rich_available and self.console:
            self.console.print()
            self.console.print(
                f"[bold blue]📥 Downloading:[/bold blue] [cyan]{model_name}[/cyan]"
            )
        else:
            rprint(f"\n📥 Downloading: {model_name}")

    def print_download_progress(
        self,
        percent: int,
        bytes_downloaded: int,
        bytes_total: int,
        speed_mbps: float = 0.0,
    ) -> None:
        """
        Print download progress with a progress bar that updates in place.

        Args:
            percent: Download percentage (0-100)
            bytes_downloaded: Bytes downloaded so far
            bytes_total: Total bytes to download
            speed_mbps: Download speed in MB/s (optional)
        """
        # Decimal units, as the setup plan and model sizes are given.
        if bytes_total > 1000**3:
            dl_str = f"{bytes_downloaded / 1000**3:.2f} GB"
            total_str = f"{bytes_total / 1000**3:.2f} GB"
        elif bytes_total > 1000**2:
            dl_str = f"{bytes_downloaded / 1000**2:.0f} MB"
            total_str = f"{bytes_total / 1000**2:.0f} MB"
        else:
            dl_str = f"{bytes_downloaded / 1000:.0f} KB"
            total_str = f"{bytes_total / 1000:.0f} KB"

        # Progress bar characters
        bar_width = 25
        filled = int(bar_width * percent / 100)
        bar = "━" * filled + "─" * (bar_width - filled)

        # Build progress line with optional speed
        progress_line = f"   [{bar}] {percent:3d}%  {dl_str} / {total_str}"
        if speed_mbps > 0.1:
            progress_line += f" @ {speed_mbps:.0f} MB/s"

        # Update in place with carriage return
        sys.stdout.write(f"\r{progress_line:<80}")
        sys.stdout.flush()

    def print_download_complete(self, model_name: str = None) -> None:
        """
        Print download complete notification.

        Args:
            model_name: Optional name of the downloaded model
        """
        if self.rich_available and self.console:
            self.console.print()  # Newline after progress bar
            if model_name:
                self.console.print(
                    f"   [green]✅ Downloaded successfully:[/green] [cyan]{model_name}[/cyan]"
                )
            else:
                self.console.print("   [green]✅ Download complete[/green]")
        else:
            rprint()
            msg = (
                f"   ✅ Downloaded: {model_name}"
                if model_name
                else "   ✅ Download complete"
            )
            rprint(msg)

    def print_download_error(self, error_message: str, model_name: str = None) -> None:
        """
        Print download error notification.

        Args:
            error_message: Error description
            model_name: Optional name of the model that failed
        """
        if self.rich_available and self.console:
            self.console.print()  # Newline after progress bar
            if model_name:
                self.console.print(
                    f"   [red]❌ Download failed for {model_name}:[/red] {error_message}"
                )
            else:
                self.console.print(f"   [red]❌ Download failed:[/red] {error_message}")
        else:
            rprint()
            msg = (
                f"   ❌ Download failed for {model_name}: {error_message}"
                if model_name
                else f"   ❌ Download failed: {error_message}"
            )
            rprint(msg)

    def print_download_skipped(
        self, model_name: str, reason: str = "already downloaded"
    ) -> None:
        """
        Print download skipped notification.

        Args:
            model_name: Name of the model that was skipped
            reason: Reason for skipping
        """
        if self.rich_available and self.console:
            self.console.print(
                f"[green]✅[/green] [cyan]{model_name}[/cyan] [dim]({reason})[/dim]"
            )
        else:
            rprint(f"✅ {model_name} ({reason})")

    def print_extraction_start(
        self, image_num: int, page_num: int, mime_type: str
    ) -> None:
        """
        Print VLM extraction starting notification.

        Args:
            image_num: Image number being processed
            page_num: Page number (for PDFs)
            mime_type: MIME type of the image
        """
        if self.rich_available:
            self.console.print(
                f"   [dim]🔍 VLM extracting from image {image_num} "
                f"on page {page_num} ({mime_type})...[/dim]"
            )
        else:
            print(
                f"   🔍 VLM extracting from image {image_num} "
                f"on page {page_num} ({mime_type})..."
            )

    def print_extraction_complete(
        self, chars: int, image_num: int, elapsed_seconds: float, size_kb: float
    ) -> None:
        """
        Print VLM extraction complete notification.

        Args:
            chars: Number of characters extracted
            image_num: Image number processed
            elapsed_seconds: Time taken for extraction
            size_kb: Image size in KB
        """
        if self.rich_available:
            self.console.print(
                f"   [green]✅ Extracted {chars} chars from image {image_num} "
                f"in {elapsed_seconds:.2f}s ({size_kb:.0f}KB image)[/green]"
            )
        else:
            print(
                f"   ✅ Extracted {chars} chars from image {image_num} "
                f"in {elapsed_seconds:.2f}s ({size_kb:.0f}KB image)"
            )

    def print_ready_for_input(self) -> None:
        """
        Print a visual separator indicating ready for user input.

        Used after file processing completes to show the user
        that the system is ready for commands.
        """
        if self.rich_available:
            self.console.print()
            self.console.print("─" * 80, style="dim")
            self.console.print("> ", end="", style="bold green")
        else:
            print()
            print("─" * 80)
            print("> ", end="")

    # === Processing Pipeline Progress Methods ===

    def print_processing_step(
        self,
        step_num: int,
        total_steps: int,
        step_name: str,
        status: str = "running",
    ) -> None:
        """
        Print a processing step indicator with progress bar.

        Args:
            step_num: Current step number (1-based)
            total_steps: Total number of steps
            step_name: Human-readable name of the current step
            status: Step status - 'running', 'complete', 'error'
        """
        # Create a simple progress bar
        progress_width = 20
        completed = int((step_num - 1) / total_steps * progress_width)
        current = 1 if step_num <= total_steps else 0
        remaining = progress_width - completed - current

        if status == "complete":
            bar = "█" * progress_width
        elif status == "error":
            bar = "█" * completed + "✗" + "░" * remaining
        else:
            bar = "█" * completed + "▶" * current + "░" * remaining

        # Status icon
        icons = {
            "running": "⏳",
            "complete": "✅",
            "error": "❌",
        }
        icon = icons.get(status, "⏳")

        if self.rich_available:
            # Style based on status
            if status == "complete":
                style = "green"
            elif status == "error":
                style = "red"
            else:
                style = "cyan"

            self.console.print(
                f"   [{style}]{icon} [{step_num}/{total_steps}][/{style}] "
                f"[dim]{bar}[/dim] [bold]{step_name}[/bold]"
            )
        else:
            print(f"   {icon} [{step_num}/{total_steps}] {bar} {step_name}")

    def print_processing_pipeline_start(self, filename: str, total_steps: int) -> None:
        """
        Print the start of a processing pipeline.

        Args:
            filename: Name of the file being processed
            total_steps: Total number of processing steps
        """
        if self.rich_available:
            self.console.print()
            self.console.print(
                f"[bold cyan]⚙️  Processing Pipeline[/bold cyan] "
                f"[dim]({total_steps} steps)[/dim]"
            )
            self.console.print(f"   [dim]File:[/dim] [cyan]{filename}[/cyan]")
        else:
            print(f"\n⚙️  Processing Pipeline ({total_steps} steps)")
            print(f"   File: {filename}")

    def print_processing_pipeline_complete(
        self,
        filename: str,  # pylint: disable=unused-argument
        success: bool,
        elapsed_seconds: float,
        patient_name: str = None,
        is_duplicate: bool = False,
    ) -> None:
        """
        Print the completion of a processing pipeline.

        Args:
            filename: Name of the file processed (kept for API consistency)
            success: Whether processing was successful
            elapsed_seconds: Total processing time
            patient_name: Optional patient name for success message
            is_duplicate: Whether this was a duplicate file (skipped)
        """
        if self.rich_available:
            if is_duplicate:
                msg = f"[bold yellow]⚡ Duplicate skipped[/bold yellow] in {elapsed_seconds:.1f}s"
                if patient_name:
                    msg += f" → [cyan]{patient_name}[/cyan] (already processed)"
                self.console.print(msg)
            elif success:
                msg = f"[bold green]✅ Pipeline complete[/bold green] in {elapsed_seconds:.1f}s"
                if patient_name:
                    msg += f" → [cyan]{patient_name}[/cyan]"
                self.console.print(msg)
            else:
                self.console.print(
                    f"[bold red]❌ Pipeline failed[/bold red] after {elapsed_seconds:.1f}s"
                )
        else:
            if is_duplicate:
                msg = f"⚡ Duplicate skipped in {elapsed_seconds:.1f}s"
                if patient_name:
                    msg += f" → {patient_name} (already processed)"
                print(msg)
            elif success:
                msg = f"✅ Pipeline complete in {elapsed_seconds:.1f}s"
                if patient_name:
                    msg += f" → {patient_name}"
                print(msg)
            else:
                print(f"❌ Pipeline failed after {elapsed_seconds:.1f}s")

    # === File Preview Methods ===

    def start_file_preview(
        self, filename: str, max_lines: int = 15, title_prefix: str = "📄"
    ) -> None:
        """
        Start a live streaming file preview window.

        Args:
            filename: Name of the file being generated
            max_lines: Maximum number of lines to show (default: 15)
            title_prefix: Emoji/prefix for the title (default: 📄)
        """
        # CRITICAL: Stop progress indicator if running to prevent overlapping Live displays
        if self.progress.is_running:
            self.stop_progress()

        # Stop any existing preview first to prevent stacking
        if self.file_preview_live is not None:
            try:
                self.file_preview_live.stop()
            except Exception as e:
                logger.debug("Stopping previous file preview failed: %s", e)
            finally:
                self.file_preview_live = None
                # Small delay to ensure display cleanup
                time.sleep(0.1)
                # Ensure we're on a new line after stopping the previous preview
                if self.rich_available:
                    self.console.print()

        # Reset state for new file
        self.file_preview_filename = filename
        self.file_preview_content = ""
        self.file_preview_max_lines = max_lines

        if self.rich_available:
            # DON'T start the live preview here - wait for first content
            pass
        else:
            # For non-rich mode, just print a header
            print(f"\n{title_prefix} Generating {filename}...")
            print("=" * 80)

    def update_file_preview(self, content_chunk: str) -> None:
        """
        Update the live file preview with new content.

        Args:
            content_chunk: New content to append to the preview
        """
        self.file_preview_content += content_chunk

        if self.rich_available:
            # Only process if we have a filename set (preview has been started)
            if not self.file_preview_filename:
                return

            # Check if enough time has passed for throttling
            current_time = time.time()
            time_since_last_update = current_time - self._last_preview_update_time

            # Start the live preview on first content if not already started
            if self.file_preview_live is None and self.file_preview_content:
                preview = self._generate_file_preview_panel("📄")
                self.file_preview_live = Live(
                    preview,
                    console=self.console,
                    refresh_per_second=4,
                    transient=False,  # Keep False to prevent double rendering
                )
                self.file_preview_live.start()
                self._last_preview_update_time = current_time
            elif (
                self.file_preview_live
                and time_since_last_update >= self._preview_update_interval
            ):
                try:
                    # Update existing live display with new content
                    preview = self._generate_file_preview_panel("📄")
                    # Just update, don't force refresh
                    self.file_preview_live.update(preview)
                    self._last_preview_update_time = current_time
                except Exception as e:
                    logger.debug("File preview update failed: %s", e)
        else:
            # For non-rich mode, print new content directly
            print(content_chunk, end="", flush=True)

    def stop_file_preview(self) -> None:
        """Stop the live file preview and show final summary."""
        if self.rich_available:
            # Only stop if it was started
            if self.file_preview_live:
                try:
                    self.file_preview_live.stop()
                except Exception as e:
                    logger.debug("Stopping file preview failed: %s", e)
                finally:
                    self.file_preview_live = None

            # Show completion message only if we generated content
            if self.file_preview_content:
                total_lines = len(self.file_preview_content.splitlines())
                self.console.print(
                    f"[green]✅ Generated {self.file_preview_filename} ({total_lines} lines)[/green]\n"
                )
        else:
            print("\n" + "=" * 80)
            total_lines = len(self.file_preview_content.splitlines())
            print(f"✅ Generated {self.file_preview_filename} ({total_lines} lines)\n")

        # Reset state - IMPORTANT: Clear filename first to prevent updates
        self.file_preview_filename = ""
        self.file_preview_content = ""

    def _generate_file_preview_panel(self, title_prefix: str) -> Panel:
        """
        Generate a Rich Panel with the current file preview content.

        Args:
            title_prefix: Emoji/prefix for the title

        Returns:
            Rich Panel with syntax-highlighted content
        """
        lines = self.file_preview_content.splitlines()
        total_lines = len(lines)

        # Truncate extremely long lines to prevent display issues
        truncated_lines = []
        for line in lines:
            if len(line) > MAX_DISPLAY_LINE_LENGTH:
                truncated_lines.append(line[:MAX_DISPLAY_LINE_LENGTH] + "...")
            else:
                truncated_lines.append(line)

        # Show last N lines
        if total_lines <= self.file_preview_max_lines:
            preview_lines = truncated_lines
            line_info = f"All {total_lines} lines"
        else:
            preview_lines = truncated_lines[-self.file_preview_max_lines :]
            line_info = f"Last {self.file_preview_max_lines} of {total_lines} lines"

        # Determine syntax highlighting
        ext = (
            self.file_preview_filename.split(".")[-1]
            if "." in self.file_preview_filename
            else "txt"
        )
        syntax_map = {
            "py": "python",
            "js": "javascript",
            "ts": "typescript",
            "jsx": "jsx",
            "tsx": "tsx",
            "json": "json",
            "md": "markdown",
            "yml": "yaml",
            "yaml": "yaml",
            "toml": "toml",
            "ini": "ini",
            "sh": "bash",
            "bash": "bash",
            "ps1": "powershell",
            "sql": "sql",
            "html": "html",
            "css": "css",
            "xml": "xml",
            "c": "c",
            "cpp": "cpp",
            "java": "java",
            "go": "go",
            "rs": "rust",
        }
        syntax_lang = syntax_map.get(ext.lower(), "text")

        # Create syntax-highlighted preview
        preview_content = (
            "\n".join(preview_lines) if preview_lines else "[dim]Generating...[/dim]"
        )

        if preview_lines:
            # Calculate starting line number for the preview
            if total_lines <= self.file_preview_max_lines:
                start_line = 1
            else:
                start_line = total_lines - self.file_preview_max_lines + 1

            syntax = Syntax(
                preview_content,
                syntax_lang,
                theme="monokai",
                line_numbers=True,
                start_line=start_line,
                word_wrap=False,  # Prevent line wrapping that causes display issues
            )
        else:
            syntax = preview_content

        return Panel(
            syntax,
            title=f"{title_prefix} {self.file_preview_filename} ({line_info})",
            border_style="cyan",
            padding=(1, 2),
        )


class SilentConsole(TerminalConfirmationMixin, OutputHandler):
    """
    A silent console that suppresses all output for JSON-only mode.
    Provides the same interface as AgentConsole but with no-op methods.
    Implements OutputHandler for silent/suppressed output.

    Silence covers narration, not consent: `gaia chat` runs on this console with
    a real user at the terminal, so confirmation-gated tools still prompt when
    stdin/stdout are a TTY and are denied otherwise (#2210). The unattended
    denial notice is logged rather than printed, so JSON-only output stays clean.
    """

    def __init__(
        self,
        silence_final_answer: bool = False,
        auto_approve_gated_tools: bool = False,
    ):
        """Initialize the silent console.

        Args:
            silence_final_answer: If True, suppress even the final answer (for JSON-only mode)
            auto_approve_gated_tools: Run confirmation-gated tools without asking.
                Unattended harnesses only; every approval is logged.
        """
        self.streaming_buffer = ""  # Maintain compatibility
        self.silence_final_answer = silence_final_answer
        self.auto_approve_gated_tools = auto_approve_gated_tools

    def _show_denial_notice(self, reason: str) -> None:
        """Stay silent — JSON-only output must remain parseable. The denial is
        still logged by ``deny_tool_execution`` and returned to the caller in the
        tool result."""

    # Implementation of OutputHandler abstract methods - all no-ops
    def print_final_answer(
        self,
        answer: str,
        streaming: bool = True,  # pylint: disable=unused-argument
        total_tokens: Optional[int] = None,  # pylint: disable=unused-argument
        ttft_seconds: Optional[float] = None,  # pylint: disable=unused-argument
        tok_per_s: Optional[float] = None,  # pylint: disable=unused-argument
        input_tokens: Optional[int] = None,  # pylint: disable=unused-argument
        cached_tokens: Optional[int] = None,  # pylint: disable=unused-argument
    ) -> None:
        """
        Print the final answer.
        Only suppressed if silence_final_answer is True.

        Args:
            answer: The final answer to display
            streaming: Not used (kept for compatibility)
            total_tokens: Not used here (JSON-only mode has its own stats path)
            ttft_seconds: Not used here (JSON-only mode has its own stats path)
            tok_per_s: Not used here (JSON-only mode has its own stats path)
        """
        if self.silence_final_answer:
            return  # Completely silent

        # Print the final answer directly
        print(f"\n🧠 gaia: {answer}")

    def display_stats(self, stats: Dict[str, Any]) -> None:
        """
        Display stats even in silent mode (since explicitly requested).
        Uses the same Rich table format as AgentConsole.

        Args:
            stats: Dictionary containing performance statistics
        """
        if not stats:
            return

        # Check if we have query-level stats or LLM-level stats
        has_query_stats = any(
            key in stats for key in ["duration", "steps_taken", "total_tokens"]
        )
        has_llm_stats = any(
            key in stats for key in ["time_to_first_token", "tokens_per_second"]
        )

        # Skip if there's no meaningful stats
        if not has_query_stats and not has_llm_stats:
            return

        # Use Rich table format (same as AgentConsole)
        if not RICH_AVAILABLE:
            # Fallback: print plain text stats
            for key, value in stats.items():
                if value is not None:
                    print(f"  {key}: {value}")
            return

        from rich.console import Console
        from rich.panel import Panel
        from rich.table import Table

        console = Console()

        title = "📊 Query Stats" if has_query_stats else "🚀 LLM Performance Stats"
        table = Table(
            title=title,
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("Metric", style="dim")
        table.add_column("Value", justify="right")

        # Add query-level stats (timing and steps)
        if "duration" in stats and stats["duration"] is not None:
            table.add_row("Duration", f"{stats['duration']:.2f}s")

        if "steps_taken" in stats and stats["steps_taken"] is not None:
            table.add_row("Steps", f"{stats['steps_taken']}")

        # Add LLM performance stats (timing)
        if "time_to_first_token" in stats and stats["time_to_first_token"] is not None:
            table.add_row("Time to First Token", f"{stats['time_to_first_token']:.2f}s")

        if "tokens_per_second" in stats and stats["tokens_per_second"] is not None:
            table.add_row("Tokens/Second", f"{stats['tokens_per_second']:.1f}")

        # Add token usage stats (always show in consistent format)
        if "input_tokens" in stats and stats["input_tokens"] is not None:
            table.add_row("Input Tokens", f"{stats['input_tokens']:,}")

        if "output_tokens" in stats and stats["output_tokens"] is not None:
            table.add_row("Output Tokens", f"{stats['output_tokens']:,}")

        if "total_tokens" in stats and stats["total_tokens"] is not None:
            table.add_row("Total Tokens", f"{stats['total_tokens']:,}")

        # Print the table in a panel
        console.print(Panel(table, border_style="blue"))

    # All other abstract methods as no-ops
    def print_processing_start(self, query: str, max_steps: int, model_id: str = None):
        """No-op implementation."""

    def print_step_header(self, step_num: int, step_limit: int):
        """No-op implementation."""

    def print_state_info(self, state_message: str):
        """No-op implementation."""

    def print_thought(self, thought: str):
        """No-op implementation."""

    def print_goal(self, goal: str):
        """No-op implementation."""

    def print_plan(self, plan: List[Any], current_step: int = None):
        """No-op implementation."""

    def print_step_paused(self, description: str):
        """No-op implementation."""

    def print_checklist(self, items: List[Any], current_idx: int):
        """No-op implementation."""

    def print_checklist_reasoning(self, reasoning: str):
        """No-op implementation."""

    def print_command_executing(self, command: str):
        """No-op implementation."""

    def print_tool_usage(self, tool_name: str):
        """No-op implementation."""

    def print_tool_complete(self):
        """No-op implementation."""

    def pretty_print_json(self, data: Dict[str, Any], title: str = None):
        """No-op implementation."""

    def print_error(self, error_message: str, recoverable: bool = False):
        """No-op implementation."""

    def print_warning(self, warning_message: str, key=None, params=None):
        """No-op implementation."""

    def print_info(self, message: str):
        """No-op implementation."""

    def start_progress(self, message: str):
        """No-op implementation."""

    def stop_progress(self):
        """No-op implementation."""

    def pause_progress(self):
        """No-op implementation."""

    def resume_progress(self):
        """No-op implementation."""

    def print_repeated_tool_warning(self):
        """No-op implementation."""

    def print_completion(self, steps_taken: int, steps_limit: int):
        """No-op implementation."""

    def print_success(self, message: str):
        """No-op implementation."""

    def print_file_created(self, filename: str, size: int = 0, extension: str = ""):
        """No-op implementation."""

    def print_file_modified(self, filename: str, size: int = 0):
        """No-op implementation."""

    def print_file_deleted(self, filename: str):
        """No-op implementation."""

    def print_file_moved(self, src_filename: str, dest_filename: str):
        """No-op implementation."""

    def print_model_loading(self, model_name: str):
        """No-op implementation."""

    def print_model_ready(self, model_name: str, already_loaded: bool = False):
        """No-op implementation."""

    def print_extraction_start(self, image_num: int, page_num: int, mime_type: str):
        """No-op implementation."""

    def print_extraction_complete(
        self, chars: int, image_num: int, elapsed_seconds: float, size_kb: float
    ):
        """No-op implementation."""

    def print_ready_for_input(self):
        """No-op implementation."""

    def print_processing_step(
        self, step_num: int, total_steps: int, step_name: str, status: str = "running"
    ):
        """No-op implementation."""

    def print_processing_pipeline_start(self, filename: str, total_steps: int):
        """No-op implementation."""

    def print_processing_pipeline_complete(
        self,
        filename: str,
        success: bool,
        elapsed_seconds: float,
        patient_name: str = None,
        is_duplicate: bool = False,
    ):
        """No-op implementation."""
