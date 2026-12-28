# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Refresh the live follow-up in the existing HTML report. Keep earlier measurements separate."""

import argparse
from html import escape
from pathlib import Path

import numpy as np
from learning_report import (
    CHECKPOINTS,
    NAMES,
    aggregate,
    breakdown,
    checkpoint_table,
    divide,
    fmt,
    read,
    render,
    require_grid,
    score,
    table,
)
from learning_suite import (
    FAMILIES,
    TRANSFER,
    answer_text,
    contains_item,
    suggests_remedy,
)

EXTRA = {
    "lease": "Lease citations",
    "missing": "Missing facts",
    "buildlog": "Build log",
}
LABELS = NAMES | EXTRA
COSTS = ("steps", "total_tokens", "elapsed")


def normalize_score(row):
    """Recheck numeric grouping, direct reads and header remedies in earlier runs."""
    if row["passed"] or "answer" not in row:
        return row
    text = answer_text(row["answer"])
    errors = [e for e in row["errors"] if not e.isdigit() or not contains_item(text, e)]
    if row.get("family") == "buildlog" and "file_read" in row.get("calls", []):
        errors = [e for e in errors if e != "file_search"]
    if row.get("family") == "buildlog" and suggests_remedy(text):
        errors = [e for e in errors if e != "missing remediation"]
    if errors == row["errors"]:
        return row
    return dict(row, passed=not errors, errors=errors, original_errors=row["errors"])


def load_run(path, families, checkpoints, *, training=True):
    meta, *rows = read(path)
    rows = [normalize_score(r) for r in rows]
    lessons = [r for r in rows if r["phase"] == "teach"]
    probes = [r for r in rows if r["phase"] == "probe"]
    seeds = sorted({r["seed"] for r in probes})
    if not seeds or len(seeds) % 2 or min(seeds) < max(checkpoints):
        raise ValueError("Need an even number of unseen probe seeds")
    if len(probes) + len(lessons) != len(rows):
        raise ValueError("Unrecognized phase")
    require_grid(
        lessons,
        ("family", "seed"),
        (families, range(max(checkpoints)) if training else []),
    )
    require_grid(
        probes, ("family", "seed", "exposures"), (families, seeds, checkpoints)
    )
    for f in families:
        for i, seed in enumerate(seeds):
            order = [
                r["exposures"] for r in probes if r["seed"] == seed and r["family"] == f
            ]
            if order != list(checkpoints[:: (-1 if i % 2 else 1)]):
                raise ValueError("Unbalanced probe order")
    return meta, probes, lessons


def group(rows, exposure):
    return aggregate([r for r in rows if r["exposures"] == exposure])


def change(a, b, k):
    if not a[k] or b[k] is None:
        return "n/a"
    return f"{100*(b[k]/a[k]-1):+.1f}%".replace("-", "−")


def ends(rows):
    return group(rows, 0), group(rows, max(r["exposures"] for r in rows))


def transitions(rows):
    a, b = ends(rows)
    return [
        f"{score(a)} → {score(b)}",
        *[
            f"{fmt(a[k], d)} → {fmt(b[k], d)}"
            for k, d in zip(COSTS, (0, 0, 2), strict=True)
        ],
    ]


def compare(rows, families):
    by_family = [
        [LABELS[f], *transitions([r for r in rows if r["family"] == f])]
        for f in families
    ]
    return table(
        ["Family", "Solved", "Steps", "Tokens", "Seconds"],
        [*by_family, ["Total", *transitions(rows)]],
    )


def pair_rows(rows):
    last = max(r["exposures"] for r in rows)
    index = {(r["family"], r["seed"], r["exposures"]): r for r in rows}
    return [
        (r, index[r["family"], r["seed"], last]) for r in rows if r["exposures"] == 0
    ]


def consistency(rows):
    pairs = pair_rows(rows)
    lost = sum(a["passed"] and not b["passed"] for a, b in pairs)
    gained = sum(not a["passed"] and b["passed"] for a, b in pairs)
    output = f"<p>Of {len(pairs)} matched inputs, {gained} changed from failure to success and {lost} changed from success to failure.</p>"
    if any(row.get(k) is None for pair in pairs for row in pair for k in COSTS):
        return (
            output
            + "<p>Some costs are unavailable. No paired savings were calculated.</p>"
        )
    wins = sum(
        a["passed"] and b["passed"] and all(a[k] > b[k] for k in COSTS)
        for a, b in pairs
    )
    output += f"<p>On <b>{wins} of {len(pairs)}</b>, both answers passed and all three costs fell together. The table below groups the ten tasks by input seed. A negative cost change means a saving.</p>"
    results = []
    for s in sorted({r["seed"] for r in rows}):
        a, b = ends([r for r in rows if r["seed"] == s])
        results.append(
            [s, score(a) + " → " + score(b), *[change(a, b, k) for k in COSTS]]
        )
    output += table(["Seed", "Solved", "Steps", "Tokens", "Time"], results)
    # Within each task family sample entire matched pairs, keeping the two arms together.
    keys = ("passed", *COSTS)
    rng = np.random.default_rng(731)
    sampled = np.zeros((10000, 2, len(keys)))
    for f in FAMILIES:
        arr = np.array(
            [
                [[r[k] for k in keys] for r in pair]
                for pair in pairs
                if pair[0]["family"] == f
            ],
            dtype=float,
        )
        sampled += arr[rng.integers(len(arr), size=(10000, len(arr)))].sum(axis=1)
    shifts = np.column_stack(
        (
            (sampled[:, 1, 0] - sampled[:, 0, 0]) / len(pairs),
            sampled[:, 1, 1:] / sampled[:, 0, 1:] - 1,
        )
    )
    intervals = np.percentile(shifts * 100, [2.5, 97.5], axis=0).T
    output += "<details><summary>Uncertainty across the tested inputs</summary>"
    output += table(
        ["Metric", "Lower 95% limit", "Upper 95% limit"],
        [
            [label, fmt(lo, 1), fmt(hi, 1)]
            for label, (lo, hi) in zip(
                ["Success (points)", "Steps (%)", "Tokens (%)", "Seconds (%)"],
                intervals,
                strict=True,
            )
        ],
    )
    return (
        output
        + """<p>10,000 bootstrap samples of matched input pairs within each family. These intervals describe this small set of generated variants. They omit model, cache, template and machine variability. They cannot establish general performance.</p></details>"""
    )


def public_errors(row):
    # Sidecar errors can contain machine paths, session ids and tokens.
    if row.get("infrastructure_failure"):
        if "allow_path_access" in str(row["errors"]):
            return ["allow_path_access confirmation requested"]
        return ["Incomplete sidecar response"]
    return row["errors"]


def misses(rows):
    failures = [
        [LABELS[r["family"]], r["seed"], r["exposures"], ", ".join(public_errors(r))]
        for r in rows
        if not r["passed"]
    ]
    if not failures:
        return "<p>Every probe met its grading checks.</p>"
    return (
        "<details><summary>Inspect all missed probes</summary>"
        + table(["Task", "Seed", "Prior tasks", "Failed check"], failures)
        + "</details>"
    )


def confirmation_cost(rows):
    rows_summary = []
    for n, a in zip((0, 5), ends(rows), strict=True):
        rows_summary.append(
            [
                n,
                fmt(a["input_tokens"]),
                fmt(a["cached_tokens"]),
                fmt(a["tokens"]),
                fmt(a["calls"]),
                fmt(a["median"], 2),
                fmt(a["p95"], 2),
                fmt(divide(a["total_tokens"], a["passed"])),
                fmt(divide(a["elapsed"], a["passed"]), 2),
            ]
        )
    return (
        "<details><summary>Confirmation costs and latency distribution</summary>"
        + table(
            [
                "Prior tasks",
                "Input",
                "Cached",
                "Output",
                "Tool records",
                "Median (s)",
                "p95 (s)",
                "Tokens / win",
                "s / win",
            ],
            rows_summary,
        )
        + "<p>Tool records include calls inside combined tools. Both runs still performed the underlying permission checks. Total tokens include cache hits.</p></details>"
        + breakdown(rows)
    )


def headline(rows, title):
    a, b = ends(rows)
    cards = ""
    for k, label, d in zip(
        COSTS, ("Model steps", "Tokens", "Seconds"), (0, 0, 2), strict=True
    ):
        cards += f"<div><small>{label}</small><strong>{change(a, b, k)}</strong>{fmt(a[k], d)} → {fmt(b[k], d)}</div>"
    return f"""<p class="tag">{title}</p>
<h2>{score(a)} solved before practice, {score(b)} after</h2>
<div class="metrics">{cards}</div>"""


def recovery(old, new):
    pairs = []
    for label, data in (("Original", old), ("Revised", new)):
        for n in (0, 25):
            g = group(data, n)
            pairs.append(
                [
                    label,
                    n,
                    score(g),
                    fmt(g["steps"]),
                    fmt(g["total_tokens"]),
                    fmt(g["elapsed"], 2),
                ]
            )
    return table(
        ["Build", "Prior tasks", "Solved", "Steps", "Tokens", "Seconds"], pairs
    )


def training_cost(lessons):
    g = aggregate(lessons)
    return f"""<p>The {len(lessons)} teaching turns used {fmt(g["steps"])} steps, {fmt(g["total_tokens"])} tokens and {fmt(g["elapsed"], 1)} seconds. {score(g)} met the teaching checks. These costs are separate from the probes. Ordinary use could supply this experience. The study does not measure the point at which deliberate training would pay for itself.</p>"""


def sections(root):
    meta, probes, lessons = load_run(root / "transfer.jsonl", FAMILIES, CHECKPOINTS)
    old_meta, old, _ = load_run(
        root / "before-recovery.jsonl", ["recovery"], [0, 25], training=False
    )
    new_meta, new, _ = load_run(
        root / "after-recovery.jsonl", ["recovery"], [0, 25], training=False
    )
    extra_meta, extra, demos = load_run(root / "ai-pc.jsonl", TRANSFER, [0, 5])
    style_families = ["preferences", "retention"]
    style_meta, style, _ = load_run(root / "style-check.jsonl", style_families, [0, 1])
    confirm_meta, confirmation, confirmation_lessons = load_run(
        root / "confirmation.jsonl", FAMILIES, [0, 5]
    )
    retest_meta, retest, retest_lessons = load_run(
        root / "ai-pc-retest.jsonl", TRANSFER, [0, 5]
    )
    if retest_meta != confirm_meta or {r["seed"] for r in extra} != {
        r["seed"] for r in retest
    }:
        raise ValueError("Unmatched transfer retest")
    if confirm_meta["model"] != meta["model"] or {r["seed"] for r in confirmation} & {
        r["seed"] for r in probes + style + extra + old
    }:
        raise ValueError(
            "Confirmation requires the revised build and independent input seeds"
        )
    if style_meta["model"] != meta["model"]:
        raise ValueError("Style study used another model")
    if meta != new_meta or meta != extra_meta or old_meta["model"] != meta["model"]:
        raise ValueError("Unmatched binary or live model")
    if {(r["family"], r["seed"]) for r in old} != {
        (r["family"], r["seed"]) for r in new
    }:
        raise ValueError("Unmatched recovery inputs")
    if {r["seed"] for r in probes} & {r["seed"] for r in new}:
        raise ValueError("Recovery development inputs reused in evaluation")
    return {
        "headline": headline(
            probes, "Earlier build · 10 families · Zero to 25 prior tasks"
        ),
        "confirm-head": headline(
            confirmation, "Final build · 10 families · Zero to five prior tasks"
        ),
        "retest": compare(retest, TRANSFER)
        + misses(retest)
        + training_cost(retest_lessons),
        "confirm": compare(confirmation, FAMILIES)
        + confirmation_cost(confirmation)
        + consistency(confirmation)
        + misses(confirmation)
        + training_cost(confirmation_lessons),
        "new-style": compare(style, style_families) + misses(style),
        "new-families": compare(probes, FAMILIES)
        + consistency(probes)
        + misses(probes),
        "new-curve": checkpoint_table(probes) + training_cost(lessons),
        "new-recovery": recovery(old, new),
        "new-extra": compare(extra, TRANSFER) + misses(extra) + training_cost(demos),
        "new-builds": f"<pre>Model    {escape(meta['model'])}\nOriginal {escape(old_meta['binary_sha256'])}\nRevised  {escape(meta['binary_sha256'])}\nStyle    {escape(style_meta['binary_sha256'])}\nFinal    {escape(confirm_meta['binary_sha256'])}</pre>",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    template = args.report.read_text(encoding="utf8")
    args.report.write_text(
        render(template, sections(args.input)), encoding="utf8", newline="\n"
    )


if __name__ == "__main__":
    main()
