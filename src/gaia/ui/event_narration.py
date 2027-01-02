# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Turn machine-shaped agent events into the one line a human wants to read.

The canonical ``/query`` stream (see :mod:`gaia.ui.sse_translation`) carries
``tool_call {tool, args}`` and ``tool_result {tool, data}`` — accurate, and
unreadable. A user watching a two-minute turn should see *what the agent is
doing*, not the harness driving it:

    Checking your installed skills
    Loading skill: github-triage
    Checking git history

This module derives those phrases. At import it needs only its stdlib-only
sibling :mod:`gaia.ui.command_titles`, matching ``sse_translation``'s
dependency-light contract; the memory and shell checks a few phrases need are
imported when called. It unit-tests without Lemonade, a registry, or a running
agent.

Two entry points:

- :func:`derive_narration` — ``tool_call.narration``, a present-tense phrase
  naming the action in the user's terms.
- :func:`derive_preview` — ``tool_result.preview``, a hard-truncated single
  line carrying the outcome plus size/latency.

Design commitments
------------------
- **Never blocks a new tool.** Narration is derived from the tool *name* first
  (``load_skill`` → "Loading skill"), so a tool nobody taught this module still
  gets a user-facing phrase. Curated overrides exist only where the derived
  form reads badly.
- **Never silently empty** (CLAUDE.md, no-silent-fallbacks). Every path returns
  a non-empty, honest phrase. The last-resort form names the tool rather than
  inventing an action or emitting ``""``.
- **Never a raw payload.** Both functions collapse whitespace and hard-truncate,
  so a 40 KB stdout or a nested JSON blob can't blow up a single-line UI.
"""

from __future__ import annotations

import math
import re
from pathlib import PureWindowsPath
from typing import Any, Dict, Mapping, Optional

from gaia.ui.command_titles import command_title

#: ``channel`` value marking an event as harness bookkeeping rather than a
#: description of the user's work. Lives here because the layer that *tags*
#: (``gaia.ui.sse_handler``) and the layer that *filters* (
#: ``gaia.ui.sse_translation``) must agree on it, and a magic string in two
#: files drifts the moment one of them is edited alone.
DEBUG_CHANNEL = "debug"

#: Longest argument fragment embedded in a narration phrase.
_ARG_MAX_CHARS = 80

#: Longest ``tool_result.preview`` line. The front-end renders it on one row.
_PREVIEW_MAX_CHARS = 120

#: An ``error:`` the upstream summary already carries — ``sse_handler`` renders
#: a failed status as ``"<status>: <message>"``, which this module would
#: otherwise prefix a second time.
_LEADING_ERROR = re.compile(r"^error\s*[:\-—]\s*", re.IGNORECASE)

#: ``verb token -> present participle``. Tool names are overwhelmingly
#: ``verb_object`` (``list_skills``, ``read_file``), so conjugating the first
#: token yields a natural phrase for tools this module has never seen.
_VERB_FORMS = {
    "add": "Adding",
    "analyze": "Analyzing",
    "append": "Appending",
    "apply": "Applying",
    "build": "Building",
    "call": "Calling",
    "cancel": "Cancelling",
    "check": "Checking",
    "clear": "Clearing",
    "close": "Closing",
    "compare": "Comparing",
    "convert": "Converting",
    "copy": "Copying",
    "count": "Counting",
    "create": "Creating",
    "delete": "Deleting",
    "describe": "Describing",
    "download": "Downloading",
    "edit": "Editing",
    "execute": "Running",
    "export": "Exporting",
    "extract": "Extracting",
    "fetch": "Fetching",
    "find": "Finding",
    "generate": "Generating",
    "get": "Getting",
    "import": "Importing",
    "index": "Indexing",
    "insert": "Inserting",
    "inspect": "Inspecting",
    "install": "Installing",
    "list": "Listing",
    "load": "Loading",
    "make": "Making",
    "move": "Moving",
    "open": "Opening",
    "parse": "Parsing",
    "pull": "Pulling",
    "push": "Pushing",
    "query": "Querying",
    "read": "Reading",
    "remove": "Removing",
    "rename": "Renaming",
    "render": "Rendering",
    "replace": "Replacing",
    "reply": "Replying",
    "resolve": "Resolving",
    "run": "Running",
    "save": "Saving",
    "scan": "Scanning",
    "search": "Searching",
    "send": "Sending",
    "set": "Setting",
    "show": "Showing",
    "start": "Starting",
    "stop": "Stopping",
    "summarize": "Summarizing",
    "sync": "Syncing",
    "translate": "Translating",
    "update": "Updating",
    "upload": "Uploading",
    "validate": "Validating",
    "verify": "Verifying",
    "view": "Viewing",
    "write": "Writing",
}

#: Argument names that carry the point of the call, most-specific first. The
#: first one present becomes the narration's detail fragment.
_SALIENT_ARG_KEYS = (
    "command",
    "cmd",
    "script",
    "shell_command",
    "query",
    "question",
    "search_query",
    "prompt",
    "url",
    "reason",
    "file_path",
    "filepath",
    "filename",
    "path",
    "file",
    "directory",
    "pattern",
    "skill_name",
    "skill",
    "name",
    "topic",
    "issue_number",
    "issue",
    "number",
    "table",
    "sql",
    "subject",
    "to",
    "text",
    "content",
    "fact",
    "id",
)

#: Tools whose derived phrase reads badly or loses the point. Kept deliberately
#: small — the generic deriver is the contract, this is the exception list.
_NARRATION_OVERRIDES = {
    "trust_project_folder": "Asking to trust this folder",
    "list_skills": "Checking your installed skills",
    "list_directory": "Listing folder contents",
    "browse_directory": "Listing folder",
    "list_indexed_documents": "Checking which documents are indexed",
    "query_documents": "Searching your documents",
    "search_indexed_chunks": "Searching your documents",
    "web_search": "Searching the web",
    "fetch_page": "Reading web page",
    "fetch_webpage": "Reading web page",
    "get_system_info": "Checking this PC",
    "open_url": "Opening link",
    "get_file_preview": "Previewing file",
    "transcribe_media": "Transcribing recording",
    "refine_transcript": "Preparing transcript",
    "analyze_transcript": "Analyzing transcript",
    "export_transcript": "Exporting transcript",
    # The flagship's tools whose names don't open with a verb.
    "answer_question_about_image": "Looking at the image",
    "analyze_image": "Looking at the image",
    "request_user_input": "Asking you a question",
    "update_plan": "Updating the plan",
    "run_python": "Running Python",
    "execute_python_file": "Running a Python file",
    "bookmark": "Bookmarking a folder",
    "tree": "Listing folder tree",
    "file_info": "Getting file info",
    "browser_back": "Going back in the browser",
    "browser_batch": "Running actions in the browser",
    "browser_browse": "Browsing pages in the browser",
    "browser_click": "Clicking in the browser",
    "browser_find": "Finding on the page",
    "browser_login": "Signing in on a website",
    "app_help": "Checking the app guide",
    "browser_open": "Opening a page in the browser",
    "browser_scroll": "Scrolling in the browser",
    "browser_sessions": "Checking browser sign-ins",
    "browser_snapshot": "Reading the page in the browser",
    "browser_tabs": "Checking browser tabs",
    "browser_type": "Typing in the browser",
    "browser_upload": "Uploading files in the browser",
    "browser_wait_for_login": "Waiting for sign-in in browser",
    "capture_skill": "Saving a skill",
    "dictate_document": "Turning a document into audio",
    "drop_table": "Deleting a table",
    "dump_document": "Extracting text",
    "evaluate_retrieval": "Checking search results",
    "forget": "Deleting from memory",
    "forget_everything": "Erasing all memory",
    "notify_desktop": "Showing a notification",
    "rag_status": "Checking your documents",
    "recall": "Recalling memory",
    "remember": "Saving to memory",
    "remember_skill_lesson": "Saving a lesson for a skill",
    "reset_shell_session": "Resetting the terminal",
    "get_shell_state": "Checking the terminal",
    "sign_in_cli": "Signing in to a tool",
    "skill_status": "Checking skills",
    "sleep": "Waiting",
    "take_screenshot": "Taking a screenshot",
    "text_to_speech": "Reading aloud",
    "unload_skill": "Putting away skill",
    "check_cli_setup": "Checking tool setup",
    "install_cli": "Installing tool",
    "search_tools": "Looking up tools",
    "call_tool": "Running a found tool",
    "wait_for_condition": "Waiting for condition",
    "read_terminal": "Watching the terminal",
    "send_terminal_input": "Typing in the terminal",
    "stop_terminal_command": "Stopping the command",
}

#: Substrings marking a tool that shells out. The narration for these MUST
#: carry the actual command — "Running a shell command" tells a user nothing
#: about whether the agent is about to ``ls`` or ``rm -rf``.
_SHELL_TOOL_MARKERS = ("shell", "bash", "terminal", "subprocess", "run_command")

#: Tools whose argument is a long path where only the file's name says anything.
_FILE_NAME_TOOLS = frozenset(
    {
        "transcribe_media",
        "refine_transcript",
        "analyze_transcript",
        "export_transcript",
    }
)

_WHITESPACE_RUN = re.compile(r"\s+")

#: The optional argument a model fills with what a call is for, in a few plain
#: words ("Reading Antigravity's saved chats"). It titles the step and nothing
#: else: the tool ignores it, and the opened step still shows what ran.
STEP_REASON_ARG = "description"

#: Tools that take :data:`STEP_REASON_ARG`. Elsewhere ``description`` can be
#: real content (an event's description), so it is never read as a title.
STEP_REASON_TOOLS = frozenset({"run_shell_command", "run_python", "bash_execute"})

#: Longest model-written title; past it the text is the model's, not a title.
_REASON_MAX_CHARS = 60

#: Control, zero-width and bidi characters: a title can't hide or reorder text.
_HIDDEN_CHARS = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)

#: Memory write tools whose narration and arguments carry privacy or UUID rules.
MEMORY_WRITE_TOOLS = frozenset({"remember", "update_memory", "forget"})

#: Placeholder substituted for private memory text in activity cards and summaries.
PRIVATE_MEMORY_PLACEHOLDER = "[private]"

#: A memory id: the Python agent's UUID, or gaiacpp's "m" plus hex digits.
_MEMORY_ID_RE = re.compile(
    r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|m[0-9a-f]{8,})$",
    re.IGNORECASE,
)


def is_sensitive_memory_args(args: Optional[Mapping[str, Any]]) -> bool:
    """Return True when a memory write marks the entry private."""
    if not isinstance(args, Mapping):
        return False
    raw = args.get("sensitive")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("true", "1", "yes")
    return False


def _looks_like_credential(text: str) -> bool:
    # The same check remember/update_memory use to refuse a secret.
    from gaia.agents.base.memory import MemoryMixin

    return MemoryMixin._looks_like_credential(text)


def is_private_memory_write(
    tool: Optional[str], args: Optional[Mapping[str, Any]]
) -> bool:
    """Return True when a memory write's text must stay off the activity row.

    That is a private entry, a credential the tool refuses, or an
    update_memory that doesn't say the entry is public: an edit keeps the
    stored entry's privacy, which the UI can't see from here.
    """
    if tool not in ("remember", "update_memory") or not isinstance(args, Mapping):
        return False
    if is_sensitive_memory_args(args):
        return True
    texts = [args.get(key) for key in ("fact", "content")]
    if any(isinstance(t, str) and t and _looks_like_credential(t) for t in texts):
        return True
    if tool == "update_memory":
        return str(args.get("sensitive", "")).strip().lower() not in (
            "false",
            "0",
            "no",
        )
    return False


def sanitize_memory_args(tool: Optional[str], args: Dict[str, Any]) -> Dict[str, Any]:
    """Mask private memory text before args enter UI events or turn logs."""
    if not is_private_memory_write(tool, args):
        return args
    masked = dict(args)
    for key in ("fact", "content"):
        if isinstance(masked.get(key), str) and masked[key]:
            masked[key] = PRIVATE_MEMORY_PLACEHOLDER
    return masked


#: What a finished write to a private memory says, in place of the agent's words.
#: gaiacpp says the same (approval_text.cpp) and the Agent UI translates it.
_PRIVATE_MEMORY_SUMMARIES = {
    "remember": "Saved a private memory",
    "update_memory": "Updated a private memory",
    "forget": "Forgot a private memory",
}


def _is_private_memory_result(tool: Optional[str], data: Any) -> bool:
    """Whether the agent says the memory it saved, changed or erased is private."""
    return (
        tool in MEMORY_WRITE_TOOLS
        and isinstance(data, Mapping)
        and data.get("sensitive") is True
    )


def private_memory_summary(
    tool: Optional[str], data: Any, was_private: bool = False
) -> Optional[str]:
    """The line for a finished write whose text must stay hidden, else None.

    *was_private* is :func:`is_private_memory_write` on the call. The stored
    memory's own flag, which the result carries, counts whatever the call said.
    """
    if not isinstance(data, Mapping) or data.get("status") not in (
        "success",
        "stored",
        "updated",
        "removed",
    ):
        return None
    if _is_private_memory_result(tool, data):
        return _PRIVATE_MEMORY_SUMMARIES[tool]
    if not was_private or tool not in ("remember", "update_memory"):
        return None
    # An update that didn't say is only treated as private, not known to be.
    return (
        "Updated the memory"
        if tool == "update_memory"
        else _PRIVATE_MEMORY_SUMMARIES[tool]
    )


def sanitize_memory_result(
    tool: Optional[str], data: Any, was_private: bool = False
) -> Any:
    """Drop echoed private text from a successful private memory write's result."""
    summary = private_memory_summary(tool, data, was_private)
    if summary is None or not isinstance(data.get("message"), str):
        return data
    return {**data, "message": summary}


def private_memory_detail(tool: Optional[str], data: Any) -> Optional[Dict[str, str]]:
    """The masked arguments of a write whose result says the memory is private.

    The call was already shown with its text when it didn't say so itself.
    """
    if tool == "forget" or not _is_private_memory_result(tool, data):
        return None
    return {"fact": PRIVATE_MEMORY_PLACEHOLDER}


def memory_result_narration(tool: Optional[str], data: Any) -> Optional[str]:
    """A memory row's narration once its result says more than the call, else None.

    Both agents send ``erased`` (the text forget removed) or ``sensitive`` (a
    private memory, whose text they never send).
    """
    if tool not in MEMORY_WRITE_TOOLS or not isinstance(data, Mapping):
        return None
    if _is_private_memory_result(tool, data):
        if tool != "forget":
            return derive_narration(tool)
        detail = PRIVATE_MEMORY_PLACEHOLDER
    elif (
        tool == "forget"
        and isinstance(data.get("erased"), str)
        and _collapse(data["erased"])
    ):
        detail = _clip(_collapse(data["erased"]), _ARG_MAX_CHARS)
    else:
        return None
    return f"{_NARRATION_OVERRIDES['forget']}: {detail}"


def _collapse(text: Any) -> str:
    """Flatten any value to a single line of normalized whitespace."""
    return _WHITESPACE_RUN.sub(" ", str(text)).strip()


def _clip(text: str, limit: int) -> str:
    """Hard-truncate to ``limit`` characters, marking the cut with an ellipsis."""
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _clip_arg(text: str, limit: int) -> str:
    """Clip a long argument; a file path keeps its tail, where the file name is."""
    if len(text) > limit and "://" not in text and re.search(r"[\\/]", text):
        if not any(ch.isspace() for ch in text):
            return "…" + text[-(limit - 1) :]
    return _clip(text, limit)


def _is_scalar(value: Any) -> bool:
    # bool is an int subclass; a ``recursive=True`` flag is never the point of a
    # call, so it must not win the salient-argument race against a real value.
    return isinstance(value, (str, int, float)) and not isinstance(value, bool)


def _salient_arg(args: Mapping[str, Any]) -> Optional[str]:
    """Pick the one argument worth showing, as a clipped single line.

    Prefers :data:`_SALIENT_ARG_KEYS` by priority. Falls back to a lone scalar
    argument — with exactly one, it is unambiguously the point of the call. With
    several unrecognized arguments it returns ``None``: a ``k=v, k=v`` dump is
    the noise this module exists to remove.
    """
    for key in _SALIENT_ARG_KEYS:
        value = args.get(key)
        if _is_scalar(value) and _collapse(value):
            return _clip_arg(_collapse(value), _ARG_MAX_CHARS)
    scalars = [v for v in args.values() if _is_scalar(v) and _collapse(v)]
    if len(scalars) == 1:
        return _clip_arg(_collapse(scalars[0]), _ARG_MAX_CHARS)
    return None


def _humanize_tool(tool: str) -> str:
    """Conjugate ``verb_object`` into a present-tense phrase.

    ``list_skills`` → "Listing skills"; ``load_skill`` → "Loading skill". An
    unrecognized leading token is not forced into a verb — ``triage_inbox``
    becomes "Running triage inbox", which is honest about the fact that this
    module only knows the tool's name.
    """
    tokens = [t for t in re.split(r"[_\-.\s]+", tool.strip()) if t]
    if not tokens:
        return "Running a tool"
    verb = _VERB_FORMS.get(tokens[0].lower())
    if verb is None:
        return f"Running {' '.join(tokens).lower()}"
    rest = " ".join(tokens[1:]).lower()
    return f"{verb} {rest}".strip() if rest else verb


def _is_shell_tool(tool: str) -> bool:
    lowered = tool.lower()
    return any(marker in lowered for marker in _SHELL_TOOL_MARKERS)


def _seconds_phrase(value: Any) -> Optional[str]:
    """``12`` -> "12 s", ``2.5`` -> "2.5 s"; None for a missing or bogus duration."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0 or value > 24 * 3600:
        return None
    return f"{value:g} s" if float(value).is_integer() else f"{value:.1f} s"


def _command_only_reads(command: Any) -> bool:
    """Whether the shell tool's own read-only check judges *command* a pure read."""
    if not isinstance(command, str) or not command.strip():
        return False
    # Imported here: the shell tools are heavy, and only a titled command needs them.
    from gaia.agents.tools.shell_tools import line_only_reads

    return line_only_reads(command)


def step_reason(tool: str, args: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The model's few words on what this call is for, made safe to show; None without one.

    Only a command that just reads gets them. Anything that writes, deletes,
    installs or runs code keeps GAIA's own title, so a model can't call
    ``rm -rf ~/Documents`` "Listing files in src".

    Untrusted display text: hidden characters are dropped, whitespace
    collapsed, and the length capped, so it can only ever be a short title.
    """
    if tool not in STEP_REASON_TOOLS or not isinstance(args, Mapping):
        return None
    raw = args.get(STEP_REASON_ARG)
    if not isinstance(raw, str):
        return None
    if not _command_only_reads(args.get("command")):
        return None
    text = _collapse(_HIDDEN_CHARS.sub(" ", raw)).rstrip(".").strip()
    if not text:
        return None
    return _clip(text[:1].upper() + text[1:], _REASON_MAX_CHARS)


def _without_reason(
    tool: str, args: Optional[Mapping[str, Any]]
) -> Optional[Mapping[str, Any]]:
    """*args* minus the model's title, so it can't surface as the call's detail."""
    if tool not in STEP_REASON_TOOLS or not isinstance(args, Mapping):
        return args
    return {k: v for k, v in args.items() if k != STEP_REASON_ARG}


def _audio_narration(tool: str, args: Mapping[str, Any]) -> Optional[str]:
    """Music/SFX generation reads as what is being made and how long."""
    if tool == "list_audio_generation_models":
        return "Checking which audio models are downloaded"
    if tool not in ("generate_music", "generate_sound_effect"):
        return None
    seconds = _seconds_phrase(args.get("duration"))
    if tool == "generate_music":
        base = f"Composing {seconds} of music" if seconds else "Composing music"
    else:
        base = (
            f"Generating a {seconds} sound effect"
            if seconds
            else "Generating a sound effect"
        )
    prompt = args.get("prompt")
    if isinstance(prompt, str) and _collapse(prompt):
        return f"{base}: {_clip(_collapse(prompt), _ARG_MAX_CHARS)}"
    return base


# The line each engine sends when a gated call ran without asking; the Agent UI
# marks that call's step instead of showing the line as a row.
UNASKED_NOTICES = {
    "full_access": "Full access is on, so GAIA didn't ask first.",
    "accept_edits": "Accept edits is on, so GAIA didn't ask first.",
    "workspace_access": "Workspace access is on, so GAIA didn't ask first.",
}


def unasked_notice(mode: str, tool: str, args: Optional[Mapping[str, Any]]) -> str:
    """The line for a call ``mode`` let run without asking, in GAIA's words, never the model's."""
    return (
        f"{UNASKED_NOTICES[mode]} {derive_narration(tool, _without_reason(tool, args))}"
    )


def unasked_mode(message: str) -> Optional[str]:
    """Which mode an unasked-call line names, or None for any other line."""
    for mode, notice in UNASKED_NOTICES.items():
        if message.startswith(notice):
            return None if mode == "workspace_access" else mode
    return None


def derive_narration(tool: str, args: Optional[Mapping[str, Any]] = None) -> str:
    """Return the present-tense phrase for a ``tool_call``.

    Args:
        tool: Registered tool name, e.g. ``load_skill``.
        args: Arguments the agent is calling it with. Only one is ever shown.

    Returns:
        A non-empty, single-line, user-facing phrase. Never a raw payload, never
        ``""`` — an unnamed tool narrates as "Running a tool" rather than
        blocking the event.
    """
    name = _collapse(tool) if tool is not None else ""
    if not name:
        return "Running a tool"
    if not isinstance(args, Mapping):
        args = {}

    audio = _audio_narration(name, args)
    if audio is not None:
        return audio

    reason = step_reason(name, args)
    if reason:
        return reason
    args = _without_reason(name, args)

    if is_private_memory_write(name, args):
        detail = None
    else:
        detail = _salient_arg(args)
        if (
            detail
            and name in ("forget", "update_memory")
            and _MEMORY_ID_RE.match(detail)
        ):
            detail = None
        if detail and name in _FILE_NAME_TOOLS and "://" not in detail:
            detail = PureWindowsPath(detail).name or detail

    override = _NARRATION_OVERRIDES.get(name)
    # What the command does in plain words; the opened step shows the command.
    if override is None and _is_shell_tool(name):
        command = next(
            (
                args[key]
                for key in ("command", "cmd", "script", "shell_command")
                if isinstance(args.get(key), str) and args[key].strip()
            ),
            None,
        )
        return command_title(command) if command else "Running a shell command"

    base = override or _humanize_tool(name)
    return f"{base}: {detail}" if detail else base


def grant_phrase(tool: str, subject: str) -> Optional[str]:
    """What an "always allow" grant covers, in narration's verb: "editing notes.txt".

    ``None`` when the tool's name does not open with a known verb — the caller
    keeps its own label rather than guessing what the tool does.
    """
    head = re.split(r"[_.\s-]+", (tool or "").strip(), maxsplit=1)[0]
    verb = _VERB_FORMS.get(head.lower())
    if verb is None or not subject:
        return None
    return f"{verb.lower()} {subject}"


def tool_phrase(tool: str) -> str:
    """``write_file`` -> "writing file", the tool as a permission question names it."""
    phrase = derive_narration(tool)
    return phrase[:1].lower() + phrase[1:]


# -- tool_result preview ----------------------------------------------------


def _singularize(word: str) -> str:
    """Best-effort English singular for a payload key.

    Covers the shapes that actually appear as result keys (``skills``,
    ``entries``, ``matches``) and deliberately leaves ``status`` / ``analysis``
    alone rather than mangling them into ``statu`` / ``analysi``.
    """
    lowered = word.lower()
    if lowered.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if lowered.endswith(("sses", "shes", "ches", "xes", "zes")):
        return word[:-2]
    if lowered.endswith(("ss", "us", "is")):
        return word
    if lowered.endswith("s") and len(word) > 1:
        return word[:-1]
    return word


def format_count(count: int, noun: str) -> str:
    """``(1, "loaded_skills")`` -> ``"1 loaded skill"``.

    Shared with the SSE handler's summary builder so a count reads the same
    wherever it is produced. Only the final word is singularized, so a
    multi-word key keeps its qualifiers.
    """
    label = noun.replace("_", " ").strip()
    if count == 1 and label:
        head, _, last = label.rpartition(" ")
        label = f"{head} {_singularize(last)}".strip()
    return f"{count} {label}"


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _error_text(payload: Mapping[str, Any]) -> str:
    for key in ("display_message", "error", "message", "detail", "summary"):
        value = payload.get(key)
        if _is_scalar(value) and _collapse(value):
            return _collapse(value)
    return "tool call failed"


def _strip_error_prefix(text: str) -> str:
    """Drop a leading ``error:`` so this module's own prefix isn't doubled."""
    stripped = _LEADING_ERROR.sub("", text, count=1).strip()
    return stripped or text


def _command_head(command_output: Mapping[str, Any]) -> str:
    """One line describing how a shell command ended."""
    return_code = command_output.get("return_code", 0)
    stdout = str(command_output.get("stdout") or "")
    stderr = str(command_output.get("stderr") or "")
    if return_code:
        tail = _collapse(stderr.strip().splitlines()[0]) if stderr.strip() else ""
        return f"exit {return_code}" + (f": {tail}" if tail else "")
    lines = stdout.strip().splitlines()
    if not lines:
        return "exit 0 · no output"
    return f"exit 0 · {len(lines)} line{'s' if len(lines) != 1 else ''}"


def _count_head(payload: Mapping[str, Any]) -> Optional[str]:
    """``{"skills": [...18]}`` → "18 skills"."""
    for key, value in payload.items():
        if isinstance(value, list) and value:
            return format_count(len(value), key)
    count = payload.get("count")
    if isinstance(count, int):
        return format_count(count, "results")
    return None


def _preview_head(payload: Mapping[str, Any]) -> str:
    """The outcome fragment, before size and latency are appended."""
    command_output = payload.get("command_output")
    if isinstance(command_output, Mapping):
        return _command_head(command_output)

    failed = payload.get("success") is False or payload.get("status") == "error"
    if failed:
        return f"error: {_strip_error_prefix(_error_text(payload))}"

    summary = payload.get("summary")
    if _is_scalar(summary) and _collapse(summary):
        text = _collapse(summary)
        # A bare "success" carries no information; prefer a real count if the
        # payload has one, and only fall back to the status word if it doesn't.
        if text.lower() in {"success", "ok", "done", "completed"}:
            return _count_head(payload) or text
        return text

    return _count_head(payload) or "done"


def derive_preview(
    tool: str,
    payload: Optional[Mapping[str, Any]] = None,
    *,
    max_chars: int = _PREVIEW_MAX_CHARS,
) -> str:
    """Return the single-line outcome summary for a ``tool_result``.

    Args:
        tool: The tool that produced this result, used only for the no-payload
            phrasing.
        payload: The source result event — ``summary`` / ``success`` /
            ``latency_ms`` / ``command_output`` are read when present.
        max_chars: Hard ceiling on the returned line.

    Returns:
        A non-empty line such as ``18 skills · 21ms`` or
        ``error: GITHUB_TOKEN not set``. Long outcomes are clipped and annotated
        with the payload size so the user knows something was withheld.
    """
    if not isinstance(payload, Mapping) or not payload:
        return f"{_collapse(tool) or 'tool'} returned no result"

    head = _preview_head(payload)
    parts = [head]

    # Only claim "truncated" when the outcome text itself was cut — the size of
    # the raw payload is meaningless if the user is seeing all of it.
    budget = max_chars
    latency = payload.get("latency_ms")
    latency_note = ""
    if isinstance(latency, (int, float)) and latency >= 0:
        latency_note = f"{round(latency)}ms"
        budget -= len(latency_note) + 3

    if len(head) > budget:
        raw_size = len(str(payload.get("summary") or "")) or len(str(payload))
        size_note = f"{_format_bytes(raw_size)} truncated"
        parts = [_clip(head, max(8, budget - len(size_note) - 3)), size_note]

    if latency_note:
        parts.append(latency_note)
    return " · ".join(parts)


__all__ = [
    "DEBUG_CHANNEL",
    "MEMORY_WRITE_TOOLS",
    "PRIVATE_MEMORY_PLACEHOLDER",
    "STEP_REASON_ARG",
    "STEP_REASON_TOOLS",
    "derive_narration",
    "derive_preview",
    "format_count",
    "grant_phrase",
    "is_private_memory_write",
    "is_sensitive_memory_args",
    "memory_result_narration",
    "private_memory_detail",
    "private_memory_summary",
    "sanitize_memory_args",
    "sanitize_memory_result",
    "step_reason",
    "tool_phrase",
]
