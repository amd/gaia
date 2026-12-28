# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Paired native learning benchmark across independent processes and unseen synthetic inputs.

Run on a loopback model server. Isolated, disposable GAIA homes. No remote
datasets, remote judge, shell, real user files, write tools or network tools.
"""

import argparse
import hashlib
import json
import sqlite3
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
from itertools import zip_longest
from pathlib import Path
from urllib.request import urlopen

from learning_cases import (
    CATALOGUE,
    COMPONENTS,
    FOLLOWUPS,
    HANDOFF_TRANSFER,
    TASKS,
    group,
    make_case,
)
from learning_eval import query, sidecar
from learning_suite import capture, fixture_digest, latest_receipt, snapshot

ARMS = ("cold", "observe", "prompt", "actions", "full")
TOOLS = {
    "skills": ["load_skill"],
    "documents": ["list_indexed_documents", "query_documents", "index_document"],
    "reads": ["file_read", "file_search"],
    "tables": ["file_read", "file_search"],
    "lookup": ["file_read", "file_search", "find_and_read"],
    "delegation": ["delegate_task", "file_read", "file_search"],
}


# Same read-oriented menu on every request. The existing strict grader still
# checks that agents choose the tools appropriate to the task. Native tool
# gating may withhold a tool until the workflow has earned its use.
TOOLBOX = sorted(
    {tool for names in TOOLS.values() for tool in names}
    | {"list_skills", "inspect_learning_prompt"}
)
TOOLBOX_ARMS = ["cold", "observe", "online"]


def rotation(arms, index):
    """Balance first positions across scenarios. Reverse every pair of seeds."""
    shift = (index // 2) % len(arms)
    cycle = arms[shift:] + arms[:shift]
    return cycle[::-1] if index % 2 else cycle


def persisted_sessions(home):
    """Confirm distinct sessions from SQLite after exit, without exporting any IDs."""
    with closing(
        sqlite3.connect((home / "memory.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        return db.execute(
            "SELECT COUNT(DISTINCT session_id) FROM conversations"
        ).fetchone()[0]


def measure(agent, folder, case, row):
    """Meter all model work, including helpers, attempted tool calls and failed tasks."""
    start = time.perf_counter()
    try:
        event = query(
            agent,
            folder,
            case.question,
            max_steps=8,
            collect_metered_failures=True,
            **(case.options or {}),
        )
        wall = time.perf_counter() - start
        timeline = event["performance"]["conversation"]
        calls = [tool["name"] for step in timeline for tool in step["content"]["tools"]]
        learning = event.get("learning", {})
        if not event.get("failed") and not learning:
            raise RuntimeError(
                "No learning event. Check model eligibility and sidecar settings."
            )
        verdict = case.score(event["answer"], calls, learning)
        checks = len(verdict)
        if event.get("failed"):
            verdict.append("agent reported a failed turn")
        if event.get("unexpected_approvals"):
            verdict.append("unexpected permission request denied")
            row["denials"] = event["unexpected_approvals"]
        unexpected = set(calls) - set(TOOLS[row["group"]])
        if unexpected:
            verdict.append("unexpected tool " + ",".join(sorted(unexpected)))
        usage = event["usage"]
        helper = learning.get("helpers", {})
        tokens = (
            usage["input_tokens"] + usage["tokens"]
        )  # already includes helper usage
        cached = usage.get("cached_tokens", 0)
        first = next(
            (
                s["content"]["performance_stats"]
                for s in timeline
                if "performance_stats" in s["content"]
            ),
            {},
        )
        row.update(
            calls=calls,
            errors=verdict,
            passed=not verdict,
            # Keep metering and execution failures separate so changing
            # an answer checker cannot turn a failed run into a pass.
            execution_errors=verdict[checks:],
            answer=event["answer"][:24000],
            answer_chars=len(event["answer"]),
            parent_steps=usage["steps"],
            steps=usage["steps"] + helper.get("steps", 0),
            elapsed=usage["elapsed"],
            input_tokens=usage["input_tokens"],
            output_tokens=usage["tokens"],
            total_tokens=tokens,
            cached_tokens=cached,
            fresh_tokens=tokens - cached,
            first_text_s=event.get("first_text_s"),
            first_tool_s=event.get("first_tool_s"),
            final_only=event.get("final_only", False),
            model_ttft_s=next(
                (
                    s["content"].get("ttft_seconds")
                    for s in timeline
                    if "performance_stats" in s["content"]
                ),
                None,
            ),
            first_input=first.get("prompt_tokens"),
            first_cached=first.get("cached_tokens"),
            wall=wall,
            system_load=event.get("system_load", {}),
            learning=learning,
        )
    except (RuntimeError, OSError, KeyError) as exc:
        row.update(
            infrastructure_failure=True,
            passed=False,
            errors=[str(exc)[:400]],
            wall=time.perf_counter() - start,
        )
    return row


def groups(tasks):
    grouped = defaultdict(list)
    for name in tasks:
        grouped[group(name)].append(name)
    return grouped


def plan(tasks, seed, repeats, exposures, mixed):
    """Yield practice and evaluation in a reproducible, paired order.

    In a single shared history, cycle through workflows before the next example
    of any one workflow. Each workflow still sees both phrasings per task.
    """
    streams = []
    for profile, names in groups(tasks).items():
        episodes = [(profile, profile, i) for i in range(exposures)]
        episodes.extend(
            (profile, name, n) for name in names for n in range(seed, seed + repeats)
        )
        if mixed:
            streams.append(episodes)
        else:
            yield from episodes
    if mixed:
        for round_ in zip_longest(*streams):
            yield from filter(None, round_)


def run(args):
    endpoint = f"http://127.0.0.1:{args.port}/v1"
    with urlopen(endpoint + "/models", timeout=10) as response:
        model = json.load(response)["data"][0]["id"]
    binary = args.binary.resolve()
    args.output.parent.mkdir(exist_ok=True, parents=True)

    broad = getattr(args, "toolbox", False)
    fresh_folders = not getattr(args, "legacy_folders", False)

    def launch(home, profile, arm):
        mode = "full" if arm in ("teach", "cold", "online") else arm
        return sidecar(
            binary,
            endpoint,
            model,
            home,
            True,
            tools=TOOLBOX if broad else TOOLS[profile],
            learning_mode=mode,
        )

    with (
        args.output.open("x", encoding="utf8") as out,
        tempfile.TemporaryDirectory(prefix="gaia-advanced-") as temp,
    ):
        root = Path(temp)

        def save(row):
            print(json.dumps(row, ensure_ascii=True), file=out, flush=True)

        save(
            dict(
                type="metadata",
                model=Path(model).name,
                binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                tasks=args.tasks,
                arms=args.arms,
                exposures=args.exposures,
                repeats=args.repeats,
                seed=args.seed,
                online=args.online,
                mixed=args.mixed,
                verify_sessions=True,
                toolbox=TOOLBOX if broad else None,
                fresh_folders=fresh_folders,
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        )
        training = Counter()
        observing = Counter()
        indices = Counter()
        saved_sessions = Counter()

        def episode(profile, name, seed, arm, order):
            observer = broad and arm == "observe"
            seen = observing if observer else training
            index = indices[profile]
            teach = arm == "teach"
            folder = root / ("shared" if args.mixed else profile)
            history = root / (
                "continuous-history" if args.mixed else profile + "-history"
            )
            if observer:
                history = root / "observer-history"
            # Every first-visit probe needs its own root. Reusing this folder
            # allows an ongoing account to learn here legitimately by visit three.
            workspace = folder
            if name == "isolation":
                workspace = root / (
                    f"independent-{seed}" if fresh_folders else "independent"
                )
            workspace.mkdir(exist_ok=True)
            # Every path belongs to this synthetic, temporary workspace.
            for old in workspace.iterdir():
                if old.is_file():
                    old.unlink()
            case = make_case(name, workspace, seed, teach=teach)
            cohort = (
                "component"
                if name in COMPONENTS
                else "local variant" if name in CATALOGUE else "native"
            )
            row = dict(
                type="teach" if teach else "probe",
                group=profile,
                task=name,
                phase=cohort,
                source=CATALOGUE.get(name),
                seed=seed,
                arm=arm,
                order=order,
                exposures=0 if arm == "cold" else seen[profile],
                prior_sessions=(
                    0
                    if arm == "cold"
                    else sum(seen.values()) if args.mixed else seen[profile]
                ),
                question=case.question,
                input_sha256=fixture_digest(workspace, case.question, case.options),
            )
            if name == "isolation":
                row["isolation_folder"] = workspace.name
            continued = teach or arm == "online" or observer
            # Discard each frozen clone as soon as its receipts are captured.
            # Only the teaching or ongoing database persists between sessions.
            context = (
                nullcontext(history)
                if continued
                else tempfile.TemporaryDirectory(
                    dir=root, prefix=f"probe-{profile}-{index:03d}-{order}-"
                )
            )
            with context as root_name:
                home = Path(root_name)
                if not continued and arm != "cold" and seen[profile]:
                    snapshot(history / "memory.db", home / "memory.db")
                with launch(home, profile, arm) as agent:
                    measure(agent, workspace, case, row)
                if not row.get("infrastructure_failure"):
                    row["after"] = capture(home)
                    count = row["persisted_sessions"] = persisted_sessions(home)
                    # The frozen arms start from a copy of the teaching history.
                    # The live and observation streams own different databases.
                    previous = saved_sessions[history] if arm != "cold" else 0
                    # A terminal model failure may produce a metered final event
                    # without saving either message. Charge all work, claim no
                    # new memory and never attribute an older receipt to it.
                    if (
                        count == previous
                        and not row["passed"]
                        and (
                            "agent reported a failed turn" in row["errors"]
                            and row["steps"] > 0
                            and row["total_tokens"] > 0
                            and row["elapsed"] > 0
                        )
                    ):
                        row.update(unsaved_failure=True, receipt=None)
                    elif count != previous + 1:
                        row["infrastructure_failure"] = True
                        row["errors"].append("unexpected session count in memory")
                    else:
                        row["receipt"] = latest_receipt(home)
                        if continued:
                            saved_sessions[history] = count
            save(row)
            if continued:
                seen[profile] += 1
            if row.get("infrastructure_failure"):
                raise RuntimeError(f"Unmetered {name} {seed} {arm}. See {args.output}.")
            if teach and not row["passed"]:
                # A bad demonstration is part of the cost of learning. Preserve it
                # and test the policy the agent really earned, without reseeding.
                print(f"Training case {profile} failed: {row['errors']}", flush=True)

        for profile, name, seed in plan(
            args.tasks, args.seed, args.repeats, args.exposures, args.mixed
        ):
            if seed < args.exposures:
                episode(profile, name, seed, "teach", seed)
                if seed + 1 == args.exposures and not capture(
                    root / (profile + "-history")
                ):
                    print(
                        f"No version after {training[profile]} {profile} turns. Measuring abstention.",
                        flush=True,
                    )
                continue
            for order, arm in enumerate(rotation(args.arms, indices[profile])):
                episode(profile, name, seed, arm, order)
            indices[profile] += 1
        save(
            {
                "type": "complete",
                "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )


def paired(rows, before, after):
    """One to one joins only. Never drop a failed response from the totals."""
    arms = {before: {}, after: {}}
    if before == after:
        raise ValueError("Choose different arms")
    for row in rows:
        if row.get("type") != "probe" or row["arm"] not in arms:
            continue
        arm = arms[row["arm"]]
        key = (row["task"], row["seed"])
        if key in arm:
            raise ValueError(f"Duplicate {key}")
        if row.get("infrastructure_failure"):
            raise ValueError(f"Unmetered {key}")
        arm[key] = row
    if not arms[before] or arms[before].keys() != arms[after].keys():
        raise ValueError("Unmatched probes")
    return [(r, arms[after][k]) for k, r in arms[before].items()]


def summarize(pairs):
    metrics = ("steps", "total_tokens", "fresh_tokens", "elapsed", "wall")

    def totals(rows):
        latency = {}
        for key in ("model_ttft_s", "first_text_s", "wall"):
            samples = [r[key] for r in rows if r.get(key) is not None]
            latency[key] = {
                "measured": len(samples),
                "median": statistics.median(samples) if samples else None,
                "worst": max(samples, default=None),
            }
        return {
            "latency": latency,
            "passed": sum(r["passed"] for r in rows),
            **{k: sum(r[k] for r in rows) for k in metrics},
            "median_s": statistics.median(r["elapsed"] for r in rows),
        }

    return {
        "n": len(pairs),
        "before": totals([a for a, _ in pairs]),
        "after": totals([b for _, b in pairs]),
        "lost": sum(a["passed"] and not b["passed"] for a, b in pairs),
        "gained": sum(not a["passed"] and b["passed"] for a, b in pairs),
        "faster": sum(b["elapsed"] < a["elapsed"] for a, b in pairs),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--tasks",
        nargs="+",
        choices=sorted(set(TASKS + FOLLOWUPS + HANDOFF_TRANSFER)),
        default=TASKS,
    )
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=["cold", "full"])
    parser.add_argument("--exposures", type=int, default=2)
    parser.add_argument("--seed", type=int, default=12001)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument(
        "--online",
        action="store_true",
        help="Keep evaluating and adapting on each subsequent session",
    )
    parser.add_argument(
        "--mixed",
        action="store_true",
        help="Interleave workflows in one shared folder and database, starting empty",
    )
    parser.add_argument(
        "--toolbox",
        action="store_true",
        help="Shared tool menu and a second continuing history in observation mode",
    )
    parser.add_argument(
        "--legacy-folders",
        action="store_true",
        help="Reproduce the earlier isolation protocol that reused a single folder",
    )
    a = parser.parse_args()
    if a.toolbox and not a.mixed:
        parser.error(
            "The common tool comparison requires --online --mixed --exposures 0"
        )
    if a.mixed and (not a.online or a.exposures):
        parser.error("Shared history requires --online --exposures 0")
    if a.online:
        a.arms = TOOLBOX_ARMS if a.toolbox else ["cold", "online"]
    if (
        (a.exposures < 0 if a.online else a.exposures < 2)
        or a.repeats < 1
        or a.seed < a.exposures
        or len(set(a.arms)) != len(a.arms)
    ):
        parser.error(
            "Use distinct arms, disjoint seeds, and two or more exposures for frozen comparisons"
        )
    if len(set(a.tasks)) != len(a.tasks):
        parser.error("Each task must appear once")
    run(a)
