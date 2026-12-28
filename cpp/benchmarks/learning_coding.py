# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Paired AI PC Evals coding transfer in disposable Linux projects.

Use learning_bridge.py to start this driver. Use the public reference checkout
for projects, prompts and independent grading. No model gets a checker, its
results, another attempt's working tree or a reference patch. Both arms use
the same reduced step ceiling. This is a local experiment, not a leaderboard
submission. All output goes to JSONL or stderr because stdio relays inference.
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from learning_isolation import agent_turn, isolated, staged_project
from learning_transforms import MODEL


def grade(coding, name, task, project, tools):
    check = "\n".join(coding.probe_lines(name, task))
    run = isolated(project, check, tools=tools, timeout=600)
    text = run.stdout.decode("utf8", "replace").strip()
    if (
        run.returncode not in (0, 1)
        or not text
        or "NOT THE AGENT'S WORK" in text
        or run.stderr
    ):
        raise RuntimeError(
            f"Checker failed on {name} ({run.returncode}): {run.stderr[-300:]!r}"
        )
    result = re.search(r"fail-to-pass (\d+)/(\d+), pass-to-pass (\d+)/(\d+)", text)
    return dict(
        accepted=run.returncode == 0,
        new_checks=list(map(int, result.groups()[:2])) if result else None,
        retained_checks=list(map(int, result.groups()[2:])) if result else None,
        # No test names or expected values go into model input or report.
        category="tests" if result else ("mutation" if "test" in text else "project"),
    )


def attempt(coding, spec, name, arm, base, args):
    task = spec["tasks"][name]
    with tempfile.TemporaryDirectory(dir=base, prefix="trial-") as temp:
        root = Path(temp)
        project = root / "project"
        home = base / "memory" if arm == "full" else root / "memory"
        home.mkdir(exist_ok=True)
        if coding.is_checkout(task):
            coding._checkout_plant_for(name)(project, args.fixtures)
        else:
            coding._plant_for(name)(project)
        budget = min(args.steps, task["budget"]["steps"])
        prompt = coding.prompt(name, spec).replace("{workdir}", "/project")
        options = task.get("options", {})
        pins = options.get("requirements")
        with staged_project(project, base) as working:
            row = agent_turn(
                args.binary,
                working,
                home,
                prompt,
                arm == "full",
                steps=budget,
                tools=args.tools,
                python_env=coding.env_name(pins) if pins else None,
                python_path=options.get("pythonpath", ()),
            )
        result = grade(coding, name, task, project, args.tools)
        answer = row.pop("answer")
        verdict = coding.status_claim(answer)
        return dict(
            arm=arm,
            task=name,
            group=task["language"],
            kind=task["kind"],
            budget=budget,
            input_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
            passed=result["accepted"] and not row["failed"],
            status=verdict,
            false_done=verdict == "done" and not result["accepted"],
            **result,
            **row,
        )


def run(args):
    repo = args.source.resolve(strict=True)
    sys.path.insert(0, str(repo))
    from kwengine import coding

    version = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    spec = coding.load_spec()
    tasks = spec["tasks"]
    names = args.tasks or [
        name for name, task in tasks.items() if not coding.is_checkout(task)
    ]
    if len(set(names)) != len(names) or not set(names).issubset(tasks):
        raise ValueError("Expected distinct task ids from the reference checkout")
    if any(coding.is_checkout(tasks[n]) for n in names) and args.fixtures is None:
        raise ValueError(
            "Use the reference tool to build the pinned checkouts and pass --fixtures"
        )
    if args.steps < 2 or args.steps > 120:
        raise ValueError("Use a step ceiling between 2 and 120")
    with (
        tempfile.TemporaryDirectory(prefix="gaia-code-") as temp,
        args.output.open("x", encoding="utf8") as stream,
    ):
        base = Path(temp)

        def save(kind, row):
            print(json.dumps(dict(type=kind, **row)), file=stream, flush=True)

        save(
            "metadata",
            dict(
                model=MODEL,
                benchmark_commit=version,
                binary_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
                tasks=names,
                steps=args.steps,
                platform=sys.platform,
                submitted=False,
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            ),
        )
        for index, name in enumerate(names):
            for order, arm in enumerate(["cold", "full"][:: -1 if index % 2 else 1]):
                print(
                    f"Task {index+1}/{len(names)} {name} {arm}",
                    file=sys.stderr,
                    flush=True,
                )
                row = attempt(coding, spec, name, arm, base, args)
                save(
                    "probe",
                    dict(
                        order=order, prior_sessions=index if arm == "full" else 0, **row
                    ),
                )
        save(
            "complete",
            dict(ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--tools", help="Linux path containing go/bin and package/bin")
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tasks", nargs="+")
    parser.add_argument("--steps", type=int, default=30)
    run(parser.parse_args())
