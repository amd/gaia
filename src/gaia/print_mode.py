# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia -p``: run the flagship agent once, headless, and print the answer.

The scriptable counterpart of ``claude -p``. stdout carries only the answer
(``--output-format text``), one JSON object (``--output-format json``), or one
JSON line per step then the final record (``--output-format stream-json``);
progress, logs and failure reasons go to stderr. The exit code is 0 when the
turn succeeded and 1 otherwise. ``--quiet`` drops the stderr trace; a failure
still prints its one line there.
"""

from __future__ import annotations

import json
import os
import select
import stat
import sys
import time
from fnmatch import fnmatchcase
from typing import Any, Dict, List, Optional, Sequence

from gaia.logger import get_logger
from gaia.utils.download_tally import DownloadTally

log = get_logger(__name__)

OUTPUT_FORMATS = ("text", "json", "stream-json")

# How long a turn told to stop at its time limit gets to wind down before it is
# abandoned: a model call already sent does not hear the stop.
HARD_STOP_GRACE_S = 5.0

#: Tools ``--no-web`` withholds: GAIA's own tools that search, read or download
#: from the internet, or install from it. The shell and MCP tools stay on.
WEB_TOOL_PATTERNS = (
    "search_web",
    "fetch_page",
    "fetch_webpage",
    "download_file",
    "open_url",
    "browser_*",
    "search_documentation",
    "search_skill_hub",
    "install_skill",
    "install_cli",
    "transcribe_media",
)

#: Added to the request under ``--no-web``: the shell can still reach the
#: internet, so the model is told the rule the withheld tools only imply.
NO_WEB_NOTE = (
    "\n\n[Web access is off for this run. Do not search the web or fetch "
    "pages, repositories or answers through the shell or a script either. "
    "Installing a package the task needs is fine. If the answer needs the "
    "web, say you can't look it up with web access off; don't search this "
    "PC's files for it instead.]"
)

#: Added under ``--no-skills``: without it a model hunted the disk for skills.
NO_SKILLS_NOTE = (
    "\n\n[Skills are off for this run. Do not search the disk for skills to "
    "load; do the task with your other tools, or say you can't. Files the "
    "user names are still fine to read.]"
)

#: Tools ``--no-skills`` withholds, so no skill can be found, loaded or learned.
SKILL_TOOL_PATTERNS = (
    "list_skills",
    "search_skill_hub",
    "install_skill",
    "capture_skill",
    "remove_skill",
    "load_skill",
    "unload_skill",
    "skill_status",
    "remember_skill_lesson",
)

# What `-p` holds when given no text. Not "": an empty $PROMPT in a script must
# be refused, not wait on a stdin that may never close.
READ_STDIN = "\0stdin"


# Matches gaiacpp/piped_input.h limits for text piped beside a prompt.
PIPED_INPUT_MAX_BYTES = 64 * 1024 * 1024
PIPED_FIRST_BYTE_WAIT_S = 3.0

# Windows values from gaiacpp/piped_input.h: GetFileType results, and the
# PeekNamedPipe/ReadFile errors that mean the writing end is closed (EOF).
_WIN_FILE_TYPE_DISK = 1
_WIN_FILE_TYPE_PIPE = 3
_WIN_ERROR_HANDLE_EOF = 38
_WIN_ERROR_BROKEN_PIPE = 109
_WIN_ERROR_PIPE_NOT_CONNECTED = 233
_WIN_PEEK_EOF_ERRORS = frozenset(
    {_WIN_ERROR_BROKEN_PIPE, _WIN_ERROR_PIPE_NOT_CONNECTED}
)
_WIN_READ_EOF_ERRORS = _WIN_PEEK_EOF_ERRORS | {_WIN_ERROR_HANDLE_EOF}

_win32_kernel32_cache: Any = None


def _win32_handle(fd: int) -> Any:
    import msvcrt

    return msvcrt.get_osfhandle(fd)


def _win32_kernel32() -> Any:
    """kernel32 with the prototypes the pipe helpers use, loaded once."""
    global _win32_kernel32_cache
    if _win32_kernel32_cache is None:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.PeekNamedPipe.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_void_p,
        ]
        kernel32.PeekNamedPipe.restype = ctypes.c_int
        kernel32.GetFileType.argtypes = [ctypes.c_void_p]
        kernel32.GetFileType.restype = ctypes.c_ulong
        kernel32.GetFileInformationByHandleEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_ulong,
        ]
        kernel32.GetFileInformationByHandleEx.restype = ctypes.c_int
        _win32_kernel32_cache = kernel32
    return _win32_kernel32_cache


def _win32_file_type(handle: Any) -> int:
    return int(_win32_kernel32().GetFileType(handle))


def _win32_pipe_name(handle: Any) -> str | None:
    """The name of the pipe behind *handle*, or ``None`` when it has none."""
    import ctypes

    class _FileNameInfo(ctypes.Structure):
        _fields_ = [
            ("FileNameLength", ctypes.c_ulong),
            ("FileName", ctypes.c_wchar * 260),
        ]

    info = _FileNameInfo()
    if not _win32_kernel32().GetFileInformationByHandleEx(
        handle,
        2,
        ctypes.byref(info),
        ctypes.sizeof(info),  # FileNameInfo
    ):
        return None
    chars = info.FileNameLength // ctypes.sizeof(ctypes.c_wchar)
    return info.FileName[:chars]


def _is_msys_terminal(handle: Any) -> bool:
    """Whether *handle* is a Git Bash/msys terminal, not a real pipe.

    Such a terminal arrives as a pipe named ``\\msys-<id>-pty...`` (or
    ``cygwin-...``), as in gaiacpp/piped_input.h.
    """
    try:
        name = _win32_pipe_name(handle)
    except (AttributeError, OSError, TypeError, ValueError):
        return False
    return bool(name) and ("msys-" in name or "cygwin-" in name) and "-pty" in name


def _win32_pipe_ready(handle: Any) -> bool:
    """Whether a read on the pipe behind *handle* returns at once.

    ``PeekNamedPipe`` reports bytes waiting without consuming them. A broken
    pipe means the writing end is closed, which gaiacpp counts as ready so
    the read that follows returns the end of the input.
    """
    import ctypes

    waiting = ctypes.c_ulong(0)
    ctypes.set_last_error(0)  # type: ignore[attr-defined]
    if not _win32_kernel32().PeekNamedPipe(
        handle, None, 0, None, ctypes.byref(waiting), None
    ):
        error = ctypes.get_last_error()  # type: ignore[attr-defined]
        if error in _WIN_PEEK_EOF_ERRORS:
            return True
        exc = OSError(error, "PeekNamedPipe failed on standard input")
        exc.winerror = error  # type: ignore[attr-defined]
        raise exc
    return waiting.value > 0


def _pipe_ready(fd: int, timeout_s: float) -> bool:
    """Whether *fd* can be read within *timeout_s*, without blocking in a read.

    ``select`` works only on sockets on Windows, so there the pipe is polled
    with ``PeekNamedPipe`` every ~10ms, as gaiacpp polls it.
    """
    if sys.platform == "win32":
        handle = _win32_handle(fd)
        deadline = time.monotonic() + timeout_s
        while True:
            if _win32_pipe_ready(handle):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
    ready, _, _ = select.select([fd], [], [], timeout_s)
    return bool(ready)


def _stdin_kind(stream: Any) -> str | None:
    """Return ``'file'``, ``'pipe'``, or ``None`` for *stream*."""
    if stream is None:
        return None
    try:
        if stream.isatty():
            return None
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return None
    if sys.platform == "win32":
        # GetFileType, as gaiacpp: a disk is a redirect, a pipe is piped
        # input unless it is really an msys/cygwin terminal, anything else
        # (a console, NUL) is no input at all.
        try:
            handle = _win32_handle(fd)
            file_type = _win32_file_type(handle)
        except (AttributeError, OSError, ValueError):
            return None
        if file_type == _WIN_FILE_TYPE_DISK:
            return "file"
        if file_type == _WIN_FILE_TYPE_PIPE:
            return None if _is_msys_terminal(handle) else "pipe"
        return None
    try:
        mode = os.fstat(fd).st_mode
    except (AttributeError, OSError, ValueError):
        return None
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
        return "pipe"
    return None


def read_piped_input(
    stream: Any = None, *, wait_s: float = PIPED_FIRST_BYTE_WAIT_S
) -> bytes:
    """Read beside a routed prompt once, before starting independent attempts.

    All turns receive the same bytes on stdin. The native agent owns decoding,
    binary rejection, context limits and separation of content from instructions.

    Returns ``b""`` for terminals, ``/dev/null``, in-memory streams without a
    file descriptor, or a pipe that receives no bytes
    within *wait_s* seconds (with a warning to stderr).
    """
    target = sys.stdin if stream is None else stream
    kind = _stdin_kind(target)
    if kind is None:
        return b""
    fd = target.fileno()
    chunks: list[bytes] = []
    total = 0
    deadline = time.monotonic() + wait_s
    while True:
        if kind == "pipe" and total == 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print(
                    f"gaia -p: standard input is open but nothing arrived on it "
                    f"within {wait_s:g} seconds, so the run goes on with the "
                    "prompt alone. If you meant to pipe text in, save it to a "
                    "file first and add `< FILE`.",
                    file=sys.stderr,
                )
                return b""
            try:
                ready = _pipe_ready(fd, min(remaining, 0.05))
            except OSError as exc:
                print(
                    f"gaia -p: standard input could not be read ({exc}), so the "
                    "run goes on with the prompt alone.",
                    file=sys.stderr,
                )
                return b""
            if not ready:
                continue
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            time.sleep(0.01)
            continue
        except OSError as exc:
            # On Windows a closed writing end can surface as a broken-pipe
            # error instead of an empty read; gaiacpp counts that as the end.
            winerror = getattr(exc, "winerror", None)
            if sys.platform == "win32" and winerror in _WIN_READ_EOF_ERRORS:
                break
            if total > 0:
                raise ValueError(
                    f"gaia -p: the piped text was cut short ({exc})."
                ) from exc
            print(
                f"gaia -p: standard input could not be read ({exc}), so the "
                "run goes on with the prompt alone.",
                file=sys.stderr,
            )
            return b""
        if not chunk:
            break
        total += len(chunk)
        if total > PIPED_INPUT_MAX_BYTES:
            limit_mb = PIPED_INPUT_MAX_BYTES >> 20
            raise ValueError(
                f"gaia -p: the piped text is over {limit_mb} MB. Save it to a "
                "file and name the file in the prompt instead."
            )
        chunks.append(chunk)
    return b"".join(chunks)


def read_prompt(prompt: Optional[str]) -> str:
    """The prompt from ``-p``, or from stdin when ``-p`` was given no text."""
    if prompt != READ_STDIN and prompt is not None:
        if not prompt.strip():
            raise ValueError("gaia -p was given an empty prompt.")
        return prompt
    if sys.stdin is None or sys.stdin.isatty():
        raise ValueError(
            'gaia -p needs a prompt: pass it as `gaia -p "<prompt>"` or pipe it '
            'on stdin (`echo "<prompt>" | gaia -p`).'
        )
    stdin_buffer = getattr(sys.stdin, "buffer", None)
    if stdin_buffer is None:
        # Lightweight StringIO-style streams used by callers/tests do not
        # expose the raw byte stream. Real piped stdin does, so production
        # input still follows the explicit UTF-8 path below.
        text = sys.stdin.read()
    else:
        try:
            text = stdin_buffer.read().decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(
                "gaia -p expects piped stdin to be a UTF-8 text file. Save the "
                "prompt as UTF-8 (in Windows PowerShell 5.1: "
                "`Out-File -Encoding utf8`), or pass it as an argument: "
                'gaia -p "<prompt>".'
            ) from exc
    text = text.strip()
    if not text:
        raise ValueError("gaia -p read an empty prompt from stdin.")
    return text


def _cached_tokens(conversation: List[Any]) -> int:
    from gaia.agents.base.agent import _sum_cached_tokens

    return int(_sum_cached_tokens([m for m in conversation if isinstance(m, dict)]))


def _turn_error(result: Dict[str, Any]) -> str:
    """Why a turn did not succeed, from what the agent recorded."""
    if result.get("error"):
        return str(result["error"])
    history = [e for e in result.get("error_history") or [] if isinstance(e, dict)]
    if history:
        return str(history[-1].get("error") or history[-1])
    return f"the turn ended with status '{result.get('status') or 'error'}'"


def summarize(
    result: Dict[str, Any],
    model: Optional[str],
    duration_s: float,
    verbose: bool = False,
) -> Dict[str, Any]:
    """The JSON record ``--output-format json`` prints for one turn."""
    conversation = result.get("conversation") or []
    status = result.get("status") or "error"
    record: Dict[str, Any] = {
        "type": "result",
        "is_error": status != "success",
        "status": status,
        "result": result.get("result") or "",
        "model": model,
        "num_steps": int(result.get("steps_taken") or 0),
        "num_tool_calls": sum(
            1 for m in conversation if isinstance(m, dict) and m.get("role") == "tool"
        ),
        "input_tokens": int(result.get("input_tokens") or 0),
        "cached_tokens": _cached_tokens(conversation),
        "output_tokens": int(result.get("output_tokens") or 0),
        "duration_s": round(duration_s, 2),
        "error_count": int(result.get("error_count") or 0),
    }
    if result.get("time_limit_reached"):
        record["time_limit_reached"] = True
    if result.get("skipped_tools"):
        record["skipped_tools"] = list(result["skipped_tools"])
    if record["is_error"]:
        # The agent words its errors for the TUI; this is a terminal command.
        record["error"] = _cli(_turn_error(result))
        record["result"] = _cli(record["result"])
    if verbose:
        record["conversation"] = conversation
    return record


class PrintModeError(RuntimeError):
    """A refusal worded for the user, printed as it is."""

    #: The exit code a run that ends on this error returns.
    code = 1
    #: The JSON record's ``error_kind``, as gaiacpp's ``-p`` names it.
    kind = "setup"

    def __init__(self, message: str, kind: Optional[str] = None):
        super().__init__(message)
        if kind:
            self.kind = kind


class DownloadStopped(PrintModeError):
    """Ctrl+C during a model download, or at the question before it."""

    code = 130
    kind = "cancelled"


def failure_kind(exc: BaseException, default: str = "setup") -> str:
    """The ``error_kind`` for a run that failed before its turn began.

    Typed by the failure, through the classifier the agent loop uses, never by
    matching the wording of a plain ValueError (a bad flag or input).
    """
    if isinstance(exc, KeyboardInterrupt):
        return "cancelled"
    if isinstance(exc, PrintModeError):
        return exc.kind
    if exc.__class__ is ValueError:
        return default
    from gaia.llm import lemonade_client as lc
    from gaia.llm.providers import lemonade as lp

    if isinstance(
        exc, (lc.LemonadeUnresponsiveError, lc.GaiaLemonadeNotAnsweringError)
    ):
        return "model_unreachable"
    typed = lp.classify_lemonade_exception(exc)
    for types_, kind in (
        ((lp.LemonadeNetworkError, lp.LemonadeEngineStartError), "model_unreachable"),
        (
            (
                lp.LemonadeModelNotFoundError,
                lp.LemonadeUnknownModelError,
                lp.LemonadeCloudModelUnavailableError,
            ),
            "model_missing",
        ),
        ((lp.LemonadeAuthRejectedError,), "auth"),
        ((lp.LemonadeLocalOnlyError,), "refused"),
    ):
        if isinstance(typed, types_):
            return kind
    return default


def configure_console(console: Any, skip_permissions: bool, full_access: bool) -> None:
    """Set a headless console's permissions from the -p flags."""
    console.silence_final_answer = True
    # Headless: without this, a confirmation-gated tool is denied, as in `claude -p`.
    console.auto_approve_gated_tools = skip_permissions or full_access
    # Asked for by name on the command line, as the TUI's /full-access is.
    console.full_access = full_access
    console.approval_surface = "cli"


def with_unattended_refusal(result: Dict[str, Any], console: Any) -> Dict[str, Any]:
    """*result* failed at the tool nobody could approve, as the relayed run ends.

    A tool that succeeded after the denial means the agent worked around it:
    the answer stands, with a line naming the skipped step.
    """
    denial = console.unattended_denial()
    if denial is None or result.get("status") != "success":
        return result
    from gaia.agents.base.console import cli_refusal_message, cli_skipped_step_note

    answer = str(result.get("result") or "").rstrip()
    if answer and console.recovered_from_denial():
        note = cli_skipped_step_note(denial.tool)
        denied_fn = getattr(console, "denied_tools", None)
        skipped = list(denied_fn()) if callable(denied_fn) else []
        if not skipped:
            skipped = [denial.tool]
        return {**result, "result": f"{answer}\n\n{note}", "skipped_tools": skipped}

    refusal = cli_refusal_message(denial.tool)
    return {**result, "status": "error", "result": refusal, "error": refusal}


def _describe(exc: BaseException) -> str:
    """An exception as the user reads it.

    A plain ValueError is a bad flag, setting or input, worded for the user.
    Any other type, its subclasses (a JSON or Unicode decode error) included,
    is unexpected, and its class name helps a bug report.
    """
    if exc.__class__ is ValueError and str(exc):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def _emit_failure(
    output_format: str, message: str, code: int = 1, kind: str = "setup"
) -> int:
    """Report a run that never produced a turn, in the shape stdout promises.

    The stderr line prints even under ``--quiet``: quiet drops the trace, never
    the reason a run failed.
    """
    message = _cli(message)
    if output_format in ("json", "stream-json"):
        print(
            json.dumps(
                {
                    "type": "result",
                    "is_error": True,
                    "status": "error",
                    "error_kind": kind,
                    "result": message,
                    "error": message,
                },
                ensure_ascii=False,
            )
        )
    prefix = "" if message.startswith("gaia -p") else "gaia -p: "
    print(f"❌ {prefix}{message}", file=sys.stderr)
    return code


def run(
    prompt: Optional[str],
    *,
    model: Optional[str] = None,
    output_format: str = "text",
    verbose: bool = False,
    max_steps: Optional[int] = None,
    skip_permissions: bool = False,
    full_access: bool = False,
    base_url: Optional[str] = None,
    attempts: int = 1,
    time_limit: Optional[int] = None,
    disallowed_tools: Sequence[str] = (),
    no_web: bool = False,
    no_skills: bool = False,
    yes: bool = False,
    binary=None,
    quiet: bool = False,
    other_server: bool = False,
) -> int:
    """Run one headless turn and print its result. Returns the exit code.

    With *attempts* > 1, that many independent attempts run first, each in a
    copy of the current folder, and the turn combines their drafts.
    """
    if output_format not in OUTPUT_FORMATS:
        raise ValueError(
            f"Unknown --output-format {output_format!r}; choose one of: "
            f"{', '.join(OUTPUT_FORMATS)}."
        )
    if time_limit and attempts > 1:
        return _emit_failure(
            output_format,
            "--time-limit can't be combined with --attempts yet. Drop one of them.",
            code=2,
        )
    route = settings = None
    try:
        text = read_prompt(prompt)
        # As on a direct launch, the environment overrides a saved hybrid profile.
        model = model or os.environ.get("GAIA_MODEL_ID", "").strip() or None
        # Resolve the server before hybrid picks a model so the classifier,
        # every attempt and the final answer all use the same endpoint.
        if other_server and not base_url:
            from gaia.harness_cli import native_server_from_env

            base_url = native_server_from_env()
        model, route, settings = _route(text, model, base_url, yes, quiet=quiet)
        # Piped material must never participate in routing or become the prompt.
        piped = (
            read_piped_input() if prompt is not None and prompt != READ_STDIN else b""
        )
        if route is not None:
            _model_on_disk(
                model, base_url, setting=_routed_setting(settings, model), yes=yes
            )
        turn = dict(
            binary=binary,
            model=model,
            verbose=verbose,
            max_steps=max_steps,
            skip_permissions=skip_permissions,
            full_access=full_access,
            base_url=base_url,
            disallowed_tools=tuple(disallowed_tools),
            no_web=no_web,
            no_skills=no_skills,
            yes=yes,
            quiet=quiet,
            stream_steps=output_format == "stream-json",
            piped=piped,
            other_server=other_server and route is None,
        )
        record = (
            _run_with_attempts(text, attempts, **turn)
            if attempts > 1
            else _run_turn(text, time_limit=time_limit, **turn)
        )
        if route is not None:
            record["route"] = {
                k: _cli(v) if k in ("fix", "notice") else v
                for k, v in route.as_record().items()
            }
            if record["is_error"] and record.get("error"):
                record["error"] = _cli(
                    _explain_routed(settings, route, record["error"]) or record["error"]
                )
    except KeyboardInterrupt:
        return _emit_failure(output_format, "interrupted", code=130, kind="cancelled")
    except PrintModeError as exc:
        return _emit_failure(output_format, str(exc), code=exc.code, kind=exc.kind)
    except Exception as exc:  # noqa: BLE001 - CLI boundary: report, never a traceback
        # DEBUG, not INFO: the console handler prints INFO, traceback and all.
        log.debug("gaia -p failed", exc_info=True)
        return _emit_failure(
            output_format,
            _explain_routed(settings, route, exc) or _describe(exc),
            kind=failure_kind(exc),
        )

    if output_format in ("json", "stream-json"):
        print(json.dumps(record, ensure_ascii=False))
    elif not record["is_error"] or (
        record["result"] and record["result"] != record.get("error")
    ):
        # A failed turn leaves stdout empty, not one blank line, when it has no
        # answer or its answer is the error, which stderr says once below.
        print(record["result"])
    if record["is_error"]:
        ended = f"the turn ended with status '{record['status']}'"
        error = record.get("error")
        detail = f": {error}" if error and error != ended else ""
        print(f"❌ gaia -p: {ended}{detail}", file=sys.stderr)
        return 1
    return 0


_SUMMED = (
    "num_steps",
    "num_tool_calls",
    "input_tokens",
    "cached_tokens",
    "output_tokens",
)


def _routed_permission_flags(*, skip_permissions: bool, full_access: bool) -> List[str]:
    """Hybrid turns, drafts and merges all require explicit consent.

    Unlike direct native print, routing can choose a different model or run
    multiple independent turns. Both harness spellings keep this restriction.
    """
    if full_access:
        return ["--full-access", "--dangerously-skip-permissions"]
    if not skip_permissions:
        return ["--deny-gated"]
    flags = ["--dangerously-skip-permissions"]
    if not os.getenv("GAIA_ALLOWED_PATHS"):
        flags += ["--allow-dir", "."]
    return flags


def _print_target(
    model: Optional[str], base_url: Optional[str], yes: bool, other_server: bool
):
    """Leave a user-supplied server to the same native client on every attempt."""
    if other_server:
        return model, base_url
    model = _model_on_disk(model, base_url, yes=yes)
    return model, _start_server(model, base_url)


def _run_with_attempts(text: str, attempts: int, **turn: Any) -> Dict[str, Any]:
    """Independent attempts in copies of the folder, then the combining turn here."""
    from gaia.attempts import run_attempts, try_remove

    model, reached = _print_target(
        turn["model"], turn["base_url"], turn["yes"], turn.get("other_server", False)
    )
    turn["model"] = model
    turn["base_url"] = turn["base_url"] or reached
    flags: List[str] = []
    if model:
        flags += ["--model", model]
    if turn["max_steps"]:
        flags += ["--max-steps", str(turn["max_steps"])]
    flags += _routed_permission_flags(
        skip_permissions=turn["skip_permissions"], full_access=turn["full_access"]
    )
    if turn["base_url"]:
        flags += ["--base-url", turn["base_url"]]
    if turn["disallowed_tools"]:
        flags += ["--disallowed-tools", ",".join(turn["disallowed_tools"])]
    if turn["no_web"]:
        flags.append("--no-web")
    if turn["no_skills"]:
        flags.append("--no-skills")
    if not turn.get("quiet"):
        print(f"gaia -p: running {attempts} independent attempts…", file=sys.stderr)
    final_prompt, records, scratch = run_attempts(
        text, attempts, flags, piped=turn.get("piped", b"")
    )
    try:
        record = _run_turn(final_prompt, extra_paths=[str(scratch)], **turn)
    finally:
        try_remove(scratch)
    record["attempts"] = [
        {k: r.get(k) for k in ("is_error", "status", "error", "duration_s", *_SUMMED)}
        for r in records
    ]
    for key in _SUMMED:
        record[key] += sum(int(r.get(key) or 0) for r in records)
    return record


def _route(
    text: str,
    model: Optional[str],
    base_url: Optional[str],
    yes: bool = False,
    *,
    quiet: bool = False,
):
    """``(model to run, route, settings)``: the hybrid router's pick, else
    *model* and two Nones.

    Decided once, before any attempt starts, so every attempt and the final
    turn run on the same model.
    """
    from gaia.llm.hybrid import HybridRouter, is_hybrid_model

    if not is_hybrid_model(_resolve_model(model)):
        return model, None, None
    router = HybridRouter()
    classifier = _model_on_disk(
        router.settings.classifier_model,
        base_url,
        setting="hybrid_classifier_model",
        yes=yes,
    )
    detected = _start_server(classifier, base_url)
    route = router.decide(text, base_url=base_url or detected)
    label = (
        f"{route.kind}, difficulty {route.difficulty}, {route.stakes} stakes"
        if route.classified
        else route.reason
    )
    if not quiet:
        print(
            f"gaia -p: hybrid runs this turn on {route.model} ({label})",
            file=sys.stderr,
        )
    if route.notice:
        print(f"⚠️  gaia -p: {_cli(route.notice)}", file=sys.stderr)
    elif route.fix:
        print(
            f"⚠️  gaia -p: hybrid's classifier failed. To fix: {_cli(route.fix)}",
            file=sys.stderr,
        )
    return route.model, route, router.settings


def _routed_setting(settings: Any, model: str) -> str:
    """The hybrid config key that chose *model*, the turn's routed model."""
    if model == settings.strong_model:
        return "hybrid_strong_model"
    return "hybrid_cheap_model"


def _cli(text: str) -> str:
    """*text* with the apps' advice swapped for the CLI's commands."""
    from gaia.llm.surface_hints import surface_wording

    return surface_wording(text, "cli")


def _explain_routed(settings: Any, route: Any, error: Any) -> Optional[str]:
    """*error* restated with the hybrid setting that chose the turn's model."""
    if route is None:
        return None
    from gaia.llm.hybrid import explain_route_failure

    return explain_route_failure(settings, route.model, error)


def _resolve_model(model: Optional[str]) -> Optional[str]:
    """*model*, else the app's pick, else ``default_model``: ``hybrid`` kept."""
    if model is None:
        from gaia.config import GaiaConfig

        config = GaiaConfig.load()
        model = config.last_model or config.default_model or None
    return model


def _model_on_disk(
    model: Optional[str],
    base_url: Optional[str],
    setting: Optional[str] = None,
    yes: bool = False,
) -> str:
    """The model this run uses, downloaded first when it is not on disk.

    Unset means the model the Agent UI and TUI reopen on. A download is
    confirmed at the terminal first, unless *yes* (``--yes``) agreed to it in
    advance. *setting* names the config key that chose *model*, for the remedy
    when the id is unknown.
    """
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        cloud_model_provider,
        find_model_requirement,
        resolve_chat_model,
    )

    requested = model
    model = model or resolve_chat_model()
    if cloud_model_provider(model):
        return model
    detected_base_url = _start_server(model, base_url, preload=False)
    client = LemonadeClient(base_url=base_url or detected_base_url, verbose=False)
    # A gateway model the catalog leaves out (no or expired token) has nothing to download.
    if client._is_cloud_model(model):  # pylint: disable=protected-access
        return model
    info = client.get_model_info(model)
    # GAIA's own models (a user.* pick, an NPU model) are listed only once pulled.
    if not info["listed"] and find_model_requirement(model) is None:
        raise PrintModeError(
            f"{model} isn't a model the model server knows, so gaia -p can't run "
            f"it. {_unknown_model_remedy(model, requested, setting)}",
            kind="model_missing",
        )
    if not info["downloaded"]:
        _confirm_download(model, info["size_gb"], yes)
        _download_model(client, model, info["size_gb"])
    return model


class _DownloadProgress:
    """Draws a model pull's streamed events on stderr; stdout stays the answer's.

    A terminal gets one bar redrawn in place, anything else a plain line every
    ``LOG_STEP`` percent. Lemonade reports bytes per file, so a model's bytes
    are the files already finished plus the one in flight.
    """

    REDRAW_S = 0.2
    LOG_STEP = 10
    BAR_WIDTH = 24

    def __init__(self, model: str, planned_bytes: int = 0, stream=None, clock=None):
        self.model = model
        self.stream = stream if stream is not None else sys.stderr
        self.live = bool(getattr(self.stream, "isatty", lambda: False)())
        self.bytes_done = 0
        self.bytes_total = planned_bytes
        self._clock = clock or time.monotonic
        self._tally_bytes = DownloadTally(planned_bytes)
        self._drawn_at: Optional[float] = None
        self._next_log = self.LOG_STEP
        self._line_open = False

    def __call__(self, event: Dict[str, Any]) -> None:
        kind = event.get("event")
        if kind == "complete":
            if self._line_open:
                self.bytes_done = self.bytes_total
                self._draw(100)
            self.close()
        if kind != "progress":
            return
        self._tally(event)
        if not self.bytes_total:
            return
        percent = min(100, int(self.bytes_done * 100 / self.bytes_total))
        if not self.live:
            if percent >= self._next_log:
                self._next_log = (percent // self.LOG_STEP + 1) * self.LOG_STEP
                self._write(
                    f"gaia -p: downloading {self.model}: {percent}% "
                    f"({self._sizes()})\n"
                )
            return
        now = self._clock()
        if self._drawn_at is not None and now - self._drawn_at < self.REDRAW_S:
            return
        self._drawn_at = now
        self._draw(percent)

    def _draw(self, percent: int) -> None:
        filled = self.BAR_WIDTH * percent // 100
        bar = "#" * filled + "-" * (self.BAR_WIDTH - filled)
        self._write(f"\r  [{bar}] {percent:3d}%  {self._sizes()}".ljust(60))
        self._line_open = True

    def close(self) -> None:
        """End the bar's line, so what prints next starts on its own."""
        if self._line_open:
            self._line_open = False
            self._write("\n")

    def _tally(self, event: Dict[str, Any]) -> None:
        self._tally_bytes.add(event)
        self.bytes_done = self._tally_bytes.bytes_done
        self.bytes_total = self._tally_bytes.bytes_total

    def _sizes(self) -> str:
        unit, name = (1e9, "GB") if self.bytes_total >= 1e9 else (1e6, "MB")
        return f"{self.bytes_done / unit:.1f} / {self.bytes_total / unit:.1f} {name}"

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()


def _confirm_download(model: str, size_gb: Optional[float], yes: bool) -> None:
    """Ask at the terminal before *model* is downloaded; refuse without a yes.

    The question and its answer use stderr and stdin, so stdout stays the
    answer's. With no terminal to ask at (stdin carries the prompt or is
    redirected, or stderr is), nothing is downloaded: ``--yes`` says yes in
    advance.
    """
    if yes:
        return
    size = f" ({size_gb:.1f} GB)" if size_gb else ""
    missing = f"{model} is not downloaded{size}"
    if not _stream_is_tty(sys.stdin) or not _stream_is_tty(sys.stderr):
        raise PrintModeError(
            f"{missing}, and there is no terminal to ask whether to download "
            "it, so nothing was downloaded. Pass --yes to download it, or "
            "--model with a model you have.",
            kind="model_missing",
        )
    sys.stderr.write(f"gaia -p: {missing}. Download it now? [y/N] ")
    sys.stderr.flush()
    try:
        answer = sys.stdin.readline()
    except KeyboardInterrupt:
        sys.stderr.write("\n")
        raise DownloadStopped(
            f"Nothing was downloaded. Run the command again and answer y to "
            f"download {model}, or pass --yes."
        ) from None
    if not answer:
        sys.stderr.write("\n")  # EOF left the question's line open
    if answer.strip().lower() not in ("y", "yes"):
        raise PrintModeError(
            f"Nothing was downloaded. Run the command again and answer y to "
            f"download {model}, pass --yes to download without being asked, or "
            "pass --model with a model you have.",
            kind="model_missing",
        )


def _stream_is_tty(stream: Any) -> bool:
    return stream is not None and bool(getattr(stream, "isatty", lambda: False)())


def _download_model(client: Any, model: str, size_gb: Optional[float]) -> None:
    """Download *model*, showing progress on stderr."""
    from gaia.llm.lemonade_client import (
        LemonadeClientError,
        ModelDownloadCancelledError,
    )

    size = f" ({size_gb:.1f} GB)" if size_gb else ""
    print(
        f"gaia -p: downloading {model}{size}. Ctrl+C stops the download.",
        file=sys.stderr,
    )
    progress = _DownloadProgress(model, planned_bytes=int((size_gb or 0) * 1e9))
    try:
        client.ensure_model_downloaded(model, show_progress=False, on_progress=progress)
    except (KeyboardInterrupt, ModelDownloadCancelledError) as exc:
        raise DownloadStopped(
            f"Download of {model} stopped. Run the same command again to "
            "continue it."
        ) from exc
    except LemonadeClientError as exc:
        raise PrintModeError(
            str(exc), kind=failure_kind(exc, default="model_missing")
        ) from exc
    finally:
        progress.close()
    print(f"gaia -p: downloaded {model}", file=sys.stderr)


def _unknown_model_remedy(
    model: str, requested: Optional[str], setting: Optional[str] = None
) -> str:
    """What makes the next run work, given where the unknown *model* came from.

    The order is ``--model``, then ``last_model``, then ``default_model``, so a
    remedy that changes a later one does nothing while an earlier one is set.
    """
    from gaia.config import GaiaConfig

    if setting:
        return (
            f"Run `gaia config set {setting} <id>` with a model you have, or "
            "correct the id."
        )
    if requested:
        return "Pass --model with a model you have, or correct the id."
    if GaiaConfig.load().last_model == model:
        return (
            "It is the model the GAIA app last used (`last_model`), which wins "
            "over `default_model`. Pass --model with a model you have, pick "
            "one you have in the GAIA app, run `gaia config set last_model "
            '<id>` (or `gaia config set last_model ""` to use '
            "`default_model`), or correct the id."
        )
    return (
        "Pass --model with a model you have, run `gaia config set "
        "default_model <id>`, or correct the id."
    )


def _start_server(
    model: Optional[str], base_url: Optional[str], preload: bool = True
) -> Optional[str]:
    """Start (or reach) the model server; return the base URL it reported."""
    from gaia.tls import use_os_trust_store

    use_os_trust_store()  # before the first request, which may be HTTPS
    from gaia.cli import initialize_lemonade_for_agent
    from gaia.llm.lemonade_client import LemonadeClientError

    # quiet: stdout is the answer alone, so start-up progress must not reach it.
    try:
        success, detected_base_url = initialize_lemonade_for_agent(
            "chat",
            quiet=True,
            base_url=base_url,
            model=model,
            preload=preload,
            raise_errors=True,
        )
    except LemonadeClientError as exc:
        # It answered and refused (too old, bad key): not a server that is down.
        raise PrintModeError(str(exc), kind=failure_kind(exc)) from exc
    if not success:
        raise PrintModeError(_server_down_message(base_url), kind="model_unreachable")
    return detected_base_url


def _server_down_message(base_url: Optional[str]) -> str:
    """Why the model server is unreachable, for GAIA's own or the user's server."""
    from gaia.llm.lemonade_client import configured_lemonade_url
    from gaia.llm.lemonade_launcher import gaia_runs_lemonade

    chosen = base_url or configured_lemonade_url()
    if chosen and not gaia_runs_lemonade(base_url):
        return (
            f"The model server at {chosen} isn't answering. GAIA doesn't start "
            "a model server at an address you chose, so start it the way you "
            "usually do, then try again."
        )
    return (
        "The model server could not be started. Run `gaia daemon status` for "
        "its state and `gaia init` if Lemonade is not installed."
    )


def _run_turn(
    text: str,
    *,
    model: Optional[str],
    verbose: bool,
    max_steps: Optional[int],
    skip_permissions: bool,
    full_access: bool,
    base_url: Optional[str],
    binary=None,
    extra_paths: Optional[List[str]] = None,
    time_limit: Optional[int] = None,
    disallowed_tools: Sequence[str] = (),
    no_web: bool = False,
    no_skills: bool = False,
    yes: bool = False,
    quiet: bool = False,
    stream_steps: bool = False,
    piped: bytes = b"",
    other_server: bool = False,
) -> Dict[str, Any]:
    from gaia.gaiacpp_client import find_gaiacpp
    from gaia.gaiacpp_client.oneshot import print_inputs, run_record

    binary = find_gaiacpp(binary)
    model, reached = _print_target(model, base_url, yes, other_server)
    fmt = "stream-json" if stream_steps else "json"
    argv = [str(binary), "-p", "--output-format", fmt]
    if model:
        argv += ["--model", model]
    if base_url or reached:
        argv += ["--base-url", base_url or reached]
    if max_steps:
        argv += ["--max-steps", str(max_steps)]
    if time_limit:
        argv += ["--time-limit", str(time_limit)]
    if disallowed_tools:
        argv += ["--disallowed-tools", ",".join(disallowed_tools)]
    if no_web:
        argv.append("--no-web")
    if no_skills:
        argv.append("--no-skills")
    if verbose:
        argv.append("--verbose")
    if quiet:
        argv.append("--quiet")
    if full_access:
        _warn_full_access()
    argv += _routed_permission_flags(
        skip_permissions=skip_permissions, full_access=full_access
    )
    for path in extra_paths or ():
        argv += ["--allow-dir", path]

    def write_step(event):
        print(json.dumps(event, ensure_ascii=False), flush=True)

    with print_inputs(argv, text, piped) as (command, data):
        result = run_record(
            command,
            on_step=write_step if stream_steps else None,
            prompt=data,
            timeout=time_limit + HARD_STOP_GRACE_S if time_limit else None,
        )
    record = result.record
    record.setdefault("is_error", result.exit_code != 0)
    record.setdefault("result", result.answer)
    if record["is_error"] and not record.get("error"):
        record["error"] = (
            result.answer or f"the turn ended with status '{result.status}'"
        )
    return record


def _warn_full_access() -> None:
    log.warning("Full access ENABLED at launch (gaia -p): shell gates off")
    print(
        "⚠️  gaia -p: full access is on — shell guardrails off, paths outside "
        "the current folder granted without asking.",
        file=sys.stderr,
    )


def restrict_tools(
    agent: Any,
    disallowed_tools: Sequence[str],
    *,
    no_web: bool = False,
    no_skills: bool = False,
) -> List[str]:
    """Withhold the tools the -p flags turn off; return the names withheld.

    A ``--disallowed-tools`` pattern that matches no tool is an error. The
    ``--no-web`` and ``--no-skills`` sets withhold whichever of theirs this
    agent has, since a model's feature tier may already leave some out.
    """
    if not (disallowed_tools or no_web or no_skills):
        return []
    patterns = list(disallowed_tools)
    present = set(agent.get_tools_info())
    for wanted, preset in (
        (no_web, WEB_TOOL_PATTERNS),
        (no_skills, SKILL_TOOL_PATTERNS),
    ):
        if wanted:
            patterns += [
                p for p in preset if any(fnmatchcase(name, p) for name in present)
            ]
    if no_skills:
        agent._learned_skills_enabled = False  # pylint: disable=protected-access
    withheld = agent.deny_tools(list(dict.fromkeys(patterns))) if patterns else []
    agent.rebuild_system_prompt()
    return withheld
