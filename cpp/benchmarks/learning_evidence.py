# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Pack verified, paired local receipts for the offline learning report.

Keep the raw experiments outside the repo. No conversation, code, answer,
private path or hidden test appears in the resulting metrics table.
"""

import argparse
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from learning_transforms import MODEL

FIELDS = (
    "passed",
    "steps",
    "total_tokens",
    "fresh_tokens",
    "wall",
    "first_text_s",
    "model_ttft_s",
    "first_input",
    "first_cached",
    "suffix_bytes",
    "local",
    "failed",
    "final_only",
    "first_tool_s",
)


def number(value):
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    ):
        return round(value, 5)
    raise ValueError(f"Expected a non-negative measurement, got {value!r}")


def sample(row):
    if row.get("infrastructure_failure") or not isinstance(row.get("passed"), bool):
        raise ValueError("Cannot report an unmeasured or ungraded trial")
    row = dict(row)
    learn = row.get("learning") or {}
    routine = row.get("routine") or learn.get("routine", {})
    row["local"] = bool(routine.get("local"))
    row["suffix_bytes"] = learn.get("learned_suffix_bytes", row.get("prompt_bytes"))
    for key in ("wall", "steps", "total_tokens", "fresh_tokens"):
        number(row[key])
    if row["fresh_tokens"] > row["total_tokens"]:
        raise ValueError("Fresh tokens exceed total tokens")
    if row["local"] and any(
        row.get(k) for k in ("steps", "total_tokens", "model_ttft_s")
    ):
        raise ValueError("A local answer cannot include model work")
    if not row["local"] and not row["steps"]:
        raise ValueError("Missing model usage")
    return [
        (
            int(bool(row.get(k)))
            if k in ("passed", "local", "failed", "final_only")
            else (number(row[k]) if row.get(k) is not None else None)
        )
        for k in FIELDS
    ]


def receipts(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if not rows or rows[0]["type"] != "metadata" or rows[-1]["type"] != "complete":
        raise ValueError(f"Unfinished run in {path.name}")
    if rows[0]["model"] != MODEL:
        raise ValueError("Only Qwen4 runs belong in this comparison")
    return rows


def checkpoints(rows):
    """Only the first and last measurements form a pair. Keep the curve separately."""
    meta = rows[0]
    steps = meta["checkpoints"]
    if (
        not meta["balanced"]
        or steps != sorted(set(steps))
        or len(steps) < 2
        or steps[0] != 0
    ):
        raise ValueError("Checkpoints must be balanced and start with zero")
    families = meta["tasks"]
    if (
        not families
        or len(families) != len(set(families))
        or meta["repeats"] <= 0
        or meta["repeats"] % 2
    ):
        raise ValueError("Invalid checkpoint task count or repetitions")
    seeds = range(meta["seed"], meta["seed"] + meta["repeats"])
    practice = {}
    trials = {}
    for row in rows[1:-1]:
        tag = row["phase"]
        if tag not in ("probe", "teach") or row["arm"] != "on":
            raise ValueError("Unknown checkpoint trial")
        key = (row["family"], row["seed"], row["exposures"])
        dest = practice if tag == "teach" else trials
        if key in dest:
            raise ValueError("Duplicate checkpoint trial")
        dest[key] = row
    if set(trials) != {
        (f, s, n) for f in families for s in seeds for n in steps
    } or set(practice) != {(f, n, n) for f in families for n in range(steps[-1])}:
        raise ValueError("Missing or unexpected checkpoint data")
    packed = []
    middle = {str(n): [] for n in steps[1:-1]}
    for f in families:
        for s in seeds:
            run = [trials[(f, s, n)] for n in steps]
            if (
                not run[0].get("input_sha256")
                or len({v["input_sha256"] for v in run}) != 1
            ):
                raise ValueError("Checkpoint inputs differ")
            packed.append([f, f, s, sample(run[0]), sample(run[-1])])
            for n, row in zip(steps[1:-1], run[1:-1]):
                middle[str(n)].append(sample(row))
    return dict(
        binary=meta["binary_sha256"],
        started=meta.get("started_utc"),
        ended=rows[-1]["ended_utc"],
        checkpoints=steps,
        middle=middle,
        pairs=packed,
        practice=[sample(r) for r in practice.values()],
    )


def paired(path, baseline="cold"):
    rows = receipts(path)
    meta = rows[0]
    if meta.get("layout") == "checkpoints":
        if baseline != "cold":
            raise ValueError("A checkpoint has no script-only control")
        return checkpoints(rows)
    expected = set(meta.get("arms", ("cold", "full")))
    if expected not in (
        {"cold", "full"},
        {"cold", "files", "full"},
        {"cold", "short", "full"},
    ) or baseline not in expected - {"full"}:
        raise ValueError("Unrecognized comparison")
    practice = []
    pairs = defaultdict(dict)
    audit = None
    ungraded = []
    documents = set()
    if meta.get("suite") == "everyday":
        from learning_everyday import DOCUMENTS

        documents = DOCUMENTS
    if "verify_sessions" in meta:
        from learning_regrade import VERSION, rescore_pair

        audit = dict(version=VERSION, changed=[], excluded=[])
    for row in rows[1:-1]:
        if row["type"] == "teach":
            practice.append(sample(row))
            continue
        if row["type"] != "probe" or row["arm"] not in expected:
            raise ValueError(f"Unexpected trial in {path.name}")
        key = (row.get("group", "tools"), row["task"], row.get("seed", 0))
        if row["arm"] in pairs[key]:
            raise ValueError(f"Duplicate trial {key}")
        pairs[key][row["arm"]] = row
    if set(meta["tasks"]) != {k[1] for k in pairs}:
        raise ValueError("Task set changed during the study")
    packed = []
    for (group, name, seed), arms in pairs.items():
        if set(arms) != expected:
            raise ValueError("Incomplete pair")
        cold, full = arms[baseline], arms["full"]
        if len({v.get("input_sha256") for v in arms.values()}) != 1:
            raise ValueError(f"Inputs differ for {name} {seed}")
        if name in documents:
            # Older trials could offer document search with no readable
            # attachment. Exclude both settings and costs before aggregation.
            for row in arms.values():
                sample(row)
            passages = [row.get("indexed_passages") for row in arms.values()]
            if (
                any(type(n) is not int or n < 1 for n in passages)
                or len(set(passages)) != 1
            ):
                ungraded.append([name, seed, "missing or unequal indexed passages"])
                continue
        if "short" in expected:
            for item in arms.values():
                sample(item)
            if not full.get("input_sha256") or not meta.get("transcript_sha256"):
                raise ValueError(
                    "Historical comparisons need matched prompts and verified chat history"
                )
        if "files" in expected:
            for item in arms.values():
                sample(item)
            if not full.get("scripts_sha256") or full["scripts_sha256"] != arms[
                "files"
            ].get("scripts_sha256"):
                raise ValueError(
                    "Cannot attribute changes to memory if prior scripts differ"
                )
        if audit is not None:
            for row in arms.values():
                sample(row)
            revised = rescore_pair(arms)
            if revised is None:
                audit["excluded"].append([name, seed, "incomplete answer"])
                continue
            for arm, row in revised.items():
                if row["passed"] != arms[arm]["passed"]:
                    audit["changed"].append([name, seed, arm, row["passed"]])
            cold, full = revised[baseline], revised["full"]
        packed.append([group, name, seed, sample(cold), sample(full)])
    counts = Counter(key[1] for key in pairs)
    if len(meta["tasks"]) != len(counts) or any(
        n != meta.get("repeats", 1) for n in counts.values()
    ):
        raise ValueError(f"Unexpected pair count in {path.name}")
    return dict(
        binary=meta["binary_sha256"],
        started=meta.get("started_utc"),
        ended=rows[-1].get("ended_utc"),
        **({"grading": audit} if audit is not None else {}),
        **({"ungraded": ungraded} if ungraded else {}),
        practice=practice,
        pairs=packed,
    )


def embed(report, studies):
    text = report.read_text(encoding="utf8")
    marker = '<script type="application/json" id="q4evidence">'
    if text.count(marker) != 1:
        raise ValueError("Missing Qwen4 data container")
    start = text.index(marker) + len(marker)
    end = text.index("</script>", start)
    data = json.loads(text[start:end])
    # Preserve older timings, leaving an unavailable measurement empty.
    previous = data.get("fields", list(FIELDS))
    if previous == list(FIELDS[:-1]):
        for key, study in data.items():
            if key == "fields":
                continue
            samples = [row for pair in study["pairs"] for row in pair[3:]]
            samples.extend(study["practice"])
            for group in study.get("middle", {}).values():
                samples.extend(group)
            for row in samples:
                if len(row) != len(previous):
                    raise ValueError("Inconsistent previous measurement")
                row.append(None)
    elif previous != list(FIELDS):
        raise ValueError("Incompatible report schema")
    data["fields"] = FIELDS
    for name, path in studies:
        data[name] = paired(path)
        if name == "loaded":
            data["loadedShort"] = paired(path, baseline="short")
        if name == "projects":
            data["scriptMemory"] = paired(path, baseline="files")
    raw = json.dumps(data, separators=(",", ":"), allow_nan=False).replace(
        "<", "\\u003c"
    )
    report.write_text(text[:start] + raw + text[end:], encoding="utf8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument(
        "--study", nargs=2, action="append", required=True, metavar=("NAME", "RECEIPTS")
    )
    args = parser.parse_args()
    embed(args.report, [(name, Path(path)) for name, path in args.study])
