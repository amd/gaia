# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Stdio transport for MCP protocol communication via subprocess."""

import collections
import json
import os
import queue
import shlex
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

import psutil

from gaia.env import child_env
from gaia.logger import get_logger
from gaia.tool_cancellation import ToolCancelled, tool_cancelled
from gaia.utils.file_lock import FileLockError, HeldFileLock, acquire_file_lock
from gaia.utils.terminal import windows_hidden_popen_kwargs

from ..redaction import LONGEST_FORM_PER_CHAR, redact, secrets_from_launch
from .base import MCPTransport

logger = get_logger(__name__)

# Operator characters shlex isolates into their own token when unquoted. A
# token made only of these was shell syntax; quoted uses stay inside a larger
# token and are inert under shell=False, so they are left alone.
_SHELL_OPERATOR_CHARS = frozenset(";|&<>()")

# How often a blocked read wakes to check for cancellation.
_POLL_INTERVAL_S = 0.25

# How long connect() watches for an immediate crash, and in how many steps.
_STARTUP_CHECK_S = 0.1
_STARTUP_CHECK_SLICES = 5

# How often a running server's child processes are recorded. A launcher that
# starts a child and exits sooner than this can leave that child behind.
_CHILD_SCAN_S = 0.5
_CHILD_SCAN_MAX_S = 8.0

# The longest stderr line kept, and how much of it is read and cleaned so a
# secret at the cut is still matched whole. The rest of a longer line is read
# and dropped.
_STDERR_LINE_CHARS = 8192

# Lines of server stderr kept for crash diagnostics.
_STDERR_TAIL_LINES = 200

# A tool call ends this much before the agent's own per-tool limit, so the
# error the user sees names the MCP server instead of a generic tool timeout.
_TOOL_CALL_MARGIN_S = 5

# Lines read from the server and not yet consumed. A full queue stops the
# reader, which back-pressures the server instead of growing without bound.
_STDOUT_QUEUE_LINES = 10_000


# How long an ``npx`` launch waits for another one installing the same package,
# and how long a launch given up on mid-install may run on to finish it.
_NPX_INSTALL_WAIT_S = 300.0

_NPX_PROGRAMS = frozenset({"npx", "npx.cmd", "npx.exe", "npx.ps1"})

# Launchers most MCP servers start through, and where to get the runtime that
# provides each one.
_NODE = ("Node.js", "https://nodejs.org")
_UV = ("uv", "https://docs.astral.sh/uv/getting-started/installation/")
_RUNTIME_LAUNCHERS = {
    "npx": _NODE,
    "npm": _NODE,
    "node": _NODE,
    "uvx": _UV,
    "uv": _UV,
}


def _launcher_name(program: str) -> str:
    """The bare launcher name of *program*: no directory, Windows suffix or case."""
    name = os.path.basename(program.rstrip("/\\")).lower()
    stem, ext = os.path.splitext(name)
    return stem if ext in (".cmd", ".exe", ".bat", ".ps1") else name


def npx_package(argv: List[str]) -> Optional[str]:
    """The package an ``npx`` launch runs, or None for any other program."""
    # Either separator: a Windows path names npx.cmd wherever this runs.
    program = argv[0].replace("\\", "/").rsplit("/", 1)[-1] if argv else ""
    if program.lower() not in _NPX_PROGRAMS:
        return None
    args = argv[1:]
    for i, arg in enumerate(args):
        if arg.startswith("--package="):
            return arg.split("=", 1)[1] or None
        if arg in ("-p", "--package"):
            return args[i + 1] if i + 1 < len(args) else None
        if not arg.startswith("-"):
            return arg
    return None


def _npx_lock_target(package: str) -> str:
    from gaia.home import machine_home

    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in package)
    return str(machine_home() / "mcp" / "npx" / safe)


def tool_call_timeout() -> float:
    """Seconds a ``tools/call`` may wait: the agent's per-tool limit, less a margin."""
    # Imported here: gaia.agents imports gaia.mcp, not the other way round.
    from gaia.agents.base.agent import tool_execution_timeout

    return max(tool_execution_timeout() - _TOOL_CALL_MARGIN_S, 1.0)


# JSON-RPC "method not found": the reply to a request this client can't serve.
_METHOD_NOT_FOUND = -32601

_EOF = object()

_FIX_HINT = (
    'Split the program from its arguments instead: {"command": "npx", '
    '"args": ["-y", "@scope/server"]}. See docs/spec/mcp-client.mdx.'
)


def _split_command_string(command: str) -> List[str]:
    """Split a single-string server command into an argv list.

    Args:
        command: Full command line, e.g. ``"npx -y @scope/server"``.

    Returns:
        List[str]: argv tokens, program first, with ``~`` and environment
        variables expanded the way the shell used to expand them.

    Raises:
        ValueError: If the string is blank, unparseable, or carries shell
            syntax that would no longer be interpreted.
    """
    # Windows: double the backslashes so POSIX quoting rules apply without
    # eating path separators. Matches what CommandLineToArgvW would produce.
    raw = command.replace("\\", "\\\\") if os.name == "nt" else command

    lexer = shlex.shlex(raw, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError as exc:
        raise ValueError(
            f"MCP server command could not be parsed ({exc}). "
            f"Check for unbalanced quotes. {_FIX_HINT}"
        ) from exc

    if not tokens:
        raise ValueError(
            "MCP server command is empty. Set 'command' to the "
            f'program to run, e.g. "npx". {_FIX_HINT}'
        )

    for token in tokens:
        # A backtick never forms its own token, so quoting state is already
        # lost here — reject it anywhere in the string rather than guess.
        if set(token) <= _SHELL_OPERATOR_CHARS or "`" in token:
            raise ValueError(
                "MCP server command contains shell syntax (; | & < > ( ) or a "
                "backtick). GAIA launches MCP servers without a shell, so this "
                "would be passed through as literal text rather than interpreted. "
                f"{_FIX_HINT}"
            )

    # The shell used to expand these; do it here so existing configs using
    # ~ or $VAR/%VAR% keep resolving instead of reaching the child literally.
    return [os.path.expandvars(os.path.expanduser(token)) for token in tokens]


def _program_token(command: str) -> str:
    """The first token of a command line, tokenized as ``_split_command_string`` does.

    No validation or expansion: this only names the program in an error.
    """
    raw = command.replace("\\", "\\\\") if os.name == "nt" else command
    lexer = shlex.shlex(raw, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return next(iter(lexer), "")
    except ValueError:
        return ""


class StdioTransport(MCPTransport):
    """Stdio-based transport using subprocess for MCP servers.

    This transport launches MCP servers as subprocesses and communicates
    via stdin/stdout using JSON-RPC messages.

    Servers are always launched with ``shell=False``. Two input shapes are
    accepted:

    1. Legacy: a single command string (e.g. ``"npx -y server"``), tokenized
       here into an argv list rather than handed to a shell.
    2. Modern: ``command`` plus an ``args`` list (matches the Anthropic format).

    Args:
        command: Base command to start the MCP server (e.g., "npx" or "python")
        args: Optional list of arguments (e.g., ["-y", "@modelcontextprotocol/server-github"])
        env: Extra variables for the server, overlaid on the child environment
        timeout: Seconds to wait for each reply (default: 30). A server that
            stays silent that long raises ``TimeoutError``.
        debug: Enable debug logging (default: False)
        name: The server's configured name, used in errors
    """

    def __init__(
        self,
        command: str,
        args: Optional[List[str]] = None,
        env: Optional[Dict[str, str]] = None,
        timeout: int = 30,
        debug: bool = False,
        name: Optional[str] = None,
    ):
        self.name = name
        self._label: Optional[str] = None
        self.command = command
        self.args = args
        self.env = env
        self.timeout = timeout
        self.debug = debug
        self._process: Optional[subprocess.Popen] = None
        self._request_id = 0
        # One request in flight at a time: replies are read off a shared pipe.
        self._request_lock = threading.Lock()
        self._stdout_lines: Optional[queue.Queue] = None
        self._stderr_tail: Optional[collections.deque] = None
        self._stderr_reader: Optional[threading.Thread] = None
        #: Descendants seen so far, by PID, so a dead parent's are still found.
        self._children: Dict[int, "psutil.Process"] = {}
        #: The server process as psutil sees it; None when it cannot be
        #: inspected after launch.
        self._ps_server: Optional["psutil.Process"] = None
        self._secret_values: Optional[List[str]] = None
        #: Held from an ``npx`` launch until the server first answers or exits,
        #: so two first starts never install one package into npx's cache at once.
        self._install_lock: Optional[HeldFileLock] = None
        self._npx_package: Optional[str] = None
        #: The package of the last ``npx`` launch whose process died at startup.
        self.died_installing: Optional[str] = None

    @property
    def label(self) -> str:
        """The server's configured name and executable, for errors.

        The executable is shown only once it resolves to a real file, by its
        file name; anything else from the command shows as ``?``.
        """
        if self._label is None:
            program = self.command if self.args else _program_token(self.command)
            executable = "?"
            if program and (os.path.isfile(program) or shutil.which(program)):
                executable = os.path.basename(program.rstrip("/\\")) or "?"
            self._label = f"{self.name} ({executable})" if self.name else executable
        return self._label

    def _secrets(self) -> List[str]:
        """The known secret values in this server's launch config, longest first.

        Computed once: the launch config doesn't change while the server runs.
        See ``redaction.secrets_from_launch`` for exactly what counts.
        """
        if self._secret_values is None:
            try:
                tokens = _split_command_string(self.command)
            except ValueError:
                tokens = self.command.split()
            self._secret_values = secrets_from_launch(
                [*tokens, *(self.args or [])], self.env
            )
        return self._secret_values

    def redact(self, text: str) -> str:
        """*text* from the server with this server's known secrets removed.

        The contract: GAIA's own messages never include a server's command,
        arguments or env; text a server sends back is cleaned of exactly the
        known secret values ``_secrets`` lists, in every form they can arrive
        in, and of nothing else. Debug logs of raw traffic (``debug=True``)
        can still hold other server output.
        """
        return redact(text, self._secrets())

    def _clean(self, text: str, limit: int) -> str:
        """The first *limit* characters of *text*, with every secret redacted."""
        return redact(text, self._secrets(), limit)

    @property
    def _stderr_window(self) -> int:
        """Characters of a stderr line read at once: the kept part, plus room
        for the longest form any secret can be written in to end past it."""
        longest = max((len(secret) for secret in self._secrets()), default=0)
        return _STDERR_LINE_CHARS + max(4096, LONGEST_FORM_PER_CHAR * longest)

    def redact_value(self, value: Any) -> Any:
        """*value* (a decoded reply) with every string in it redacted, keys too.

        Cleaned before it is serialized, so a secret is matched as decoded
        text rather than through JSON escaping.
        """
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, dict):
            return {
                (self.redact(k) if isinstance(k, str) else k): self.redact_value(v)
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self.redact_value(v) for v in value]
        return value

    def _start_readers(self) -> None:
        """Drain stdout into a queue and stderr into a tail buffer.

        Reads on a pipe can't time out, so they happen on daemon threads and
        ``send_request`` waits on the queue instead. Draining stderr also stops
        a chatty server from filling the pipe and blocking mid-write.
        """
        self._stdout_lines = queue.Queue(maxsize=_STDOUT_QUEUE_LINES)
        self._stderr_tail = collections.deque(maxlen=_STDERR_TAIL_LINES)
        threading.Thread(
            target=self._pump_stdout,
            args=(self._process.stdout, self._stdout_lines),
            name=f"mcp-stdout:{self._process.pid}",
            daemon=True,
        ).start()
        self._stderr_reader = threading.Thread(
            target=self._pump_stderr,
            args=(self._process.stderr, self._stderr_tail),
            name=f"mcp-stderr:{self._process.pid}",
            daemon=True,
        )
        self._stderr_reader.start()
        threading.Thread(
            target=self._watch_children,
            args=(self._process,),
            name=f"mcp-children:{self._process.pid}",
            daemon=True,
        ).start()

    def _watch_children(self, proc: subprocess.Popen) -> None:
        # Once the parent exits, POSIX re-parents its children and they can no
        # longer be found from it, so they are recorded while it runs.
        # A scan walks the whole process table, so it backs off once the
        # server's tree has settled and speeds up again when it changes.
        server = self._ps_server
        interval = _CHILD_SCAN_S
        while self._process is proc and server is not None and server.is_running():
            known = len(self._children)
            self._track_children()
            changed = len(self._children) != known
            interval = (
                _CHILD_SCAN_S if changed else min(interval * 2, _CHILD_SCAN_MAX_S)
            )
            time.sleep(interval)

    @staticmethod
    def _discard_rest_of_line(stream) -> None:
        """Read through the next newline without keeping any of it."""
        while True:
            part = stream.readline(65536)
            if not isinstance(part, str) or not part or part.endswith("\n"):
                return

    @staticmethod
    def _pump_stdout(stream, lines: queue.Queue) -> None:
        try:
            while True:
                line = stream.readline()
                if not isinstance(line, str) or not line:
                    break
                lines.put(line)
        except (OSError, ValueError) as e:
            logger.debug("MCP server stdout closed: %s", e)
        finally:
            lines.put(_EOF)

    def _pump_stderr(self, stream, tail: collections.deque) -> None:
        try:
            while True:
                # Bounded: a server writing endlessly without a newline must
                # not grow GAIA's memory with it.
                window = self._stderr_window
                line = stream.readline(window)
                if not isinstance(line, str) or not line:
                    return
                ended = line.endswith("\n")
                if not ended and len(line) >= window:
                    self._discard_rest_of_line(stream)
                body = line[:-1] if ended else line
                # The original is cut, not the cleaned text: a secret across
                # the cut is still matched whole, within the window.
                kept = self._clean(body, _STDERR_LINE_CHARS)
                if len(body) > _STDERR_LINE_CHARS or not (ended or len(line) < window):
                    kept += " [line cut]"
                tail.append(kept + "\n")
        except (OSError, ValueError) as e:
            logger.debug("MCP server stderr closed: %s", e)

    def _build_argv(self) -> List[str]:
        """Resolve this transport's command into an argv list for ``shell=False``.

        Returns:
            List[str]: Program path (resolved via PATH when possible) plus args.

        Raises:
            ValueError: If a single-string command cannot be tokenized safely, or
                its launcher (``npx``, ``uvx``, ...) is not installed.
        """
        if self.args:
            program, extra = self.command, list(self.args)
        else:
            tokens = _split_command_string(self.command)
            program, extra = tokens[0], tokens[1:]

        # Resolve via PATH (handles Windows .cmd/.bat extensions). Keep this —
        # Popen needs the .cmd suffix to launch npx-style shims with shell=False.
        resolved = shutil.which(program)
        if resolved is None:
            launcher = _launcher_name(program)
            runtime = _RUNTIME_LAUNCHERS.get(launcher)
            # A PATH in the server's own env counts: POSIX Popen searches it.
            server_path = next(
                (v for k, v in (self.env or {}).items() if k.upper() == "PATH"),
                None,
            )
            if runtime is not None and not (
                server_path and shutil.which(program, path=server_path)
            ):
                name, url = runtime
                raise ValueError(
                    f"MCP server '{self.name or launcher}' needs {name} to start, "
                    f"but '{launcher}' was not found on PATH. Install {name} from "
                    f"{url}, then restart GAIA and try again."
                )
        return [resolved or program] + extra

    def connect(self) -> bool:
        """Launch the MCP server subprocess.

        Returns:
            bool: True if process started successfully

        Raises:
            ValueError: If the configured command cannot be tokenized safely.
            RuntimeError: If the process dies immediately after launch.
        """
        if self._process is not None:
            logger.warning("Transport already connected")
            return True

        # Built outside the try so a bad command surfaces as an actionable
        # ValueError instead of a bare "failed to start" False.
        argv = self._build_argv()
        package = self._npx_package = npx_package(argv)
        self.died_installing = None
        if package is not None:
            self._take_install_lock(package)

        try:
            if self.debug:
                logger.debug("Starting MCP server '%s'", self.label)

            # Never None: an inherited environment would carry GAIA's own
            # credentials into the server.
            merged_env = child_env(self.env)

            self._process = subprocess.Popen(
                argv,
                shell=False,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
                env=merged_env,
                # close_fds=False lets Python use posix_spawn instead of
                # fork+exec.  fork() in a process that has background C
                # threads (e.g. after loading native extensions via
                # LemonadeManager) crashes the child with SIGSEGV on macOS.
                close_fds=False,
                **windows_hidden_popen_kwargs(),
            )

            logger.debug(f"MCP server process started (PID: {self._process.pid})")

            self._ps_server = self._own_process(self._process.pid)
            self._start_readers()

            # Brief pause to catch immediate crashes (e.g. missing binary, SIGSEGV
            # on load), recording children as it goes: a launcher that dies in
            # this window must still have them stopped.
            for _ in range(_STARTUP_CHECK_SLICES):
                self._track_children()
                time.sleep(_STARTUP_CHECK_S / _STARTUP_CHECK_SLICES)
            if self._process.poll() is not None:
                error = self._process_died_error()
                self._process = None
                self.died_installing = package
                raise error

            return True

        except RuntimeError:
            # Propagate crash diagnostics (from early death detection) to
            # caller, and "can't start new thread" from the readers.
            self._abandon_launch()
            raise
        except Exception as e:
            # The exception's text can name the program; its type cannot.
            logger.error(
                "Failed to start MCP server '%s': %s (errno %s)",
                self.label,
                type(e).__name__,
                getattr(e, "errno", None),
            )
            self._abandon_launch()
            return False

    def _take_install_lock(self, package: str) -> None:
        """Wait for any other launch still installing *package* through npx.

        Raises:
            RuntimeError: That install has run past ``_NPX_INSTALL_WAIT_S``, or
                the lock could not be taken.
        """
        target = _npx_lock_target(package)
        try:
            self._install_lock = acquire_file_lock(target, timeout=_NPX_INSTALL_WAIT_S)
        except FileLockError as e:
            raise RuntimeError(
                f"MCP server '{self.label}' could not start: another start is still "
                f"installing {package} through npx ({e}). Try again once it finishes."
            ) from e

    def _release_install_lock(self) -> None:
        held, self._install_lock = self._install_lock, None
        if held is not None:
            held.release()

    def _finish_install_then_stop(self, proc: subprocess.Popen) -> None:
        """Let an ``npx`` launch given up on mid-install finish, then stop it.

        Killing npx while it unpacks leaves the package in its cache without
        the command it runs, and every later start fails on that copy. With its
        input closed the server exits once it starts.
        """
        held, self._install_lock = self._install_lock, None
        try:
            proc.stdin.close()
        except (OSError, ValueError) as e:
            logger.debug("MCP server '%s' stdin already closed: %s", self.label, e)
        children = dict(self._children)

        def _wait() -> None:
            try:
                proc.wait(timeout=_NPX_INSTALL_WAIT_S)
            except subprocess.TimeoutExpired:
                logger.warning(
                    "MCP server '%s' was still starting %.0fs after it was given up "
                    "on; stopping it.",
                    self.label,
                    _NPX_INSTALL_WAIT_S,
                )
                for child in children.values():
                    try:
                        if child.is_running():
                            child.kill()
                    except psutil.Error as e:
                        logger.debug(
                            "MCP server child %s already gone: %s", child.pid, e
                        )
                proc.kill()
                proc.wait()
            finally:
                if held is not None:
                    held.release()

        threading.Thread(
            target=_wait, name=f"mcp-npx-install:{proc.pid}", daemon=True
        ).start()

    def _abandon_launch(self) -> None:
        """Stop a server whose launch failed after Popen, so none runs unread."""
        proc, self._process = self._process, None
        self._stop_children()
        self._release_install_lock()
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.kill()
            proc.wait(timeout=5)
        except (OSError, subprocess.SubprocessError) as e:
            logger.warning(
                "Could not stop MCP server '%s' after a failed start: %s",
                self.label,
                e,
            )

    def disconnect(self) -> None:
        """Terminate the MCP server subprocess."""
        if self._process is None:
            self._release_install_lock()
            return

        if self._install_lock is not None and self._process.poll() is None:
            # Never answered: npx may still be installing the package.
            proc, self._process = self._process, None
            self._finish_install_then_stop(proc)
            return

        try:
            logger.debug(f"Terminating MCP server process (PID: {self._process.pid})")

            # If process already died, capture stderr for diagnostics
            if self._process.poll() is not None:
                stderr = self._read_stderr()
                if stderr:
                    logger.debug(
                        "Server stderr before disconnect:\n%s", self.redact(stderr)
                    )

            # npx and uvx run the real server as a child, which terminate()
            # alone would leave running, holding our pipes open.
            self._stop_children()
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning("Process did not terminate, killing...")
                self._process.kill()
                self._process.wait()

            logger.debug("MCP server process terminated")

        except Exception as e:
            logger.error(
                "Error disconnecting MCP server '%s': %s", self.label, type(e).__name__
            )

        finally:
            self._process = None
            self._release_install_lock()

    @staticmethod
    def _own_process(pid: Any) -> Optional["psutil.Process"]:
        """Return a just-launched child process when psutil can inspect its PID.

        ``Popen`` retains the child until it is reaped, so this PID cannot be
        recycled while the transport still owns that launch.
        """
        if not isinstance(pid, int):
            return None
        try:
            return psutil.Process(pid)
        except psutil.Error as e:
            logger.debug("MCP server PID %s not visible to psutil: %s", pid, e)
            return None

    def _track_children(self) -> None:
        """Remember the processes the server has started so far.

        ``npx`` and ``uvx`` run the real server as a child. Remembering them
        lets disconnect() stop them even after the parent has exited, when
        its tree can no longer be walked.
        """
        server = self._ps_server
        if server is None:
            return
        try:
            children = server.children(recursive=True)
        except psutil.Error as e:
            logger.debug("Could not list MCP server '%s' children: %s", self.label, e)
            return
        for child in children:
            self._children.setdefault(child.pid, child)

    def _stop_children(self) -> None:
        """Stop every process the server started, before stopping the server."""
        # Only processes seen as the server's own descendants: finding orphans
        # by parent PID could hit another program once the OS reuses that PID.
        self._track_children()
        survivors = []
        for child in list(self._children.values()):
            try:
                # is_running() also checks create time, so a reused PID is spared.
                if child.is_running():
                    child.terminate()
                    survivors.append(child)
            except psutil.Error as e:
                logger.debug("MCP server child %s already gone: %s", child.pid, e)
        _, alive = psutil.wait_procs(survivors, timeout=3)
        for child in alive:
            try:
                child.kill()
            except psutil.Error as e:
                logger.warning(
                    "Could not stop child %s of MCP server '%s': %s",
                    child.pid,
                    self.label,
                    e,
                )
        self._children.clear()

    @staticmethod
    def _format_exit_code(exit_code: int) -> str:
        """Format an exit code with signal name if applicable.

        Negative exit codes on Unix indicate termination by signal.
        E.g. -11 means SIGSEGV, -9 means SIGKILL.

        Args:
            exit_code: Process exit code

        Returns:
            str: Formatted exit code, e.g. "-11 (SIGSEGV)" or "1"
        """
        if exit_code is None:
            return "None"
        text = str(exit_code)
        if exit_code < 0:
            try:
                sig = signal.Signals(-exit_code)
                text += f" ({sig.name})"
            except ValueError:
                pass
        return text

    def _read_stderr(self) -> str:
        """Read available stderr from the process without blocking.

        Only reads when the process has exited (poll() is not None) to
        prevent blocking on a live process's stderr pipe.

        Returns:
            str: Stderr content (truncated to last 2000 chars), or empty string
        """
        if self._process is None or self._process.stderr is None:
            return ""
        # Only read stderr from a dead process to avoid blocking
        if self._process.poll() is None:
            return ""
        if self._stderr_tail is not None:
            # The process is gone, so its stderr reader reaches EOF promptly.
            if self._stderr_reader is not None:
                self._stderr_reader.join(timeout=1)
            stderr = "".join(self._stderr_tail)
            return self.redact(stderr.strip())[-2000:] if stderr else ""
        try:
            stderr = self._process.stderr.read()
        except (OSError, ValueError) as e:
            logger.debug("Could not read the MCP server's stderr: %s", e)
            return ""
        return self.redact(stderr.strip())[-2000:] if stderr else ""

    def _process_died_error(self) -> RuntimeError:
        """Build a RuntimeError with exit code, signal name, and stderr from a dead process."""
        exit_code = self._process.returncode if self._process else None
        stderr = self._read_stderr()
        formatted_code = self._format_exit_code(exit_code)
        msg = f"MCP server '{self.label}' process died (exit code: {formatted_code})"
        if stderr:
            msg += f"\nServer stderr:\n{self.redact(stderr)}"
        if exit_code is not None and exit_code < 0:
            msg += (
                "\nHint: The server crashed with a signal. "
                "Try: uvx cache clean && uvx <server-command>"
            )
        return RuntimeError(msg)

    def send_request(
        self,
        method: str,
        params: Dict[str, Any] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Send a JSON-RPC request via stdin and wait for its reply.

        Notifications and replies to earlier, timed-out requests are skipped;
        a request from the server gets a "method not found" error back so it
        doesn't wait on us. The wait ends early once the agent abandons the
        tool call (``tool_cancelled()``), and a request given up on is
        cancelled on the server with ``notifications/cancelled``.

        Args:
            method: JSON-RPC method name
            params: Optional parameters dictionary
            timeout: Seconds to wait for the reply. Defaults to
                ``self.timeout``, or ``tool_call_timeout()`` for ``tools/call``
                when that is longer.

        Returns:
            dict: JSON-RPC response

        Raises:
            RuntimeError: If not connected, the process died, or the server
                rejected the request without naming it
            TimeoutError: If the server doesn't reply in time
            ToolCancelled: If the agent stopped waiting for this tool call
            ValueError: If the server writes something other than JSON-RPC
        """
        # One handle for the whole request: disconnect() may clear the attribute.
        proc = self._process
        if proc is None:
            raise RuntimeError("Transport not connected")

        # Check if process is still alive
        if proc.poll() is not None:
            self._note_death_while_installing(proc)
            raise self._process_died_error()

        if timeout is not None:
            wait_s = timeout
        elif method == "tools/call":
            wait_s = max(self.timeout, tool_call_timeout())
        else:
            wait_s = self.timeout
        # One deadline covers waiting for the lock and for the reply.
        deadline = time.monotonic() + wait_s

        self._take_request_lock(method, wait_s, deadline)
        try:
            request_id = self._request_id
            self._request_id += 1
            request = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            }

            if self.debug:
                logger.debug(f"Sending request: {json.dumps(request, indent=2)}")

            try:
                self._write(proc, request, deadline)
                try:
                    response = self._await_reply(
                        proc, request_id, method, wait_s, deadline
                    )
                except (TimeoutError, ToolCancelled) as e:
                    self._cancel_on_server(proc, request_id, str(e))
                    raise
            except RuntimeError:
                self._note_death_while_installing(proc)
                raise
            # It answered, so npx has finished installing it.
            self._release_install_lock()

            if self.debug:
                logger.debug(
                    "Received response: %s",
                    json.dumps(self.redact_value(response), indent=2),
                )

            return response
        finally:
            self._request_lock.release()
            self._track_children()

    def send_notification(self, method: str, params: Dict[str, Any] = None) -> None:
        """Write a JSON-RPC notification to stdin; servers never answer one.

        Raises:
            RuntimeError: If not connected or the process died
            TimeoutError: If the server stops reading its input
        """
        proc = self._process
        if proc is None:
            raise RuntimeError("Transport not connected")
        if proc.poll() is not None:
            raise self._process_died_error()

        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            message["params"] = params
        deadline = time.monotonic() + self.timeout
        # A write racing a request's write would interleave the two lines.
        self._take_request_lock(method, self.timeout, deadline)
        try:
            if self.debug:
                logger.debug(f"Sending notification: {json.dumps(message, indent=2)}")
            self._write(proc, message, deadline)
        finally:
            self._request_lock.release()

    def _take_request_lock(self, method: str, wait_s: float, deadline: float) -> None:
        """Wait for the request in flight to finish, honouring Stop and the deadline."""
        while not self._request_lock.acquire(timeout=_POLL_INTERVAL_S):
            if tool_cancelled():
                raise ToolCancelled(
                    f"Stopped waiting to send '{method}' to MCP server "
                    f"'{self.label}': the tool call was cancelled."
                )
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"MCP server '{self.label}' was still busy with another "
                    f"request after {wait_s:g}s, so '{method}' was never sent."
                )

    def _note_death_while_installing(self, proc: subprocess.Popen) -> None:
        """Died before its first answer: npx may have left a broken install."""
        if self._install_lock is not None and proc.poll() is not None:
            self.died_installing = self._npx_package
            self._release_install_lock()

    def _write(
        self,
        proc: subprocess.Popen,
        message: Dict[str, Any],
        deadline: Optional[float] = None,
        honour_cancel: bool = True,
    ) -> None:
        """Write one message; a server that stops reading can't block us for good.

        The write runs on a helper thread because a pipe write can't time out.
        One that doesn't finish by *deadline* has left a partial message on
        the pipe, so the server is stopped: nothing after it could be framed.
        """
        payload = json.dumps(message) + "\n"
        outcome: Dict[str, BaseException] = {}

        def _send() -> None:
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except BaseException as e:  # noqa: BLE001 — re-raised below
                outcome["error"] = e

        writer = threading.Thread(target=_send, name="mcp-stdin", daemon=True)
        writer.start()
        end = time.monotonic() + self.timeout if deadline is None else deadline
        while writer.is_alive():
            writer.join(_POLL_INTERVAL_S)
            cancelled = honour_cancel and tool_cancelled()
            if writer.is_alive() and (cancelled or time.monotonic() >= end):
                why = "cancelled" if cancelled else "timed out"
                self.disconnect()
                raise (ToolCancelled if why == "cancelled" else TimeoutError)(
                    f"Writing to MCP server '{self.label}' {why}: it stopped "
                    "reading its input, so it was stopped. Reconnect it."
                )
        error = outcome.get("error")
        if error is None:
            return
        if isinstance(error, (BrokenPipeError, OSError, ValueError)):
            # A server that closed its input is usually exiting; wait for it so
            # its stderr can say why, as _closed_error does for its output.
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            if proc.poll() is not None:
                raise self._process_died_error() from error
            raise RuntimeError(
                f"MCP server '{self.label}' closed its input unexpectedly"
            ) from error
        raise error

    def _cancel_on_server(
        self, proc: subprocess.Popen, request_id: int, reason: str
    ) -> None:
        """Tell the server to drop a request nobody is waiting for any more."""
        try:
            self._write(
                proc,
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": request_id, "reason": reason[:200]},
                },
                deadline=time.monotonic() + 2,
                honour_cancel=False,
            )
        except (RuntimeError, TimeoutError) as e:
            # The caller is already raising the reason it gave up.
            logger.warning(
                "Could not cancel request %s on MCP server '%s': %s",
                request_id,
                self.label,
                e,
            )

    def _await_reply(
        self,
        proc: subprocess.Popen,
        request_id: int,
        method: str,
        wait_s: float,
        deadline: float,
    ) -> Dict[str, Any]:
        while True:
            if tool_cancelled():
                raise ToolCancelled(
                    f"Stopped waiting for MCP server '{self.label}' to answer "
                    f"'{method}': the tool call was cancelled."
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                hint = (
                    " A first run of npx -y or uvx downloads the server first; "
                    "set a longer 'timeout' (seconds) in its config if it needs one."
                    if method == "initialize"
                    else ""
                )
                raise TimeoutError(
                    f"MCP server '{self.label}' did not answer '{method}' within "
                    f"{wait_s:g}s. It may be hung or overloaded; check that it "
                    "starts and answers when run on its own from a terminal, "
                    f"then reconnect it.{hint}"
                )
            try:
                line = self._stdout_lines.get(timeout=min(remaining, _POLL_INTERVAL_S))
            except queue.Empty:
                # A child still holding the pipe open hides EOF; poll as well.
                if proc.poll() is not None and self._stdout_lines.empty():
                    raise self._closed_error(proc, method)
                continue

            if line is _EOF:
                raise self._closed_error(proc, method)
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(
                    f"MCP server '{self.label}' wrote non-JSON to stdout while "
                    f"answering '{method}': {self.redact(line)[:200]!r}. Servers must log to "
                    "stderr, never stdout."
                ) from e
            if not isinstance(message, dict):
                raise ValueError(
                    f"MCP server '{self.label}' sent a JSON-RPC message that is "
                    f"not an object: {self.redact(line)[:200]!r}"
                )

            if "method" in message:
                self._handle_server_message(proc, message, deadline)
                continue
            if message.get("id") is None and "error" in message:
                # A parse error has no id to match; it answers what we just sent.
                error = message["error"]
                detail = error.get("message") if isinstance(error, dict) else error
                raise RuntimeError(
                    f"MCP server '{self.label}' rejected '{method}': "
                    f"{self.redact_value(detail)}"
                )
            if message.get("id") != request_id:
                logger.debug(
                    "MCP server '%s': dropping reply to id %r while waiting on %r",
                    self.label,
                    self.redact_value(message.get("id")),
                    request_id,
                )
                continue
            return message

    def _handle_server_message(
        self, proc: subprocess.Popen, message: Dict[str, Any], deadline: float
    ) -> None:
        """Answer a server request within the request's *deadline*; log a notification."""
        if "id" not in message:
            logger.debug(
                "MCP server '%s' notification: %s",
                self.label,
                self.redact_value(message["method"]),
            )
            return
        if message["method"] == "ping":
            self._write(
                proc, {"jsonrpc": "2.0", "id": message["id"], "result": {}}, deadline
            )
            return
        self._write(
            proc,
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {
                    "code": _METHOD_NOT_FOUND,
                    "message": "GAIA's MCP client does not support "
                    f"'{message['method']}'",
                },
            },
            deadline,
        )

    def _closed_error(self, proc: subprocess.Popen, method: str) -> RuntimeError:
        """The error for a server whose stdout reached EOF mid-request."""
        if self._process is not proc:
            return RuntimeError(
                f"MCP server '{self.label}' was disconnected while answering "
                f"'{method}'."
            )
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            return RuntimeError(
                f"MCP server '{self.label}' closed its output but is still "
                "running; reconnect it."
            )
        return self._process_died_error()

    def is_connected(self) -> bool:
        """Check if the subprocess is running.

        Returns:
            bool: True if process is alive
        """
        return self._process is not None and self._process.poll() is None
