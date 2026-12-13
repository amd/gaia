#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Hold a PR that changes GAIA's default local models until the eval has run.

A default model reaches every user who runs ``gaia init``, and unit tests say
nothing about how it behaves as an agent (CLAUDE.md, "Run agent evals when
changing LLM-affecting code paths"). So a pull request that changes the
*default-model surface* fails this check until ``eval_flagship.yml`` has
measured the new model on the Strix Halo pool.

The surface, read from the files rather than from their diff, so an unrelated
edit to the same file passes:

- ``src/gaia/llm/lemonade_client.py``: the ``*_DEFAULT_MODEL_NAME`` constants,
  ``DEFAULT_MODEL_LADDER`` and ``NPU_MODEL_LADDER``;
- ``tui/internal/lemonade/recommended_models.json``: the local models it
  recommends, in order;
- ``eval/ci_tiers.json``: ``halo_model``, the model the pool scores.

Evidence is a completed, not cancelled, ``eval_flagship.yml`` run on one of
the PR's commits whose surface matches the head's, that uploaded the
``flagship-model-<model>`` marker for each model that must be measured. The
workflow uploads that marker only when its lanes ran, so a run that measured
nothing does not count. A push that leaves the surface alone keeps an earlier
run's evidence.

Usage (on a hosted runner, after a full-history checkout)::

    python util/check_default_model_eval.py --repo amd/gaia --pr 123 \\
        --base <base sha> --head <head sha>
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Optional

WORKFLOW_FILE = "eval_flagship.yml"
MARKER_PREFIX = "flagship-model-"
LEMONADE_CLIENT = "src/gaia/llm/lemonade_client.py"
RECOMMENDED = "tui/internal/lemonade/recommended_models.json"
TIERS = "eval/ci_tiers.json"
LADDERS = ("DEFAULT_MODEL_LADDER", "NPU_MODEL_LADDER")

#: ``(sha, path) -> text``, or None when the file does not exist there.
ReadFile = Callable[[str, str], Optional[str]]
#: ``gh api`` path -> parsed JSON.
Api = Callable[[str], object]


class GateError(RuntimeError):
    """The surface could not be read; the message says what to fix."""


def _model_constants(source: str) -> dict:
    """Module-level ``*_MODEL_NAME`` strings and the ladders, resolved to ids."""
    tree = ast.parse(source)
    names: dict = {}
    ladders: dict = {}
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            names[target.id] = value.value
        elif target.id in LADDERS and isinstance(value, ast.Tuple):
            items = []
            for elt in value.elts:
                if isinstance(elt, ast.Name) and elt.id in names:
                    items.append(names[elt.id])
                elif isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    items.append(elt.value)
                else:
                    raise GateError(
                        f"{target.id} in {LEMONADE_CLIENT} holds {ast.dump(elt)}, "
                        "which this check cannot resolve to a model id. Use a "
                        "module-level string constant, or teach "
                        "util/check_default_model_eval.py to read it."
                    )
            ladders[target.id] = tuple(items)
    defaults = {k: v for k, v in names.items() if k.endswith("_DEFAULT_MODEL_NAME")}
    return {**defaults, **ladders}


def surface(read: ReadFile, sha: str) -> dict:
    """The default-model surface at commit *sha*."""
    out: dict = {}
    source = read(sha, LEMONADE_CLIENT)
    if source is None:
        raise GateError(f"{LEMONADE_CLIENT} is missing at {sha[:9]}")
    out.update(_model_constants(source))
    recommended = read(sha, RECOMMENDED)
    if recommended is not None:
        doc = json.loads(recommended)
        out["recommended_local"] = tuple(
            m["id"]
            for m in doc.get("models", [])
            if m.get("provider") == "local" and not m.get("option")
        )
    tiers = read(sha, TIERS)
    if tiers is not None:
        doc = json.loads(tiers)
        out["halo_model"] = doc.get("halo_model")
        out["scored_models"] = tuple(sorted((doc.get("baselines") or {}).keys()))
    return out


def changed_keys(base: dict, head: dict) -> list:
    keys = (set(base) | set(head)) - {"scored_models"}
    return sorted(k for k in keys if base.get(k) != head.get(k))


def models_to_measure(base: dict, head: dict) -> list:
    """The models the pool must score: each changed default it can score, else
    the model it scores by default (a change it cannot score still runs there)."""
    scored = set(head.get("scored_models") or ())
    before = _all_models(base)
    after = _all_models(head)
    new = [m for m in after if m not in before and m in scored]
    if new:
        return new
    halo = head.get("halo_model")
    if not halo:
        raise GateError(
            f"{TIERS} names no halo_model, so there is no model the eval would score."
        )
    return [halo]


def _all_models(s: dict) -> list:
    seen: list = []
    for key in sorted(s):
        if key == "scored_models":
            continue
        value = s[key]
        for model in value if isinstance(value, tuple) else (value,):
            if isinstance(model, str) and model not in seen:
                seen.append(model)
    return seen


@dataclass
class Verdict:
    ok: bool
    lines: list


def evaluate(
    repo: str,
    pr: int,
    base: str,
    head: str,
    read: ReadFile,
    api: Api,
    commits: list,
) -> Verdict:
    """Pass when the surface is unchanged, or a measured run covers it."""
    before, after = surface(read, base), surface(read, head)
    changed = changed_keys(before, after)
    if not changed:
        return Verdict(True, ["No default or recommended model changed."])
    need = models_to_measure(before, after)
    lines = [
        f"## PR #{pr} changes GAIA's default models",
        "",
        "Changed: " + ", ".join(f"`{k}`" for k in changed),
        "",
    ]
    for key in changed:
        lines.append(f"- `{key}`: `{before.get(key)}` -> `{after.get(key)}`")
    lines.append("")
    same = [c for c in commits if c == head or surface(read, c) == after]
    found: dict = {m: None for m in need}
    for commit in same:
        runs = api(
            f"repos/{repo}/actions/workflows/{WORKFLOW_FILE}/runs"
            f"?head_sha={commit}&per_page=100"
        )
        for run in (runs or {}).get("workflow_runs", []):
            if run.get("status") != "completed" or run.get("conclusion") == "cancelled":
                continue
            for model in need:
                if found[model]:
                    continue
                arts = api(
                    f"repos/{repo}/actions/runs/{run['id']}/artifacts"
                    f"?name={MARKER_PREFIX}{model}"
                )
                if (arts or {}).get("artifacts"):
                    found[model] = run.get("html_url") or str(run["id"])
    missing = [m for m, url in found.items() if not url]
    for model, url in found.items():
        if url:
            lines.append(f"Measured `{model}`: {url}")
    if not missing:
        return Verdict(True, lines)
    lines += [
        "",
        "**No flagship eval has measured "
        + ", ".join(f"`{m}`" for m in missing)
        + " on this PR's commits.** Dispatch it on the Strix Halo pool, then re-run "
        "this check:",
        "",
    ]
    for model in missing:
        lines.append(
            f"    gh workflow run {WORKFLOW_FILE} --repo {repo} --ref <this PR's branch> "
            f"-f model={model} -f tier=smoke"
        )
    lines += [
        "",
        "A fork PR's branch cannot be dispatched: push it to a branch in "
        f"{repo} first. `-f tier=full` is the release-grade sweep. The eval must "
        "run on a commit whose default models match this PR's head; a later push "
        "that leaves them alone keeps it. See CLAUDE.md, 'Run agent evals when "
        "changing LLM-affecting code paths'.",
    ]
    return Verdict(False, lines)


# --- plumbing -----------------------------------------------------------------

#: Seconds any one git or gh call may take before the check fails.
CALL_TIMEOUT_S = 120


def _run(argv: list, **kwargs) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=CALL_TIMEOUT_S,
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise GateError(
            f"`{' '.join(argv)}` did not finish in {CALL_TIMEOUT_S}s. Re-run the "
            "check; if it keeps hanging, the runner's git or GitHub API is stuck."
        ) from exc


def git_read(sha: str, path: str) -> Optional[str]:
    result = _run(["git", "show", f"{sha}:{path}"], encoding="utf-8")
    if result.returncode != 0:
        if "does not exist" in result.stderr or "exists on disk, but not in" in (
            result.stderr
        ):
            return None
        raise GateError(
            f"`git show {sha}:{path}` failed: {result.stderr.strip()}. The job must "
            "check out full history (actions/checkout fetch-depth: 0)."
        )
    return result.stdout


def merge_base(base: str, head: str) -> str:
    result = _run(["git", "merge-base", base, head])
    if result.returncode != 0:
        raise GateError(
            f"`git merge-base {base} {head}` failed: {result.stderr.strip()}. "
            "Check out full history (fetch-depth: 0)."
        )
    return result.stdout.strip()


def gh_api(path: str) -> object:
    result = _run(["gh", "api", "-H", "Accept: application/vnd.github+json", path])
    if result.returncode != 0:
        raise GateError(
            f"`gh api {path}` failed (exit {result.returncode}): "
            f"{result.stderr.strip()}. Check the job's GH_TOKEN and its "
            "`actions: read` and `pull-requests: read` permissions."
        )
    return json.loads(result.stdout)


def pr_commits(repo: str, pr: int, api: Api = gh_api) -> list:
    """The PR's commit shas, newest first."""
    commits = api(f"repos/{repo}/pulls/{pr}/commits?per_page=100") or []
    return [c["sha"] for c in reversed(commits)]


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--base", required=True, help="the PR base branch's sha")
    parser.add_argument("--head", required=True, help="the PR head sha")
    args = parser.parse_args(argv)
    try:
        verdict = evaluate(
            args.repo,
            args.pr,
            merge_base(args.base, args.head),
            args.head,
            git_read,
            gh_api,
            pr_commits(args.repo, args.pr),
        )
    except GateError as exc:
        print(f"::error title=Default model eval gate::{exc}")
        return 1
    text = "\n".join(verdict.lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if not verdict.ok:
        print(
            "::error title=Default model needs a flagship eval::This PR changes a "
            "default or recommended model and no eval_flagship.yml run on its "
            "commits measured it. The job summary names the command to dispatch."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
