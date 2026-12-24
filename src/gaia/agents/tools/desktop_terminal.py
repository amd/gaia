# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The agent's commands in GAIA desktop's terminal.

GAIA desktop runs each approved command as its own process in the panel's GAIA
tab, where the user can watch it, type into it or stop it, and answers the
agent over its loopback bridge (op ``terminal`` in
``services/browser-pane/bridge-server.cjs``). The agent reaches that bridge
the same way from the backend and from a daemon sidecar, through the
discovery file the desktop app writes, so this works however GAIA is
installed. See docs/plans/desktop-terminal.mdx (Phase 2).
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from gaia.browser._pane_bridge import PROTOCOL, Discovery, PaneUnreachable, discover

logger = logging.getLogger(__name__)

#: How long one bridge read waits. Short, so a Stop in the chat is honoured within a second.
READ_SLICE_SECONDS = 1.0

#: How long typed input is given to draw a reaction before the answer goes back.
INPUT_SETTLE_SECONDS = 1.5

#: Per-call ceiling; a read slice is far shorter.
CALL_TIMEOUT_SECONDS = 15.0

#: Finding the terminal is two quick local calls; a desktop app this slow is not serving.
FIND_TIMEOUT_SECONDS = 3.0

#: A command quiet this long on an unfinished line is waiting for an answer: hand it back now.
PROMPT_QUIET_SECONDS = 2.0

# No proxy, whatever the environment says: the token must never leave this machine.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

#: What GAIA says for each refusal from the desktop app's terminal.
_REFUSALS = {
    "terminal_busy": "{message}",
    "terminal_off": "GAIA desktop is not running GAIA's commands in its terminal.",
    "no_such_run": (
        "That command is no longer running in GAIA's terminal. It has ended, or "
        "GAIA desktop was restarted. Run it again with run_shell_command if it is "
        "still needed."
    ),
    "person_only": (
        "Not typed: this command is about turning computer use on, and only the "
        "user does that. Tell them to use Settings > Safety and privacy > Computer use."
    ),
    "secret_prompt": (
        "Not typed: the command is asking for a secret. GAIA does not type "
        "passwords, codes or keys. Tell the user the command is waiting for them "
        "in the terminal."
    ),
    "not_in_desktop": (
        "This chat is not the one open in GAIA desktop, so its commands can't "
        "start in the terminal. Ask the user to switch back to this chat."
    ),
}


class TerminalRunFailed(RuntimeError):
    """GAIA desktop could not do what was asked; the message says what to do."""

    def __init__(self, message: str, code: str = "", started: bool = False) -> None:
        super().__init__(message)
        self.code = code
        #: The command had started: it may still be running, so it must not be reported as never run.
        self.started = started


@dataclass
class TerminalOutcome:
    """What a command printed since the last answer, and where it stands."""

    output: str = ""
    #: None while it runs, and when it was stopped before exiting.
    exit_code: Optional[int] = None
    #: A Stop, or the user closing its tab, ended it.
    stopped: bool = False
    #: Still going.
    running: bool = False
    #: The line the cursor is on, e.g. a question waiting for an answer.
    last_line: str = ""
    #: Its time limit ran out after it was handed back, and GAIA desktop stopped it.
    timed_out: bool = False


@dataclass(frozen=True)
class LiveRun:
    """This chat's command in the terminal, until GAIA has read how it ended."""

    run_id: str
    display: str
    seconds: float
    #: It has ended; a read returns its exit code and last output.
    ended: bool = False


def _outcome(reply: Dict[str, Any], before: str = "") -> TerminalOutcome:
    return TerminalOutcome(
        output=before + str(reply.get("output") or ""),
        exit_code=reply.get("exitCode"),
        stopped=bool(reply.get("stopped")),
        timed_out=reply.get("timedOut") is True,
        running=reply.get("running") is True,
        last_line=str(reply.get("lastLine") or ""),
    )


class DesktopTerminal:
    """One chat's view of GAIA desktop's terminal."""

    def __init__(
        self,
        disc: Discovery,
        session_id: str,
        *,
        read_slice: float = READ_SLICE_SECONDS,
        input_settle: float = INPUT_SETTLE_SECONDS,
    ) -> None:
        self._disc = disc
        self.session_id = session_id
        self._read_slice = read_slice
        self._input_settle = input_settle

    # ── finding it ───────────────────────────────────────────────────────

    @classmethod
    def find(cls, session_id: Optional[str]) -> Optional["DesktopTerminal"]:
        """GAIA desktop's terminal for *session_id*, or None when there is none to use."""
        return cls.locate(session_id)[0]

    @classmethod
    def locate(
        cls, session_id: Optional[str]
    ) -> Tuple[Optional["DesktopTerminal"], str]:
        """GAIA desktop's terminal for *session_id*, and why there is none.

        None with no reason when the chat is not an Agent UI chat, no desktop
        app runs, or its terminal is switched off for GAIA. None with a reason
        when GAIA desktop is there but did not answer: the caller says so, and
        the command runs hidden, as it does without GAIA desktop.
        """
        if not session_id:
            return None, ""
        try:
            disc = discover()
        except PaneUnreachable as e:
            return None, f"its discovery file could not be read ({e})"
        if disc is None:
            return None, ""
        term = cls(disc, session_id)
        try:
            hello = term._call("hello", {}, timeout=FIND_TIMEOUT_SECONDS)
            if int(hello.get("protocol", -1)) != PROTOCOL or "terminal" not in (
                hello.get("ops") or ()
            ):
                return None, ""
            status = term._call(
                "terminal",
                {"sessionId": session_id, "op": "status"},
                timeout=FIND_TIMEOUT_SECONDS,
            )
        except TerminalRunFailed as e:
            logger.warning("GAIA desktop's terminal did not answer: %s", e)
            return None, str(e)
        if not status.get("enabled"):
            return None, ""
        term.attached = bool(status.get("attached"))
        live = status.get("liveRun")
        term.live = (
            LiveRun(
                str(live["runId"]),
                str(live["display"]),
                float(live["seconds"]),
                live.get("ended") is True,
            )
            if isinstance(live, dict)
            else None
        )
        return term, ""

    attached: bool = False
    live: Optional[LiveRun] = None

    # ── the agent's side ─────────────────────────────────────────────────

    def start(
        self,
        spec: Dict[str, Any],
        timeout: float,
        cancelled: Callable[[], bool],
        background_after: Optional[float] = None,
    ) -> TerminalOutcome:
        """Run *spec* and wait for it.

        Returns when it exits, when a Stop ends it (``stopped``), or, given
        *background_after*, once that many seconds pass with it still going
        (``running``). Raises ``subprocess.TimeoutExpired`` (carrying the output
        so far) when *timeout* runs out, and :class:`TerminalRunFailed` when the
        desktop app could not start it.
        """
        wire = {
            "file": spec["file"],
            "args": spec["args"],
            "env": spec["env"],
            "pathPrepend": spec["path_prepend"],
            "pathAbsoluteOnly": spec["path_absolute_only"],
            "cwd": spec["cwd"],
            "display": spec["display"],
            "timeoutSeconds": timeout,
        }
        run_id = str(self._terminal("run", spec=wire)["runId"])
        try:
            return self._await(run_id, spec, timeout, cancelled, background_after)
        except TerminalRunFailed as e:
            raise TerminalRunFailed(
                f"The command started in GAIA's terminal, but its state is now "
                f"unknown: {e} Check the terminal before running it again.",
                e.code,
                started=True,
            ) from e

    def _await(
        self,
        run_id: str,
        spec: Dict[str, Any],
        timeout: float,
        cancelled: Callable[[], bool],
        background_after: Optional[float],
    ) -> TerminalOutcome:
        started = time.monotonic()
        output = ""
        quiet_since, last_line = started, ""
        while True:
            elapsed = time.monotonic() - started
            if cancelled():
                final = self._terminal("stop", runId=run_id)
                return TerminalOutcome(
                    output + str(final.get("output") or ""), None, True
                )
            if elapsed >= timeout:
                final = self._terminal("stop", runId=run_id)
                raise subprocess.TimeoutExpired(
                    spec.get("display", ""),
                    timeout,
                    output=output + str(final.get("output") or ""),
                )
            reply = self._read(run_id, min(self._read_slice, timeout - elapsed))
            now = _outcome(reply, output)
            if not now.running:
                return now
            if now.output != output or now.last_line != last_line:
                quiet_since, last_line = time.monotonic(), now.last_line
            output = now.output
            if background_after is None:
                continue
            if time.monotonic() - started >= background_after:
                return now
            # Quiet on an unfinished line: it is asking something. Hand it back to answer.
            if (
                now.last_line.strip()
                and time.monotonic() - quiet_since >= PROMPT_QUIET_SECONDS
            ):
                return now

    def read(self, wait: float, cancelled: Callable[[], bool]) -> TerminalOutcome:
        """What this chat's running command printed since the last answer.

        Waits up to *wait* seconds for it to end. A Stop while waiting stops it.
        """
        run_id = self._require_live().run_id
        return self._follow(run_id, wait, cancelled, "")

    def send(self, data: str, cancelled: Callable[[], bool]) -> TerminalOutcome:
        """Type *data* into the running command and return what it printed next."""
        run_id = self._require_live().run_id
        typed = self._terminal("input", runId=run_id, data=data)
        if not typed.get("typed"):
            # It ended before the text arrived; report the end instead.
            return self._follow(run_id, 0, cancelled, "")
        return self._follow(run_id, self._input_settle, cancelled, "")

    def stop(self) -> TerminalOutcome:
        """Stop this chat's running command and return what it printed since the last answer."""
        run_id = self._require_live().run_id
        return _outcome(self._terminal("stop", runId=run_id))

    def reveal(self) -> None:
        """Open the panel on the GAIA tab: the command is waiting for the user."""
        self._terminal("reveal")

    # ── plumbing ─────────────────────────────────────────────────────────

    def _require_live(self) -> LiveRun:
        if self.live is None:
            raise TerminalRunFailed(
                "No command is running in the terminal for this chat. It has "
                "ended or was stopped; run_shell_command starts a new one.",
                "no_such_run",
            )
        return self.live

    def _follow(
        self, run_id: str, wait: float, cancelled: Callable[[], bool], before: str
    ) -> TerminalOutcome:
        started = time.monotonic()
        output = before
        # Only a question that appears during this read ends it early: one the user is
        # already answering (a password) stays quiet for as long as they type.
        changed, quiet_since, last_line = False, started, None
        while True:
            if cancelled():
                final = self._terminal("stop", runId=run_id)
                return TerminalOutcome(
                    output + str(final.get("output") or ""), None, True
                )
            left = wait - (time.monotonic() - started)
            now = _outcome(
                self._read(run_id, max(0.0, min(self._read_slice, left))), output
            )
            if not now.running or left <= self._read_slice:
                return now
            if now.output != output or (
                last_line is not None and now.last_line != last_line
            ):
                changed, quiet_since = True, time.monotonic()
            last_line = now.last_line
            output = now.output
            if (
                changed
                and now.last_line.strip()
                and time.monotonic() - quiet_since >= PROMPT_QUIET_SECONDS
            ):
                return now

    def _read(self, run_id: str, seconds: float) -> Dict[str, Any]:
        return self._terminal("read", runId=run_id, waitMs=int(seconds * 1000))

    def _terminal(self, op: str, **body: Any) -> Dict[str, Any]:
        return self._call("terminal", {"sessionId": self.session_id, "op": op, **body})

    def _call(
        self, op: str, body: Dict[str, Any], timeout: float = CALL_TIMEOUT_SECONDS
    ) -> Dict[str, Any]:
        """POST /v1/<op> to the desktop bridge with its token; refusals raise TerminalRunFailed."""
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._disc.port}/v1/{op}",
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._disc.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise _refusal(e) from e
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TerminalRunFailed(
                "GAIA desktop's terminal did not answer, so the command's state is "
                "unknown. GAIA desktop may have been closed; open the chat in the "
                f"GAIA app and ask again. ({getattr(e, 'reason', e)})",
                "unreachable",
            ) from e


def _refusal(e: urllib.error.HTTPError) -> TerminalRunFailed:
    try:
        err = json.loads(e.read().decode("utf-8"))["error"]
        code, message = str(err["code"]), str(err["message"])
    except (ValueError, KeyError, TypeError):
        return TerminalRunFailed(
            f"GAIA desktop's terminal answered HTTP {e.code} with no reason.",
            "internal",
        )
    text = _REFUSALS.get(code, "GAIA desktop's terminal could not do that: {message}")
    return TerminalRunFailed(text.format(message=message), code)
