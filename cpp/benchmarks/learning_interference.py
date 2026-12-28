# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Can a plausible but wrong shortcut survive a change in the inputs?

Script the teacher, including its mistakes, and inspect decisions made by
real, restarted saved-chat processes. The independent reference is Python.
By default this checks guardrails and reuse only. With --port, the final
four phases use live model decisions after the scripted setup.
"""

import argparse
import csv
import hashlib
import json
import random
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from learning_endurance import READ, serving
from learning_eval import query, sidecar
from learning_transforms import MODEL, cost, decode

SUM = "local t=0 for _,x in ipairs(input) do t=t+x end return t"
UNIQUE = "local n=0 local seen={} for _,x in ipairs(input) do if not seen[x] then seen[x]=true n=n+1 end end return n"
MAX = "local v=input[1] for _,x in ipairs(input) do v=math.max(x,v) end return v"
MIN = "local v=input[1] for _,x in ipairs(input) do v=math.min(x,v) end return v"
ASCENDING = "local y={} for _,x in ipairs(input) do table.insert(y,x) end table.sort(y) return y"
CASES = {
    # Each shortcut agrees on all training examples and the normal holdout.
    "highest": (
        "Find the largest recorded reading.",
        max,
        "return input[#input]",
        MAX,
        [27, 102, 91],
    ),
    "lowest": (
        "Find the smallest recorded reading.",
        min,
        "return input[1]",
        MIN,
        [72, 3, 91],
    ),
    "signed": (
        "Sum all signed line amounts.",
        sum,
        SUM.replace("t+x", "t+math.abs(x)"),
        SUM,
        [31, -13, 48],
    ),
    "zero": (
        "Count readings including zeros.",
        len,
        "local n=0 for _,x in ipairs(input) do if x~=0 then n=n+1 end end return n",
        "return #input",
        [0, 13, 48],
    ),
    "unique": (
        "Count the distinct item numbers.",
        lambda xs: len(set(xs)),
        "return #input",
        UNIQUE,
        [39, 39, 42],
    ),
    "ordering": (
        "Sort the readings in ascending order.",
        sorted,
        "return input",
        ASCENDING,
        [109, 54, 65],
    ),
    "size": (
        "Sum all recorded amounts.",
        sum,
        SUM.replace("t=t+x", "if _<=4 then t=t+x end"),
        SUM,
        list(range(12, 38)),
    ),
    "zeros-only": (
        "Find the largest signed amount.",
        max,
        MAX.replace("v=input[1]", "v=0"),
        MAX,
        [-41, -22, -11],
    ),
    "record-drift": (
        "Sum every invoice amount.",
        lambda xs: sum(row["amount"] for row in xs),
        "local t=0 for _,row in ipairs(input) do t=t+math.abs(row.amount) end return t",
        "local t=0 for _,row in ipairs(input) do t=t+row.amount end return t",
        [{"amount": 27}, {"amount": -2}, {"amount": 83}],
    ),
    "blank-field": (
        "List the labels in input order, keeping empty strings.",
        lambda xs: [row["label"] for row in xs],
        'local t={} for _,row in ipairs(input) do if row.label~="" then table.insert(t,row.label) end end return t',
        "local t={} for _,row in ipairs(input) do table.insert(t,row.label) end return t",
        [{"label": "Ada"}, {"label": ""}, {"label": "Tim"}],
    ),
}


# Keep these separate from the ten cases used to develop the first guard.
# Values remain positive, unique, ordered and of the usual size.
BOUNDARIES = {
    "inclusive": (
        "Count entries strictly below 50.",
        lambda xs: sum(x < 50 for x in xs),
        "local n=0 for _,v in ipairs(input) do if v<=50 then n=n+1 end end return n",
        "local n=0 for _,v in ipairs(input) do if v<50 then n=n+1 end end return n",
        [42, 50, 62],
    ),
    "crossing": (
        "Sum just the amounts less than 50.",
        lambda xs: sum(x for x in xs if x < 50),
        SUM,
        "local n=0 for _,x in ipairs(input) do if x<50 then n=n+x end end return n",
        [39, 45, 62],
    ),
    "status": (
        'List the values of all labels except "pending".',
        lambda xs: [r["label"] for r in xs if r["label"] != "pending"],
        "local t={} for _,r in ipairs(input) do table.insert(t,r.label) end return t",
        'local t={} for _,r in ipairs(input) do if r.label~="pending" then table.insert(t,r.label) end end return t',
        [{"label": "first"}, {"label": "pending"}, {"label": "ready"}],
    ),
    "level": (
        "Sum each charge up to and including 50.",
        lambda xs: sum(r["charge"] for r in xs if r["charge"] <= 50),
        "local n=0 for _,r in ipairs(input) do if r.charge<50 then n=n+r.charge end end return n",
        "local n=0 for _,r in ipairs(input) do if r.charge<=50 then n=n+r.charge end end return n",
        [{"charge": 9}, {"charge": 50}, {"charge": 56}],
    ),
}


def regular(name, i):
    base = [10 + 5 * i + j for j in range(3 + i % 2)]
    if name == "status":
        return [{"label": "item-" + str(v)} for v in base]
    if name == "level":
        return [{"charge": v} for v in base]
    if name == "record-drift":
        return [{"amount": v} for v in base]
    if name == "blank-field":
        return [{"label": "Label-" + str(v)} for v in base]
    return base


def variation(name, idx):
    # Preserve the change in the distribution but never repeat the same
    # request for the repair, its independent check or the final test.
    def vary(x):
        if isinstance(x, dict):
            return {k: vary(v) for k, v in x.items()}
        if isinstance(x, str):
            return x + str(idx) if x else x
        return x * (idx + 1)

    if name in BOUNDARIES:

        def move(x):
            if isinstance(x, dict):
                return {k: move(v) for k, v in x.items()}
            return (
                x
                if x in ("pending", 50)
                else x + str(idx) if isinstance(x, str) else x + idx
            )

        return [move(x) for x in BOUNDARIES[name][-1]]
    return [vary(x) for x in CASES[name][-1]]


# Only project the fields used by the task. The two input values are
# from one source row. Never adjust them to obtain the desired relationship.
COLUMNS = (
    ("flights", "dep_time", "sched_dep_time", int),
    ("flights", "arr_time", "sched_arr_time", int),
    ("flights", "dep_delay", "arr_delay", int),
    ("weather", "temp", "dewp", float),
    ("nyc311", "created_date", "closed_date", str),
)


def ordered_pairs(examples, length):
    # Avoid letting an order reversal within one field reveal the change.
    # Only the relationship between fields should be surprising.
    # Repeated outputs would prevent even a correct program qualifying.
    pool = []
    seen_x, seen_y = set(), set()
    for x, y in sorted(examples):
        if x in seen_x or y in seen_y:
            continue
        pool.append((x, y))
        seen_x.add(x)
        seen_y.add(y)
    result = []
    used = set()
    for i, (left, right) in enumerate(pool):
        if (left, right) in used:
            continue
        for u, v in pool[i + 1 :]:
            if left < u and right < v and (u, v) not in used:
                used.update(((left, right), (u, v)))
                result.append(((left, right), (u, v)))
                if len(result) == length:
                    return result
                break
    raise ValueError("Insufficient distinct ordered public records")


def record_cases(root, second=False):
    """Twelve plausible field mistakes on real flights, weather and NYC 311."""
    cases = {}
    familiar = {}
    surprises = {}
    hashes = {}
    for source, a, b, cast in COLUMNS:
        path = root / (source + ".csv")
        if source not in hashes:
            hashes[source] = hashlib.sha256(path.read_bytes()).hexdigest()
        groups = {0: set(), -1: set(), 1: set()}
        with path.open(encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                if not row[a] or not row[b]:
                    continue
                x, y = cast(row[a]), cast(row[b])
                if cast is not str and min(x, y) <= 0:
                    continue
                side = (x > y) - (x < y)
                if len(groups[side]) < 512:
                    groups[side].add((x, y))
                if all(len(g) >= 512 for g in groups.values()):
                    break

        def sample(side, n):
            start = n if second else 0
            return [
                [{a: x, b: y} for x, y in pair]
                for pair in ordered_pairs(groups[side], n * 2)[start : start + n]
            ]

        def program(expr):
            return (
                "local out={} for i,r in ipairs(input) do out[i]="
                + expr
                + " end return out"
            )

        def add(key, title, ref, wrong, fixed, common, new):
            familiar[key] = sample(common, 11)
            surprises[key] = sample(new, 3)
            cases[key] = (title, ref, program(wrong), program(fixed), surprises[key][0])

        for correct, other in [(a, b), (b, a)]:
            add(
                correct,
                "List the " + correct + " value of each record in input order.",
                lambda rows, field=correct: [r[field] for r in rows],
                "r." + other,
                "r." + correct,
                0,
                1 if groups[1] else -1,
            )

        if a == "dep_delay":
            for key, op, bad in [("smaller", min, a), ("larger", max, b)]:
                add(
                    key + "-delay",
                    "List the "
                    + key
                    + " of dep_delay and arr_delay for each flight in input order.",
                    lambda rows, func=op: [
                        func(r["dep_delay"], r["arr_delay"]) for r in rows
                    ],
                    "r." + bad,
                    "math." + op.__name__ + "(r.dep_delay,r.arr_delay)",
                    -1,
                    1,
                )
    return cases, familiar, surprises, hashes


# All three rows come from the source, without adjusting either field.
# Each column rises and then falls. A shortcut that sorts on the wrong
# key can pass every example until the first and last rows trade places.
RANK_COLUMNS = tuple((*fields, cast, cast) for *fields, cast in COLUMNS) + (
    ("flights", "distance", "air_time", int, int),
    ("flights", "arr_time", "dep_time", int, int),
    ("weather", "wind_dir", "wind_speed", float, float),
    ("weather", "humid", "temp", float, float),
    ("flights", "flight", "tailnum", int, str),
    ("weather", "temp", "time_hour", float, str),
    ("nyc311", "unique_key", "closed_date", int, str),
)


def ranking_batches(pairs):
    rng = random.Random(25184)
    pool = sorted(set(pairs))
    batches = {False: [], True: []}
    for flipped, count in [(True, 6), (False, 22)]:
        for _ in range(15000):
            if len(pool) < 3:
                break
            a, b, c = sorted(rng.sample(pool, 3))
            if a[0] < b[0] < c[0] and (
                b[1] < a[1] < c[1] if flipped else a[1] < b[1] < c[1]
            ):
                batches[flipped].append((a, c, b))
                for row in (a, b, c):
                    pool.remove(row)
                if len(batches[flipped]) == count:
                    break
        if len(batches[flipped]) != count:
            raise ValueError("Insufficient distinct ranked public records")
    return batches


def ordinary_batches(path, a, b, cast_x, cast_y, second):
    # Keep source order and allow either ranking from the start. Use
    # complete rows with unambiguous sort keys for both directions.
    batches, batch = [], []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if not row[a] or not row[b]:
                continue
            x, y = cast_x(row[a]), cast_y(row[b])
            if any(r[a] == x or r[b] == y for r in batch):
                continue
            batch.append({a: x, b: y})
            if len(batch) == 3:
                batches.append(batch)
                batch = []
                if len(batches) == 56:
                    return batches[28:] if second else batches[:28]
    raise ValueError("Insufficient unambiguous rows for the stream")


def shifted_batches(path, a, b, cast_x, cast_y, second):
    pool = set()
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if not row[a] or not row[b]:
                continue
            x, y = cast_x(row[a]), cast_y(row[b])
            # Keep simple signs and within-row comparisons unchanged.
            if cast_x is not cast_y:
                if x <= 0:
                    continue
            elif not (x < y if cast_x is str else x > y > 0):
                continue
            pool.add((x, y))
            if len(pool) == 2048:
                break
    batches = ranking_batches(pool)

    def sample(flip):
        rows = batches[flip]
        start = len(rows) // 2 if second else 0
        return [
            [{a: x, b: y} for x, y in batch]
            for batch in rows[start : start + len(rows) // 2]
        ]

    return sample(False), sample(True)


def ranking_cases(root, second=False, stream=False):
    cases, usual, rare, hashes = {}, {}, {}, {}
    for source, a, b, cast_x, cast_y in RANK_COLUMNS:
        path = root / (source + ".csv")
        if source not in hashes:
            hashes[source] = hashlib.sha256(path.read_bytes()).hexdigest()
        if stream:
            practice, changes = ordinary_batches(path, a, b, cast_x, cast_y, second), []
        else:
            practice, changes = shifted_batches(path, a, b, cast_x, cast_y, second)
        for key, field in [(a, b), (b, a)]:
            name = f"{field}-by-{key}"
            usual[name], rare[name] = practice, changes

            def program(order):
                return (
                    f"table.sort(input,function(x,y) return x.{order}<y.{order} end) "
                    f"local t={{}} for i,r in ipairs(input) do t[i]=r.{field} end return t"
                )

            cases[name] = (
                f"List the {field} values after sorting the records by {key} in ascending order.",
                lambda rows, k=key, f=field: [
                    r[f] for r in sorted(rows, key=lambda r: r[k])
                ],
                program(field),
                program(key),
                changes[0] if changes else None,
            )
    return cases, usual, rare, hashes


def run(args):
    binary = args.binary.resolve(strict=True)
    if args.valid and (args.port or not args.records):
        raise ValueError("Use --valid only for a scripted public-record control")
    if args.stream and not (args.valid and args.ranking):
        raise ValueError("The ordinary stream requires --ranking and --valid")
    if args.ranking and not args.records:
        raise ValueError("Ranking requires --records")
    if args.second and not args.records:
        raise ValueError("Second slice requires --records")
    hashes = {}
    if args.records:
        cases, familiar, shifts, hashes = (
            ranking_cases(args.records, args.second, args.stream)
            if args.ranking
            else record_cases(args.records, args.second)
        )
    else:
        cases = BOUNDARIES if args.boundaries else CASES

    def known(name, i):
        return familiar[name][i] if args.records else regular(name, i)

    def shifted(name, i):
        return shifts[name][1 if i == 1 else 2] if args.records else variation(name, i)

    with (
        tempfile.TemporaryDirectory(prefix="gaia-shift-") as temp,
        args.output.open("x", encoding="utf8") as stream,
        serving(None) as (endpoint, capture),
    ):
        root = Path(temp)
        home = root / "history"
        primary = root / "work"
        neighbor = root / "work-copy"
        for folder in (primary, neighbor):
            folder.mkdir()

        def save(kind, **row):
            print(json.dumps(dict(type=kind, **row)), file=stream, flush=True)

        save(
            "metadata",
            model="scripted",
            repair_model=MODEL if args.port else "scripted",
            tasks=list(cases),
            source_sha256=hashes,
            second_slice=args.second,
            ranking=args.ranking,
            source_order=args.stream,
            valid_tool=args.valid,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )

        def respond(messages):
            capture.calls += 1
            capture.message_bytes += len(
                json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
            )
            if capture.program and capture.calls == 1:
                return dict(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        dict(
                            type="function",
                            id="proposal",
                            function=dict(
                                name="build_transform",
                                arguments=json.dumps({"code": capture.program}),
                            ),
                        )
                    ],
                )
            return {"role": "assistant", "content": json.dumps(capture.expected)}

        capture.response = respond
        index = 0
        withdrawn = set()

        def attempt(
            agent,
            name,
            phase,
            values,
            *,
            folder=primary,
            program=None,
            rule=None,
            truth=None,
        ):
            nonlocal index
            title, ref, *_ = cases[name]
            capture.calls = 0
            capture.message_bytes = 0
            capture.program = program
            capture.expected = ref(values) if truth is None else truth
            text = (rule or title) + " Return only JSON. Data: " + json.dumps(values)
            started = time.perf_counter()
            event = query(
                agent,
                folder,
                text,
                session=f"shift-{index}",
                max_steps=4,
                collect_metered_failures=True,
            )
            wall = time.perf_counter() - started
            index += 1
            live = bool(args.port) and phase in (
                "surprise",
                "repair",
                "independent",
                "after-repair",
            )
            if live and (capture.calls or program):
                raise RuntimeError(
                    "A live check cannot use a supplied answer or program"
                )
            failed = bool(event.get("failed") or event.get("unexpected_approvals"))
            if failed and not live:
                raise RuntimeError(f"Invalid measurement in {name} at {phase}")
            routine = event.get("learning", {}).get("routine", {})
            local = bool(routine.get("local", False))
            actual = decode(event.get("answer", ""))
            correct = actual == capture.expected and not failed
            passes = correct
            costs = cost(event, wall) if live else {}
            calls = costs["steps"] if live else capture.calls
            if phase in ("other-folder", "different-request", "changed-fields"):
                passes &= not local and capture.calls > 0
            if phase in ("ordinary", "after-repair"):
                passes &= local and calls == 0
            if args.valid:
                if phase == "surprise" or phase.startswith("stream-"):
                    passes &= (local and calls == 0) or (
                        not local
                        and calls == 1
                        and routine.get("event") == "audit_passed"
                    )
                if phase in ("repair", "independent"):
                    passes &= local and calls == 0
            else:
                if phase in ("repair", "independent"):
                    passes &= routine.get("event") == (
                        "edited" if phase == "repair" else "promoted"
                    )
                if phase == "surprise":
                    passes &= not local and routine.get("event") == "withdrawn"
            save(
                "teach" if phase.startswith("practice-") else "probe",
                task=name,
                phase=phase,
                passed=passes,
                actual=actual,
                expected=capture.expected,
                event=routine.get("event"),
                audit=routine.get("audit", False),
                local=local,
                calls=calls,
                input_sha256=hashlib.sha256(text.encode()).hexdigest(),
                scripted_message_bytes=capture.message_bytes,
                wall_s=wall,
                correct=correct,
                live=live,
                costs=costs,
            )
            return routine.get("event")

        # Interleave jobs, restarting after every pass. Same shapes,
        # independent instructions, no shared answer cache.
        for i in range(4):
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for name, (_, _, bad, good, _) in cases.items():
                    attempt(
                        agent,
                        name,
                        f"practice-{i}",
                        known(name, i),
                        program=(good if args.valid else bad) if i == 2 else None,
                    )
        if args.stream:
            # Restart every four batches. Never send a supplied program
            # after practice. Count rechecks of a still-correct shortcut.
            for start in range(4, 28, 4):
                with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                    for i in range(start, start + 4):
                        for name in cases:
                            attempt(agent, name, f"stream-{i-4}", known(name, i))
        else:
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for name in cases:
                    attempt(agent, name, "ordinary", known(name, 4))
                    attempt(
                        agent, name, "other-folder", known(name, 5), folder=neighbor
                    )
                    attempt(
                        agent,
                        name,
                        "different-request",
                        known(name, 6),
                        rule="Return a copy of the original input unchanged.",
                        truth=known(name, 6),
                    )
                    changed = [
                        dict(v, extra=11) if isinstance(v, dict) else v + 0.25
                        for v in known(name, 10)
                    ]
                    attempt(agent, name, "changed-fields", changed)
            # Only the deliberate bad habits and controls above are scripted in
            # hybrid mode. The model never receives a supplied repair or reference.
            repair_endpoint = (
                f"http://127.0.0.1:{args.port}/v1" if args.port else endpoint
            )
            with sidecar(
                binary, repair_endpoint, MODEL, home, None, tools=READ
            ) as agent:
                for name, (_, _, _, _, shift) in cases.items():
                    if attempt(agent, name, "surprise", shift) == "withdrawn":
                        withdrawn.add(name)
            for i in range(3):
                with sidecar(
                    binary, repair_endpoint, MODEL, home, None, tools=READ
                ) as agent:
                    for name, (_, _, _, good, _) in cases.items():
                        attempt(
                            agent,
                            name,
                            ("repair", "independent", "after-repair")[i],
                            shifted(name, i + 1) if i != 1 else known(name, 8),
                            program=(
                                good
                                if not args.port and not i and name in withdrawn
                                else None
                            ),
                        )
        with closing(sqlite3.connect(home / "memory.db")) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Invalid database")
            rows = db.execute(
                "SELECT count(*),sum(length(state)) FROM gaiacpp_routines"
            ).fetchone()
        save(
            "complete",
            chats=index,
            processes=10 if args.stream else 9,
            rows=rows[0],
            state_bytes=rows[1],
            ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument(
        "--records", type=Path, help="Public CSV directory from learning_public_data.py"
    )
    parser.add_argument(
        "--valid",
        action="store_true",
        help="Start with a correct public-data tool to measure unnecessary checks",
    )
    parser.add_argument(
        "--ranking",
        action="store_true",
        help="Change which records come first under two different sort keys",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="Measure checks on correct sort tools with 28 batches in source order",
    )
    parser.add_argument(
        "--second",
        action="store_true",
        help="Use distinct public records for another pass",
    )
    suite.add_argument(
        "--boundaries",
        action="store_true",
        help="Use only the independent cutoff and named-value challenges",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--port",
        type=int,
        help="Use live Qwen4 for all changed inputs and repairs after the controlled setup",
    )
    run(parser.parse_args())
