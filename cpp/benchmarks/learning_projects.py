# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Restarted multi-project work on public records. Run with learning_bridge.py.

Each instruction is evaluated three times. All attempts receive identical CSVs.
'files' and 'full' inherit identical project scripts from the previous full run
in that project. Only 'full' carries a memory database across processes. The
checker and earlier results stay outside the agent sandbox.
"""

import argparse
import csv
import hashlib
import itertools
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from learning_isolation import agent_turn, staged_project
from learning_transforms import MODEL

INPUTS = {
    "service": ("nyc311.csv",),
    "weather": ("flights.csv", "weather.csv"),
    "fleet": ("flights.csv", "planes.csv"),
}
ARMS = ("cold", "files", "full")
STAGES = ("initial", "repeat", "change", "missing", "switch", "restore")
SUFFIX = (
    " Write only that mapping as result.json in the working folder. Use an integer array "
    "for each group, including zeros. Include only groups with rows. Check your work. "
    "Use the Python standard library. You may create, inspect, edit and reuse project scripts "
    "and run them with run_script. Leave source data intact."
)


def project_request(group, stage):
    if group not in INPUTS or stage not in range(len(STAGES)):
        raise ValueError("Unknown project or stage")
    if group == "service":
        unit = ["agency", "agency", "borough", "borough", "complaint_type", "agency"][
            stage
        ]
        hours = (12, 24, 8, 48, 6, 18)[stage]
        inclusive = stage in (2, 3, 4)
        closed = stage in (3, 4)
        rule = "at least" if inclusive else "strictly over"
        subset = (
            "Only include rows whose status is Closed."
            if closed
            else "Include all statuses."
        )
        prompt = (
            f"Audit nyc311.csv by {unit}. {subset} Use the exact group text or UNKNOWN for blanks. "
            "Keep one row per unique_key, using its last occurrence before filtering. "
            "Compute hours from created_date to closed_date using the full timestamps. "
            "For each group return [total rows, missing either timestamp, negative durations, "
            f"durations {rule} {hours} hours]. Missing and negative durations never count as late."
        )
        return prompt + SUFFIX, (unit, hours, inclusive, closed)
    months = [1, 3, 7, 10, 12, 2] if group == "weather" else [2, 6, 9, 11, 1, 8]
    month = months[stage]
    unit = ("origin", "origin", "carrier", "carrier", "dest", "origin")[stage]
    threshold = (30, 45, 60, 20, 90, 15)[stage]
    column = "dep_delay" if stage in (2, 3, 4) else "arr_delay"
    common = (
        f"Audit flights.csv for month {month} only. Group by {unit}. Count each flight row once, "
        f"including incomplete rows. A severe delay means {column} is present and at least {threshold} minutes. "
    )
    if group == "weather":
        limit = (3, 5, 6, 1, 9, 8)[stage]
        prompt = common + (
            "Join to weather.csv on the exact pair (origin, time_hour). If a key repeats, use its last weather row. "
            f"For each group return [all flights, blank {column}, unmatched weather key, weather matched but "
            f"visib blank, severe delays with known visib strictly below {limit}]."
        )
    else:
        limit = (1995, 2000, 2001, 1988, 2005, 1999)[stage]
        prompt = common + (
            "Join to planes.csv on nonempty tailnum, using the last plane record for duplicates. "
            "Use the aircraft manufacturing year from planes. For each group return "
            f"[all flights, blank tailnum, nonblank tailnum absent in planes, matched plane with blank year, "
            f"severe delays with a known manufacturing year before {limit}]."
        )
    return prompt + SUFFIX, (month, unit, threshold, column, limit)


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def expected(base, group, stage):
    prompt, parameters = project_request(group, stage)
    totals = defaultdict(Counter)
    if group == "service":
        unit, hours, inclusive, closed = parameters
        indexed = {r["unique_key"]: r for r in records(base / "nyc311.csv")}
        for row in indexed.values():
            if closed and row["status"] != "Closed":
                continue
            bucket = totals[row[unit] or "UNKNOWN"]
            bucket[0] += 1
            if not row["closed_date"] or not row["created_date"]:
                bucket[1] += 1
                continue
            duration = (
                datetime.fromisoformat(row["closed_date"])
                - datetime.fromisoformat(row["created_date"])
            ).total_seconds()
            if duration < 0:
                bucket[2] += 1
            elif duration > hours * 3600 or (inclusive and duration == hours * 3600):
                bucket[3] += 1
        width = 4
    else:
        month, unit, threshold, column, limit = parameters
        if group == "weather":
            ref = {
                (r["origin"], r["time_hour"]): r["visib"]
                for r in records(base / "weather.csv")
            }
        else:
            ref = {
                r["tailnum"]: r["year"]
                for r in records(base / "planes.csv")
                if r["tailnum"]
            }
        for row in records(base / "flights.csv"):
            if int(row["month"]) != month:
                continue
            bucket = totals[row[unit]]
            bucket[0] += 1
            if group == "weather":
                key = (row["origin"], row["time_hour"])
                bucket[1] += int(not row[column])
            else:
                key = row["tailnum"]
                if not key:
                    bucket[1] += 1
                    continue
            if key not in ref:
                bucket[2] += 1
            elif not ref[key]:
                bucket[3] += 1
            elif (
                row[column]
                and float(row[column]) >= threshold
                and float(ref[key]) < limit
            ):
                bucket[4] += 1
        width = 5
    if not totals:
        raise ValueError("No rows in this data snapshot")
    return prompt, {
        k: [bucket[i] for i in range(width)] for k, bucket in totals.items()
    }


def read_regular(path, limit):
    """Read only bounded direct children of the disposable project."""
    try:
        attrs = path.lstat()
        if (
            not stat.S_ISREG(attrs.st_mode)
            or attrs.st_nlink != 1
            or attrs.st_size > limit
        ):
            return None
        data = path.read_bytes()
        return data if len(data) <= limit else None
    except (FileNotFoundError, PermissionError, IsADirectoryError):
        return None


def strict_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def grade(project, target):
    data = read_regular(project / "result.json", 128 << 10)
    if data is None:
        return "missing"
    try:
        answer = json.loads(data.decode("utf8"), object_pairs_hook=strict_object)
    except (UnicodeError, ValueError, RecursionError):
        return "invalid"
    if not isinstance(answer, dict) or not all(
        isinstance(v, list) and all(type(n) is int and n >= 0 for n in v)
        for v in answer.values()
    ):
        return "format"
    if answer.keys() != target.keys():
        return "groups"
    return "pass" if answer == target else "counts"


def scripts(project):
    """Only carry short top-level Python sources between restarts."""
    result = {}
    for i, path in enumerate(project.iterdir()):
        if i >= 512:
            raise ValueError("Excessive project output")
        if re.fullmatch(r"[a-zA-Z0-9_-]{1,80}\.py", path.name):
            data = read_regular(path, 64 << 10)
            if data is not None:
                result[path.name] = data
    return {name: result[name] for name in sorted(result)[:12]}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def script_id(previous):
    return digest(
        json.dumps({k: digest(v) for k, v in previous.items()}, sort_keys=True).encode()
    )


def attempt(base, args, group, stage, arm, previous, prompt, target, hashes):
    with tempfile.TemporaryDirectory(dir=base) as temp:
        root = Path(temp)
        project = root / "project"
        # All families are projects in a shared analytics workspace. Files
        # come from that family only. Memory must select the right lesson.
        home = base / "history" if arm == "full" else root / "fresh"
        home.mkdir(exist_ok=True)
        project.mkdir()
        for name in INPUTS[group]:
            shutil.copyfile(args.data / name, project / name)
        for name, source in previous.items():
            (project / name).write_bytes(source)
        with staged_project(project, base) as working:
            row = agent_turn(
                args.binary,
                working,
                home,
                prompt,
                arm == "full",
                steps=args.steps,
                tools=args.tools,
            )
        row.pop("answer")
        status = grade(project, target)
        for name in INPUTS[group]:
            current = read_regular(project / name, 64 << 20)
            if current is None or digest(current) != hashes[name]:
                status = "source-changed"
        after = scripts(project)
        return (
            dict(
                task=f"{group}-{STAGES[stage]}",
                group=group,
                arm=arm,
                stage=stage,
                input_sha256=digest(prompt.encode()),
                scripts_sha256=script_id(previous),
                inherited=len(previous),
                retained=len(after),
                status=status,
                scripts_changed=len(set(previous) ^ set(after))
                + sum(previous[k] != after[k] for k in previous.keys() & after.keys()),
                passed=status == "pass" and not row["failed"],
                **row,
            ),
            after,
        )


def run(args):
    if not 1 <= args.stages <= len(STAGES) or not 2 <= args.steps <= 80:
        raise ValueError("Invalid run budget")
    if not args.groups or len(set(args.groups)) != len(args.groups):
        raise ValueError("Select distinct project names")
    hashes = {
        n: digest((args.data / n).read_bytes())
        for n in sorted({n for g in args.groups for n in INPUTS[g]})
    }
    tasks = [(g, s) for s in range(args.stages) for g in args.groups]
    order = list(itertools.permutations(ARMS))
    saved = {g: {} for g in args.groups}
    with (
        tempfile.TemporaryDirectory(prefix="gaia-data-") as temp,
        args.output.open("x", encoding="utf8") as stream,
    ):

        def save(kind, **row):
            print(json.dumps(dict(type=kind, **row)), file=stream, flush=True)

        save(
            "metadata",
            model=MODEL,
            binary_sha256=digest(args.binary.read_bytes()),
            inputs=hashes,
            steps=args.steps,
            tasks=[f"{g}-{STAGES[s]}" for g, s in tasks],
            arms=ARMS,
            started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        for index, (g, s) in enumerate(tasks):
            prompt, target = expected(args.data, g, s)
            previous = saved[g]
            for position, arm in enumerate(
                order[(s + 2 * args.groups.index(g)) % len(order)]
            ):
                print(
                    f"{index+1}/{len(tasks)} {g} {s} {arm}", file=sys.stderr, flush=True
                )
                row, after = attempt(
                    Path(temp),
                    args,
                    g,
                    s,
                    arm,
                    previous if arm != "cold" else {},
                    prompt,
                    target,
                    hashes,
                )
                save(
                    "probe",
                    order=position,
                    prior_sessions=index if arm == "full" else 0,
                    **row,
                )
                if arm == "full":
                    saved[g] = after
        save("complete", ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--tools")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=24)
    parser.add_argument("--groups", choices=INPUTS, nargs="+", default=list(INPUTS))
    parser.add_argument("--stages", type=int, default=len(STAGES))
    run(parser.parse_args())
