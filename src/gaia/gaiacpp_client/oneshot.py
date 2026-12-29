# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One task, one process: ``gaiacpp -p --output-format json``."""

from __future__ import annotations

import errno
import json
import queue
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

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

#: gaiacpp's exit code for a command-line mistake; it writes no record then.
USAGE_EXIT_CODE = 2


@dataclass(frozen=True)
class RunResult:
    """What one headless run reported.

    ``record`` is gaiacpp's whole result line; the other fields are the parts
    most callers read. ``ok`` is false for any ending but ``success``, and
    ``answer`` then holds the reason.
    """

    status: str
    answer: str
    ok: bool
    error_kind: Optional[str]
    model: str
    exit_code: int
    record: Dict[str, Any] = field(repr=False)


def run(
    prompt: str,
    *,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    cwd: Optional[PathLike] = None,
    args: Sequence[str] = (),
    env: Optional[Dict[str, str]] = None,
    timeout: Optional[float] = None,
    binary: Optional[PathLike] = None,
) -> RunResult:
    """Run one prompt through gaiacpp and return its result record.

    Tools that need approval are refused, because nobody is there to ask; pass
    gaiacpp's own switches in *args* to customize the run
    (``args=["--no-web", "--max-steps", "20"]``).

    Raises:
        GaiacppNotFoundError: no gaiacpp to run.
        GaiacppTimeoutError: it ran past *timeout* seconds and was stopped.
        GaiacppExitedError: it rejected the command line (exit code 2).
        GaiacppProtocolError: it wrote something other than one result record.
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")
    exe = find_gaiacpp(binary)
    argv = [str(exe), "-p", "--output-format", "json", "--deny-gated"]
    argv += common_argv(model, base_url, cwd, args)
    # After `--`, so a prompt that starts with a dash stays the prompt.
    argv += ["--", prompt]
    return run_record(argv, env=env, timeout=timeout)


@contextmanager
def print_inputs(argv: Sequence[str], prompt: str, piped: bytes):
    """Keep the user's prompt separate from untrusted stdin on every native turn.

    A long or sensitive prompt should stay off the command line. Only use a
    private temporary file when the child needs stdin for a second input.
    """
    if not piped:
        yield argv, prompt
        return
    with tempfile.TemporaryDirectory(prefix="gaia-prompt-") as folder:
        path = Path(folder) / "prompt.txt"
        path.write_bytes(prompt.encode("utf-8"))
        yield [*argv, "--prompt-file", str(path)], piped


def usage_error_message(argv: Sequence[str], diagnostic: str) -> str:
    """Keep the native diagnostic and add a remedy for an outdated engine."""
    from gaia.daemon.sidecars.errors import PlatformError
    from gaia.daemon.sidecars.native_launch import print_update_hint

    try:
        hint = print_update_hint(argv)
    except PlatformError as exc:
        hint = str(exc)
    return f"{diagnostic}\n{hint}" if hint else diagnostic


def run_record(argv, *, prompt=None, env=None, timeout=None, on_step=None) -> RunResult:
    """Read a native result. Forward stream-json steps as they arrive if requested."""
    data = prompt.encode("utf-8") if isinstance(prompt, str) else prompt
    argv, env = native_command(argv, env)
    try:
        proc = subprocess.Popen(  # pylint: disable=consider-using-with
            argv,
            stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            **own_group_kwargs(),
        )
    except OSError as e:
        raise GaiacppError(f"could not start {argv[0]}: {e}") from e
    try:
        if on_step is None:
            out, err = proc.communicate(input=data, timeout=timeout)
        else:
            out, err = _stream_record(proc, data, timeout, on_step)
    except subprocess.TimeoutExpired as e:
        # A command gaiacpp started can hold the pipes open past gaiacpp itself.
        kill_tree(proc)
        raise GaiacppTimeoutError(
            f"gaiacpp did not finish within {timeout} seconds and was stopped"
        ) from e
    except BaseException:
        kill_tree(proc)
        raise

    stderr = err.decode("utf-8", errors="replace")
    if proc.returncode == USAGE_EXIT_CODE:
        raise GaiacppExitedError(
            usage_error_message(
                argv, f"gaiacpp rejected its command line: {stderr.strip()[-2000:]}"
            ),
            returncode=proc.returncode,
            stderr=stderr,
        )
    return _parse(out, proc.returncode, stderr)


def _stream_record(proc, data, timeout, on_step):
    """Keep the final line for the caller to add routing and attempts metadata."""
    deadline = None if timeout is None else time.monotonic() + timeout
    lines = queue.Queue()
    stderr = StderrTail()

    def send_prompt():
        try:
            with proc.stdin as stream:
                stream.write(data)
        except OSError as exc:
            # Like communicate(), preserve the native diagnostic if it rejected
            # argv and closed stdin before reading the prompt.
            if not isinstance(exc, BrokenPipeError) and not (
                sys.platform == "win32" and exc.errno == errno.EINVAL
            ):
                raise

    def read_steps():
        with proc.stdout as stream:
            for line in stream:
                if line.strip():
                    lines.put(line)

    def read_errors():
        with proc.stderr as stream:
            stderr.drain(stream)

    def worker(action):
        try:
            action()
        except OSError as exc:
            lines.put(exc)
        finally:
            lines.put(None)

    # All three pipes can fill before the first step. Only the caller writes to stdout.
    actions = [read_steps, read_errors]
    if data is not None:
        actions.append(send_prompt)
    for action in actions:
        threading.Thread(target=worker, args=(action,), daemon=True).start()

    pending = len(actions)
    final = b""
    while pending:
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        # Periodically return to the main thread so Ctrl+C works on Windows.
        try:
            line = lines.get(
                timeout=0.25 if remaining is None else min(0.25, remaining)
            )
        except queue.Empty:
            continue
        if line is None:
            pending -= 1
            continue
        if isinstance(line, OSError):
            raise GaiacppError(
                f"could not exchange data with gaiacpp: {line}"
            ) from line
        if final:
            raise GaiacppProtocolError("gaiacpp wrote a line after its result")
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise GaiacppProtocolError("gaiacpp wrote invalid stream-json") from exc
        if isinstance(event, dict) and event.get("schema") == "gaiacpp.step/1":
            on_step(event)
        elif isinstance(event, dict) and event.get("type") == "result":
            final = line
        else:
            raise GaiacppProtocolError("expected a step or result from gaiacpp")
    proc.wait(timeout=None if deadline is None else max(0, deadline - time.monotonic()))
    return final, stderr.text().encode("utf-8")


def _parse(stdout: bytes, returncode: int, stderr: str) -> RunResult:
    lines = [
        ln for ln in stdout.decode("utf-8", errors="replace").splitlines() if ln.strip()
    ]
    if not lines and returncode not in (0, 1):
        # gaiacpp ends 0 or 1 with a record; anything else with none is a crash.
        raise GaiacppExitedError(
            f"gaiacpp ended with exit code {returncode} and no result. "
            f"stderr: {stderr.strip()[-2000:]}",
            returncode=returncode,
            stderr=stderr,
        )
    if len(lines) != 1:
        raise GaiacppProtocolError(
            f"expected one result record from gaiacpp, got {len(lines)} lines "
            f"(exit code {returncode}). stderr: {stderr.strip()[-2000:]}"
        )
    try:
        record = json.loads(lines[0])
    except json.JSONDecodeError as e:
        raise GaiacppProtocolError(
            f"gaiacpp's result record is not JSON: {e}: {lines[0][:500]}"
        ) from e
    if not isinstance(record, dict) or "status" not in record:
        raise GaiacppProtocolError(
            f"gaiacpp's result record has no status: {lines[0][:500]}"
        )
    return RunResult(
        status=str(record["status"]),
        answer=str(record.get("result") or ""),
        ok=record["status"] == "success",
        error_kind=record.get("error_kind"),
        model=str(record.get("model") or ""),
        exit_code=returncode,
        record=record,
    )
