# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A conversation with gaiacpp: one ``gaiacpp --stdio`` child, many turns.

The child keeps the conversation, its "always" answers and its model between
queries. Events are the JSON objects gaiacpp writes, passed on unchanged.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

from gaia.gaiacpp_client._binary import (
    PathLike,
    StderrTail,
    common_argv,
    find_gaiacpp,
    native_command,
    own_group_kwargs,
)
from gaia.gaiacpp_client.errors import (
    GaiacppError,
    GaiacppExitedError,
    GaiacppProtocolError,
    GaiacppTimeoutError,
)
from gaia.utils.process_tree import kill_tree

QUERY_KEY = "gaia_query"
CONTROL_KEY = "gaia_control"
DECISION_ALLOW = "allow"
DECISION_DENY = "deny"
DECISION_ALWAYS = "always"
_DECISIONS = frozenset({DECISION_ALLOW, DECISION_DENY, DECISION_ALWAYS})
_TERMINAL = frozenset({"final", "error"})

#: How long gaiacpp gets to write its first status line.
START_TIMEOUT_S = 60.0
#: How long a cancelled turn gets to write its terminal event before the child is stopped.
CANCEL_GRACE_S = 30.0
#: How long the child gets to leave after its stdin closes.
CLOSE_GRACE_S = 10.0

_EOF = object()

ConfirmationHandler = Callable[[Dict[str, Any]], str]


@dataclass(frozen=True)
class Turn:
    """How one query ended.

    ``ok`` is false when gaiacpp ended the turn with an ``error`` event, and
    ``error`` then holds its detail. A cancelled turn is ``ok`` with an empty
    answer, as gaiacpp reports it.
    """

    answer: str
    ok: bool
    error: Optional[str]
    usage: Dict[str, Any]
    events: List[Dict[str, Any]] = field(repr=False)


class Session:
    """One running ``gaiacpp --stdio``.

    *on_confirmation* is called with each ``needs_confirmation`` event and
    returns ``"allow"``, ``"deny"`` or ``"always"``. With none set every
    approval is denied: silence is never taken as a yes.

    *on_question* opts into non-sensitive clarification questions. Return
    text or None to decline. This callback runs synchronously and must
    respect the event's timeout_seconds. A reply grants no permissions.

    A session is started once; after :meth:`close`, make a new one. Not for
    use from several threads at once, except :meth:`cancel`, :meth:`decide`
    and :meth:`close`, which may be called while another thread reads a turn.
    """

    def __init__(
        self,
        *,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        cwd: Optional[PathLike] = None,
        args: Sequence[str] = (),
        env: Optional[Dict[str, str]] = None,
        on_confirmation: Optional[ConfirmationHandler] = None,
        on_question: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None,
        on_device_login: Optional[Callable[[Dict[str, Any]], None]] = None,
        binary: Optional[PathLike] = None,
        start_timeout: float = START_TIMEOUT_S,
    ) -> None:
        self._binary = binary
        self._argv_tail = common_argv(model, base_url, cwd, args)
        self._env = env
        self._on_confirmation = on_confirmation
        self._on_question = on_question
        self._on_device_login = on_device_login
        self._start_timeout = start_timeout
        self._proc: Optional[subprocess.Popen] = None
        self._events: "queue.Queue[Any]" = queue.Queue()
        self._stderr = StderrTail()
        self._stderr_reader: Optional[threading.Thread] = None
        self._write_lock = threading.Lock()
        self._in_turn = False
        self._broken: Optional[str] = None
        self._closed = False
        #: Latest model status, including a confirmed /model change.
        self.info: Dict[str, Any] = {}

    # -- lifecycle ------------------------------------------------------------

    def __enter__(self) -> "Session":
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def start(self) -> Dict[str, Any]:
        """Start gaiacpp and return its first status event.

        Raises:
            GaiacppNotFoundError: no gaiacpp to run.
            GaiacppExitedError: it ended before saying it was ready.
            GaiacppTimeoutError: it said nothing for ``start_timeout`` seconds.
        """
        if self._closed:
            raise GaiacppError("this session is closed; make a new Session")
        if self._proc is not None:
            raise GaiacppError("this session is already started")
        exe = find_gaiacpp(self._binary)
        argv = [str(exe), "--stdio"] + self._argv_tail
        if self._on_question is not None:
            argv.append("--stdio-questions")
        # The caller decides approvals through the session. An inherited
        # unattended shell setting must not bypass the callback.
        argv, env = native_command(
            argv, {"GAIA_AUTO_APPROVE_TOOLS": "0", **(self._env or {})}
        )
        try:
            self._proc = subprocess.Popen(  # pylint: disable=consider-using-with
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                **own_group_kwargs(),
            )
        except OSError as e:
            raise GaiacppError(f"could not start {exe}: {e}") from e
        threading.Thread(
            target=self._read_stdout, args=(self._proc.stdout,), daemon=True
        ).start()
        self._stderr_reader = threading.Thread(
            target=self._stderr.drain, args=(self._proc.stderr,), daemon=True
        )
        self._stderr_reader.start()
        try:
            first = self._next_event(time.monotonic() + self._start_timeout)
        except BaseException:
            # Ctrl+C included: gaiacpp is in its own group and would outlive it.
            self._kill("it did not start")
            raise
        if first.get("type") == "error":
            detail = str(first.get("detail") or "gaiacpp could not start")
            self._kill(detail)
            raise GaiacppExitedError(detail, stderr=self._exit_stderr())
        if first.get("type") != "status":
            self._kill("unexpected startup event")
            raise GaiacppProtocolError("expected a status event at startup")
        self.info = first
        return first

    def close(self) -> None:
        """End the session. Safe to call twice, and after a failure."""
        self._closed = True
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass  # The child already left; there is nothing to close.
        try:
            proc.wait(timeout=CLOSE_GRACE_S)
        except subprocess.TimeoutExpired:
            kill_tree(proc)

    # -- turns ----------------------------------------------------------------

    def ask(self, text: str, *, timeout: Optional[float] = None) -> Turn:
        """Send a query and wait for the turn to end."""
        events = list(self.stream(text, timeout=timeout))
        last = events[-1]
        if last["type"] == "error":
            return Turn("", False, str(last.get("detail") or ""), {}, events)
        usage = last.get("usage")
        return Turn(
            str(last.get("answer") or ""),
            True,
            None,
            usage if isinstance(usage, dict) else {},
            events,
        )

    def stream(
        self, text: str, *, timeout: Optional[float] = None
    ) -> Iterator[Dict[str, Any]]:
        """Send a query and yield its events; the last one is ``final`` or ``error``.

        Approvals are answered through ``on_confirmation`` as they arrive. A
        turn that runs past *timeout* seconds is cancelled; if gaiacpp does not
        end it, the child is stopped.

        Raises:
            GaiacppExitedError: gaiacpp ended mid-turn.
            GaiacppTimeoutError: the turn ran past *timeout* and would not stop.
            GaiacppProtocolError: gaiacpp wrote something that is not an event.
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty string")
        self._require_running()
        return self._turn_events({QUERY_KEY: text}, timeout)

    def _turn_events(
        self,
        message: Dict[str, Any],
        timeout: Optional[float],
        cancelled: Optional[threading.Event] = None,
    ) -> Iterator[Dict[str, Any]]:
        # Nothing is sent until the caller starts reading, so a stream that is
        # never read leaves no turn running.
        if self._in_turn:
            raise GaiacppError(
                "a turn is already running on this session; read it to its end "
                "or cancel it first"
            )
        self._write(message)
        self._in_turn = True
        deadline = None if timeout is None else time.monotonic() + timeout
        timed_out = False
        try:
            if cancelled is not None and cancelled.is_set():
                self.cancel()
            while True:
                try:
                    event = self._next_event(deadline)
                except GaiacppTimeoutError:
                    if timed_out:
                        self._kill("a cancelled turn did not end")
                        raise
                    timed_out = True
                    self.cancel()
                    deadline = time.monotonic() + CANCEL_GRACE_S
                    continue
                if event.get("type") == "status" and event.get("model_id"):
                    self.info = dict(event)
                if (
                    event.get("type") == "status"
                    and event.get("phase") == "device_login"
                ):
                    # The code belongs only on the live display, never in Turn.events or a trace.
                    if self._on_device_login is None:
                        raise GaiacppError(
                            "CLI sign-in needs a live on_device_login callback"
                        )
                    self._on_device_login(event)
                    continue
                if event.get("type") == "needs_input":
                    request_id = event.get("request_id")
                    if not isinstance(request_id, str) or not request_id:
                        raise GaiacppProtocolError("missing question request_id")
                    if event.get("sensitive") is not False:
                        raise GaiacppProtocolError("refusing a sensitive question")
                    value = None
                    if (
                        not timed_out
                        and self._on_question is not None
                        and not (cancelled is not None and cancelled.is_set())
                    ):
                        value = self._on_question(event)
                    if value is not None and (
                        not isinstance(value, str)
                        or not value.strip()
                        or "\x00" in value
                        or len(value.encode("utf-8")) > 8192
                    ):
                        raise ValueError(
                            "on_question must return nonempty text up to 8192 bytes or None"
                        )
                    self._write(
                        {
                            CONTROL_KEY: "question_answer",
                            "request_id": request_id,
                            "value": value,
                        }
                    )
                if event.get("type") == "needs_confirmation":
                    self._answer(event)
                yield event
                if event.get("type") in _TERMINAL:
                    if timed_out:
                        raise GaiacppTimeoutError(
                            f"the turn ran past {timeout} seconds and was cancelled"
                        )
                    return
        finally:
            # A reader that stops early leaves gaiacpp mid-turn; stop that turn
            # so the next query does not read its leftover events.
            still_running = self._in_turn and not self._closed
            self._in_turn = False
            if still_running and not self._turn_ended_cleanly:
                self._abandon_turn()

    # -- controls -------------------------------------------------------------

    def decide(self, confirm_id: str, decision: str) -> None:
        """Answer the approval with *confirm_id*."""
        if decision not in _DECISIONS:
            raise ValueError(f"decision must be one of {sorted(_DECISIONS)}")
        self._write(
            {
                CONTROL_KEY: "tool_decision",
                "decision": decision,
                "confirm_id": confirm_id,
            }
        )

    def cancel(self) -> None:
        """Stop the running turn; it still ends with its one terminal event."""
        self._write({CONTROL_KEY: "cancel"})

    def clear_history(self) -> None:
        """Forget the conversation and its "always" answers."""
        self._write({CONTROL_KEY: "clear_history"})

    def get_tools_info(self) -> Dict[str, Dict[str, Any]]:
        """Read native tool metadata between turns, without prompting the model.

        Approval requirements describe static policy. Runtime checks still apply
        to individual calls, including their arguments and target paths.
        """
        self._require_running()
        if self._in_turn:
            raise GaiacppError("inspect tools only between turns")
        if self.info.get("tool_catalog") is not True:
            raise GaiacppError("update gaiacpp to inspect session tools")
        self._write({CONTROL_KEY: "list_tools"})
        try:
            event = self._next_event(time.monotonic() + self._start_timeout)
        except BaseException:
            self._kill("tool catalog request interrupted")
            raise
        catalog = event.get("tools_info")
        if (
            event["type"] != "status"
            or not isinstance(catalog, dict)
            or any(
                not isinstance(info, dict) or info.get("name") != name
                for name, info in catalog.items()
            )
        ):
            self._kill("unexpected tool catalog response")
            raise GaiacppProtocolError("unexpected response to list_tools")
        return catalog

    def list_tools(self, verbose: bool = True) -> None:
        """Display enabled tools without starting a model turn."""

        def line(value: str) -> str:
            # Descriptions can come from an external MCP server.
            return "".join(c if c.isprintable() else " " for c in value).strip()

        catalog = self.get_tools_info()
        print(f"Enabled tools ({len(catalog)})")
        for name, info in sorted(catalog.items()):
            flags = []
            if info.get("requires_confirmation"):
                flags.append("may ask for approval")
            if not info.get("listed", True):
                flags.append("hidden from model")
            suffix = " [" + ", ".join(flags) + "]" if flags else ""
            print(line(name) + suffix)
            if verbose:
                print("  " + line(info.get("description", "")))
                for key, param in info.get("parameters", {}).items():
                    kind = line(param.get("type", "any"))
                    required = "required" if param.get("required") else "optional"
                    description = line(param.get("description", ""))
                    print(f"  {line(key)} ({kind}, {required}) {description}".rstrip())

    def reindex_file(self, file_path: PathLike) -> None:
        """Refresh a regular file using the engine's document permissions."""
        path = os.fspath(file_path)
        if not isinstance(path, str) or not path or "\0" in path:
            raise ValueError("file_path must be a non-empty text path without NULs")
        self._document_control("reindex_file", path=path)

    def stop_watching(self) -> None:
        """Stop refreshing indexed folders between turns."""
        self._document_control("stop_watching")

    def _document_control(self, verb: str, **fields: str) -> None:
        self._require_running()
        if self._in_turn:
            raise GaiacppError("change document indexing only between turns")
        if self.info.get("document_controls") is not True:
            raise GaiacppError(
                "update gaiacpp and use a local session for document controls"
            )
        self._write({CONTROL_KEY: verb, **fields})
        try:
            event = self._next_event(time.monotonic() + self._start_timeout)
        except BaseException:
            self._kill("document operation did not finish")
            raise
        if (
            event["type"] == "status"
            and event.get("document_control") == verb
            and event.get("path") == fields.get("path")
        ):
            if event.get("ok") is True:
                return
            if event.get("ok") is False and event.get("document_error"):
                raise GaiacppError(str(event["document_error"]))
        self._kill("unexpected document acknowledgement")
        raise GaiacppProtocolError(f"unexpected acknowledgement for {verb}")

    def set_skill(self, name: str, enabled: bool) -> None:
        """Load or unload an installed skill between turns, awaiting acknowledgement."""
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean")
        self._require_running()
        if self._in_turn:
            raise GaiacppError("change skills only between turns")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("skill name must be a non-empty string")
        if self.info.get("skill_controls") is not True:
            raise GaiacppError("update gaiacpp to change skills during a session")
        verb = "load_skill" if enabled else "unload_skill"
        self._write({CONTROL_KEY: verb, "name": name})
        try:
            event = self._next_event(time.monotonic() + self._start_timeout)
        except BaseException:
            self._kill("skill change did not finish")
            raise
        if event.get("skill") == name and event.get("skill_error"):
            raise GaiacppError(str(event["skill_error"]))
        if (
            event["type"] != "status"
            or event.get("skill") != name
            or event.get("loaded") is not enabled
        ):
            self._kill("unexpected skill acknowledgement")
            raise GaiacppProtocolError(f"unexpected acknowledgement for {verb}")

    def set_full_access(self, enabled: bool) -> None:
        """Turn approval prompts off or on from the next tool call."""
        self._set_permission("full_access", enabled)

    def set_accept_edits(self, enabled: bool) -> None:
        """Let file edits inside the working folder run without asking."""
        self._set_permission("accept_edits", enabled)

    def set_workspace(self, enabled: bool) -> None:
        """Allow eligible edits and sandboxed commands in the project, or revoke the grant."""
        self._set_permission("workspace", enabled)

    def _set_permission(self, name: str, enabled: bool) -> None:
        # A string such as "false" is truthy and must never grant permission.
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean")
        if name == "workspace" and name not in self.info.get("permission_modes", ()):
            raise GaiacppError("update gaiacpp to use workspace mode")
        self._write({CONTROL_KEY: name, "enabled": enabled})

    # -- internals ------------------------------------------------------------

    _turn_ended_cleanly = False

    def _answer(self, event: Dict[str, Any]) -> None:
        decision = DECISION_DENY
        confirm_id = str(event.get("confirm_id") or "")
        if event.get("action") == "sign_in_cli" and self._on_device_login is None:
            self.decide(confirm_id, DECISION_DENY)
            return
        if self._on_confirmation is not None:
            try:
                decision = self._on_confirmation(event)
            except BaseException:
                # An approval nobody answered must not stay open: refuse it.
                self.decide(confirm_id, DECISION_DENY)
                raise
            if decision not in _DECISIONS:
                self.decide(confirm_id, DECISION_DENY)
                raise ValueError(
                    f"on_confirmation returned {decision!r}; it must return one "
                    f"of {sorted(_DECISIONS)}. The approval was denied."
                )
        self.decide(confirm_id, decision)

    def _abandon_turn(self) -> None:
        if self._broken:
            return
        try:
            self.cancel()
            deadline = time.monotonic() + CANCEL_GRACE_S
            while self._next_event(deadline).get("type") not in _TERMINAL:
                pass
        except GaiacppError:
            self._kill("an abandoned turn did not end")

    def _require_running(self) -> None:
        if self._broken:
            raise GaiacppExitedError(
                f"this session has ended: {self._broken}", stderr=self._stderr.text()
            )
        if self._closed:
            raise GaiacppExitedError("this session is closed")
        if self._proc is None:
            raise GaiacppError("this session is not started; call start() first")

    def _write(self, message: Dict[str, Any]) -> None:
        self._require_running()
        line = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            # Read once: close() on another thread may clear it at any moment.
            proc = self._proc
            if proc is None:
                raise GaiacppExitedError("this session is closed")
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except (OSError, ValueError) as e:
                self._broken = f"gaiacpp stopped reading: {e}"
                raise GaiacppExitedError(
                    self._broken,
                    returncode=proc.poll(),
                    stderr=self._exit_stderr(),
                ) from e

    def _read_stdout(self, stream) -> None:
        for raw in iter(stream.readline, b""):
            if raw.strip():
                self._events.put(raw)
        self._events.put(_EOF)

    def _next_event(self, deadline: Optional[float]) -> Dict[str, Any]:
        self._turn_ended_cleanly = False
        wait = None if deadline is None else deadline - time.monotonic()
        if wait is not None and wait <= 0:
            raise GaiacppTimeoutError("gaiacpp did not answer in time")
        try:
            raw = self._events.get(timeout=wait)
        except queue.Empty as e:
            raise GaiacppTimeoutError("gaiacpp did not answer in time") from e
        if raw is _EOF:
            self._events.put(_EOF)
            code = self._exit_code()
            self._broken = f"gaiacpp ended (exit code {code})"
            tail = self._exit_stderr()
            raise GaiacppExitedError(
                f"{self._broken} before the turn finished. {tail[-2000:]}".strip(),
                returncode=code,
                stderr=tail,
            )
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            self._kill("it wrote a line that is not JSON")
            raise GaiacppProtocolError(
                f"gaiacpp wrote a line that is not JSON: {raw[:300]!r}"
            ) from e
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            self._kill("it wrote a line that is not an event")
            raise GaiacppProtocolError(
                f"gaiacpp wrote a line that is not an event: {raw[:300]!r}"
            )
        self._turn_ended_cleanly = event["type"] in _TERMINAL
        return event

    def _exit_stderr(self) -> str:
        # A process can exit before its stderr thread gets to run. Bound the
        # wait in case a descendant inherited the write end of the pipe.
        if self._stderr_reader is not None:
            self._stderr_reader.join(timeout=1.0)
        return self._stderr.text()

    def _exit_code(self) -> Optional[int]:
        """The child's exit code once its output has ended; None if it is not known."""
        proc = self._proc
        if proc is None:
            return None
        try:
            return proc.wait(timeout=CLOSE_GRACE_S)
        except subprocess.TimeoutExpired:
            # Its stdout closed but it lives on: it can no longer answer.
            kill_tree(proc)
            return proc.returncode

    def _kill(self, why: str) -> None:
        self._broken = why
        proc = self._proc
        if proc is not None and proc.poll() is None:
            kill_tree(proc)
