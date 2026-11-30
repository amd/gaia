# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run the ai-pc-evals coding suites from a GAIA checkout: ``gaia eval coding``.

The coding benchmark lives in https://github.com/amd/ai-pc-evals (suites
``coding`` and ``coding-smoke``): each task is a project in a git repository, a
request, and tests the agent never sees. This module does not grade anything.
It finds a checkout of that repository, starts its runner with a GAIA agent as
the agent under test, and passes on what its grader and report tool wrote.

The checkout is named by ``--evals-dir`` or ``AI_PC_EVALS_DIR``, the same
variable ``util/agent_ui_release/pc_evals.py`` reads.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence

ENV_DIR = "AI_PC_EVALS_DIR"
ENV_PYTHON = "AI_PC_EVALS_PYTHON"
REPO_URL = "https://github.com/amd/ai-pc-evals"
SUITES = ("coding-smoke", "coding")
#: The agents of the ai-pc-evals runner this command offers: GAIA's two
#: harnesses and the cloud baseline they are compared with.
AGENTS = ("gaiacode", "gaia", "claude-code")
#: gaiacode has no proven local model yet, so its runs name one. This is the
#: model its headless runs have been made with, served by Fireworks through
#: Lemonade; a local model is a comparison point, passed with --model.
DEFAULT_MODELS = {"gaiacode": "fireworks.deepseek-v4p1-flash"}
#: GAIA's repository root when this module runs from a checkout.
CHECKOUT = Path(__file__).resolve().parents[3]

_RUN_LINE = re.compile(r"^run:\s+(.+?)\s*$", re.MULTILINE)


class CodingEvalError(RuntimeError):
    """The coding suites could not be started; the message says what to do."""


def evals_dir(given: Optional[str], env: Optional[Mapping[str, str]] = None) -> Path:
    """The ai-pc-evals checkout to run, or an error naming how to get one."""
    env = os.environ if env is None else env
    raw = given or env.get(ENV_DIR)
    if not raw:
        raise CodingEvalError(
            f"No ai-pc-evals checkout given. Clone {REPO_URL} and pass --evals-dir, "
            f"or set {ENV_DIR} to it. See docs/reference/eval.mdx, 'Coding suites'."
        )
    root = Path(raw).expanduser().resolve()
    if not (root / "tools" / "run_eval.py").is_file():
        raise CodingEvalError(
            f"{root} is not an ai-pc-evals checkout (no tools/run_eval.py). "
            f"Clone {REPO_URL} and point --evals-dir or {ENV_DIR} at it."
        )
    if not (root / "tools" / "coding_report.py").is_file():
        raise CodingEvalError(
            f"{root} has no coding suites (no tools/coding_report.py): it predates "
            f"them. Update the checkout from {REPO_URL}."
        )
    return root


def model_for(agent: str, model: Optional[str]) -> str:
    """The model to run *agent* on: the one given, else that agent's default."""
    if model:
        return model
    if agent in DEFAULT_MODELS:
        return DEFAULT_MODELS[agent]
    raise CodingEvalError(
        f"--model is required for --agent {agent}: name the model it should run "
        "(for claude-code: haiku, sonnet or opus; for gaia: a model Lemonade serves)."
    )


def run_environment(
    base: Mapping[str, str],
    *,
    gaiacode_binary: Optional[str] = None,
    base_url: Optional[str] = None,
    gaia_python: Optional[str] = None,
) -> Dict[str, str]:
    """The runner's environment: where gaiacode is, where the model server is,
    and what the GAIA-sourced tasks need (a Python with GAIA's requirements, and
    this checkout to fetch GAIA's commits from instead of GitHub).

    A value already in *base* is kept: the person's own setting wins.
    """
    env = dict(base)
    env["PYTHONUTF8"] = "1"
    if gaiacode_binary:
        # The runner starts in the ai-pc-evals checkout, so a path relative to
        # here would point nowhere there; a bare name is left for PATH.
        given = Path(gaiacode_binary).expanduser()
        is_path = given.exists() or given.parent != Path(".")
        env["GAIACODE_EXE"] = str(given.resolve()) if is_path else gaiacode_binary
    if base_url:
        env["KW_LOCAL_BASE_URL"] = base_url
    env.setdefault("KW_GAIA_PYTHON", gaia_python or sys.executable)
    # The agent's own `python` must be the one with GAIA's requirements, or the
    # tests it runs on a GAIA task fail on imports the grader's run would pass.
    python_dir = str(Path(env["KW_GAIA_PYTHON"]).expanduser().resolve().parent)
    path = env.get("PATH", "")
    if python_dir not in path.split(os.pathsep):
        env["PATH"] = python_dir + (os.pathsep + path if path else "")
    if (CHECKOUT / ".git").exists():
        env.setdefault("KW_CODING_URL_AMD_GAIA", str(CHECKOUT))
    return env


def run_command(
    python: str,
    agent: str,
    model: str,
    suite: str,
    *,
    tasks: Optional[str] = None,
    tag: Optional[str] = None,
) -> List[str]:
    cmd = [python, "tools/run_eval.py", "--agent", agent, "--model", model]
    cmd += ["--suite", suite]
    if tasks:
        cmd += ["--tasks", tasks]
    if tag:
        cmd += ["--tag", tag]
    return cmd


def check_agent(agent: str, env: Mapping[str, str]) -> None:
    """Fail before any task is prepared when the agent's program is missing."""
    if agent != "gaiacode":
        return
    exe = env.get("GAIACODE_EXE") or "gaiacode"
    if not shutil.which(exe, path=env.get("PATH")):
        raise CodingEvalError(
            f"{exe} was not found. Build gaiacode (cmake --build <build dir> "
            "--target gaiacode, from cpp/) and pass --gaiacode-binary, or put it on PATH."
        )


def run_dir_of(output: str) -> Optional[Path]:
    """The run folder the ai-pc-evals runner printed, or None if it never got that far."""
    found = _RUN_LINE.findall(output)
    return Path(found[-1]) if found else None


def run(
    root: Path,
    cmd: Sequence[str],
    env: Mapping[str, str],
    *,
    echo=print,
) -> tuple[int, str]:
    """Run the ai-pc-evals runner in *root*, echoing its lines as they come."""
    proc = subprocess.Popen(
        list(cmd),
        cwd=root,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines: List[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        lines.append(line)
        echo(line.rstrip("\n"))
    return proc.wait(), "".join(lines)


def write_report(
    root: Path,
    python: str,
    run_dir: Path,
    out_dir: Path,
    env: Mapping[str, str],
) -> Dict[str, Path]:
    """Ask ai-pc-evals' report tool for the run's results: ``results.json`` and
    ``report.html`` in *out_dir*. Every figure in them is the grader's."""
    # Absolute, because the report tool runs in the ai-pc-evals checkout.
    out_dir = out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    results, page = out_dir / "results.json", out_dir / "report.html"
    done = subprocess.run(
        [python, "tools/coding_report.py", str(run_dir), "--json", "--html", str(page)],
        cwd=root,
        env=dict(env),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        check=False,
    )
    if done.returncode != 0:
        raise CodingEvalError(
            f"ai-pc-evals could not report {run_dir}: "
            f"{(done.stderr or done.stdout).strip()[-400:]}"
        )
    json.loads(done.stdout)  # the tool's own JSON, or a loud failure here
    results.write_text(done.stdout, encoding="utf-8")
    return {"results": results, "report": page}


def default_out(agent: str, model: str, suite: str) -> Path:
    leg = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{agent}-{model}").strip("-.")
    return Path("eval") / "results" / f"{suite}-{leg}-{time.strftime('%Y%m%d-%H%M%S')}"
