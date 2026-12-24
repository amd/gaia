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
from gaia.utils.process_tree import CLOSE_STDIN, launch

log = get_logger(__name__)

GAIA = "gaia"
CLAUDE_CODE = "claude-code"
#: The native C++ agent, run through the event stream the terminal UI reads.
GAIACPP = "gaiacpp"
#: Names a gaiacpp build to use instead of the verified app binary.
GAIACPP_ENV = "GAIA_BENCH_GAIACPP"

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
    #: ``PYTHONPATH`` for the agent's own commands, so ``import gaia`` is the task's.
    tool_pythonpath: Tuple[str, ...] = ()
    #: Native clients also use the API path to identify Lemonade.
    openai_prefix: str = "/api/v1"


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
        extra["LEMONADE_BASE_URL"] = conditions.gateway_url + conditions.openai_prefix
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
    if harness in (GAIA, GAIACPP):
        # The parent can be running embedded Lemonade. Its state file,
        # credentials and any direct server override belong to the gateway.
        env.pop("GAIA_LEMONADE_EMBEDDED", None)
        env["GAIA_BASE_URL"] = env["LEMONADE_BASE_URL"]
    if conditions.tool_python is not None:
        isolate_python(env, conditions.tool_python)
    if conditions.tool_pythonpath:
        env["PYTHONPATH"] = os.pathsep.join(conditions.tool_pythonpath)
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
                "tool_pythonpath": list(conditions.tool_pythonpath),
                "outcome": str(outcome_path),
                "progress": str(progress_path),
            }
        ),
        encoding="utf-8",
    )
    env = conditions_env(conditions, GAIA, model)
    env["GAIA_MEMORY_DB"] = str(memory_db)
    # The child imports the harness's GAIA; it hands its tools tool_pythonpath.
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
# gaiacpp
# ---------------------------------------------------------------------------


def gaiacpp_binary() -> str:
    """The gaiacpp to test: ``GAIA_BENCH_GAIACPP`` when set, else the verified app binary."""
    named = os.environ.get(GAIACPP_ENV, "").strip()
    if named:
        if not Path(named).is_file():
            raise FileNotFoundError(
                f"{GAIACPP_ENV} names {named}, which is not a file. Point it at a "
                "gaiacpp binary, or unset it to use the verified app binary."
            )
        return named
    from gaia.daemon.sidecars.fetch import verified_native_flagship

    found = verified_native_flagship()
    if found is None:
        raise FileNotFoundError(
            "Install gaiacpp with gaia agent-program download or set "
            f"{GAIACPP_ENV} to a local build."
        )
    return str(found)


def gaiacpp_command(model: str, max_steps: int, workdir: Path) -> List[str]:
    """``gaiacpp --stdio``: the one mode that reports each tool call and its result.

    ``--full-access`` there turns approval prompts off and nothing else: the
    file tools stay inside the working directory, whatever the run's own
    full-access setting. A shell command it can't check still asks, and
    :func:`answer_gaiacpp` is who answers.
    """
    return [
        gaiacpp_binary(),
        "--stdio",
        "--full-access",
        "--model",
        model,
        "--cwd",
        str(workdir),
        "--max-steps",
        str(max_steps),
        "--no-memory",
    ]


#: The card gaiacpp shows before a tool leaves the working directory.
GAIACPP_PATH_PROMPT = "allow_path_access"


def _leaves_folder(card: Mapping[str, Any]) -> bool:
    """Whether a card asks to reach outside the working directory.

    A file write there is asked about once, place and content on one card.
    """
    return card.get("action") == GAIACPP_PATH_PROMPT or (
        card.get("action") in ("file_write", "write_files")
        and "outside this chat's folders" in str(card.get("summary") or "")
    )


def answer_gaiacpp(line: str) -> Any:
    """The host's side of a ``gaiacpp --stdio`` run: approve its shell cards, then hang up.

    gaiacpp asks before a command it can't check (``python -m pytest``, ``gh``),
    full access or not. The other harnesses run those unasked, so with nobody
    answering it alone could not run a project's tests. A request to leave the
    working directory is left unanswered, as it was.
    """
    if not line.lstrip().startswith("{"):
        return None
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None  # not an event; the stream is parsed again once the run ends
    if not isinstance(event, dict):
        return None
    if event.get("type") in ("final", "error"):
        return CLOSE_STDIN
    if event.get("type") != "needs_confirmation":
        return None
    leaves = _leaves_folder(event)
    return json.dumps(
        {
            "gaia_control": "tool_decision",
            "decision": "timeout" if leaves else "allow",
            "confirm_id": event.get("confirm_id"),
        }
    )


#: gaiacpp's tool result for a call that needed approval and got no answer.
GAIACPP_UNATTENDED = "it needs approval and nobody could give it"


def unanswered_approvals(events: Sequence[Mapping[str, Any]]) -> int:
    """How many of gaiacpp's calls were refused because the benchmark did not answer.

    Leaving the working directory is refused on purpose, one call per card, so
    those are not counted. Anything above that is the benchmark's fault: the
    other harnesses run the same commands unasked.
    """
    refused = left_folder = 0
    for event in events:
        if event.get("type") == "needs_confirmation":
            left_folder += _leaves_folder(event)
        elif event.get("type") == "tool_result":
            said = json.dumps(event.get("data") or event.get("preview") or "")
            refused += GAIACPP_UNATTENDED in said
    return max(0, refused - left_folder)


def gaiacpp_conversation(events: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """gaiacpp's ``tool_call`` / ``tool_result`` events as GAIA ``tool`` entries."""
    conversation: List[Dict[str, Any]] = []
    waiting: List[Dict[str, Any]] = []
    for event in events:
        kind = event.get("type")
        if kind == "tool_call":
            entry = {
                "role": "tool",
                "name": str(event.get("tool") or ""),
                "tool_args": event.get("args") or {},
                "content": None,
            }
            conversation.append(entry)
            waiting.append(entry)
        elif kind == "tool_result":
            name = str(event.get("tool") or "")
            match = next((e for e in waiting if e["name"] == name), None)
            if match is None:
                continue
            waiting.remove(match)
            match["content"] = event.get("data")
            if match["content"] is None:
                match["content"] = event.get("preview")
    return conversation


def run_gaiacpp(
    *,
    prompt: str,
    model: str,
    max_steps: int,
    workdir: Path,
    harness_dir: Path,
    conditions: Conditions,
) -> AgentRun:
    """The native agent on one query, read from its event stream."""
    stdin_path = harness_dir / "gaiacpp-stdin.jsonl"
    stdout_path = harness_dir / "gaiacpp-stdout.jsonl"
    stdin_path.write_text(json.dumps({"gaia_query": prompt}) + "\n", encoding="utf-8")
    cmd = _fenced(gaiacpp_command(model, max_steps, workdir), conditions)
    env = conditions_env(conditions, GAIACPP, model)
    started = time.time()
    code, timed_out = launch(
        cmd,
        env=env,
        cwd=workdir,
        timeout_s=conditions.time_limit_s,
        stdout_path=stdout_path,
        stderr_path=harness_dir / "gaiacpp-stderr.log",
        stdin_path=stdin_path,
        respond=answer_gaiacpp,
    )
    run = AgentRun(wall_seconds=round(time.time() - started, 1), timed_out=timed_out)
    events = parse_stream(stdout_path.read_text(encoding="utf-8", errors="replace"))
    final = next((e for e in reversed(events) if e.get("type") == "final"), {})
    usage = final.get("usage") or {}
    conversation = gaiacpp_conversation(events)
    run.answer = str(final.get("answer") or "")
    run.conversation = conversation
    run.tool_calls = len(conversation)
    run.steps = int(usage.get("steps") or 0) or len(conversation)
    run.input_tokens = int(usage.get("input_tokens") or 0)
    run.cached_tokens = int(usage.get("cached_tokens") or 0)
    run.output_tokens = int(usage.get("tokens") or 0)
    run.transcript = {
        "prompt": prompt,
        "answer": run.answer,
        "conversation": conversation,
        # What the agent said besides tool calls and tokens (status, notices,
        # errors), so why a run stopped can be read after its folder is gone.
        "agent_events": [
            e
            for e in events
            if e.get("type") not in ("token", "tool_call", "tool_result")
            and e.get("message") != "Thinking"
        ],
    }
    failed = next((e for e in reversed(events) if e.get("type") == "error"), None)
    if timed_out:
        run.error = f"timed out after {conditions.time_limit_s}s"
        run.error_kind = "failed"
    elif not final:
        said = str((failed or {}).get("detail") or (failed or {}).get("message") or "")[
            :300
        ]
        run.error = (
            f"gaiacpp exited {code} without an answer: "
            f"{said or _tail(harness_dir / 'gaiacpp-stderr.log')}"
        )
        run.error_kind = "failed"
    elif final.get("status", "success") != "success":
        reason = final.get("stop_reason") or run.answer
        run.error = f"gaiacpp ended with status {final['status']}"
        if reason:
            run.error += f": {str(reason)[:300]}"
        run.error_kind = "failed"
    elif code:
        run.error = f"gaiacpp exited {code} after its final answer"
        run.error_kind = "failed"
    else:
        unanswered = unanswered_approvals(events)
        if unanswered:
            run.error = (
                f"gaiacpp asked to run {unanswered} command(s) and the benchmark "
                "never answered, so they were refused. The other harnesses run "
                "the same commands unasked, so this run measures the benchmark, "
                "not the agent, and is not scored. See answer_gaiacpp in "
                "src/gaia/eval/bench/harness.py."
            )
            run.error_kind = "unavailable"
    return run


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
