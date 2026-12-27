# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run a coding agent on GAIA's own source, in a worktree of its own.

``start_fix`` is what developer mode's "fix this" comes down to: a git worktree
cut from the commit the user is running, and one headless coding run inside
it. Two coders can do the run:

- ``gaia``: the flagship itself (``gaia -p``) on a model that passed the
  developer-mode gate (:mod:`gaia.developer_mode`).
- ``claude-code``: ``claude -p``, for the work the eval shows GAIA cannot yet do.

Nothing here touches the checkout the user runs from. The coder runs with the
user's own permissions and is only told to stay in the worktree and not to
commit or push; the result says what changed and whether it committed.
Applying the fix is a separate step.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from gaia import developer_mode
from gaia.env import child_env
from gaia.frozen import is_frozen
from gaia.llm.local_only import CloudDisabledError, assert_provider_permitted

GAIA = developer_mode.CODER_GAIA
CLAUDE_CODE = developer_mode.CODER_CLAUDE_CODE
CODERS = developer_mode.CODERS
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
DEFAULT_TIME_LIMIT_S = 1800
GIT_TIMEOUT_S = 120
BRANCH_PREFIX = "gaia/fix-"

Runner = Callable[..., subprocess.CompletedProcess]


class CoderError(RuntimeError):
    """A fix could not be started or run; the message says what to do."""


@dataclass
class FixResult:
    worktree: str
    branch: str
    base_commit: str
    coder: str
    model: str
    exit_code: int
    timed_out: bool = False
    changed_files: List[str] = field(default_factory=list)
    answer: str = ""
    #: The coder made commits on the fix branch, against its instructions.
    committed: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def running_checkout() -> Path:
    """The git checkout this GAIA runs from."""
    if is_frozen():
        raise CoderError(
            "This GAIA is an installed build, which has no source to fix in place. "
            "Clone https://github.com/amd/gaia, then pass its folder with --repo."
        )
    source = Path(__file__).resolve().parents[3]
    if not (source / ".git").exists():
        raise CoderError(
            f"{source} is not a git checkout, so there is nothing to branch a fix "
            "from. Pass a clone of https://github.com/amd/gaia with --repo."
        )
    return source


def _git(repo: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise CoderError("git is not on PATH. Install Git, then try again.")
    try:
        proc = subprocess.run(
            [git, "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=GIT_TIMEOUT_S,
            check=False,
            env=child_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise CoderError(
            f"git {' '.join(args)} did not finish in {GIT_TIMEOUT_S}s in {repo}."
        ) from exc
    if proc.returncode != 0:
        raise CoderError(
            f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip()[:400]}"
        )
    return proc.stdout.strip()


def slug(problem: str) -> str:
    """A short branch-safe name for the fix, from the problem's first words."""
    words = re.findall(r"[a-z0-9]+", problem.lower())[:6]
    return "-".join(words)[:40].strip("-") or "fix"


def create_worktree(repo: Path, worktrees_dir: Path, problem: str) -> FixResult:
    """A new worktree of *repo* at its current commit, on a branch of its own."""
    repo = repo.resolve()
    top = Path(_git(repo, "rev-parse", "--show-toplevel")).resolve()
    commit = _git(top, "rev-parse", "HEAD")
    name = f"{slug(problem)}-{uuid.uuid4().hex[:8]}"
    path = worktrees_dir.expanduser().resolve() / name
    if top in path.parents or path == top:
        raise CoderError(
            f"{path} is inside the checkout it would branch from. Choose a "
            "--worktrees-dir outside the repository."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    branch = BRANCH_PREFIX + name
    _git(top, "worktree", "add", "--quiet", "-b", branch, str(path), commit)
    return FixResult(
        worktree=str(path),
        branch=branch,
        base_commit=commit,
        coder="",
        model="",
        exit_code=0,
    )


def brief(problem: str, worktree: Path) -> str:
    return (
        f"You are working in {worktree}, a git worktree of GAIA's source code "
        "made for this one fix. The problem to fix:\n\n"
        f"{problem.strip()}\n\n"
        "Find the code responsible and fix it. Add or update the tests that "
        "cover it and run them. Do not commit, push, or change anything outside "
        "this folder. Finish with a short summary of what was wrong, what you "
        "changed, and which tests you ran."
    )


def gaia_command(prompt: str, model: str, time_limit_s: int) -> List[str]:
    if not developer_mode.is_developer_model(model):
        raise CoderError(
            f"GAIA fixes its own code only on {developer_mode.REQUIRED_MODEL_LABEL}, "
            f"and {model} is not one. Use --model "
            f"{developer_mode.RECOMMENDED_MODEL}, or --coder {CLAUDE_CODE}."
        )
    # The developer models are cloud models; refuse before a worktree exists.
    assert_provider_permitted("Fireworks")
    launcher = [sys.executable] if is_frozen() else [sys.executable, "-m", "gaia.cli"]
    return [
        *launcher,
        "-p",
        prompt,
        "--harness",
        "gaiacpp",
        "--model",
        model,
        "--output-format",
        "json",
        # Guarded, GAIA's shell refuses test runners, and a fix it cannot test
        # is a guess. This is the reach `claude -p` gets here, and the one the
        # gaia-fixes eval measured.
        "--full-access",
        "--time-limit",
        str(time_limit_s),
    ]


def claude_code_installed() -> bool:
    """True when the Claude Code CLI is on PATH."""
    return shutil.which("claude") is not None


def claude_code_command(prompt: str, model: str) -> List[str]:
    # Refused under Local only, like every other path to a cloud model.
    assert_provider_permitted("the Claude Code CLI")
    claude = shutil.which("claude")
    if claude is None:
        raise CoderError(
            "The Claude Code CLI (`claude`) is not on PATH. Install it from "
            "https://claude.com/claude-code and sign in, or use --coder gaia."
        )
    return [
        claude,
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "json",
        "--dangerously-skip-permissions",
    ]


def coder_command(
    coder: str, prompt: str, model: Optional[str], time_limit_s: int
) -> tuple[List[str], str]:
    """``(argv, model)`` for *coder*; refuses a coder or model that may not run."""
    if coder == GAIA:
        try:
            chosen = model or developer_mode.saved_coder_model()
        except ValueError as exc:
            raise CoderError(str(exc)) from exc
        return gaia_command(prompt, chosen, time_limit_s), chosen
    if coder == CLAUDE_CODE:
        chosen = model or DEFAULT_CLAUDE_MODEL
        return claude_code_command(prompt, chosen), chosen
    raise CoderError(f"Unknown coder {coder!r}. Choose one of: {', '.join(CODERS)}.")


def _answer(stdout: str) -> str:
    """The coder's closing text: both print one JSON record with ``result``."""
    for line in reversed(stdout.strip().splitlines()):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("result"), str):
            return record["result"]
    return stdout.strip()[-4000:]


def changed_files(worktree: Path, base: str) -> List[str]:
    """Paths the coder added, changed or deleted since *base*, committed or not."""
    tracked = _git(worktree, "diff", "--name-only", base)
    new = _git(worktree, "ls-files", "--others", "--exclude-standard")
    return sorted({line for line in (tracked + "\n" + new).splitlines() if line})


def start_fix(
    problem: str,
    *,
    coder: Optional[str] = None,
    model: Optional[str] = None,
    repo: Optional[Path] = None,
    worktrees_dir: Optional[Path] = None,
    time_limit_s: int = DEFAULT_TIME_LIMIT_S,
    runner: Runner = subprocess.run,
) -> FixResult:
    """Cut a worktree from the running commit and run *coder* on *problem* in it.

    With no *coder*, the one saved on the Developer screen does the work.
    """
    if coder is None:
        try:
            coder = developer_mode.saved_coder()
        except ValueError as exc:
            raise CoderError(str(exc)) from exc
    if not problem.strip():
        raise CoderError("Say what to fix: the problem description is empty.")
    if time_limit_s <= 0:
        raise CoderError(
            f"--time-limit must be a positive number of seconds, got {time_limit_s}."
        )
    source = repo or running_checkout()
    if worktrees_dir is None:
        worktrees_dir = Path.home() / "gaia-fixes"
    # Refused before anything is created: a coder that cannot run leaves no worktree.
    try:
        coder_command(coder, "", model, time_limit_s)
    except CloudDisabledError as exc:
        raise CoderError(str(exc)) from exc
    result = create_worktree(source, worktrees_dir, problem)
    worktree = Path(result.worktree)
    argv, chosen = coder_command(coder, brief(problem, worktree), model, time_limit_s)
    result.coder, result.model = coder, chosen
    try:
        proc = runner(
            argv,
            cwd=str(worktree),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=time_limit_s + 60,
            check=False,
            # The coder works on the code; it does not hand work on again.
            env=child_env(
                extra={developer_mode.ENV_VAR: "0"}, relaunch_self=coder == GAIA
            ),
        )
    except subprocess.TimeoutExpired:
        result.exit_code, result.timed_out = 1, True
        result.answer = f"The coder did not finish within {time_limit_s}s."
    except OSError as exc:
        raise CoderError(
            f"Could not start {argv[0]}: {exc}. The empty worktree is at {worktree}."
        ) from exc
    else:
        result.exit_code = proc.returncode
        result.answer = _answer(proc.stdout) or proc.stderr.strip()[-2000:]
    result.changed_files = changed_files(worktree, result.base_commit)
    result.committed = _git(worktree, "rev-parse", "HEAD") != result.base_commit
    return result


def describe(result: FixResult) -> Sequence[str]:
    """What to tell the user once a fix run ends."""
    lines = [
        f"Fix branch {result.branch} is in {result.worktree}",
        f"Coder: {result.coder} on {result.model}",
    ]
    if result.timed_out or result.exit_code != 0:
        lines.append(
            "The coder did not finish cleanly"
            + (
                " (time limit reached)."
                if result.timed_out
                else f" (exit {result.exit_code})."
            )
        )
    if result.changed_files:
        lines.append(f"Changed {len(result.changed_files)} file(s):")
        lines.extend(f"  {name}" for name in result.changed_files)
    else:
        lines.append("Nothing was changed.")
    if result.committed:
        lines.append(
            f"The coder committed to {result.branch}, though it was told not to. "
            f"Review it with: git -C {result.worktree} diff {result.base_commit[:12]}"
        )
    else:
        lines.append(f"Review it with: git -C {result.worktree} diff")
    lines.append(
        "GAIA applied nothing to the copy you are running. The coder worked with "
        "your permissions and was told to stay in that folder and not to push; "
        "check the branch before you merge it."
    )
    return lines
