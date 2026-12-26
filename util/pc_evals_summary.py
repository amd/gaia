#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Write the three answer-free files the admin dashboard reads for AI PC evals.

ai-pc-evals keeps its answers secret, and this repository's artifacts are
public. So an eval job uploads only what this tool writes, built from the
scoreboard file ``tools/results_tables.py --scoreboard-out`` produces (its
documented, answer-free format). It never opens a graded run folder.

- ``summary``: one machine's ``pc-evals-summary.json``, from one scoreboard
  file per suite it ran, or ``--skipped REASON`` for a run that measured nothing.
- ``stability``: ``pc-evals-stability.json``, each task's record over the runs
  that used the same tasks.
- ``verdict``: ``pc-evals-verdict.json``, the release-gate result.

Only identifiers leave: every string is checked against the same pattern the
dashboard enforces (``workers/admin/src/pcevals.ts``), so a sentence from a
grader or a judge cannot be written by mistake.

Usage::

    python util/pc_evals_summary.py summary --leg halo-1 --tier full --harness gaiacpp \\
        --suite everyday=everyday.json --suite developer=developer.json --out out/pc-evals-summary.json
    python util/pc_evals_summary.py stability --history history/ --current out/ --out out/pc-evals-stability.json
    python util/pc_evals_summary.py verdict --history history/ --current out/ --out out/pc-evals-verdict.json

``--history`` holds one folder per earlier run, oldest first by name, each with
that run's summary files. ``--current`` holds this run's.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

SUMMARY_SCHEMA = "gaia/pc-evals-summary@1"
STABILITY_SCHEMA = "gaia/pc-evals-stability@1"
VERDICT_SCHEMA = "gaia/pc-evals-verdict@1"

SKIPS = ("POOL_BUSY", "MAIN_UNCHANGED", "NO_JUDGE_QUOTA", "NO_RELEASE", "SETUP_FAILED")
GRADED = ("PASS", "FAIL", "TIMEOUT")
FAILED = ("FAIL", "TIMEOUT")
UNMEASURED = ("NOT_GRADED", "INFRA_ERROR")

WARM_UP = "verify-"

CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+@/-]{0,119}$")

# A task is stable after this many graded runs with at most this many failures in the last ten.
STABLE_MIN_RUNS = 8
STABLE_MAX_FAILS = 1


class ContractError(ValueError):
    """The input cannot be turned into a file the dashboard accepts."""


def _code(value: Any, where: str) -> str:
    if not isinstance(value, str) or not CODE.match(value):
        raise ContractError(
            f"{where} must be an identifier (letters, digits and . _ : + @ / -, no spaces, "
            f"at most 120 characters); got {value!r}."
        )
    return value


def _opt_code(value: Any, where: str) -> str | None:
    return None if value is None else _code(value, where)


def _seconds(value: Any, where: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError(f"{where} must be a number of zero or more; got {value!r}.")
    if not math.isfinite(value) or value < 0:
        raise ContractError(f"{where} must be a number of zero or more; got {value!r}.")
    return value


def _isolation(value: Any, path: Path) -> str | None:
    """The kind of isolation only: "separate-user:<name>" names a local account, which stays on the machine."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContractError(f"{path}: isolation must be text or null; got {value!r}.")
    return value.split(":", 1)[0]


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ContractError(f"Cannot read {path}: {e}") from e


def _task_status(task: dict[str, Any], where: str) -> str:
    note = task.get("note")
    if note == "contaminated":
        return "CONTAMINATED"
    if note == "not recorded":
        return "FAIL"
    passed = task.get("pass")
    if passed is None:
        return "NOT_GRADED"
    if not isinstance(passed, bool):
        raise ContractError(
            f"{where}.pass must be true, false or null; got {passed!r}."
        )
    if passed:
        return "PASS"
    return "TIMEOUT" if task.get("timed_out") is True else "FAIL"


def _one_arm(board: dict[str, Any], path: Path) -> dict[str, Any]:
    arms = board.get("arms")
    if not isinstance(arms, dict) or len(arms) != 1:
        n = len(arms) if isinstance(arms, dict) else 0
        raise ContractError(
            f"{path} holds {n} experiments; a CI scoreboard must hold exactly one. "
            "Write each suite's run to its own --scoreboard-out file."
        )
    arm = next(iter(arms.values()))
    if not isinstance(arm, dict) or not isinstance(arm.get("tasks"), dict):
        raise ContractError(f"{path}: the experiment has no tasks object.")
    return arm


def build_summary(
    *,
    leg: str,
    suites: list[tuple[str, Path]],
    tier: str | None = None,
    harness: str | None = None,
    judge_model: str | None = None,
    audit: str | None = None,
    skipped: str | None = None,
    bench_version: str | None = None,
    tasks_fingerprint: str | None = None,
    minutes: dict[str, float | None] | None = None,
) -> dict[str, Any]:
    """One machine's summary. Free text in the scoreboard (notes, source, machine) is never copied."""
    if skipped is not None and skipped not in SKIPS:
        raise ContractError(
            f"--skipped must be one of {', '.join(SKIPS)}; got {skipped!r}."
        )
    if skipped and suites:
        raise ContractError(
            "A skipped run measured nothing: give --skipped or --suite files, not both."
        )
    if not skipped and not suites:
        raise ContractError(
            f"No --suite file given. A run that measured nothing must say why: --skipped {'|'.join(SKIPS)}."
        )

    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    version, fingerprint = bench_version, tasks_fingerprint
    models: set[str] = set()
    isolations: set[str | None] = set()
    for suite, path in suites:
        _code(suite, "A --suite name")
        board = _load(path)
        if not isinstance(board, dict):
            raise ContractError(f"{path} is not a scoreboard object.")
        arm = _one_arm(board, path)
        # An experiment's own "eval" wins, and null there means unknown.
        ev = arm["eval"] if "eval" in arm else board.get("eval")
        if not isinstance(ev, dict) or not ev.get("version") or not ev.get("tasks"):
            raise ContractError(
                f"{path} does not record the eval version and task fingerprint it was graded with."
            )
        for name, have, got in (
            ("version", version, ev["version"]),
            ("task fingerprint", fingerprint, ev["tasks"]),
        ):
            if have is not None and have != got:
                raise ContractError(
                    f"{path} was graded with eval {name} {got!r}, but this run is {have!r}. One run measures one release."
                )
        version, fingerprint = ev["version"], ev["tasks"]
        if arm.get("model"):
            models.add(arm["model"])
        isolations.add(_isolation(arm.get("isolation"), path))
        for task_id, task in sorted(arm["tasks"].items()):
            at = f"{path}: tasks[{task_id!r}]"
            if not isinstance(task, dict):
                raise ContractError(f"{at} is not an object.")
            if task.get("set") == "heldout":
                raise ContractError(
                    f"{at} is a held-out task. Its id is not public, so CI runs the public set only."
                )
            # Warm-ups check the setup; the benchmark's own totals leave them out too.
            if task_id.startswith(WARM_UP):
                continue
            if task_id in seen:
                raise ContractError(
                    f"Task {task_id!r} appears in two suites of one run."
                )
            seen.add(task_id)
            tasks.append(
                {
                    "id": _code(task_id, f"{at} id"),
                    "suite": suite,
                    "status": _task_status(task, at),
                    "seconds": _seconds(task.get("wall_s"), f"{at}.wall_s"),
                }
            )
        not_run = (arm.get("summary") or {}).get("not_run") or []
        if not isinstance(not_run, list):
            raise ContractError(f"{path}: summary.not_run must be a list.")
        for task_id in sorted(_code(t, f"{path}: not_run id") for t in not_run):
            if task_id.startswith(WARM_UP):
                continue
            if task_id in seen:
                raise ContractError(
                    f"{path}: task {task_id!r} is listed as not run and also has a result."
                )
            seen.add(task_id)
            tasks.append(
                {
                    "id": _code(task_id, f"{path}: not_run id"),
                    "suite": suite,
                    "status": "SKIPPED_NOT_RUN",
                    "seconds": None,
                }
            )

    if not skipped and not tasks:
        raise ContractError(
            f"The scoreboards list no tasks. A run that measured nothing must say why: --skipped {'|'.join(SKIPS)}."
        )
    if len(models) > 1:
        raise ContractError(
            f"The suites of one run used different models: {', '.join(sorted(models))}."
        )
    if len(isolations) > 1:
        isolation: str | None = "mixed"
    else:
        isolation = next(iter(isolations), None)
    if version is None or fingerprint is None:
        raise ContractError(
            "A skipped run still names what it would have measured: give --bench-version and --tasks-fingerprint."
        )
    mins = minutes or {}
    return {
        "schema": SUMMARY_SCHEMA,
        "leg": _code(leg, "--leg"),
        "tier": _opt_code(tier, "--tier"),
        "benchmark": {
            "version": _code(version, "The eval version"),
            "tasks_fingerprint": _code(fingerprint, "The task fingerprint"),
        },
        "harness": _opt_code(harness, "--harness"),
        "agent_model": _opt_code(next(iter(models), None), "The scoreboard's model"),
        "judge_model": _opt_code(judge_model, "--judge-model"),
        "isolation": _opt_code(isolation, "The scoreboard's isolation"),
        "audit": _opt_code(audit, "--audit"),
        "skipped": skipped,
        "minutes": {
            k: _seconds(mins.get(k), f"--{k}-minutes")
            for k in ("queue", "setup", "agent", "grading")
        },
        "tasks": tasks,
    }


def _read_run(folder: Path) -> list[dict[str, Any]]:
    """Every machine's summary of one run. The stability and verdict files beside them are not summaries."""
    out = []
    for path in sorted(folder.rglob("*.json")):
        data = _load(path)
        schema = data.get("schema") if isinstance(data, dict) else None
        if schema == SUMMARY_SCHEMA:
            out.append(data)
        elif schema not in (STABILITY_SCHEMA, VERDICT_SCHEMA):
            # A summary this tool cannot read would silently drop that machine's tasks.
            raise ContractError(
                f"{path} has schema {schema!r}; expected one of {SUMMARY_SCHEMA}, {STABILITY_SCHEMA}, {VERDICT_SCHEMA}."
            )
    return out


def _run_results(summaries: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Task id -> (suite, status) for one run; a task two machines both report is an error."""
    out: dict[str, tuple[str, str]] = {}
    for s in summaries:
        for t in s["tasks"]:
            if t["id"] in out:
                raise ContractError(
                    f"Task {t['id']!r} was reported by two machines of one run."
                )
            out[t["id"]] = (t["suite"], t["status"])
    return out


def _fingerprint(summaries: list[dict[str, Any]], where: str) -> str:
    prints = {s["benchmark"]["tasks_fingerprint"] for s in summaries}
    if len(prints) != 1:
        raise ContractError(
            f"{where}: the machines of one run must share one task fingerprint; found {sorted(prints) or 'no summary files'}."
        )
    return prints.pop()


def _history(
    history: Path | None, fingerprint: str
) -> list[dict[str, tuple[str, str]]]:
    """Earlier runs on the same tasks, oldest first. A new benchmark release starts a new record."""
    if history is None:
        return []
    if not history.is_dir():
        raise ContractError(f"--history {history} is not a folder.")
    runs = []
    folders = sorted(p for p in history.iterdir() if p.is_dir())
    if len({len(p.name) for p in folders}) > 1:
        # "run-10" sorts before "run-9"; names of one length (a timestamp) cannot be misordered that way.
        raise ContractError(
            f"The folders in --history {history} must have names of one length that sort oldest first, "
            "for example 20261216T0100Z."
        )
    for folder in folders:
        # Every run writes a summary, even one that measured nothing, so an empty folder is a failed download.
        if _fingerprint(_read_run(folder), str(folder)) == fingerprint:
            runs.append(_run_results(_read_run(folder)))
    return runs


def _record(runs: list[dict[str, tuple[str, str]]], task_id: str) -> tuple[int, int]:
    graded = [r[task_id][1] for r in runs if task_id in r and r[task_id][1] in GRADED]
    return len(graded), sum(1 for s in graded[-10:] if s in FAILED)


def _stable(runs: list[dict[str, tuple[str, str]]], task_id: str) -> bool:
    graded, fails = _record(runs, task_id)
    return graded >= STABLE_MIN_RUNS and fails <= STABLE_MAX_FAILS


def build_stability(
    current: list[dict[str, Any]],
    history: list[dict[str, tuple[str, str]]],
    protected: set[str],
) -> dict[str, Any]:
    now = _run_results(current)
    runs = [*history, now]
    tasks = []
    for task_id in sorted(now):
        graded, fails = _record(runs, task_id)
        tasks.append(
            {
                "id": task_id,
                "suite": now[task_id][0],
                "graded_runs": graded,
                "fails_last_10": fails,
                "stable": _stable(runs, task_id),
                "protected": task_id in protected,
            }
        )
    return {
        "schema": STABILITY_SCHEMA,
        "tasks_fingerprint": _fingerprint(current, "--current"),
        "tasks": tasks,
    }


def build_verdict(
    current: list[dict[str, Any]],
    history: list[dict[str, tuple[str, str]]],
    protected: set[str],
    *,
    enforce: bool,
    require_full: bool,
    waiver_by: str | None = None,
) -> dict[str, Any]:
    """
    FAIL when the run measured nothing or lost a result, when a task reached for
    answers, or when a stable or protected task failed in this run and in its
    last graded run before it. One failure of such a task is noise, not a verdict.
    """
    now = _run_results(current)
    reasons: list[dict[str, str | None]] = []
    # A machine that measured nothing took its share of the tasks with it.
    if not now or any(s.get("skipped") for s in current):
        reasons.append({"code": "UNMEASURED", "task": None})
    if require_full and any(s.get("tier") != "full" for s in current):
        reasons.append({"code": "NO_FULL_RUN", "task": None})
    if any(s.get("audit") not in (None, "clean") for s in current):
        reasons.append({"code": "CONTAMINATED", "task": None})
    for task_id in sorted(now):
        status = now[task_id][1]
        if status == "CONTAMINATED":
            reasons.append({"code": "CONTAMINATED", "task": task_id})
        elif status in UNMEASURED:
            reasons.append({"code": "UNMEASURED", "task": task_id})
        elif status in FAILED:
            before = [
                r[task_id][1]
                for r in history
                if task_id in r and r[task_id][1] in GRADED
            ]
            if not before or before[-1] not in FAILED:
                continue
            if task_id in protected:
                reasons.append({"code": "PROTECTED_TASK_FAILED_TWICE", "task": task_id})
            elif _stable(history, task_id):
                reasons.append({"code": "STABLE_TASK_FAILED_TWICE", "task": task_id})
    # A task the last graded run measured and this one did not is a lost result, whatever the reason.
    measured = [r for r in history if any(s in GRADED for _, s in r.values())]
    if measured:
        for task_id in sorted(measured[-1]):
            was, is_now = measured[-1][task_id][1], now.get(task_id, ("", "MISSING"))[1]
            if was in GRADED and (is_now == "MISSING" or is_now.startswith("SKIPPED_")):
                reasons.append({"code": "UNMEASURED", "task": task_id})
    failed = bool(reasons)
    # Too few graded runs on these tasks to call any of them stable: reported, and never a reason to fail.
    graded_now = any(s in GRADED for _, s in now.values())
    if len(measured) + graded_now < STABLE_MIN_RUNS:
        reasons.append({"code": "BENCHMARK_TOO_NEW", "task": None})
    verdict = "FAIL" if failed else "PASS"
    if failed and waiver_by:
        verdict = "WAIVED"
    return {
        "schema": VERDICT_SCHEMA,
        "verdict": verdict,
        "enforced": enforce,
        "reasons": reasons,
        "waiver_by": (
            _opt_code(waiver_by, "--waiver-by") if verdict == "WAIVED" else None
        ),
    }


def _protected(path: Path | None) -> set[str]:
    if path is None:
        return set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise ContractError(f"Cannot read --protected {path}: {e}") from e
    return {
        _code(line.strip(), f"{path}: a protected task id")
        for line in lines
        if line.strip() and not line.startswith("#")
    }


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path}")


def _suite_arg(value: str) -> tuple[str, Path]:
    name, sep, path = value.partition("=")
    if not sep or not name or not path:
        raise argparse.ArgumentTypeError(
            f"--suite takes NAME=SCOREBOARD.json; got {value!r}"
        )
    return name, Path(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    s = sub.add_parser("summary", help="one machine's pc-evals-summary.json")
    s.add_argument(
        "--leg", required=True, help="this machine's name within the run, e.g. halo-1"
    )
    s.add_argument(
        "--suite",
        action="append",
        default=[],
        type=_suite_arg,
        metavar="NAME=SCOREBOARD.json",
    )
    s.add_argument("--tier")
    s.add_argument("--harness")
    s.add_argument("--judge-model")
    s.add_argument("--audit", help="the audit's result as one word, e.g. clean")
    s.add_argument("--skipped", choices=SKIPS, help="why the run measured nothing")
    s.add_argument(
        "--bench-version",
        help="needed with --skipped; otherwise read from the scoreboards",
    )
    s.add_argument(
        "--tasks-fingerprint",
        help="needed with --skipped; otherwise read from the scoreboards",
    )
    for k in ("queue", "setup", "agent", "grading"):
        s.add_argument(f"--{k}-minutes", type=float)
    s.add_argument("--out", required=True, type=Path)

    for name, text in (
        ("stability", "pc-evals-stability.json"),
        ("verdict", "pc-evals-verdict.json"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument(
            "--current",
            required=True,
            type=Path,
            help="folder with this run's summary files",
        )
        p.add_argument(
            "--history",
            type=Path,
            help="folder with one sub-folder per earlier run, oldest first by name",
        )
        p.add_argument(
            "--protected", type=Path, help="file listing protected task ids, one a line"
        )
        p.add_argument("--out", required=True, type=Path)
        if name == "verdict":
            p.add_argument(
                "--enforce",
                action="store_true",
                help="the release waits on this verdict",
            )
            p.add_argument(
                "--require-full",
                action="store_true",
                help="fail unless every machine ran the full tier",
            )
            p.add_argument("--waiver-by", help="who waived a failing verdict (a login)")

    args = parser.parse_args(argv)
    try:
        if args.command == "summary":
            data = build_summary(
                leg=args.leg,
                suites=args.suite,
                tier=args.tier,
                harness=args.harness,
                judge_model=args.judge_model,
                audit=args.audit,
                skipped=args.skipped,
                bench_version=args.bench_version,
                tasks_fingerprint=args.tasks_fingerprint,
                minutes={
                    k: getattr(args, f"{k}_minutes")
                    for k in ("queue", "setup", "agent", "grading")
                },
            )
        else:
            current = _read_run(args.current)
            history = _history(args.history, _fingerprint(current, "--current"))
            protected = _protected(args.protected)
            if args.command == "stability":
                data = build_stability(current, history, protected)
            else:
                data = build_verdict(
                    current,
                    history,
                    protected,
                    enforce=args.enforce,
                    require_full=args.require_full,
                    waiver_by=args.waiver_by,
                )
    except ContractError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    _write(args.out, data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
