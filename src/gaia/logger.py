# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import logging
import os
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Optional

from gaia.home import gaia_home, harden_gaia_home
from gaia.log_rotation import SharedRotatingFileHandler
from gaia.tool_cancellation import AbandonedWorkerLogFilter

#: Env override for the log file of an agent run from the CLI (`gaia chat`).
AGENT_LOG_ENV = "GAIA_AGENT_LOG"
#: Env override for every GAIA process's log file, instead of ``~/.gaia/gaia.log``.
LOG_FILE_ENV = "GAIA_LOG_FILE"


def _home_log_file():
    """Return ``<gaia_home>/gaia.log``, or ``None`` when the home dir is unresolvable.

    ``GAIA_HOME`` relocates it with the rest of GAIA's state.

    ``Path.home()`` raises ``RuntimeError`` on Windows when neither ``USERPROFILE``
    nor ``HOMEDRIVE``+``HOMEPATH`` is set -- common for services, scheduled tasks
    and curated ``subprocess`` environments, which would otherwise fail to
    ``import gaia`` at all.
    """
    try:
        return gaia_home() / "gaia.log"
    except RuntimeError:
        return None


def _same_path(a: Path, b: Path) -> bool:
    """Whether *a* and *b* name one file; a path that won't resolve (a symlink
    loop) counts as the same, so the broken one isn't tried twice."""
    try:
        return a.resolve() == b.resolve()
    except (OSError, RuntimeError):
        return True


def configure_console_encoding():
    """Configure console encoding to support Unicode characters on Windows."""
    if sys.platform.startswith("win"):
        try:
            # Use reconfigure() to change encoding in-place without creating
            # new TextIOWrapper instances. Creating new wrappers detaches the
            # underlying buffer from the original stream, which breaks pytest's
            # capture mechanism (causes "I/O operation on closed file" errors).
            for stream_name in ("stdout", "stderr"):
                stream = getattr(sys, stream_name)
                # A replacement stream (a tee, a capture) may lack .closed.
                if (
                    stream
                    and not getattr(stream, "closed", False)
                    and hasattr(stream, "reconfigure")
                ):
                    stream.reconfigure(encoding="utf-8", errors="replace")

            # Also try to set the console code page to UTF-8
            try:
                # chcp is a cmd.exe builtin; invoke via cmd /c so we avoid shell=True
                # Not our stdin: cmd.exe would move a redirected file to its end.
                subprocess.run(
                    ["cmd", "/c", "chcp", "65001"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    shell=False,
                    check=False,
                    timeout=10,
                )
            except (subprocess.SubprocessError, OSError) as e:
                logging.getLogger(__name__).debug(
                    "chcp 65001 failed; console code page unchanged: %s", e
                )

        except (OSError, ValueError, LookupError, AttributeError, TypeError) as e:
            # The streams keep their original encoding; output still works.
            logging.getLogger(__name__).debug(
                "UTF-8 console setup failed; using the original streams: %s", e
            )


class GaiaLogger:
    def __init__(self, log_file=None):
        # Configure console encoding for Unicode support first
        configure_console_encoding()

        # Default to the user's ~/.gaia directory so we don't litter the
        # current working directory with gaia.log files and don't crash
        # when CWD is not writable (e.g. /, system dirs, read-only mounts).
        if log_file is None:
            override = os.environ.get(LOG_FILE_ENV, "").strip()
            log_file = Path(override).expanduser() if override else _home_log_file()
            if log_file is None:
                # No resolvable home dir -- use the tempdir the handler
                # fallback below would have picked anyway.
                log_file = Path(tempfile.gettempdir()) / "gaia.log"
                print(
                    "[gaia] Home directory is not resolvable; "
                    f"writing logs to: {log_file}",
                    file=sys.stderr,
                )
            try:
                log_file.parent.mkdir(parents=True, exist_ok=True)
            except (PermissionError, OSError):
                # Home directory not writable either -- fall through to
                # the file-handler try/except below which falls back to
                # a tempfile.
                pass
            try:
                harden_gaia_home()
            except OSError as e:
                print(
                    f"[gaia] Could not make GAIA's data private to your account: {e}. "
                    "Run `chmod -R go-rwx ~/.gaia` to fix it by hand.",
                    file=sys.stderr,
                )

        self.log_file = Path(log_file)
        self.loggers = {}

        # Filter warnings
        warnings.filterwarnings(
            "ignore", message="dropout option adds dropout after all but last"
        )
        warnings.filterwarnings(
            "ignore", message="torch.nn.utils.weight_norm is deprecated"
        )

        # Define color codes
        self.colors = {
            "DEBUG": "\033[37m",  # White
            "INFO": "\033[37m",  # White
            "WARNING": "\033[33m",  # Yellow
            "ERROR": "\033[31m",  # Red
            "CRITICAL": "\033[41m",  # Red background
            "RESET": "\033[0m",  # Reset color
        }

        # Base configuration
        self.default_level = logging.INFO

        # Create colored formatter for console and regular formatter for file
        console_formatter = logging.Formatter(
            "%(asctime)s | %(color)s%(levelname)s%(reset)s | %(name)s.%(funcName)s | %(filename)s:%(lineno)d | %(message)s",
            datefmt="[%Y-%m-%d %H:%M:%S]",
        )
        file_formatter = logging.Formatter(
            "[%(asctime)s] | %(levelname)s | %(name)s.%(funcName)s | %(filename)s:%(lineno)d | %(message)s"
        )

        # stderr: stdout carries command output and stdio protocols (MCP, JSON).
        console_handler = logging.StreamHandler(sys.stderr)
        self.console_formatter = console_formatter
        console_handler.setFormatter(console_formatter)

        # Size-capped and safe to share across GAIA processes; see gaia.log_rotation.
        # Fall back gracefully if the log file can't be opened for writing
        # (e.g. permission denied, read-only filesystem). We try a couple
        # of fallback locations before giving up and going console-only.
        file_handler = None
        try:
            file_handler = SharedRotatingFileHandler(self.log_file)
            file_handler.setFormatter(file_formatter)
        except (PermissionError, OSError) as primary_err:
            fallback_candidates = []

            home_fallback = _home_log_file()
            if home_fallback is not None and not _same_path(
                Path(self.log_file), home_fallback
            ):
                fallback_candidates.append(home_fallback)

            fallback_candidates.append(Path(tempfile.gettempdir()) / "gaia.log")

            print(
                f"[gaia] Cannot write to {self.log_file} ({primary_err}).",
                file=sys.stderr,
            )

            for candidate in fallback_candidates:
                try:
                    candidate.parent.mkdir(parents=True, exist_ok=True)
                    file_handler = SharedRotatingFileHandler(candidate)
                    file_handler.setFormatter(file_formatter)
                    print(
                        f"[gaia] Writing logs to: {candidate}",
                        file=sys.stderr,
                    )
                    self.log_file = candidate
                    break
                except (PermissionError, OSError):
                    continue

            if file_handler is None:
                print(
                    "[gaia] No writable log location found; "
                    "continuing with console logging only.",
                    file=sys.stderr,
                )

        # Configure root logger
        root_logger = logging.getLogger()
        root_logger.setLevel(self.default_level)
        root_logger.addHandler(console_handler)
        if file_handler is not None:
            root_logger.addHandler(file_handler)

        # Add color filter to console handler
        console_handler.addFilter(self.add_color_filter)
        self.console_handler = console_handler
        self.file_handler = file_handler
        self.file_formatter = file_formatter

        # Drop records from a tool-call worker thread the agent has stopped
        # waiting for (#2600). gaia.tool_cancellation is stdlib-only and sits
        # below gaia.agents, which itself depends on gaia.logger -- importing
        # gaia.agents.base.tools here instead would be a circular import.
        abandoned_worker_filter = AbandonedWorkerLogFilter()
        self.abandoned_worker_filter = abandoned_worker_filter
        console_handler.addFilter(abandoned_worker_filter)
        if file_handler is not None:
            file_handler.addFilter(abandoned_worker_filter)

        # Default levels for different modules
        self.default_levels = {
            "gaia.agents": logging.INFO,
            "gaia.llm": logging.INFO,
        }

        # Suppress specific aiohttp.access log messages
        aiohttp_access_logger = logging.getLogger("aiohttp.access")
        aiohttp_access_logger.addFilter(self.filter_aiohttp_access)

        # Suppress specific datasets log messages
        datasets_logger = logging.getLogger("datasets")
        datasets_logger.addFilter(self.filter_datasets)

        # Suppress specific httpx log messages
        httpx_logger = logging.getLogger("httpx")
        httpx_logger.addFilter(self.filter_httpx)

        # Suppress phonemizer warnings
        phonemizer_logger = logging.getLogger("phonemizer")
        phonemizer_logger.addFilter(self.filter_phonemizer)

    def add_color_filter(self, record):
        record.color = self.colors.get(record.levelname, "")
        record.reset = self.colors["RESET"]
        return True

    def filter_aiohttp_access(self, record):
        return not (
            record.name == "aiohttp.access"
            and "POST /stream_to_ui" in record.getMessage()
        )

    def filter_datasets(self, record):
        return not (
            "PyTorch version" in record.getMessage()
            and "available." in record.getMessage()
        )

    def filter_httpx(self, record):
        message = record.getMessage()
        return not ("HTTP Request:" in message and "HTTP/1.1 200 OK" in message)

    def filter_phonemizer(self, record):
        message = record.getMessage()
        return "words count mismatch" not in message

    def get_logger(self, name):
        if name not in self.loggers:
            logger = logging.getLogger(name)
            level = self._get_level_for_module(name)
            logger.setLevel(level)
            self.loggers[name] = logger
        return self.loggers[name]

    def _get_level_for_module(self, name):
        for module, level in self.default_levels.items():
            if module in name:
                return level
        return self.default_level

    def set_level(self, name, level):
        """Set logging level for a logger name or prefix.

        If name matches an existing logger exactly, update that logger.
        Otherwise, set as default_level for future loggers matching the prefix.
        Also updates all existing loggers that start with the given name prefix.
        """
        # Update exact match if it exists
        if name in self.loggers:
            self.loggers[name].setLevel(level)

        # Update all existing loggers that start with this prefix
        for logger_name, logger in self.loggers.items():
            if logger_name.startswith(name + ".") or logger_name == name:
                logger.setLevel(level)

        # Set as default for future loggers matching this prefix
        self.default_levels[name] = level
        for module in self.default_levels:
            if module.startswith(name + "."):
                self.default_levels[module] = level

    def route_console_logging_to_stderr(self):
        """Point every stdout console log handler at stderr.

        stdio transports (``gaia mcp serve --stdio`` and friends) reserve
        stdout for JSON-RPC framing; a single log line written to stdout
        corrupts the client's message parser and the session goes quiet after
        the first reply. GAIA's own console handler already writes to stderr;
        this moves any stdout ``StreamHandler`` on the root logger there too
        (e.g. one a caller or test pointed back at stdout). ``gaia``
        loggers propagate to these root handlers, so this covers log lines
        emitted lazily during a request, not just at startup.
        """
        root_logger = logging.getLogger()
        for handler in root_logger.handlers:
            # FileHandler subclasses StreamHandler but its stream is the log
            # file, so the ``is sys.stdout`` identity check skips it.
            if (
                isinstance(handler, logging.StreamHandler)
                and getattr(handler, "stream", None) is sys.stdout
            ):
                handler.setStream(sys.stderr)

    def configure_cli_console(self, *, show_logs, warnings):
        """Keep the file log intact and route CLI notices to stderr."""
        handler = self.console_handler
        handler.stream = sys.stderr
        handler.setFormatter(self.console_formatter if show_logs else None)
        if show_logs:
            handler.setLevel(logging.NOTSET)
        else:
            handler.setLevel(logging.WARNING if warnings else logging.CRITICAL)

    def configure_agent_console(self, *, debug, level=None):
        """Keep an interactive agent's stdout to its answer.

        Diagnostics go to stderr at the requested level, if any,
        so ``gaia chat -q ... > answer.txt`` captures just the answer. The log
        file keeps every INFO record either way, and ``GAIA_AGENT_LOG``
        retargets it.
        """
        # Not setStream(): it flushes the old stream, which may already be
        # closed; StreamHandler flushes per record, so nothing is pending.
        self.console_handler.stream = sys.stderr
        if debug:
            level = logging.DEBUG
        elif level is None:
            level = max(self.console_handler.level, logging.WARNING)
        self.console_handler.setLevel(level)
        override = os.environ.get(AGENT_LOG_ENV, "").strip()
        if override:
            self.set_log_file(Path(override).expanduser())

    def set_log_file(self, path):
        """Write the log file at ``path`` instead of the current one."""
        path = Path(path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = SharedRotatingFileHandler(path)
        except OSError as e:
            raise ValueError(
                f"Cannot write the log file {path} ({e}). "
                f"Point {AGENT_LOG_ENV} at a writable path, or unset it to log to "
                f"{self.log_file}."
            ) from e
        handler.setFormatter(self.file_formatter)
        handler.addFilter(self.abandoned_worker_filter)
        root_logger = logging.getLogger()
        if self.file_handler is not None:
            root_logger.removeHandler(self.file_handler)
            self.file_handler.close()
        root_logger.addHandler(handler)
        self.file_handler = handler
        self.log_file = path


#: Set by :func:`configure`. Importing this module must have no side effect on
#: the host process's logging.
log_manager: Optional[GaiaLogger] = None


def configure(log_file=None):
    """Install GAIA's logging configuration in this process, explicitly.

    Importing ``gaia.logger`` (directly or via ``gaia``, which imports
    ``gaia.agents.base``) no longer reconfigures the root logger or opens log
    files; entry points that own the process (``gaia.cli:main``, the
    ``gaia-mcp`` console script, ``gaia.ui.server:main``, the eval tools, the
    LLM app runner) call this first, so an application embedding the SDK
    keeps its own logging setup intact. Idempotent: calls after the
    first return the already-installed manager.
    """
    global log_manager
    if log_manager is not None:
        return log_manager
    log_manager = GaiaLogger(log_file)
    # Loggers created before configure() ran (any module-level ``get_logger``
    # in the import graph) come back inert, with no level of their own. Apply
    # the per-module defaults to the ones still unset so ``set_level`` sees
    # the same population the memoized path always did, and register them
    # in ``self.loggers`` so ``set_level`` can update them too.
    for name, state in list(logging.Logger.manager.loggerDict.items()):
        if (
            isinstance(state, logging.Logger)
            and (name == "gaia" or name.startswith("gaia."))
            and state.level == logging.NOTSET
        ):
            state.setLevel(log_manager._get_level_for_module(name))
            log_manager.loggers[name] = state
    return log_manager


def get_logger(name):
    """Return the named logger.

    Before :func:`configure` the returned logger is untouched: it carries no
    handlers and no level of its own, and this function touches nothing but
    it. After :func:`configure` the manager supplies default levels and
    memoization, as it always did.
    """
    if log_manager is None:
        return logging.getLogger(name)
    return log_manager.get_logger(name)


def route_console_logging_to_stderr():
    """Redirect stdout console logging to stderr (stdio-transport safety).

    See :meth:`GaiaLogger.route_console_logging_to_stderr`. Operates on the
    root logger's handlers, so it is safe both before and after
    :func:`configure` (before it there is nothing to move; moves by some
    other library are still caught).
    """
    for handler in logging.getLogger().handlers:
        # FileHandler subclasses StreamHandler but its stream is the log
        # file, so the ``is sys.stdout`` identity check skips it.
        if (
            isinstance(handler, logging.StreamHandler)
            and getattr(handler, "stream", None) is sys.stdout
        ):
            handler.setStream(sys.stderr)
