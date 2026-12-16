# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Turn record_proxy.py calls into training rows, keeping only turns the eval judge passed.

A call belongs to the scenario turn whose user_message appears in the last user message
of its request that holds one (GAIA's background calls carry the same message, so they
follow their turn). Calls that match no turn, or a failed turn, are dropped.

usage: traj_to_sft.py OUT.jsonl --calls a.jsonl [b.jsonl ...] --scorecards s1.json [s2.json ...]
Each row: {"messages": [..., reply], "tools": [...], "enable_thinking": bool,
           "scenario": id, "turn": n}
"""

import argparse
import json
from collections import Counter


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def turn_index(paths):
    """Map each scenario turn's user_message to (scenario_id, turn, passed, status)."""
    idx = {}
    for p in paths:
        with open(p, encoding="utf-8") as f:
            card = json.load(f)
        for s in card["scenarios"]:
            for t in s.get("turns") or []:
                msg = (t.get("user_message") or "").strip()
                if msg:
                    idx[msg] = (
                        s["scenario_id"],
                        t.get("turn"),
                        bool(t.get("pass")),
                        s.get("status"),
                    )
    return idx


def reply_message(reply, thinks):
    msg = {"role": "assistant", "content": reply.get("content") or ""}
    if thinks and (reply.get("reasoning_content") or "").strip():
        msg["reasoning_content"] = reply["reasoning_content"].strip()
    calls = []
    for c in reply.get("tool_calls") or []:
        fn = c["function"]
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            return None
        calls.append(
            {"type": "function", "function": {"name": fn["name"], "arguments": args}}
        )
    if calls:
        msg["tool_calls"] = calls
    if not msg["content"].strip() and not calls:
        return None
    return msg


def to_row(call, idx, max_reasoning_chars):
    """(training row, None) for a call to keep, else (None, why it was dropped)."""
    req, reply = call["request"], call["reply"]
    if call.get("status") != 200:
        return None, "http error"
    if reply.get("finish_reason") == "length":
        return None, "cut off"
    users = [
        text_of(m.get("content")).strip()
        for m in req["messages"]
        if m.get("role") == "user"
    ]
    hit = None
    for u in reversed(users):  # GAIA wraps the user's text in context blocks
        found = [k for k in idx if k in u]
        if found:
            hit = idx[max(found, key=len)]
            break
    if not hit:
        return None, "no matching turn"
    scenario, turn, passed, _ = hit
    if not passed:
        return None, "turn failed"
    thinks = bool((req.get("chat_template_kwargs") or {}).get("enable_thinking"))
    if thinks and len(reply.get("reasoning_content") or "") > max_reasoning_chars:
        return None, "reasoning too long"
    msg = reply_message(reply, thinks)
    if msg is None:
        return None, "empty or bad arguments"
    row = {
        "messages": req["messages"] + [msg],
        "tools": req.get("tools") or [],
        "enable_thinking": thinks,
        "scenario": scenario,
        "turn": turn,
    }
    return row, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--calls", nargs="+", required=True)
    ap.add_argument("--scorecards", nargs="+", required=True)
    ap.add_argument("--max-reasoning-chars", type=int, default=4000)
    a = ap.parse_args()
    idx = turn_index(a.scorecards)
    why = Counter()
    kept_by = Counter()
    with open(a.out, "w", encoding="utf-8") as out:
        for path in a.calls:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    row, reason = to_row(json.loads(line), idx, a.max_reasoning_chars)
                    if row is None:
                        why[reason] += 1
                        continue
                    out.write(json.dumps(row) + "\n")
                    kept_by[row["scenario"]] += 1
    print(
        f"kept {sum(kept_by.values())} calls from {len(kept_by)} scenarios; "
        f"dropped {dict(why)}"
    )


if __name__ == "__main__":
    main()
