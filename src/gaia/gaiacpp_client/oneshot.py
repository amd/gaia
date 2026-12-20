# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One task, one process: ``gaiacpp -p --output-format json``."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Sequence

from gaia.gaiacpp_client._binary import (
    PathLike,
    child_env,
    common_argv,
    find_gaiacpp,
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


def run_record(argv, *, prompt=None, env=None, timeout=None) -> RunResult:
    """Read one native JSON record. Large combined prompts travel over stdin."""
    data = prompt.encode("utf-8") if prompt is not None else None
    try:
        proc = subprocess.Popen(  # pylint: disable=consider-using-with
            argv,
            stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env(env),
            **own_group_kwargs(),
        )
    except OSError as e:
        raise GaiacppError(f"could not start {argv[0]}: {e}") from e
    try:
        out, err = proc.communicate(input=data, timeout=timeout)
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
            f"gaiacpp rejected its command line: {stderr.strip()[-2000:]}",
            returncode=proc.returncode,
            stderr=stderr,
        )
    return _parse(out, proc.returncode, stderr)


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
