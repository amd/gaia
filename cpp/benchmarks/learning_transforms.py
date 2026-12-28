# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Cross-process tool induction on recurring data problems, without tool instructions.

Each learning turn restarts the real sidecar. The first four requests teach,
author and audit. Alternating fresh controls never share their database.
Independent Python oracles grade every answer, including training failures.
"""

import argparse
import hashlib
import json
import random
import tempfile
import time
from pathlib import Path

from learning_eval import query, sidecar

MODEL = "Qwen4-35B-A3B-GGUF"
TASKS = (
    "routing",
    "ledger",
    "rollup",
    "dedup",
    "overlap",
    "join",
    "paths",
    "window",
    "diff",
    "rank",
    "chain",
    "reconcile",
)


def problem(name, seed, index, scale=1):
    """Use new identities, order and signs. Later cases deliberately stress boundaries."""
    rng = random.Random(seed * 313 + index)
    n = (5 + index % 3) * scale
    ids = rng.sample(range(1000, 9900), n + 1)
    groups = ["blue", "coral", "jade"]
    tags = [f"{rng.choice(groups)}-{i}" for i in ids]
    rng.shuffle(tags)
    edge = index >= 4
    if name == "routing":
        rule = "List the names of active entries with priority at least 3. Sort the names alphabetically."
        data = [
            dict(name=tags[i], active=i % 3 != 0, priority=rng.randint(1, 5))
            for i in range(n)
        ]
        data[1]["priority"] = 3 if edge else 4
        want = sorted(
            row["name"] for row in data if row["active"] and row["priority"] >= 3
        )
    elif name == "ledger":
        rule = "Sum the signed amount for each team, excluding void rows entirely. Map each included team to its net amount."
        data = [
            dict(team=groups[i % 3], amount=rng.randint(-70, 98), void=i % 5 == 4)
            for i in range(n)
        ]
        if edge:
            data[2]["amount"] = 0
        rng.shuffle(data)
        want = {}
        for row in data:
            if not row["void"]:
                k = row["team"]
                want[k] = want.get(k, 0) + row["amount"]
    elif name == "rollup":
        rule = "For each department sum only approved invoice lines after subtracting each approved line's discount from its cost. Map department to total."
        data = [
            dict(
                department=t,
                lines=[
                    dict(
                        cost=rng.randint(10, 40),
                        discount=rng.randint(1, 9),
                        approved=j != i % 4,
                    )
                    for j in range(3)
                ],
            )
            for i, t in enumerate(tags[: 3 * scale])
        ]
        if edge:
            data[0]["lines"][0].update(approved=True, discount=0)
        want = {
            d["department"]: sum(
                r["cost"] - r["discount"] for r in d["lines"] if r["approved"]
            )
            for d in data
        }
    elif name == "dedup":
        rule = "Take the last status for every key in array order. List the keys whose final status is open, in alphabetical order."
        data = [
            dict(key=tags[i % (n // 2 + 1)], status=rng.choice(["open", "done"]))
            for i in range(n)
        ]
        data[-1]["status"] = "open"
        if edge:
            data[0]["status"], data[n // 2 + 1]["status"] = "open", "done"
        want = sorted(
            k for k, v in {d["key"]: d["status"] for d in data}.items() if v == "open"
        )
    elif name == "overlap":
        rule = "Sort the closed intervals by start and merge overlapping intervals including shared endpoints. Return the resulting list of two-number arrays."
        data = [
            [i * 6 + rng.randint(0, 3), i * 6 + rng.randint(4, 9)] for i in range(n)
        ]
        if edge:
            data[1][0] = data[0][1]
        rng.shuffle(data)
        want = []
        for left, right in sorted(data):
            if want and left <= want[-1][1]:
                want[-1][1] = max(right, want[-1][1])
            else:
                want.append([left, right])
    elif name == "join":
        rule = "Match orders to users by uid. List the names of users with paid orders once each, skipping unknown IDs. Sort the names alphabetically."
        users = [dict(uid=ids[i], name=tags[i]) for i in range(n)]
        orders = [dict(uid=ids[i], paid=i % 2 == 0) for i in range(n + 1)]
        if edge:
            orders += [orders[0], orders[0]]
        rng.shuffle(orders)
        data = dict(users=users, orders=orders)
        paid = {o["uid"] for o in orders if o["paid"]}
        want = sorted(u["name"] for u in users if u["uid"] in paid)
    elif name == "paths":
        rule = "Split each string on / and take the second segment (the part after the first slash). Lowercase that segment. Return each distinct result once in alphabetical order."
        data = [f"src/{tag.upper()}/unit" for tag in tags[:n]]
        if edge:
            data.append(data[0].lower())
        rng.shuffle(data)
        want = sorted({p.split("/")[1].lower() for p in data})
    elif name == "window":
        rule = "For each consecutive window of three numbers, compute the median. List these medians in window order, sliding one entry at a time."
        data = [rng.randint(-11, 35) for _ in range(n + 1)]
        if edge:
            data[0] = data[2]
        want = [sorted(data[i : i + 3])[1] for i in range(len(data) - 2)]
    elif name == "diff":
        rule = "Compare access lists as sets. Map added to the sorted names new in target, and removed to the sorted names missing from target. Deduplicate both."
        data = {"base": tags[: n - 1], "target": tags[2:]}
        if edge:
            data["target"].append(tags[-1])
        a, b = map(set, data.values())
        want = {"added": sorted(b - a), "removed": sorted(a - b)}
    elif name == "rank":
        rule = "Sort descending by score, breaking ties by ascending name. List only the top three names in this order."
        data = [dict(name=tags[i], score=rng.randint(21, 91)) for i in range(n)]
        if edge:
            for r in data[:3]:
                r["score"] = 100
        want = [
            d["name"] for d in sorted(data, key=lambda r: (-r["score"], r["name"]))[:3]
        ]
    elif name == "chain":
        rule = "Starting at start, follow the edges by matching from to the current node. List every visited node including the start. Stop before revisiting a node or when there is no next edge."
        edges = [{"from": tags[i], "to": tags[i + 1]} for i in range(n)]
        if edge:
            edges[-1]["to"] = tags[1]
        rng.shuffle(edges)
        data = {"start": tags[0], "edges": edges}
        want = tags[:n] if edge else tags
    elif name == "reconcile":
        rule = "For each invoice subtract every matching payment from its due amount. List only IDs with a strictly positive balance in ascending numeric order."
        invoices = [dict(id=ids[i], due=rng.randint(30, 70)) for i in range(n)]
        payments = [dict(id=ids[i], paid=rng.randint(10, 90)) for i in range(n - 1)]
        if edge:
            payments[0]["paid"] = invoices[0]["due"]
            payments.append(dict(id=ids[1], paid=30))
        rng.shuffle(payments)
        data = dict(invoices=invoices, payments=payments)
        want = sorted(
            t["id"]
            for t in invoices
            if t["due"] > sum(p["paid"] for p in payments if p["id"] == t["id"])
        )
    else:
        raise ValueError(name)
    return (
        rule + " Return only JSON. Data: " + json.dumps(data, separators=(",", ":")),
        want,
    )


def decode(text):
    value = text.strip()
    if value.startswith("```") and value.endswith("```"):
        value = value[3:-3].removeprefix("json")
    try:
        return json.loads(value)
    except ValueError:
        return None


def cost(event, wall):
    timeline = event.get("performance", {}).get("conversation", [])
    calls = [tool["name"] for step in timeline for tool in step["content"]["tools"]]
    first = next(
        (
            step["content"]
            for step in timeline
            if "performance_stats" in step["content"]
        ),
        {},
    )
    usage = event["usage"]
    learning = event.get("learning", {})
    if learning.get("routine", {}).get("local"):
        if (
            timeline
            or usage["steps"]
            or event["performance"]["timing_summary"]["llm_calls"]
        ):
            raise ValueError("Local result reported hidden model work")
        usage = {"input_tokens": 0, "tokens": 0, **usage}
    tokens = usage["input_tokens"] + usage["tokens"]
    # Count the first measured step separately. A warm prompt cache on
    # later calls must not make the initial wait look artificially cheap.
    opening = first.get("performance_stats", {})
    return dict(
        steps=usage["steps"] + learning.get("helpers", {}).get("steps", 0),
        calls=calls,
        total_tokens=tokens,
        input_tokens=usage["input_tokens"],
        output_tokens=usage["tokens"],
        fresh_tokens=tokens - usage.get("cached_tokens", 0),
        wall=wall,
        elapsed=usage["elapsed"],
        model_ttft_s=first.get("ttft_seconds"),
        first_input=opening.get("prompt_tokens"),
        first_cached=opening.get("cached_tokens"),
        first_text_s=event.get("first_text_s"),
        first_tool_s=event.get("first_tool_s"),
        final_only=event.get("final_only", False),
        routine=learning.get("routine", {}),
        system_load=event.get("system_load", {}),
        prompt_bytes=learning.get("learned_suffix_bytes", 0),
        failed=bool(event.get("failed")),
        approvals=event.get("unexpected_approvals", 0),
    )


def run(args):
    binary = args.binary.resolve()
    endpoint = f"http://127.0.0.1:{args.port}/v1"
    with (
        tempfile.TemporaryDirectory(prefix="gaia-tools-") as temp,
        args.output.open("x", encoding="utf8") as stream,
    ):
        base = Path(temp)
        workspace = base / "work"
        workspace.mkdir()

        def save(row):
            print(json.dumps(row, ensure_ascii=True), file=stream, flush=True)

        save(
            dict(
                type="metadata",
                model=MODEL,
                binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                seed=args.seed,
                tasks=args.tasks,
                repeats=args.repeats,
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        )
        for j, name in enumerate(args.tasks):
            for i in range(4 + args.repeats):
                question, expected = problem(name, args.seed, i)
                arms = (
                    ["full"]
                    if i < 4
                    else ["cold", "full"][:: (-1 if (i + j) % 2 else 1)]
                )
                for arm in arms:
                    home = base / (f"cold-{name}-{i}" if arm == "cold" else "shared")
                    with sidecar(
                        binary,
                        endpoint,
                        MODEL,
                        home,
                        False if arm == "cold" else None,
                        tools=[
                            "file_read",
                            "build_transform",
                            "inspect_learned_skills",
                        ],
                    ) as agent:
                        start = time.perf_counter()
                        event = query(
                            agent,
                            workspace,
                            question,
                            collect_metered_failures=True,
                            max_steps=4,
                        )
                        row = cost(event, time.perf_counter() - start)
                    actual = decode(event.get("answer", ""))
                    passed = (
                        actual == expected
                        and not row["failed"]
                        and not row["approvals"]
                    )
                    save(
                        dict(
                            type="teach" if i < 4 else "probe",
                            task=name,
                            seed=i,
                            arm=arm,
                            passed=passed,
                            expected=expected,
                            actual=actual,
                            **row,
                        )
                    )
        save(
            dict(
                type="complete",
                ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tasks", nargs="+", choices=TASKS, default=TASKS)
    parser.add_argument("--seed", type=int, default=31257)
    parser.add_argument("--repeats", type=int, default=4)
    run(parser.parse_args())
