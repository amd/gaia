# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A short, serial evaluation of the actual repair loop on historical GAIA defects.

The public gaia-fixes suite owns the inputs. The repair sees the pre-fix
checkout and public issue prompt. The grader independently overlays only
the production files onto clean source with the shipped tests.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from gaia import developer_mode
from gaia.engineering import checks
from gaia.engineering.candidate import current, export_tree
from gaia.engineering.isolation import (
    isolated_profile,
    temporary_directory,
    while_enabled,
)
from gaia.engineering.repairs import Repairs
from gaia.engineering.repository import Repository, repository_lock
from gaia.engineering.service import EngineeringService
from gaia.engineering.store import is_json_integer, private_directory

# Pin the public prompt, commits, source and hidden test list. A modified local
# task file must not accidentally send a private example or select another tree.
CASES = {
    "gf-9251": "9e5126ab5394da92f309c2b4c2ba214f5d577cd7c31a4aa5784f531d93823697",
    "gf-6726": "cd8e93f33baf51da71842071a798ba5a31d75a206377f91f6feb024994901fb8",
    "gf-7659": "dfa16e1c164592c78e4b336ff2a0159cfdd95a89d761e6b30f95fb20b89c623d",
}


@dataclass(frozen=True)
class Task:
    id: str
    prompt: str
    gaiafix: dict


def tasks(only=None):
    # The full evaluation dataset lives outside the installed Python package.
    # Ship only the pinned inputs, checked against the public suite in CI.
    path = Path(__file__).with_name("benchmark_cases.json")
    selected = json.loads(path.read_text(encoding="utf-8"))
    result = []
    for key in [only] if only else CASES:
        if key not in CASES or key not in selected:
            raise ValueError("Unknown or missing GAIA repair benchmark")
        task = Task(key, **selected[key])
        data = json.dumps([task.prompt, task.gaiafix], sort_keys=True).encode()
        if hashlib.sha256(data).hexdigest() != CASES[key]:
            raise ValueError(
                "Benchmark inputs changed. Check against the official GAIA suite."
            )
        result.append(task)
    return result


def snapshots(root, task):
    """Cache two immutable revisions per case. Never set a user's development remote."""
    repo = Repository(private_directory(root / task.id))
    git = ("--git-dir", str(repo.repo))
    base = task.gaiafix["base"]
    merge = task.gaiafix["merge"]
    with repository_lock(repo.root / "fetch.lock", timeout=120):
        if not repo.repo.exists():
            repo.git("init", "--bare", "--initial-branch=main", str(repo.repo))
            repo.git(*git, "remote", "add", "origin", repo.remote)
        repo._check_repo()
        repo.git(
            *git,
            "fetch",
            "--depth=1",
            "--no-tags",
            "origin",
            f"{base}:refs/heads/main",
            f"{merge}:refs/gaia/solution",
        )
        if repo.git(*git, "rev-parse", "HEAD") != base:
            raise ValueError("Unexpected baseline")
    return repo


def _overlay(folder, repo, revision, names):
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.resolve() != path:
            raise ValueError("Invalid benchmark file")
        contents = repo.git(
            "--git-dir", str(repo.repo), "show", f"{revision}:{name}", raw=True
        )
        path.write_bytes(contents.encode("utf8"))


def grade(repo, task, source=None):
    """Always run held-out tests on the original harness in a new profile."""
    block = task.gaiafix
    with (
        temporary_directory("gaia-grade-") as tmp,
        isolated_profile() as env,
    ):
        folder = Path(tmp) / "source"
        export_tree(repo, block["base"], folder)
        if source:
            _overlay(folder, *source, block["reference_files"])
        _overlay(folder, repo, block["merge"], block["tests"])
        tests = block["tests"]
        if task.id == "gf-6726":
            # This file also holds environment-dependent memory integrations.
            # Both regressions shipped in these two complete unit-test classes.
            tests = [
                tests[0] + "::" + name
                for name in ("TestUpdateMemoryTool", "TestForgetTool")
            ]
        return checks.python_tests(folder, tests, env)


def trial(repo, task, explicit: bool, model: str):
    started = time.monotonic()
    with temporary_directory("gaia-trial-") as tmp:
        service = EngineeringService(Path(tmp) / "profile", developer_mode=True)
        # A local historical remote makes even a successful trial ineligible for publication.
        service.repository = Repository(service.root / "cache", remote=str(repo.repo))
        manager = Repairs(service, explicit=explicit)
        record = manager.create(None, developer_mode.CODER_GAIA)
        result = manager.repair(
            record,
            task.prompt,
            model=model,
            time_limit_s=150,
            run_tests=True,
        )
        job = manager.get(record["fix_id"])
        row = dict(
            task=task.id,
            model=model,
            status=job["status"],
            attempts=job["attempts"],
            model_s=job["duration_s"],
            steps=job["steps"],
            input_tokens=job["input_tokens"],
            output_tokens=job["output_tokens"],
            cached_tokens=job["cached_tokens"],
            peak_context_tokens=job["peak_context_tokens"],
            tool_counts=job["tool_counts"],
            tool_seconds=job["tool_seconds"],
            llm_retries=job["llm_retries"],
            rate_limited=job["rate_limited"],
            failure_kind=job["failure_kind"],
            checks=job.get("checks", []),
            passed=False,
        )
        if result.exit_code == 0 and job["status"] == "verified":
            candidate = current(manager, job["fix_id"], job["verified"])
            if candidate.base != task.gaiafix["base"]:
                raise RuntimeError("Invalid trial source")
            hidden = grade(repo, task, (service.repository, candidate.tree))
            row.update(held_out=asdict(hidden), passed=hidden.status == "passed")
    row["total_s"] = round(time.monotonic() - started, 2)
    return row


def _summary(check: checks.Check) -> str:
    """Explain an unscorable control run without printing any test output."""
    if check.status not in {
        "passed",
        "assertion",
        "failed",
        "unavailable",
        "timeout",
        "no_tests",
    } or any(
        not is_json_integer(count) or not 0 <= count < 1_000_000
        for count in (check.passed, check.failed)
    ):
        return "unknown"
    return f"{check.status} ({check.passed} passed, {check.failed} failed)"


def run(service, *, explicit=False, trials=1, only=None, emit=None):
    def require():
        developer_mode.require(explicit=explicit)

    require()
    if not is_json_integer(trials) or not 1 <= trials <= 5:
        raise ValueError("Choose one to five trials per task")
    rows = []
    model = developer_mode.saved_coder_model()
    with while_enabled(require):
        for task in tasks(only):
            require()
            repo = snapshots(service.repository.root / "benchmarks", task)
            before = grade(repo, task)
            reference = grade(repo, task, (repo, task.gaiafix["merge"]))
            if (
                before.failed == 0
                or before.status != "assertion"
                or reference.status != "passed"
            ):
                raise RuntimeError(
                    f"Cannot reproduce {task.id}. Original {_summary(before)}. "
                    f"Published fix {_summary(reference)}. No trial scored for this case."
                )
            for number in range(1, trials + 1):
                require()
                row = trial(repo, task, explicit, model)
                row.update(
                    trial=number, before=asdict(before), reference=asdict(reference)
                )
                if emit:
                    emit(row)
                rows.append(row)
    return rows
