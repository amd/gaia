# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check that gaiacpp finishes a job bigger than its context window by trimming old tool results.

The job is ten reports that together outgrow a 32K window. The agent reads them all, then
answers from the first, the middle and the last; a follow-up asks for a detail nobody
mentioned before. With trimming working, old results are replaced by short notes, no
request passes the window, and both answers are right. A run with trimming switched off
is recorded beside it, to show what the feature is worth.

Needs a running Lemonade (``LEMONADE_BASE_URL``, ``LEMONADE_API_KEY``) and the GPU to
itself. It loads the model at ``--window``, so reload yours at its usual size afterwards.
A Loom model's window is fixed when it is built, so ``--window`` is also saved as
``max_context_tokens``, GAIA's cap for every model.

    context_trim.py --binary gaiacpp.exe --runs 3 --out trim.json

Exit 1 when a run with trimming on trims nothing, overflows, or answers wrongly.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPORTS = 10
LINES = 210
ANIMALS = "otter heron badger lynx marten puffin stoat curlew hare osprey".split()
DOORS = "maroon teal ochre violet cream olive navy coral slate amber".split()
FILLER = (
    "The crew checked the moorings and wrote the usual note in the log",
    "Wind came round to the west and the gulls settled on the shed roof",
    "Nothing was moved from the store and the lamps were trimmed at dusk",
    "The supply boat passed the point and signalled that all was well",
)


def write_reports(folder: Path, seed: int) -> dict:
    """Ten reports with an animal and a door colour each; returns the facts per report."""
    rng = random.Random(seed)
    animals, doors = rng.sample(ANIMALS, REPORTS), rng.sample(DOORS, REPORTS)
    for n in range(REPORTS):
        lines = [f"Station report {n + 1}"]
        lines += [rng.choice(FILLER) + "." for _ in range(LINES)]
        lines[rng.randint(60, 90)] = (
            f"The keeper's companion here is a tame {animals[n]}."
        )
        lines[rng.randint(120, 160)] = f"The boathouse door was painted {doors[n]}."
        (folder / f"report-{n + 1:02d}.txt").write_text("\n".join(lines), "utf-8")
    return {"animals": animals, "doors": doors}


def run(binary: str, model: str, window: int, cwd: Path, home: Path, prompt: str,
        trim: str, resume: str = "") -> dict:  # fmt: skip
    """One ``-p`` run; its result plus the largest prompt it sent."""
    log = home / "steps.jsonl"
    log.unlink(missing_ok=True)
    env = dict(os.environ, GAIA_HOME=str(home), GAIA_CONFIG_DIR=str(home))
    env.update(GAIA_MEMORY_DB=str(home / "memory.db"), GAIA_STEP_LOG=str(log))
    env["GAIA_CONTEXT_EVICTION"] = trim
    env.pop("GAIA_LEMONADE_EMBEDDED", None)
    cmd = [binary, "-p", prompt, "-m", model, "--ctx-size", str(window)]
    cmd += ["--output-format", "json", "--no-memory"]
    if resume:
        cmd += ["--resume", resume]
    start = time.time()
    proc = subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=1200
    )  # fmt: skip
    lines = [x for x in proc.stdout.splitlines() if x.startswith("{")]
    if not lines:
        raise RuntimeError(f"no result from {binary}: {proc.stderr[-400:]}")
    steps = []
    if log.exists():
        steps = [json.loads(x) for x in log.read_text("utf-8").splitlines() if x]
    out = json.loads(lines[-1])
    sent = [s["input_tokens"] for s in steps if s.get("input_tokens")]
    return {
        "exit": proc.returncode,
        "seconds": round(time.time() - start, 1),
        "answer": out.get("result") or "",
        "session": out.get("session_id") or "",
        "trimmed": out.get("cleared_tool_results") or 0,
        "trimmed_tokens": out.get("cleared_tool_tokens") or 0,
        "peak_prompt": max(sent or [0]),
        "biggest_step": max([b - a for a, b in zip(sent, sent[1:])] or [0]),
        "model_calls": out.get("num_llm_calls"),
        "tool_errors": out.get("tool_errors"),
    }


def problems(first: dict, second: dict, facts: dict, window: int) -> list[str]:
    """What went wrong in a run with trimming on; empty when it passed."""
    bad = []
    if first.get("biggest_step", 0) > window // 2:
        return [
            f"one step added {first['biggest_step']} tokens: the model read the files all at "
            "once, and the newest step is never trimmed. This run proves nothing; run it again"
        ]
    asked = [facts["animals"][i] for i in (0, 4, 9)]
    missing = [a for a in asked if a not in first["answer"].lower()]
    if first["exit"] or missing:
        bad.append(
            f"the reading job missed {missing or 'its end'}: {first['answer'][:160]!r}"
        )
    if facts["doors"][1] not in second["answer"].lower():
        bad.append(
            f"the follow-up missed {facts['doors'][1]}: {second['answer'][:160]!r}"
        )
    if not first["trimmed"]:
        bad.append("nothing was trimmed, so the job never tested it")
    for name, r in (("reading job", first), ("follow-up", second)):
        if r["peak_prompt"] > window:
            bad.append(
                f"the {name} sent {r['peak_prompt']} tokens into a {window} window"
            )
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--binary", required=True)
    parser.add_argument("--model", default="Qwen4-35B-A3B-GGUF")
    parser.add_argument("--window", type=int, default=32768)
    parser.add_argument("--runs", type=int, default=3, help="runs with trimming on")
    parser.add_argument("--out", help="write every run as JSON")
    args = parser.parse_args(argv)
    if not os.environ.get("LEMONADE_BASE_URL"):
        parser.error("set LEMONADE_BASE_URL to the Lemonade to test against")

    binary = str(Path(args.binary).resolve())
    rows, failed = [], False
    for n, trim in enumerate(["auto"] * args.runs + ["off"]):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home, work = Path(tmp) / "home", Path(tmp) / "work"
            home.mkdir()
            work.mkdir()
            cap = {"max_context_tokens": args.window}
            (home / "config.json").write_text(json.dumps(cap), "utf-8")
            facts = write_reports(work, seed=n + 1)
            ask = (
                "Read report-01.txt to report-10.txt in this folder with file_read, one file "
                "at a time, in order and in full. Don't search and don't write a script. Then "
                "say which animal keeps the keeper company in reports 1, 5 and 10."
            )
            first = run(binary, args.model, args.window, work, home, ask, trim)
            later = "What colour was the boathouse door in report 2?"
            second = run(
                binary, args.model, args.window, work, home, later, trim, first["session"]
            )  # fmt: skip
        bad = problems(first, second, facts, args.window)
        rows.append({"trim": trim, "first": first, "second": second, "problems": bad})
        failed = failed or (trim == "auto" and bool(bad))
        print(
            f"trim {trim}: {first['seconds']}s + {second['seconds']}s, trimmed "
            f"{first['trimmed']} results ({first['trimmed_tokens']} tokens), largest prompt "
            f"{first['peak_prompt']}/{args.window}: {'; '.join(bad) or 'ok'}",
            flush=True,
        )
        if args.out:
            Path(args.out).write_text(json.dumps(rows, indent=1), "utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
