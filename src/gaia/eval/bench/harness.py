# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run one task's agent through a harness, under conditions both harnesses share.

``gaia`` runs the flagship GaiaAgent in a child process (``gaia_child``);
``claude-code`` runs ``claude -p``. Both get, from one place:

- the same wall-clock cap, enforced by :func:`launch`; a run cut off keeps the
  record of what it did before the cap instead of reporting zero turns;
- the same environment (:func:`conditions_env`): no credentials, the project
  toolchain and the ``gh`` stand-in first on ``PATH``;
- the same model route: the gateway, which alone holds the upstream key
  (Claude Code on Anthropic's own models uses its own login instead);
- the same fence, when one is requested;
- on a SWE-bench task, the same bare Python (:func:`isolate_python`), so
  neither can import a newer release of the package under test.

Scoring and judging happen afterwards, in the parent, identically for both.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import gaia
from gaia.eval.bench import sandbox, transcripts
from gaia.eval.bench.leaks import agent_env
from gaia.llm.local_only import assert_provider_permitted
from gaia.logger import get_logger
from gaia.utils.process_tree import launch

log = get_logger(__name__)

GAIA = "gaia"
CLAUDE_CODE = "claude-code"
#: The native flagship: the same agent run by its C++ program (`gaiacpp -p`).
GAIACPP = "gaiacpp"
#: Names the `gaiacpp` binary to benchmark, ahead of the one on PATH.
GAIACPP_PATH_ENV = "GAIA_GAIACPP_PATH"

#: What Claude Code sends as its key to the gateway, which drops it. Not a secret.
GATEWAY_PLACEHOLDER = "gaia-bench-gateway"
_ANTHROPIC_ALIASES = frozenset({"opus", "sonnet", "haiku", "opusplan"})


@dataclass(frozen=True)
class Conditions:
    """Everything one task's agent gets, whichever harness runs it."""

    time_limit_s: int
    #: Directories put first on ``PATH``: the gh stand-in, then the toolchain.
    path_prefix: Tuple[str, ...]
    #: Set in the agent's environment after credentials are removed.
    extra_env: Mapping[str, str]
    #: The model gateway's base URL (no path).
    gateway_url: str
    #: ``(fenced, read_write, read_only)`` when fenced; ``None`` otherwise.
    fence: Optional[Tuple[Tuple[Path, ...], Tuple[Path, ...], Tuple[Path, ...]]] = None
    full_access: bool = False
    #: The only Python the agent may run, when the host's must stay out of reach.
    tool_python: Optional[Path] = None


@dataclass
class AgentRun:
    """What the agent did, before anything is scored."""

    answer: str = ""
    transcript: Dict[str, Any] = field(default_factory=dict)
    steps: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reported_cost_usd: Optional[float] = None
    error: str = ""
    error_kind: str = ""
    timed_out: bool = False
    wall_seconds: float = 0.0
    #: The tool record, for ``tests_verified`` on a GAIA run.
    conversation: List[Dict[str, Any]] = field(default_factory=list)


#: Runs the child in the task checkout without that checkout on its import
#: path, so a task repo GAIA also imports (``requests``) cannot replace GAIA's.
#: Removed by value: under ``PYTHONSAFEPATH`` there is no cwd entry to pop.
CHILD_BOOTSTRAP = (
    "import runpy, sys; sys.path[:] = [p for p in sys.path if p != '']; "
    "runpy.run_module('gaia.eval.bench.gaia_child', run_name='__main__')"
)


def toolchain_dir() -> str:
    """The interpreter's own bin directory: pytest and the project's tools."""
    return str(Path(sys.executable).parent)


def import_roots() -> List[str]:
    """Where this process imports GAIA and the flagship from, so the child runs the same code."""
    roots = [str(Path(gaia.__file__).resolve().parents[1])]
    for name in ("gaiapy",):
        spec = importlib.util.find_spec(name)
        if spec and spec.origin:
            roots.append(str(Path(spec.origin).resolve().parents[1]))
    return list(dict.fromkeys(roots))


def is_anthropic_model(model: str) -> bool:
    return model.startswith("claude-") or model in _ANTHROPIC_ALIASES


def conditions_env(conditions: Conditions, harness: str, model: str) -> Dict[str, str]:
    """The agent's environment. Both harnesses build it here, and only here."""
    extra = dict(conditions.extra_env)
    if harness in (GAIA, GAIACPP):
        extra["LEMONADE_BASE_URL"] = f"{conditions.gateway_url}/api/v1"
    elif not is_anthropic_model(model):
        extra.update(
            {
                "ANTHROPIC_BASE_URL": conditions.gateway_url,
                "ANTHROPIC_AUTH_TOKEN": GATEWAY_PLACEHOLDER,
                "ANTHROPIC_MODEL": model,
                "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
                "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
                "ANTHROPIC_SMALL_FAST_MODEL": model,
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            }
        )
    env = agent_env(path_prefix=conditions.path_prefix, extra=extra)
    if conditions.tool_python is not None:
        isolate_python(env, conditions.tool_python)
    return env


def _host_python_dirs() -> List[str]:
    """``PATH`` entries that hold the host's Python, safe to remove."""
    dirs = []
    if sys.prefix != sys.base_prefix:
        dirs.append(Path(sys.executable).parent)
    if os.name == "nt":
        dirs += [Path(sys.base_prefix), Path(sys.base_prefix) / "Scripts"]
    return [_norm(d) for d in dirs]


def _norm(path: Any) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def isolate_python(env: Dict[str, str], tool_python: Path) -> None:
    """Make *tool_python* the Python the agent finds by name, and the host's unfindable.

    ``VIRTUAL_ENV`` points at its venv, which the Windows ``py`` launcher follows.
    """
    host = set(_host_python_dirs())
    env["PATH"] = os.pathsep.join(
        p for p in env.get("PATH", "").split(os.pathsep) if p and _norm(p) not in host
    )
    env["VIRTUAL_ENV"] = str(Path(tool_python).parent.parent)
    for name in ("PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE"):
        env.pop(name, None)


def _fenced(cmd: Sequence[str], conditions: Conditions) -> List[str]:
    if conditions.fence is None:
        return list(cmd)
    fenced, read_write, read_only = conditions.fence
    return sandbox.wrap(cmd, fenced, read_write, read_only)


def _tail(path: Path, limit: int = 400) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")[-limit:].strip()


# ---------------------------------------------------------------------------
# GAIA
# ---------------------------------------------------------------------------


def run_gaia(
    *,
    prompt: str,
    model: str,
    max_steps: int,
    workdir: Path,
    memory_db: Path,
    harness_dir: Path,
    conditions: Conditions,
) -> AgentRun:
    """The flagship in a child process, killed at the cap."""
    outcome_path = harness_dir / "gaia-outcome.json"
    progress_path = harness_dir / "gaia-progress.jsonl"
    spec_path = harness_dir / "gaia-spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "prompt": prompt,
                "model": model,
                "max_steps": max_steps,
                "workdir": str(workdir),
                "memory_db": str(memory_db),
                "full_access": conditions.full_access,
                "tool_python": (
                    str(conditions.tool_python) if conditions.tool_python else None
                ),
                "outcome": str(outcome_path),
                "progress": str(progress_path),
            }
        ),
        encoding="utf-8",
    )
    env = conditions_env(conditions, GAIA, model)
    env["GAIA_MEMORY_DB"] = str(memory_db)
    env["PYTHONPATH"] = os.pathsep.join(
        [*import_roots(), *filter(None, [env.get("PYTHONPATH")])]
    )
    cmd = _fenced([sys.executable, "-c", CHILD_BOOTSTRAP, str(spec_path)], conditions)
    started = time.time()
    code, timed_out = launch(
        cmd,
        env=env,
        cwd=workdir,
        timeout_s=conditions.time_limit_s,
        stdout_path=harness_dir / "gaia-stdout.log",
        stderr_path=harness_dir / "gaia-stderr.log",
    )
    run = AgentRun(wall_seconds=round(time.time() - started, 1), timed_out=timed_out)
    if timed_out or not outcome_path.is_file():
        conversation = _progress(progress_path)
        run.conversation = conversation
        run.steps = _progress_steps(progress_path)
        run.tool_calls = sum(1 for e in conversation if e.get("role") == "tool")
        run.transcript = {"prompt": prompt, "answer": "", "conversation": conversation}
        run.error_kind = "failed"
        run.error = (
            f"timed out after {conditions.time_limit_s}s"
            if timed_out
            else f"the agent process exited {code} without a result: "
            f"{_tail(harness_dir / 'gaia-stderr.log')}"
        )
        return run
    data = json.loads(outcome_path.read_text(encoding="utf-8"))
    outcome = data.get("outcome") or {}
    conversation = outcome.get("conversation") or []
    run.answer = str(outcome.get("result") or "")
    run.conversation = conversation
    run.steps = int(outcome.get("steps_taken") or 0)
    run.tool_calls = sum(1 for m in conversation if m.get("role") == "tool")
    run.input_tokens = int(outcome.get("input_tokens") or 0)
    run.output_tokens = int(outcome.get("output_tokens") or 0)
    run.cached_tokens = int(data.get("cached_tokens") or 0)
    run.error, run.error_kind = data.get("error") or "", data.get("error_kind") or ""
    run.transcript = {
        "prompt": prompt,
        "answer": run.answer,
        "conversation": conversation,
    }
    return run


# ---------------------------------------------------------------------------
# gaiacpp
# ---------------------------------------------------------------------------


def gaiacpp_binary() -> str:
    """The `gaiacpp` to benchmark: ``GAIA_GAIACPP_PATH``, else the one on PATH.

    Raises:
        RuntimeError: there is none, with how to name one.
    """
    named = os.environ.get(GAIACPP_PATH_ENV, "").strip()
    found = named or shutil.which("gaiacpp")
    if not found or not Path(found).is_file():
        raise RuntimeError(
            "No gaiacpp to benchmark"
            + (
                f": {GAIACPP_PATH_ENV} names {named}, which is not a file."
                if named
                else " on PATH."
            )
            + f" Build it (cpp/README.md) and set {GAIACPP_PATH_ENV} to the binary."
        )
    return found


def gaiacpp_command(
    binary: str, prompt_file: Path, model: str, max_steps: int, conditions: Conditions
) -> List[str]:
    """One headless run that reports its tool record, as the Python child does."""
    cmd = [
        binary,
        "-p",
        "--prompt-file",
        str(prompt_file),
        "--model",
        model,
        "--base-url",
        f"{conditions.gateway_url}/api/v1",
        "--max-steps",
        str(max_steps),
        "--output-format",
        "json",
        "--include-conversation",
        # Nobody answers a prompt in a benchmark run; the task folder is the fence.
        "--dangerously-skip-permissions",
    ]
    if conditions.full_access:
        cmd.append("--full-access")
    return cmd


def flagship_conversation(conversation: Any) -> List[Dict[str, Any]]:
    """gaiacpp's tool record under the flagship's tool and argument names.

    The scoring reads the record by the Python agent's names
    (``run_shell_command``, ``edit_file``), so a ``bash_execute`` is read as
    the same call the Python agent would have made. A step that called tools is
    written as the Python agent writes one, its calls listed under the step,
    because the record's reader pairs results with the step that made them.
    """
    from gaia.ui.sidecar.native_tools import as_flagship_call

    entries = (
        [e for e in conversation if isinstance(e, dict)]
        if isinstance(conversation, list)
        else []
    )
    out: List[Dict[str, Any]] = []
    for i, entry in enumerate(entries):
        if entry.get("role") == "tool":
            name, args = as_flagship_call(
                str(entry.get("name") or ""), entry.get("tool_args")
            )
            out.append({**entry, "name": name, "tool_args": args})
            continue
        step = dict(entry)
        results = []
        for later in entries[i + 1 :]:
            if later.get("role") != "tool":
                break
            results.append(
                as_flagship_call(str(later.get("name") or ""), later.get("tool_args"))
            )
        if step.get("role") == "assistant" and results:
            text = step.get("content")
            step["content"] = {
                "thought": text if isinstance(text, str) else "",
                "tool_calls": [{"name": n, "tool_args": a} for n, a in results],
            }
        out.append(step)
    return out


def run_gaiacpp(
    *,
    prompt: str,
    model: str,
    max_steps: int,
    workdir: Path,
    harness_dir: Path,
    conditions: Conditions,
) -> AgentRun:
    """The native flagship in a child process, killed at the cap."""
    prompt_file = harness_dir / "gaiacpp-prompt.txt"
    prompt_file.write_text(prompt, encoding="utf-8")
    stdout_path = harness_dir / "gaiacpp-stdout.log"
    stderr_path = harness_dir / "gaiacpp-stderr.log"
    env = conditions_env(conditions, GAIACPP, model)
    # Its own home: memory, kept conversations and unpacked skills stay with the task.
    home = harness_dir / "gaiacpp-home"
    home.mkdir(parents=True, exist_ok=True)
    env["GAIA_HOME"] = str(home)
    cmd = _fenced(
        gaiacpp_command(gaiacpp_binary(), prompt_file, model, max_steps, conditions),
        conditions,
    )
    started = time.time()
    code, timed_out = launch(
        cmd,
        env=env,
        cwd=workdir,
        timeout_s=conditions.time_limit_s,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
    )
    run = AgentRun(wall_seconds=round(time.time() - started, 1), timed_out=timed_out)
    text = (
        stdout_path.read_text(encoding="utf-8", errors="replace")
        if stdout_path.is_file()
        else ""
    )
    data: Any = None
    # The answer is the last line of stdout; progress went to stderr.
    for line in reversed(text.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        break
    if timed_out or not isinstance(data, dict):
        run.transcript = {"prompt": prompt, "answer": "", "conversation": []}
        run.error_kind = "failed"
        run.error = (
            f"timed out after {conditions.time_limit_s}s"
            if timed_out
            else f"gaiacpp exited {code} without a result: {_tail(stderr_path)}"
        )
        return run
    conversation = flagship_conversation(data.get("conversation"))
    run.answer = str(data.get("result") or "")
    run.conversation = conversation
    run.steps = int(data.get("num_steps") or 0)
    run.tool_calls = sum(1 for m in conversation if m.get("role") == "tool")
    run.input_tokens = int(data.get("input_tokens") or 0)
    run.output_tokens = int(data.get("output_tokens") or 0)
    run.cached_tokens = int(data.get("cached_tokens") or 0)
    if data.get("is_error"):
        run.error_kind = "failed"
        run.error = (
            f"gaiacpp ended with status {data.get('status')}: {run.answer[:300]}"
        )
    run.transcript = {
        "prompt": prompt,
        "answer": run.answer,
        "conversation": conversation,
    }
    return run


def _progress_lines(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    lines = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            lines.append(json.loads(line))
        except ValueError:
            continue  # the line the kill cut short
    return lines


def _progress(path: Path) -> List[Dict[str, Any]]:
    """Tool calls, and the marker where the turn first answered."""
    return [e for e in _progress_lines(path) if e.get("role") in ("tool", "system")]


def _progress_steps(path: Path) -> int:
    return sum(1 for e in _progress_lines(path) if e.get("event") == "llm_call")


# ---------------------------------------------------------------------------
# Claude Code
# ---------------------------------------------------------------------------


def claude_code_command(prompt: str, model: str) -> List[str]:
    assert_provider_permitted("the Claude Code CLI")
    claude = _which("claude")
    return [
        claude,
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "stream-json",
        "--verbose",
        "--dangerously-skip-permissions",
        "--no-session-persistence",
    ]


def _which(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise FileNotFoundError(
            f"The claude-code harness needs the Claude Code CLI ({name}) on PATH. "
            "Install it with `npm install -g @anthropic-ai/claude-code`."
        )
    return found


def parse_stream(text: str) -> List[Dict[str, Any]]:
    """Every complete JSON event; a line cut off by the cap is skipped."""
    events = []
    for line in text.splitlines():
        if line.strip().startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events


def run_claude_code(
    *,
    prompt: str,
    model: str,
    workdir: Path,
    harness_dir: Path,
    conditions: Conditions,
) -> AgentRun:
    cmd = _fenced(claude_code_command(prompt, model), conditions)
    env = conditions_env(conditions, CLAUDE_CODE, model)
    stdout_path = harness_dir / "claude-stdout.jsonl"
    started = time.time()
    code, timed_out = launch(
        cmd,
        env=env,
        cwd=workdir,
        timeout_s=conditions.time_limit_s,
        stdout_path=stdout_path,
        stderr_path=harness_dir / "claude-stderr.log",
    )
    run = AgentRun(wall_seconds=round(time.time() - started, 1), timed_out=timed_out)
    events = parse_stream(stdout_path.read_text(encoding="utf-8", errors="replace"))
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    run.answer = str(result.get("result") or "")
    run.transcript = {
        "prompt": prompt,
        "answer": run.answer,
        "events": events,
        "result": {k: v for k, v in result.items() if k != "result"},
    }
    stats = transcripts.cc_stats(run.transcript)
    run.steps = int(result.get("num_turns") or stats["turns"] or 0)
    run.tool_calls = int(stats["tool_calls"] or 0)
    usage = result.get("usage") or {}
    cached = int(usage.get("cache_read_input_tokens") or 0)
    run.cached_tokens = cached
    run.input_tokens = (
        int(usage.get("input_tokens") or 0)
        + cached
        + int(usage.get("cache_creation_input_tokens") or 0)
    )
    run.output_tokens = int(usage.get("output_tokens") or 0)
    run.reported_cost_usd = result.get("total_cost_usd")
    if timed_out:
        run.error, run.error_kind = (
            f"timed out after {conditions.time_limit_s}s",
            "failed",
        )
    elif result.get("is_error"):
        run.error = f"claude error: {str(result.get('result'))[:300]}"
        run.error_kind = "failed"
    elif not result:
        run.error = (
            f"claude exited {code} without a result: "
            f"{_tail(harness_dir / 'claude-stderr.log')}"
        )
        run.error_kind = "failed"
    return run
