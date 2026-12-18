# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Score stuck-state runs against their tasks' facts and turn the passed ones into training rows.

ROUND_DIR is what stuck_queue.sh wrote: per task NAME.out.json (gaiacpp's JSON result)
and NAME.calls.jsonl (record_proxy.py --stuck). A run passes when its final answer states
every fact in TASKS_DIR/NAME/task.json. From a passed run the teacher took over, only the
teacher's replies are kept ("correct"), unless the teacher gave more than
--max-teacher-replies of them: teachers loop too, so that run is dropped whole. A passed
run the student finished alone in at most --max-self-steps replies is kept whole ("self").
Run screen_rows.py on the output next; it drops replies whose own tool calls all failed.

usage: stuck_to_sft.py ROUND_DIR TASKS_DIR OUT.jsonl [--max-self-steps 10]
    [--max-teacher-replies 12]
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from traj_to_sft import reply_message  # noqa: E402

MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def states(answer: str, spelling: str) -> bool:
    """Whether answer states one accepted spelling of a fact.

    Integers match whole numbers, thousands separators ignored; an ISO date also matches
    it written out ("September 26, 2026", "26 Sep 2026"); anything else is a
    case-insensitive substring.
    """
    a = answer.replace(",", "")
    if re.fullmatch(r"-?\d+", spelling):
        return re.search(rf"(?<![\d.]){re.escape(spelling)}(?!\d)", a) is not None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", spelling)
    if m and spelling not in answer:
        y, mo, d = m.group(1), MONTHS[int(m.group(2)) - 1], int(m.group(3))
        mon = rf"{mo[:3]}[a-z]*\.?"
        day = rf"0?{d}(?:st|nd|rd|th)?"
        written = rf"(?<![a-z\d])(?:{mon} {day}(?!\d) {y}|{day} {mon} {y})(?!\d)"
        return re.search(written, a, re.I) is not None
    return spelling.lower() in a.lower()


def missed_facts(answer: str, expect: list) -> list:
    """The first spelling of every fact the answer does not state."""
    return [f[0] for f in expect if not any(states(answer, s) for s in f)]


def run_rows(name, calls, max_self_steps, max_teacher_replies):
    """(training rows, Counter of why the rest dropped) for one passed run."""
    rows, why = [], Counter()
    bys = [c["by"] for c in calls]
    if bys.count("teacher") > max_teacher_replies:
        why[f"teacher gave more than {max_teacher_replies} replies"] += len(calls)
        return rows, why
    for c in calls:
        req, reply = c["request"], c["reply"]
        if c.get("status") != 200 or reply.get("finish_reason") == "length":
            why["http error or cut off"] += 1
            continue
        if "teacher" in bys:
            if c["by"] == "student":
                why["student reply before handoff"] += 1
                continue
            kind = "correct"
        elif len(bys) > max_self_steps:
            why["student-only run too long"] += 1
            continue
        else:
            kind = "self"
        thinks = bool((req.get("chat_template_kwargs") or {}).get("enable_thinking"))
        msg = reply_message(reply, thinks)
        if msg is None:
            why["empty or bad arguments"] += 1
            continue
        rows.append(
            {
                "messages": req["messages"] + [msg],
                "tools": req.get("tools") or [],
                "enable_thinking": thinks,
                "scenario": name,
                "turn": 1,
                "kind": kind,
            }
        )
    return rows, why


def read_calls(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("round_dir")
    ap.add_argument("tasks_dir")
    ap.add_argument("out")
    ap.add_argument("--max-self-steps", type=int, default=10)
    ap.add_argument("--max-teacher-replies", type=int, default=12)
    a = ap.parse_args()
    # Missed facts hold names like "Renée Dvořák"; a Windows console is cp1252.
    sys.stdout.reconfigure(encoding="utf-8")
    rd, kinds, why, table = Path(a.round_dir), Counter(), Counter(), []
    outs = sorted(rd.glob("*.out.json"))
    if not outs:
        raise SystemExit(f"no *.out.json in {rd}; is it a stuck_queue.sh round?")
    with open(a.out, "w", encoding="utf-8", newline="\n") as out:
        for outp in outs:
            t = outp.name[: -len(".out.json")]
            task_file = Path(a.tasks_dir) / t / "task.json"
            task = json.loads(task_file.read_text(encoding="utf-8"))
            try:
                res = json.loads(outp.read_text(encoding="utf-8"))
            except ValueError:
                why["no result"] += 1
                continue
            missed = missed_facts(str(res.get("result") or ""), task["expect"])
            calls = read_calls(rd / f"{t}.calls.jsonl")
            bys = [c["by"] for c in calls]
            took = next((c["why"] for c in calls if c["by"] == "teacher"), None)
            table.append(
                (
                    t,
                    task["family"],
                    not missed,
                    res.get("steps"),
                    bys.count("student"),
                    bys.count("teacher"),
                    took,
                    res.get("stop_reason"),
                    missed,
                )
            )
            if missed:
                why["run failed"] += len(calls)
                continue
            rows, dropped = run_rows(t, calls, a.max_self_steps, a.max_teacher_replies)
            why.update(dropped)
            for row in rows:
                kinds[row["kind"]] += 1
                out.write(json.dumps(row) + "\n")
    for row in table:
        print(
            "{:10s} {:6s} pass={!s:5} steps={} student={} teacher={} took={} "
            "stop={} missed={}".format(*row)
        )
    fam = Counter((r[1], r[2]) for r in table)
    per_fam = {
        f: f"{fam[(f, True)]}/{fam[(f, True)] + fam[(f, False)]}"
        for f in sorted({r[1] for r in table})
    }
    print("passed", sum(r[2] for r in table), "of", len(table), per_fam)
    took_over = Counter(r[6] for r in table if r[6])
    print(
        "teacher took over in", sum(1 for r in table if r[5]), "runs:", dict(took_over)
    )
    print("rows", dict(kinds), "dropped", dict(why))


if __name__ == "__main__":
    main()
