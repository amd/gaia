#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The results file a release benchmark writes: one JSON file per benchmark and release.

``eval_terminal_bench.yml`` and ``eval_pc_evals.yml`` both write it, and the
website reads it. The format is described in docs/reference/eval.mdx, "Release
benchmarks". Two rules hold for every file:

- A run that did not measure every task it set out to is ``partial`` and has no
  score, only counts.
- Every string is an identifier, a link or a device name, so no sentence a
  grader or a model wrote can be published by mistake.
- A value nobody measured is null, and ``missing`` beside it says why.

Usage::

    python util/benchmark_results.py check benchmark-terminal-bench.json
    python util/benchmark_results.py summary benchmark-terminal-bench.json
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "gaia/benchmark-results@1"

#: Benchmark id -> (the name people know, how its files are named; see ``asset``).
BENCHMARKS = {
    "terminal-bench": ("Terminal-Bench", "benchmark-terminal-bench"),
    "ai-pc-evals": ("AI PC evals", "benchmark-ai-pc-evals"),
}


def asset(benchmark: str, model: str) -> str:
    """The file one benchmark writes for one model."""
    name = model.split(".", 1)[-1] if model.startswith(("user.", "fireworks.")) else model
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower().removesuffix("-gguf")).strip("-")
    return f"{BENCHMARKS[benchmark][1]}-{slug}.json"


#: An attempt that was measured counts in the score; ``contaminated`` is a fail.
MEASURED = ("pass", "fail", "timeout", "contaminated")
#: An attempt that was not leaves the run partial, except ``not_supported``.
UNMEASURED = ("error", "not_run", "not_supported")
STATUSES = MEASURED + UNMEASURED

CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+~@/-]{0,119}$")
URL = re.compile(r"^https://[A-Za-z0-9./_#?=&%-]{1,300}$")
HARDWARE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.,+()/-]{0,119}$")
STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

#: Added up over the run.
SUMMED = (
    "seconds",
    "steps",
    "model_calls",
    "tool_calls",
    "tool_errors",
    "input_tokens",
    "cached_tokens",
    "output_tokens",
    "cost_usd",
)
ATTEMPT_NUMBERS = SUMMED + (
    "quality",
    "cached_share",
    "peak_context_tokens",
    "context_window",
    "agent_peak_rss_mb",
    "gpu_peak_gb",
    "other_models_loaded",
)
SETUP = {
    "engine": "lemonade name backend build context_tokens temperature top_p top_k slots",
    "model_file": "repo revision file quantization",
    "device": "cpu gpu ram_gb gpu_driver os os_build",
    "prices": "input cached output",
}
#: Every key the file may hold, by the object that holds it.
KEYS = {
    "": "schema benchmark release agent model hardware setup run status partial_reasons caveats "
    "comparison_key totals change known_bad_tasks tasks",
    "benchmark": "id name version source fingerprint url",
    "release": "tag version kind commit",
    "agent": "name version sha256 flags",
    "model": "id provider runs_on judge",
    "run": "url started_at finished_at set attempts_per_task budget_usd spent_usd isolation",
    "setup": " ".join(SETUP) + " missing",
    **SETUP,
    "missing": " ".join(f"{p}.{k}" for p, v in SETUP.items() for k in v.split())
    + " trace "
    + " ".join(ATTEMPT_NUMBERS),
    "totals": "tasks attempts measured passed score score_by_attempt not_supported cached_share "
    + " ".join(SUMMED),
    "change": "from_tag from_score points newly_passing newly_failing",
    "tasks": "id group passed measured attempts",
    "attempts": "status reason trace missing " + " ".join(ATTEMPT_NUMBERS),
    "trace": "tool target ok",
}


class ResultsError(ValueError):
    """The results cannot be published as they are; the message says why."""


def _total(attempts: Iterable[dict[str, Any]], key: str) -> float | None:
    """The sum over the attempts that ran, or None if one of them has no figure."""
    values = [a.get(key) for a in attempts if a["status"] in MEASURED]
    if not values or any(v is None for v in values):
        return None
    return round(sum(values), 6)


def totals(tasks: list[dict[str, Any]], complete: bool) -> dict[str, Any]:
    attempts = [a for t in tasks for a in t["attempts"]]
    measured = [a for a in attempts if a["status"] in MEASURED]
    passed = sum(a["status"] == "pass" for a in attempts)
    out: dict[str, Any] = {
        "tasks": len(tasks),
        "attempts": len(attempts),
        "measured": len(measured),
        "passed": passed,
        "score": None,
        "score_by_attempt": [],
        "not_supported": sum(a["status"] == "not_supported" for a in attempts),
    }
    if complete and measured:
        out["score"] = round(100 * passed / len(measured), 1)
        for i in range(max(len(t["attempts"]) for t in tasks)):
            nth = [t["attempts"][i] for t in tasks if len(t["attempts"]) > i]
            nth = [a for a in nth if a["status"] in MEASURED]
            wins = sum(a["status"] == "pass" for a in nth)
            out["score_by_attempt"].append(round(100 * wins / len(nth), 1))
    for key in SUMMED:
        out[key] = _total(attempts, key)
    out["cached_share"] = _share(out)
    return out


def _share(used: dict[str, Any]) -> float | None:
    """The part of the input tokens the model server reused."""
    if not used.get("input_tokens") or used.get("cached_tokens") is None:
        return None
    return round(used["cached_tokens"] / used["input_tokens"], 4)


def _attempt_row(given: dict[str, Any]) -> dict[str, Any]:
    """*given* with every field present, and a reason for each one a measured attempt lacks."""
    if given["status"] not in MEASURED:
        return {"status": given["status"], "reason": given.get("reason")}
    out = {"reason": None, "trace": None, **dict.fromkeys(ATTEMPT_NUMBERS), **given}
    out["cached_share"] = _share(out)
    why = given.get("missing") or {}
    empty = [k for k in (*ATTEMPT_NUMBERS, "trace") if out[k] is None]
    out["missing"] = {k: why.get(k, "not-recorded") for k in empty}
    if "cached_share" in empty and out["input_tokens"] == 0:
        out["missing"]["cached_share"] = "no-input"
    return out


def build(
    *,
    benchmark: dict[str, Any],
    release: dict[str, Any],
    agent: dict[str, Any],
    model: dict[str, Any],
    hardware: str,
    setup: dict[str, Any],
    run: dict[str, Any],
    tasks: list[dict[str, Any]],
    partial_reasons: Iterable[str] = (),
    caveats: Iterable[str] = (),
    known_bad_tasks: Iterable[str] = (),
) -> dict[str, Any]:
    """The whole file. ``tasks`` is ``[{id, group, attempts}]``; the rest is worked out here."""
    rows = []
    for task in sorted(tasks, key=lambda t: t["id"]):
        attempts = [_attempt_row(a) for a in task["attempts"]]
        done = [a for a in attempts if a["status"] in MEASURED]
        rows.append(
            {
                "id": task["id"],
                "group": task.get("group"),
                "passed": sum(a["status"] == "pass" for a in done),
                "measured": len(done),
                "attempts": attempts,
            }
        )
    reasons, caveats = set(partial_reasons), set(caveats)
    windows = {a.get("context_window") for r in rows for a in r["attempts"]} - {None}
    if len(windows) > 1:
        caveats.add("mixed-context-window")
    if any(a.get("other_models_loaded") for r in rows for a in r["attempts"]):
        caveats.add("other-models-loaded")
    for row in rows:
        for a in row["attempts"]:
            if a["status"] in ("error", "not_run"):
                reasons.add(a.get("reason") or a["status"])
    complete = not reasons and any(r["measured"] for r in rows)
    if not complete and not reasons:
        reasons.add("nothing_measured")
    data = {
        "schema": SCHEMA,
        "benchmark": {"name": BENCHMARKS[benchmark["id"]][0], **benchmark},
        "release": release,
        "agent": agent,
        "model": model,
        "hardware": hardware,
        "setup": setup,
        "run": run,
        "status": "complete" if complete else "partial",
        "partial_reasons": sorted(reasons),
        "caveats": sorted(set(caveats)),
        "comparison_key": "/".join(
            [
                benchmark["id"],
                benchmark.get("fingerprint") or benchmark["version"],
                run["set"],
                model["id"],
            ]
        ),
        "totals": totals(rows, complete),
        "change": None,
        "known_bad_tasks": sorted(set(known_bad_tasks)),
        "tasks": rows,
    }
    return check(data)


def comparable(now: dict[str, Any], before: dict[str, Any]) -> bool:
    """The same tasks on the same model, both measured in full."""
    return (
        now["comparison_key"] == before["comparison_key"]
        and now["status"] == before["status"] == "complete"
    )


def with_change(now: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    """*now* with what moved since *before*. A task counts as passing when most attempts passed."""
    if not comparable(now, before):
        raise ResultsError(
            f"{before['release']['tag']} and {now['release']['tag']} did not measure the same thing."
        )

    def passing(data: dict[str, Any]) -> dict[str, bool]:
        return {
            t["id"]: 2 * t["passed"] > t["measured"]
            for t in data["tasks"]
            if t["measured"]
        }

    old, new = passing(before), passing(now)
    both = sorted(old.keys() & new.keys())
    change = {
        "from_tag": before["release"]["tag"],
        "from_score": before["totals"]["score"],
        "points": round(now["totals"]["score"] - before["totals"]["score"], 1),
        "newly_passing": [i for i in both if new[i] and not old[i]],
        "newly_failing": [i for i in both if old[i] and not new[i]],
    }
    return check({**now, "change": change})


# --- check --------------------------------------------------------------------


def _walk(value: Any, where: str, field: str) -> None:
    if isinstance(value, dict):
        extra = set(value) - set(KEYS.get(field, "").split())
        if extra:
            raise ResultsError(
                f"{where or 'The file'} has {len(extra)} unknown key(s)."
            )
        for key, item in value.items():
            _walk(item, f"{where}.{key}" if where else key, key)
    elif isinstance(value, list):
        for item in value:
            _walk(item, where, field)
    elif isinstance(value, str):
        pattern = {
            "url": URL,
            "hardware": HARDWARE,
            **dict.fromkeys(SETUP["device"].split(), HARDWARE),
            "quantization": HARDWARE,
            "started_at": STAMP,
            "finished_at": STAMP,
        }.get(field, CODE)
        # benchmark.name is one of ours; every other string must be a code.
        if where == "benchmark.name":
            if value not in {name for name, _ in BENCHMARKS.values()}:
                raise ResultsError(f"{where} is not a known benchmark.")
        elif where == "agent.flags":
            if not re.fullmatch(r"--[a-z][a-z0-9-]*", value):
                raise ResultsError(f"{where} holds something that is not a flag name.")
        elif not pattern.fullmatch(value):
            # Not quoted: the log is public and the text is unexpected.
            raise ResultsError(f"{where} holds text that is not an identifier.")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ResultsError(f"{where} is not a finite number.")


def _explained(values: dict[str, Any], holder: dict[str, Any], where: str) -> None:
    for key, value in values.items():
        if key != "reason" and value is None and not holder["missing"].get(key):
            raise ResultsError(f"{where} {key} is null without a reason in missing.")


def check(data: Any) -> dict[str, Any]:
    """Return *data*, or raise if it breaks the format."""
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ResultsError(f"Not a {SCHEMA} file.")
    missing = set(KEYS[""].split()) - set(data)
    if missing:
        raise ResultsError(f"Missing: {', '.join(sorted(missing))}.")
    _walk(data, "", "")
    if data["benchmark"]["id"] not in BENCHMARKS:
        raise ResultsError("benchmark.id is not a known benchmark.")
    if data["release"]["kind"] not in ("rc", "final", "commit"):
        raise ResultsError("release.kind must be rc, final or commit.")
    if not re.fullmatch(r"[0-9a-f]{40}", data["release"]["commit"] or ""):
        raise ResultsError("release.commit must be a full commit id.")
    for part in SETUP:
        flat = {f"{part}.{k}": v for k, v in data["setup"][part].items()}
        _explained(flat, data["setup"], "setup")
    ids = [t["id"] for t in data["tasks"]]
    if len(set(ids)) != len(ids):
        raise ResultsError("A task is listed twice.")
    for task in data["tasks"]:
        for a in task["attempts"]:
            if a["status"] not in STATUSES:
                raise ResultsError(f"{task['id']} has an unknown status.")
            if a["status"] in MEASURED:
                _explained(a, a, "attempt")
            for key in ATTEMPT_NUMBERS:
                v = a.get(key)
                if v is not None and (
                    isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0
                ):
                    raise ResultsError(f"{task['id']}.{key} is not a number of 0 or more.")
    partial = data["status"] == "partial"
    if partial == (data["totals"]["score"] is not None):
        raise ResultsError("A complete run has a score and a partial one has none.")
    if partial != bool(data["partial_reasons"]):
        raise ResultsError("A partial run, and only a partial run, says why.")
    return data


def load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ResultsError(f"Cannot read {path}: {e}") from e
    return check(data)


def save(data: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(check(data), indent=2, ensure_ascii=True) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


# --- summary ------------------------------------------------------------------


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "n/a"
    minutes = round(seconds / 60)
    return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"


def _attempt(a: dict[str, Any]) -> str:
    return a["status"] + (f" ({a['reason']})" if a.get("reason") else "")


def markdown(data: dict[str, Any]) -> str:
    """The job summary."""
    t, rel, run = data["totals"], data["release"], data["run"]
    head = f"## {data['benchmark']['name']} {data['benchmark']['version']}: GAIA {rel['tag']}"
    lines = [head, ""]
    if data["status"] == "partial":
        lines.append(
            f"**Partial run, no score** ({', '.join(data['partial_reasons'])}). "
            f"{t['passed']} of the {t['measured']} attempts it measured passed, "
            f"out of {t['attempts']} planned."
        )
    else:
        spread = t["score_by_attempt"]
        chance = (
            f" Single passes over the tasks scored {min(spread)}% to {max(spread)}%."
            if len(spread) > 1
            else ""
        )
        lines.append(
            f"**{t['score']}%** ({t['passed']} of {t['measured']} attempts passed).{chance}"
        )
    change = data["change"]
    if change:
        lines += [
            "",
            f"Since {change['from_tag']}: {change['points']:+} points "
            f"(from {change['from_score']}%).",
        ]
        for label, key in (
            ("Now passing", "newly_passing"),
            ("Now failing", "newly_failing"),
        ):
            if change[key]:
                lines.append(f"- {label}: {', '.join(f'`{i}`' for i in change[key])}")
    cost = "n/a" if run["spent_usd"] is None else f"${run['spent_usd']:.2f}"
    tokens = [t["input_tokens"], t["cached_tokens"], t["output_tokens"]]
    shown = " / ".join("n/a" if n is None else f"{int(n):,}" for n in tokens)
    lines += [
        "",
        f"- Model: `{data['model']['id']}` ({data['model']['runs_on']}), set `{run['set']}`, "
        f"{run['attempts_per_task']} attempt(s) per task, on {data['hardware']}",
        f"- Agent time {_duration(t['seconds'])}; tokens in / cached / out {shown}; cost {cost}",
    ]
    if t["not_supported"]:
        lines.append(f"- {t['not_supported']} task(s) GAIA's headless mode can't run")
    engine, device = data["setup"]["engine"], data["setup"]["device"]
    parts = [engine["name"], engine["backend"], engine["build"], device["gpu"]]
    known_parts = [str(p) for p in parts if p]
    if known_parts:
        lines.append(f"- Engine: {', '.join(known_parts)}")
    if data["caveats"]:
        lines.append(f"- Caveats: {', '.join(f'`{c}`' for c in data['caveats'])}")
    if data["known_bad_tasks"]:
        bad = ", ".join(f"`{i}`" for i in data["known_bad_tasks"])
        lines.append(f"- The reference solution fails on this runner: {bad}")
    lines += [
        "",
        "<details>",
        "<summary>Every task</summary>",
        "",
        "| Task | Result | Time |",
        "|---|---|---|",
    ]
    for task in data["tasks"]:
        results = ", ".join(_attempt(a) for a in task["attempts"])
        known = [a["seconds"] for a in task["attempts"] if a.get("seconds") is not None]
        lines.append(
            f"| `{task['id']}` | {results} | {_duration(sum(known)) if known else 'n/a'} |"
        )
    lines += ["", "</details>", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=["check", "summary"])
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        data = load(args.file)
    except ResultsError as e:
        print(f"::error title=Benchmark results::{args.file.name}: {e}")
        return 1
    print(markdown(data) if args.command == "summary" else f"{args.file.name} is valid.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
