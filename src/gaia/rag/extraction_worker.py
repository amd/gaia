# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Extract and chunk documents in a child process, off the server's loop.

Reading an 18 MB CSV and cutting it into chunks is pure Python that holds
the GIL, so done on a thread of the Agent UI server it stalls every request
for minutes (#10930). :class:`ExtractionWorker` keeps one long-lived child
process that does that work and sends the chunks back; the parent only
embeds them. The child is started on first use, restarted after a kill, and
stopped again after sitting idle.
"""

from __future__ import annotations

import atexit
import multiprocessing
import os
import pickle
import threading
import traceback
from multiprocessing.connection import Connection
from typing import Callable, List, Optional, Tuple

from gaia.logger import get_logger

logger = get_logger(__name__)

#: Files under this size are extracted in the server process: the work takes
#: milliseconds, less than a round trip to the child.
OFFLOAD_MIN_BYTES = 1024 * 1024

#: Seconds the child may sit idle before it is stopped to free its memory.
IDLE_STOP_S = 120.0

#: How often the waiting thread checks for a stop while the child works.
_POLL_S = 0.25

#: Formats the child may extract: the ones that read no images, so no vision
#: model, model-slot lease or page heartbeat is involved. PDF, PPTX and images
#: keep their in-process path for that reason.
OFFLOADABLE_EXTENSIONS = frozenset(
    {
        ".csv",
        ".tsv",
        ".json",
        ".xlsx",
        ".docx",
        ".epub",
        ".txt",
        ".md",
        ".mdx",
        ".markdown",
        ".rst",
        ".log",
        ".html",
        ".htm",
        ".xml",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".swift",
        ".kt",
        ".scala",
        ".sh",
        ".sql",
        ".css",
        ".scss",
    }
)

ExtractResult = Tuple[str, dict, List[str]]


class ExtractionWorkerError(RuntimeError):
    """The child process ended without an answer."""


def _worker_main(conn: Connection) -> None:
    """Serve extraction requests until the parent closes the pipe."""
    # Imported here: the module is loaded only in the child.
    from gaia.rag import sdk as rag_sdk

    while True:
        try:
            request = conn.recv()
        except (EOFError, OSError):
            return
        if request is None:
            return
        config, file_path = request
        try:
            # One SDK per request: its path validator is built from the
            # config's allowed paths, which name the file itself.
            rag = rag_sdk.RAGSDK(config)
            file_type = rag._get_file_type(file_path)
            rag_sdk._HEARTBEAT.fn = lambda: conn.send(("beat",))
            try:
                result = rag._extract_and_chunk_here(file_path, file_type)
            finally:
                rag_sdk._HEARTBEAT.fn = None
            conn.send(("result", result))
        except BaseException as e:  # pylint: disable=broad-except
            # The parent re-raises it; a type that doesn't survive the trip
            # (an __init__ with extra arguments) becomes a RuntimeError
            # carrying the same message.
            try:
                pickle.loads(pickle.dumps(e))
                payload = e
            except Exception as pickling_error:  # pylint: disable=broad-except
                # lint-ok: the error is sent to the parent as the RuntimeError below
                payload = RuntimeError(
                    f"{type(e).__name__}: {e} (its own type did not survive "
                    f"the trip from the worker: {pickling_error})"
                )
            conn.send(("error", payload, traceback.format_exc()))


class ExtractionWorker:
    """One child process that extracts and chunks documents on request.

    Requests are served one at a time. A ``stop`` event set while a request
    runs kills the child, so a cancelled document never finishes extracting
    in the background; the next request starts a fresh child.
    """

    def __init__(self, idle_stop_s: float = IDLE_STOP_S):
        self._lock = threading.Lock()
        self._proc: Optional[multiprocessing.process.BaseProcess] = None
        self._conn: Optional[Connection] = None
        self._idle_stop_s = idle_stop_s
        self._idle_timer: Optional[threading.Timer] = None
        atexit.register(self.stop)

    @property
    def pid(self) -> Optional[int]:
        """The child's process id while it runs, else None."""
        proc = self._proc
        return proc.pid if proc is not None and proc.is_alive() else None

    def _start(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe()
        proc = ctx.Process(
            target=_worker_main,
            args=(child_conn,),
            name="gaia-extract",
            daemon=True,
        )
        proc.start()
        child_conn.close()
        self._proc, self._conn = proc, parent_conn
        logger.info("Extraction worker started (pid %s)", proc.pid)

    def _kill(self) -> None:
        proc, conn = self._proc, self._conn
        self._proc = self._conn = None
        if conn is not None:
            conn.close()
        if proc is not None and proc.is_alive():
            proc.kill()
            proc.join(5)

    def stop(self) -> None:
        """End the child, if it runs. Idempotent."""
        with self._lock:
            self._cancel_idle_timer()
            self._kill()

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _arm_idle_timer(self) -> None:
        self._cancel_idle_timer()
        timer = threading.Timer(self._idle_stop_s, self._stop_if_idle)
        timer.daemon = True
        timer.start()
        self._idle_timer = timer

    def _stop_if_idle(self) -> None:
        # A request that took the lock meanwhile keeps the child.
        if self._lock.acquire(blocking=False):
            try:
                self._kill()
                logger.info("Extraction worker stopped after idling")
            finally:
                self._lock.release()

    def run(
        self,
        config,
        file_path: str,
        heartbeat: Optional[Callable[[], None]] = None,
        stop: Optional[threading.Event] = None,
    ) -> ExtractResult:
        """Extract and chunk *file_path* with *config* in the child.

        Returns ``(text, metadata, chunks)`` as ``RAGSDK._extract_and_chunk_here``
        would. Raises the child's exception when extraction fails there,
        :class:`gaia.rag.sdk.IndexingStopped` when *stop* is set meanwhile,
        and :class:`ExtractionWorkerError` when the child dies.
        """
        from gaia.rag.sdk import IndexingStopped

        # A request behind another one can still be cancelled while it waits.
        while not self._lock.acquire(timeout=_POLL_S):
            if stop is not None and stop.is_set():
                raise IndexingStopped(os.path.basename(file_path))
        try:
            self._cancel_idle_timer()
            try:
                if self._proc is None or not self._proc.is_alive():
                    self._kill()
                    self._start()
                assert self._conn is not None
                try:
                    self._conn.send((config, file_path))
                except (OSError, EOFError, BrokenPipeError) as e:
                    self._kill()
                    raise ExtractionWorkerError(
                        f"The extraction worker would not take {file_path}: {e}. "
                        "Try the document again; a fresh worker starts."
                    ) from e
                while True:
                    # Checked every pass: a child sending heartbeats keeps `ready` true.
                    if stop is not None and stop.is_set():
                        self._kill()
                        raise IndexingStopped(os.path.basename(file_path))
                    try:
                        ready = self._conn.poll(_POLL_S)
                    except (EOFError, OSError) as e:
                        self._kill()
                        raise ExtractionWorkerError(
                            f"The extraction worker ended while reading "
                            f"{file_path}: {e}. Try the document again."
                        ) from e
                    if ready:
                        try:
                            message = self._conn.recv()
                        except (EOFError, OSError) as e:
                            self._kill()
                            raise ExtractionWorkerError(
                                f"The extraction worker ended while reading "
                                f"{file_path}: {e}. Try the document again."
                            ) from e
                        kind = message[0]
                        if kind == "beat":
                            if heartbeat is not None:
                                try:
                                    heartbeat()
                                except BaseException:
                                    # The child is still on this file; its
                                    # answer must not reach the next request.
                                    self._kill()
                                    raise
                            continue
                        if kind == "result":
                            return message[1]
                        error, child_trace = message[1], message[2]
                        logger.debug(
                            "Extraction worker failed on %s:\n%s",
                            file_path,
                            child_trace,
                        )
                        raise error
                    if not self._proc.is_alive():
                        code = self._proc.exitcode
                        self._kill()
                        raise ExtractionWorkerError(
                            f"The extraction worker died (exit code {code}) while "
                            f"reading {file_path}. Try the document again; if it "
                            "dies again the file may need more memory than the PC "
                            "has free."
                        )
            finally:
                if self._proc is not None:
                    self._arm_idle_timer()
        finally:
            self._lock.release()


_DEFAULT: Optional[ExtractionWorker] = None
_DEFAULT_LOCK = threading.Lock()


def default_worker() -> ExtractionWorker:
    """The process-wide worker, made on first use."""
    global _DEFAULT  # pylint: disable=global-statement
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = ExtractionWorker()
        return _DEFAULT


def offloads(file_path: str, min_bytes: Optional[int] = None) -> bool:
    """Whether *file_path* is a format and size worth sending to the child."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext not in OFFLOADABLE_EXTENSIONS:
        return False
    limit = OFFLOAD_MIN_BYTES if min_bytes is None else min_bytes
    try:
        return os.path.getsize(file_path) >= limit
    except OSError:
        return False
