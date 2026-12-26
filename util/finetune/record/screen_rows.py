# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Merge traj_to_sft.py row files into one training set, dropping rows that teach the wrong thing.

Dropped: duplicates; rows whose conversation holds a shell command the harness refused for
want of approval (recorded on a build that cannot run commands unattended); final
answers that claim a check when no tool ran in that turn; and replies whose tool calls
all failed. A reply's calls are judged by the tool results in the next-longer row of the
same trajectory, so a row that recovers from a failed call is kept.

usage: screen_rows.py OUT.jsonl IN.jsonl [IN.jsonl ...]
"""

import json
import re
import sys
from collections import Counter, defaultdict

REFUSED = re.compile(
    r"needs your approval|can only approve commands that are safe to run unattended",
    re.I,
)
CLAIM = re.compile(
    r"\b(I (have )?(verified|checked|confirmed|tested|re-?ran|ran|double-checked|cross-checked)"
    r"|verified (that|by|against)|tests? pass(ed|es)?)\b",
    re.I,
)
TRACEBACK = "Traceback (most recent call last)"


def text_of(content):
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content or [] if isinstance(p, dict))


def drop_reason(row):
    """Why this row must not be trained on, judged from the row alone, or None."""
    msgs = row["messages"]
    if any(
        m["role"] == "tool" and REFUSED.search(text_of(m.get("content"))) for m in msgs
    ):
        return "refused shell in context"
    last = msgs[-1]
    if not last.get("tool_calls") and CLAIM.search(text_of(last.get("content"))):
        start = max(i for i, m in enumerate(msgs) if m["role"] == "user")
        if not any(m["role"] == "tool" for m in msgs[start:]):
            return "claims a check with no tool call this turn"
    return None


def failed(content):
    """Whether one tool result reports a failure."""
    text = text_of(content)
    try:
        body = json.loads(text)
    except ValueError:
        return TRACEBACK in text
    if not isinstance(body, dict):
        return TRACEBACK in text
    if body.get("error") or body.get("exit_code") not in (None, 0):
        return True
    return TRACEBACK in str(body.get("stdout", ""))


def call_names(msg):
    return [c.get("function", {}).get("name") for c in msg.get("tool_calls") or []]


def tool_results(row, turn_rows):
    """The tool results that answered this row's tool calls, or None if no row shows them.

    They are read from the shortest longer row of the same turn that continues this
    row's conversation with the same calls.
    """
    msgs = row["messages"]
    n = len(msgs)
    later = [
        r["messages"]
        for r in turn_rows
        if len(r["messages"]) > n
        and r["messages"][: n - 1] == msgs[:-1]
        and call_names(r["messages"][n - 1]) == call_names(msgs[-1])
    ]
    if not later:
        return None
    results = []
    for m in min(later, key=len)[n:]:
        if m["role"] != "tool":
            break
        results.append(m)
    return results


def read_rows(paths, counts):
    """Every row of every file, in order, as (path, row), without duplicates."""
    rows, seen = [], set()
    for path in paths:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                key = json.dumps(row["messages"], sort_keys=True)
                if key in seen:
                    counts["duplicate"] += 1
                    continue
                seen.add(key)
                rows.append((path, row))
    return rows


def screen(paths):
    counts = Counter()
    rows = read_rows(paths, counts)
    turns = defaultdict(list)
    for _, row in rows:
        turns[(row["scenario"], row["turn"])].append(row)
    kept = []
    for path, row in rows:
        reason = drop_reason(row)
        if reason is None and row["messages"][-1].get("tool_calls"):
            results = tool_results(row, turns[(row["scenario"], row["turn"])])
            if results is None:
                counts["tool calls not judged: no later row"] += 1
            elif results and all(failed(m.get("content")) for m in results):
                reason = "every tool call failed"
        if reason:
            counts[reason] += 1
            continue
        kept.append(row)
        counts[f"kept from {path}"] += 1
    return kept, counts


def main(argv):
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    kept, counts = screen(argv[2:])
    if not kept:
        print(f"ERROR: no rows kept from {argv[2:]}: {dict(counts)}", file=sys.stderr)
        return 1
    with open(argv[1], "w", encoding="utf-8", newline="\n") as f:
        for row in kept:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{len(kept)} rows -> {argv[1]}")
    for reason, n in sorted(counts.items()):
        print(f"  {n:6d}  {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
