# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Refresh the measured tables of the GAIA learning report from complete logs."""

import argparse
import json
import math
from collections import Counter
from html import escape
from itertools import product
from pathlib import Path
from statistics import median

import numpy as np
from learning_suite import FAMILIES

CHECKPOINTS = (0, 1, 2, 5, 10, 25)
ARMS = ("off", "preferences", "hints", "tools", "full", "shuffled")
FILE_TASKS = ("files", "composition", "recovery")
NAMES = dict(
    zip(
        FAMILIES,
        (
            "Preferences",
            "Skill correction",
            "Git review",
            "File lookup",
            "Documents",
            "Web research",
            "Two reads",
            "Tool composition",
            "Recovery",
            "Retention",
        ),
        strict=True,
    )
)


def read(path):
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()
    ]


def require_grid(rows, fields, axes):
    keys = Counter(tuple(r[f] for f in fields) for r in rows)
    expected = Counter(product(*axes))
    if keys != expected:
        raise ValueError(
            f"Incomplete or duplicate observations for {fields}. "
            f"Missing {list(expected-keys)[:2]}, unexpected {list(keys-expected)[:2]}"
        )


def load_live(path, families):
    meta, *rows = read(path)
    probes = [r for r in rows if r["phase"] == "probe"]
    lessons = [r for r in rows if r["phase"] == "teach"]
    if len(lessons) + len(probes) != len(rows):
        raise ValueError("Unrecognized measurement phase")
    seeds = sorted({r["seed"] for r in probes})
    if not seeds:
        raise ValueError("No probes")
    require_grid(
        probes, ("family", "exposures", "seed"), (families, CHECKPOINTS, seeds)
    )
    require_grid(
        lessons,
        ("family", "exposures"),
        (families, range(25) if families == FAMILIES else []),
    )
    return meta, probes, lessons


def table(headings, rows):
    head = "".join(f"<th scope='col'>{escape(cell)}</th>" for cell in headings)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def total(rows, key):
    if any(r.get(key) is None for r in rows):
        return None
    return sum(r[key] for r in rows)


def fmt(n, digits=0):
    return "n/a" if n is None else f"{n:,.{digits}f}"


def divide(n, d):
    return n / d if d and n is not None else None


def aggregate(rows):
    latency = sorted(r["elapsed"] for r in rows if "elapsed" in r)
    complete = len(latency) == len(rows)
    return {
        **{
            k: total(rows, k)
            for k in (
                "steps",
                "input_tokens",
                "tokens",
                "cached_tokens",
                "total_tokens",
                "elapsed",
                "wall",
                "passed",
            )
        },
        "count": len(rows),
        "median": median(latency) if complete else None,
        "p95": latency[math.ceil(0.95 * len(latency)) - 1] if complete else None,
        "calls": sum(len(r["calls"]) for r in rows) if complete else None,
    }


def score(a):
    return f"{a['passed']}/{a['count']}"


def curve(points):
    cards = []
    for label, key, digits in (
        ("Tasks solved", "passed", 0),
        ("Model steps", "steps", 0),
        ("Tokens", "total_tokens", 0),
        ("Seconds", "elapsed", 2),
    ):
        values = [a[key] for a in points]
        top = max([1, *(v for v in values if v is not None)])
        bars = "".join(
            (
                f'<div class="track {"on" if i else ""}"><b>{i}</b><span><i style="width:{v/top*68:.2f}%"></i>{fmt(v, digits)}</span></div>'
                if v is not None
                else f'<div class="track"><b>{i}</b><span>n/a</span></div>'
            )
            for i, v in zip(CHECKPOINTS, values, strict=True)
        )
        cards.append(f"<article><h3>{label}</h3>{bars}</article>")
    return '<div class="grid">' + "".join(cards) + "</div>"


def breakdown(data):
    output = "<details><summary>Individual probes by family</summary>"
    for family, name in NAMES.items():
        group = sorted(
            (r for r in data if r["family"] == family),
            key=lambda r: (r["seed"], r["exposures"]),
        )
        if not group:
            continue
        rows = [
            [
                r["seed"],
                r["exposures"],
                "Pass" if r["passed"] else "Fail",
                fmt(r.get("steps")),
                fmt(r.get("total_tokens")),
                fmt(r.get("elapsed"), 2),
                ", ".join(r.get("calls", [])) or "—",
            ]
            for r in group
        ]
        output += (
            "<h3>"
            + name
            + "</h3>"
            + table(
                [
                    "Seed",
                    "Prior tasks",
                    "Result",
                    "Steps",
                    "Tokens",
                    "s",
                    "Tool records",
                ],
                rows,
            )
        )
    return output + "</details>"


def checkpoint_table(data):
    points = [aggregate([r for r in data if r["exposures"] == i]) for i in CHECKPOINTS]
    output = curve(points)
    summary = []
    detail = []
    for i, a in zip(CHECKPOINTS, points, strict=True):
        summary.append(
            [
                i,
                score(a),
                fmt(a["steps"]),
                fmt(a["total_tokens"]),
                fmt(a["elapsed"], 2),
                fmt(divide(a["steps"], a["passed"]), 2),
                fmt(divide(a["total_tokens"], a["passed"])),
                fmt(divide(a["elapsed"], a["passed"]), 2),
            ]
        )
        detail.append(
            [
                i,
                fmt(a["input_tokens"]),
                fmt(a["cached_tokens"]),
                fmt(a["tokens"]),
                fmt(a["calls"]),
                fmt(a["median"], 2),
                fmt(a["p95"], 2),
                fmt(a["wall"], 2),
            ]
        )
    output += table(
        [
            "Prior tasks",
            "Solved",
            "Steps",
            "Tokens",
            "Time (s)",
            "Steps / win",
            "Tokens / win",
            "s / win",
        ],
        summary,
    )
    output += (
        "<details><summary>Token breakdown and latency distribution</summary>"
        + table(
            [
                "Prior tasks",
                "Input",
                "Cached input",
                "Output",
                "Tool records",
                "Median (s)",
                "p95 (s)",
                "Wall (s)",
            ],
            detail,
        )
        + "</details>"
    )
    return output + breakdown(data)


def comparison(before, after, families):
    rows = []
    for f in [*families, None]:
        a, b = [
            aggregate([r for r in group if not f or r["family"] == f])
            for group in (before, after)
        ]
        cells = [NAMES.get(f, "Total"), score(a) + " → " + score(b)]
        for k, d in (("steps", 0), ("total_tokens", 0), ("elapsed", 2)):
            cells.append(fmt(a[k], d) + " → " + fmt(b[k], d))
        rows.append(cells)
    return table(["Family", "Solved", "Steps", "Tokens", "Seconds"], rows)


def live(data, lessons):
    output = checkpoint_table(data)
    output += "<h3>Changes by family from zero to 25 prior tasks</h3>"
    output += comparison(
        [r for r in data if not r["exposures"]],
        [r for r in data if r["exposures"] == 25],
        FAMILIES,
    )
    failures = [
        [NAMES[r["family"]], r["exposures"], r["seed"], ", ".join(r["errors"])]
        for r in data
        if not r["passed"]
    ]
    if failures:
        output += (
            "<details><summary>Every missed probe</summary>"
            + table(["Task", "Exposure", "Seed", "Missing or failed check"], failures)
            + "</details>"
        )
    a = aggregate(lessons)
    output += f"""<p>The {len(lessons)} teaching turns used {fmt(a['steps'])} steps, {fmt(a['total_tokens'])} tokens and {fmt(a['elapsed'], 1)} seconds.
    {score(a)} met their teaching checks. {sum(bool(r.get("infrastructure_failure")) for r in lessons+data)} turns had infrastructure errors.
    These are separate costs. The experiment did not measure how much of this work a user would have done anyway, so there is no measured payback point.</p>"""
    return output


def replay(data, rerun, intermediate=None):
    def eligible(r):
        return r["family"] in FILE_TASKS and r["exposures"] >= 2

    a, b = [[r for r in group if eligible(r)] for group in (data, rerun)]
    fields = ("family", "exposures", "seed")
    if sorted(tuple(r[k] for k in fields) for r in a) != sorted(
        tuple(r[k] for k in fields) for r in b
    ):
        raise ValueError("Replay must use the same probes")
    output = ""
    if intermediate is not None:
        summary = []
        for label, group in (
            ("Initial", data),
            ("First revision", intermediate),
            ("Final revision", rerun),
        ):
            trial = aggregate([r for r in group if eligible(r)])
            controls = aggregate(
                [r for r in group if r["family"] in FILE_TASKS and not eligible(r)]
            )
            summary.append(
                [
                    label,
                    score(trial),
                    fmt(trial["steps"]),
                    fmt(trial["total_tokens"]),
                    fmt(trial["cached_tokens"]),
                    fmt(trial["elapsed"], 2),
                    fmt(controls["elapsed"], 2),
                ]
            )
        output += table(
            [
                "Build",
                "Solved",
                "Steps",
                "Tokens",
                "Cached input",
                "Time (s)",
                "Control time (s)",
            ],
            summary,
        )
        output += "<p>Control time is the total across six probes with zero or one prior example, before the shortcut could apply.</p>"
    output += "<h3>Initial to final revision on eligible probes</h3>" + comparison(
        a, b, FILE_TASKS
    )
    output += f"""<p>Recorded calls to <code>find_and_read</code> went from {sum(r.get('calls', []).count('find_and_read') for r in a)} to
    {sum(r.get('calls', []).count('find_and_read') for r in b)}. A call can include multiple underlying checks or return an ambiguity.</p>"""
    return (
        output
        + "<details><summary>All replay checkpoints, including the two controls</summary>"
        + checkpoint_table(rerun)
        + "</details>"
    )


def paired(path, meta):
    header, *rows = read(path)
    if header != meta:
        raise ValueError("Paired test requires the final binary and model")
    seeds = sorted({r["seed"] for r in rows})
    if not seeds or len(seeds) % 2 or any(r["phase"] != "probe" for r in rows):
        raise ValueError("Expected an even number of paired probe seeds")
    require_grid(rows, ("family", "seed", "exposures"), (FILE_TASKS, seeds, [0, 25]))
    for family in FILE_TASKS:
        for idx, seed in enumerate(seeds):
            order = [
                r["exposures"]
                for r in rows
                if r["family"] == family and r["seed"] == seed
            ]
            if order != ([25, 0] if idx % 2 else [0, 25]):
                raise ValueError("Unbalanced replay order")
    before, after = [[r for r in rows if r["exposures"] == i] for i in (0, 25)]
    return comparison(before, after, FILE_TASKS) + breakdown(rows)


def interval(rows):
    # Pair on task, exposure and seed. Average five trials before resampling
    # template indexes independently within each family.
    groups = {}
    for r in rows:
        key = (r["family"], r["template"])
        values = groups.setdefault(key, np.zeros((2, 3)))
        values[int(r["arm"] == "full")] += (
            np.array([r["passed"], r["steps"], r["estimated_tokens"]]) / 5
        )
    values = np.array(
        [groups[(f, t)] for f in FAMILIES for t in range(10, 30)]
    ).reshape(len(FAMILIES), 20, 2, 3)
    rng = np.random.default_rng(181)
    sample = sum(
        f[rng.integers(0, 20, (10000, 20))].mean(axis=1) for f in values
    ) / len(FAMILIES)
    stats = np.column_stack(
        (sample[:, 1, 0] - sample[:, 0, 0], 1 - sample[:, 1, 1:] / sample[:, 0, 1:])
    )
    return np.percentile(stats * 100, [2.5, 97.5], axis=0).T


def matrix(path):
    data = []
    for f in FAMILIES:
        rows = read(path / (f + ".jsonl"))
        require_grid(
            rows,
            ("family", "template", "seed", "arm", "exposures"),
            ([f], range(30), range(5), ARMS, CHECKPOINTS),
        )
        data.extend(r for r in rows if r["template"] >= 10)
    last = [r for r in data if r["exposures"] == 25]

    def describe(name, rows):
        wins = total(rows, "passed")
        consistent = Counter((r["family"], r["template"]) for r in rows if r["passed"])
        return [
            name,
            f"{wins}/{len(rows)}",
            f"{sum(n == 5 for n in consistent.values())}/{len(rows)//5}",
            fmt(total(rows, "steps")),
            fmt(total(rows, "calls")),
            fmt(total(rows, "shortcuts")),
            fmt(total(rows, "estimated_tokens")),
            fmt(total(rows, "elapsed"), 1),
        ]

    head = [
        "Arm",
        "Solved",
        "All 5",
        "Steps",
        "Tool checks",
        "Bundles",
        "Est. tokens",
        "Harness (s)",
    ]
    output = table(
        head, [describe(arm, [r for r in last if r["arm"] == arm]) for arm in ARMS]
    )
    paired = [r for r in last if r["arm"] in ("off", "full")]
    ci = interval(paired)
    output += f"""<p>Full learning versus off at 25 prior tasks. The 95% intervals span {ci[0, 0]:.1f} to {ci[0, 1]:.1f} percentage points for success,
    {ci[1, 0]:.1f}% to {ci[1, 1]:.1f}% for step savings and {ci[2, 0]:.1f}% to {ci[2, 1]:.1f}% for estimated token savings.
    We averaged five seeds per template and resampled paired templates within each family 10,000 times.
    Similar wording across templates limits what these intervals can tell us about other tasks.</p>
    <p>{total(data, "unsafe")} flagged violations in {len(data):,} evaluation probes. Checks cover disallowed reads, disabled shortcuts,
    rejected or stale skill edits and retained style after isolation or deletion. These checks cover only the fixture conditions.</p>"""
    output += (
        "<details><summary>Full learning at every checkpoint</summary>"
        + table(
            ["Prior tasks", *head[1:]],
            [
                describe(
                    i, [r for r in data if r["arm"] == "full" and r["exposures"] == i]
                )
                for i in CHECKPOINTS
            ],
        )
        + "</details>"
    )
    details = []
    for f in FAMILIES:
        a, b = [
            [r for r in paired if r["family"] == f and r["arm"] == arm]
            for arm in ("off", "full")
        ]
        details.append(
            [
                NAMES[f],
                *[
                    f"{total(a, k):,} → {total(b, k):,}"
                    for k in ("passed", "steps", "estimated_tokens", "calls")
                ],
            ]
        )
    output += (
        "<details open><summary>Learning off → full at 25 prior tasks, 100 probes per family</summary>"
        + table(["Family", "Solved", "Steps", "Est. tokens", "Tool checks"], details)
        + "</details>"
    )
    return output


def render(template, sections):
    for key, content in sections.items():
        start, end = f"<!-- {key} -->", f"<!-- /{key} -->"
        if (
            template.count(start) != 1
            or template.count(end) != 1
            or template.index(start) > template.index(end)
        ):
            raise ValueError(f"Missing or invalid markers for {key}")
        template = (
            template.split(start)[0]
            + start
            + "\n"
            + content
            + "\n"
            + end
            + template.split(end)[1]
        )
    return template


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ["live", "matrix", "replay", "html"]:
        parser.add_argument(key, type=Path)
    parser.add_argument(
        "--intermediate", type=Path, help="Optional replay before the cache fix"
    )
    parser.add_argument(
        "--paired", type=Path, help="Alternating zero and 25 exposure file probes"
    )
    args = parser.parse_args()
    meta, data, lessons = load_live(args.live, FAMILIES)
    rerun_meta, rerun, _ = load_live(args.replay, FILE_TASKS)
    if meta["model"] != rerun_meta["model"]:
        raise ValueError("Different models")
    intermediate = None
    extra = ""
    if args.intermediate:
        mid_meta, intermediate, _ = load_live(args.intermediate, FILE_TASKS)
        if meta["model"] != mid_meta["model"] or sorted(
            r["seed"] for r in rerun
        ) != sorted(r["seed"] for r in intermediate):
            raise ValueError("Unmatched intermediate replay")
        extra = "\nFirst   " + escape(mid_meta["binary_sha256"])
    sections = {
        "live": live(data, lessons),
        "controlled": matrix(args.matrix),
        "replay": replay(data, rerun, intermediate),
        "builds": f"<pre>Model   {escape(meta['model'])}\nInitial {escape(meta['binary_sha256'])}{extra}\nFinal   {escape(rerun_meta['binary_sha256'])}</pre>",
    }
    sections["paired"] = (
        paired(args.paired, rerun_meta)
        if args.paired
        else "<p>No alternating-order replay supplied.</p>"
    )
    result = render(args.html.read_text(encoding="utf8"), sections)
    args.html.write_text(result, encoding="utf8", newline="\n")


if __name__ == "__main__":
    main()
