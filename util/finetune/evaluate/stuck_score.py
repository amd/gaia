# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Score teacher-free runs of the held-out stuck-state tasks (stuck_test.sh output).

A run passes when its final answer states every fact in its task.json; a run with no
readable result fails. Per round: passes per family, steps and input tokens per task,
how runs over 20 steps fared, and how runs ended.

usage: stuck_score.py TASKS_DIR ROUND_DIR [ROUND_DIR ...]
"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "record"))
from stuck_to_sft import missed_facts  # noqa: E402

LONG_RUN = 20


def score_round(tasks: Path, rd: Path) -> dict:
    fam = defaultdict(lambda: [0, 0])
    steps, tokens, ends, long_runs = [], [], Counter(), [0, 0]
    for outp in sorted(rd.glob("*.out.json")):
        t = outp.name[: -len(".out.json")]
        task = json.loads((tasks / t / "task.json").read_text(encoding="utf-8"))
        try:
            res = json.loads(outp.read_text(encoding="utf-8"))
        except ValueError:
            res = {}
        answer = str(res.get("result") or "")
        ok = bool(res) and not missed_facts(answer, task["expect"])
        fam[task["family"]][0] += ok
        fam[task["family"]][1] += 1
        s = res.get("steps") or 0
        steps.append(s)
        tokens.append(res.get("input_tokens") or 0)
        ends[str(res.get("stop_reason") or res.get("status"))] += 1
        if s > LONG_RUN:
            long_runs[0] += ok
            long_runs[1] += 1
    return {
        "name": rd.name,
        "passed": sum(v[0] for v in fam.values()),
        "runs": len(steps),
        "families": {k: tuple(v) for k, v in sorted(fam.items())},
        "steps": steps,
        "tokens": tokens,
        "ends": dict(ends),
        "long_runs": tuple(long_runs),
    }


def main(argv):
    if len(argv) < 2:
        raise SystemExit(__doc__)
    tasks = Path(argv[0])
    for rd in map(Path, argv[1:]):
        s = score_round(tasks, rd)
        if not s["runs"]:
            raise SystemExit(f"no *.out.json in {rd}; is it a stuck_test.sh round?")
        fams = ", ".join(f"{k} {v[0]}/{v[1]}" for k, v in s["families"].items())
        print(f"{s['name']}: passed {s['passed']} of {s['runs']} | {fams}")
        n = s["runs"]
        print(
            f"  steps/task {sum(s['steps']) / n:.1f}  "
            f"tokens in/task {sum(s['tokens']) / n / 1000:.0f}K  "
            f"over {LONG_RUN} steps: {s['long_runs'][0]} of {s['long_runs'][1]} passed  "
            f"ends {s['ends']}"
        )


if __name__ == "__main__":
    main(sys.argv[1:])
