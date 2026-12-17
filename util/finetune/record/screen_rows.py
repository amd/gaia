# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Merge traj_to_sft.py row files into one training set, dropping rows that teach the wrong thing.

Dropped: duplicates; rows whose conversation holds a shell command the harness refused for
want of approval (recorded on a build that cannot run commands unattended); and final
answers that claim a check when no tool ran in that turn.

usage: screen_rows.py OUT.jsonl IN.jsonl [IN.jsonl ...]
"""

import json
import re
import sys
from collections import Counter

REFUSED = re.compile(
    r"needs your approval|can only approve commands that are safe to run unattended",
    re.I,
)
CLAIM = re.compile(
    r"\b(I (have )?(verified|checked|confirmed|tested|re-?ran|ran|double-checked|cross-checked)"
    r"|verified (that|by|against)|tests? pass(ed|es)?)\b",
    re.I,
)


def text_of(content):
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content or [] if isinstance(p, dict))


def drop_reason(row):
    """Why this row must not be trained on, or None to keep it."""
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


def screen(paths):
    kept, counts, seen = [], Counter(), set()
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
                reason = drop_reason(row)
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
