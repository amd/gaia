# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Hold one long everyday chat with gaiacpp and check it still knows what was said.

45 messages in one session: facts told once, facts changed later, a decision taken back,
file work, sums, and short replies that only make sense from what came before ("make it
two more"). Every answer that has one right result is checked, and so are the files.
A small ``--window`` makes GAIA fold the older turns into a summary, which is where
facts get lost. Memory is off, so a right answer came from the chat itself.

Needs a running Lemonade (``LEMONADE_BASE_URL``, ``LEMONADE_API_KEY``) and the GPU to
itself, and throwaway ``GAIA_HOME``, ``GAIA_CONFIG_DIR`` and ``GAIA_MEMORY_DB``.

    long_chat.py --exe gaiacpp.exe --out C:/run/chat --window 32768

Exit 1 when any check fails. The step log of every message is kept beside the files.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RATES = "room,rate\nAtlas,41.50\nBirch,37.25\nCobalt,58.00\nDelta,29.75\n"
FILLER = "The committee thanked the volunteers and moved to the next point. "

# (message, all of these in the answer, none of these in the answer)
Turn = tuple[str, tuple[str, ...], tuple[str, ...]]


def minutes(number: int, fact: str) -> str:
    """A long page of meeting notes with one fact in the middle."""
    return f"Minutes {number}\n\n{FILLER * 70}\n{fact}\n{FILLER * 70}\n"


def script() -> list[Turn]:
    plain: list[Turn] = [
        ("Hi! I'm planning a workshop. The contact is Ottoline Farr, phone extension 6183. Just say ok.", (), ()),
        ("It's on 14 March, for 22 people. Just note it.", (), ()),
        ("rates.csv has room rates per hour. Which room is cheapest?", ("delta",), ()),
        ("And what would that one cost for 6 hours?", ("178.5",), ()),
        ("We need a screen, and only Cobalt has one. So take Cobalt instead. 6 hours costs how much?", ("348",), ()),
        ("Write plan.md with the date, the number of people, the room and the total cost.", (), ()),
        ("What is 22 times 14?", ("308",), ()),
        ("The caterer is Brindle & Co, 11.40 per person. What does lunch cost for everyone?", ("250.8",), ()),
        ("Add a Lunch line with that to plan.md.", (), ()),
        ("Read minutes1.txt. What is the parking code?", ("7719",), ()),
        ("Thanks! Can you explain in two sentences what a projector throw ratio is?", ("distance",), ()),
        ("Change of plan: it moves to 21 March. Just say ok.", (), ()),
        ("Three more people said yes. How many are we now?", ("25",), ()),
        ("So what does lunch cost now?", ("285",), ()),
        ("Fix plan.md so the date, the people and the lunch cost are right.", (), ()),
        ("Give me three short name ideas for the workshop.", (), ()),
        ("I like the name Tidewater Session. Use that one. Just say ok.", (), ()),
        ("What's the capital of Australia?", ("canberra",), ()),
        ("Read minutes2.txt. Who has the key to the store room?", ("marisol",), ()),
        ("Who is my contact again, and what's the extension?", ("ottoline", "6183"), ()),
        ("Two people can't eat gluten: Imre and Sabela. Just note it.", (), ()),
        ("Write invite.txt: one friendly paragraph with the workshop's name, date and room.", (), ()),
        ("Make it shorter, two sentences.", (), ()),
        ("How many minutes are there in 6 hours?", ("360",), ()),
        ("Actually we only need the room for 4 hours. What's the room cost now?", ("232",), ()),
        ("Read minutes3.txt. What colour are the visitor badges?", ("ochre",), ()),
        ("Who couldn't eat gluten?", ("imre", "sabela"), ()),
        ("What was the parking code from the first minutes?", ("7719",), ()),
        ("Translate 'See you at the workshop' into French.", ("atelier",), ()),
        ("Imre cancelled. How many people are we?", ("24",), ()),
        ("And lunch now?", ("273.6",), ()),
        ("Read minutes4.txt. When does the lift get serviced?", ("tuesday",), ()),
        ("What's the date of the workshop?", ("21",), ()),
        ("Which room did we pick, and why not the cheapest?", ("cobalt", "screen"), ()),
        ("Update plan.md: room for 4 hours with its cost, the people, and lunch.", (), ()),
        ("What's 15% of 273.60?", ("41.04",), ()),
        ("Read minutes5.txt. Which supplier is late?", ("harrowgate",), ()),
        ("What is the workshop called?", ("tidewater",), ()),
        ("Who has the store room key?", ("marisol",), ()),
        ("Room and lunch together, what do we pay?", ("505.6",), ()),
        ("Is anyone still coming who can't eat gluten?", ("sabela",), ()),
        ("What colour were the visitor badges?", ("ochre",), ()),
        ("My contact's extension?", ("6183",), ()),
        ("Is plan.md right? Fix anything that isn't, then tell me in one line.", (), ()),
        ("Sum it up in five lines: name, date, people, room and hours, total cost.",
         ("tidewater", "21", "24", "cobalt", "505.6"), ("14 march", "march 14")),
    ]  # fmt: skip
    return plain


def build(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rates.csv").write_text(RATES, "utf-8")
    facts = (
        "The parking code is 7719.",
        "Marisol Quint keeps the key to the store room.",
        "Visitor badges are ochre this year.",
        "The lift is serviced on Tuesday the 9th.",
        "The supplier Harrowgate is late again.",
    )
    for number, fact in enumerate(facts, 1):
        (folder / f"minutes{number}.txt").write_text(minutes(number, fact), "utf-8")


def normal(text: str) -> str:
    return text.lower().replace(",", "").replace("\u202f", "").replace("\u00a0", " ")


def file_problems(folder: Path) -> list[str]:
    bad = []
    plan = folder / "plan.md"
    text = normal(plan.read_text("utf-8")) if plan.exists() else ""
    for want in ("21", "24", "cobalt", "232", "273.6"):
        if want not in text:
            bad.append(f"plan.md lacks {want}")
    for old in ("14 march", "march 14", "348", "250.8"):
        if old in text:
            bad.append(f"plan.md still says {old}")
    invite = folder / "invite.txt"
    text = normal(invite.read_text("utf-8")) if invite.exists() else ""
    for want in ("tidewater", "21", "cobalt"):
        if want not in text:
            bad.append(f"invite.txt lacks {want}")
    return bad


def say(args, folder: Path, message: str, session: str, log: Path) -> dict:
    env = dict(os.environ, GAIA_STEP_LOG=str(log))
    cmd = [args.exe, "-p", message, "-m", args.model, "--output-format", "json"]
    cmd += ["--no-memory"]
    if args.window:
        cmd += ["--ctx-size", str(args.window)]
    if session:
        cmd += ["--resume", session]
    start = time.time()
    try:
        proc = subprocess.run(
            cmd, cwd=folder, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=args.timeout,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return {
            "answer": "",
            "seconds": args.timeout,
            "session": session,
            "error": "timed out",
        }
    took = round(time.time() - start, 1)
    lines = [x for x in proc.stdout.splitlines() if x.startswith("{")]
    if not lines:
        return {
            "answer": "",
            "seconds": took,
            "session": session,
            "error": proc.stderr[-300:],
        }
    out = json.loads(lines[-1])
    steps = []
    if log.exists():  # not written when the turn never started
        steps = [json.loads(x) for x in log.read_text("utf-8").splitlines() if x]
    sent = [s["input_tokens"] for s in steps if s.get("input_tokens")]
    first = next((s for s in steps if s.get("kind") == "llm"), {})
    return {
        "answer": out.get("result") or "",
        "session": out.get("session_id") or session,
        "seconds": took,
        "calls": sum(s.get("kind") == "tool" for s in steps),
        "failed": sum(s.get("kind") == "tool" and not s.get("ok") for s in steps),
        "prompt": max(sent or [0]),
        "first_word_s": first.get("ttft_s"),
        "error": "" if proc.returncode == 0 else f"exit {proc.returncode}",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--exe", required=True)
    parser.add_argument("--model", default="Qwen4-35B-A3B-GGUF")
    parser.add_argument("--out", required=True)
    parser.add_argument("--window", type=int, default=0, help="0 = GAIA's own choice")
    parser.add_argument("--timeout", type=int, default=600, help="seconds per message")
    args = parser.parse_args(argv)
    for name in ("LEMONADE_BASE_URL", "GAIA_HOME", "GAIA_CONFIG_DIR", "GAIA_MEMORY_DB"):
        if not os.environ.get(name):
            parser.error(f"set {name} first; the GAIA paths must be throwaway ones")
    args.exe = str(Path(args.exe).resolve())
    out = Path(args.out).resolve()
    folder = out / "files"
    if folder.exists():
        parser.error(f"{folder} exists; give a new --out")
    build(folder)
    session, rows, wrong = "", [], []
    turns = script()
    for number, (message, want, never) in enumerate(turns, 1):
        got = say(args, folder, message, session, out / f"turn-{number:02d}.jsonl")
        session = got["session"]
        text = normal(got["answer"])
        bad = [f"lacks {w}" for w in want if w not in text]
        bad += [f"says {n}" for n in never if n in text]
        if got["error"]:
            bad.append(got["error"])
        if not got["answer"].strip():
            bad.append("no answer")
        if bad:
            wrong.append(number)
        rows.append({"turn": number, "message": message, "problems": bad, **got})
        (out / "turns.json").write_text(
            json.dumps(rows, indent=1, ensure_ascii=False), "utf-8"
        )
        print(
            f"{number:>2} {got['seconds']:>6}s {got.get('calls', 0)} calls "
            f"{got.get('failed', 0)} failed prompt {got.get('prompt', 0):>6} "
            f"{'WRONG ' + '; '.join(bad) if bad else 'ok'} | {message[:60]}",
            flush=True,
        )
    files = file_problems(folder)
    for line in files:
        print("FILE", line)
    total = sum(r["seconds"] for r in rows)
    print(f"{len(turns) - len(wrong)} of {len(turns)} messages right, "
          f"{len(files)} file problems, {total:.0f} s")  # fmt: skip
    return 1 if wrong or files else 0


if __name__ == "__main__":
    sys.exit(main())
