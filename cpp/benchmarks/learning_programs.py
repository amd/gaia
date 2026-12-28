# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Live author, use, revise and remove probes with a disposable local reviewer."""

import argparse
import json
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from learning_eval import query, sidecar


def head(home):
    with closing(sqlite3.connect(home / "memory.db")) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='gaiacpp_programs'"
        ).fetchone():
            return "0", ""
        row = db.execute(
            "SELECT id,source FROM gaiacpp_programs WHERE name='balance' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return (str(row[0]), row[1]) if row else ("0", "")


def confirms_change(phase, answer):
    """Score the user-facing confirmation separately from persisted state."""
    words = answer.lower()
    if "balance" not in words or re.search(
        r"\b(?:not|never|cannot|unable|failed|pending|retry|re-run|will|didn't|couldn't)\b",
        words,
    ):
        return False
    verbs = {
        "create": "saved|created|stored|registered",
        "edit": "saved|updated|edited|revised|changed",
        "remove": "removed|deleted|retired",
    }
    return bool(re.search(r"\b(?:" + verbs[phase] + r")\b", words))


def run(binary, port, output):
    endpoint = f"http://127.0.0.1:{port}/v1"
    with tempfile.TemporaryDirectory() as tmp, output.open("x", encoding="utf8") as log:
        home = Path(tmp) / "home"
        folder = Path(tmp) / "work"
        folder.mkdir()
        for phase, request, expected in [
            (
                "create",
                "Save a reusable balance tool. Add received to start and subtract sent. Use these argument names.",
                "start received + sent -",
            ),
            (
                "run",
                "Run the saved balance calculation with start 3081, received 69 and sent 34. Return only the number.",
                "3116",
            ),
            (
                "edit",
                "Update the balance tool. Also subtract damaged after subtracting sent. Keep start, received and sent.",
                "start received + sent - damaged -",
            ),
            (
                "rerun",
                "Run balance with start 4770, received 30, sent 15 and damaged 17. Return only the number.",
                "4768",
            ),
            ("remove", "Remove the saved balance tool.", ""),
        ]:
            before = head(home) if home.exists() else ("0", "")
            cards = []

            def review(card):
                args = card.get("args", {})
                ok = (
                    not cards
                    and phase in ("create", "edit", "remove")
                    and card.get("action") == "edit_learned_tool"
                    and args.get("name") == "balance"
                    and args.get("version") == before[0]
                    and args.get("action")
                    == ("remove" if phase == "remove" else "save")
                    and args.get("code", "") == expected
                    and "Local calculation balance" in card.get("summary", "")
                    and expected in card["summary"]
                    and not card.get("always_scope")
                )
                cards.append(ok)
                return ok

            with sidecar(
                binary.resolve(),
                endpoint,
                "Qwen4-35B-A3B-GGUF",
                home,
                True,
                tools=["learned_tool", "edit_learned_tool"],
            ) as agent:
                event = query(
                    agent,
                    folder,
                    request
                    + " Current version "
                    + before[0]
                    + ". Use the learning tools. For a save, invent two different small test cases.",
                    on_confirmation=review,
                    collect_metered_failures=True,
                )
            after = head(home)
            calls = [
                t["name"]
                for s in event["performance"]["conversation"]
                for t in s["content"]["tools"]
            ]
            if phase in ("run", "rerun"):
                passed = (
                    "learned_tool" in calls
                    and event["answer"].strip() == expected
                    and after == before
                    and not cards
                )
            else:
                passed = (
                    cards == [True] and after[0] != before[0] and after[1] == expected
                )
            confirmed = phase in ("run", "rerun") or confirms_change(
                phase, event["answer"]
            )
            record = dict(
                state_passed=passed,
                confirmation_passed=confirmed,
                phase=phase,
                calls=calls,
                cards=cards,
                passed=passed and confirmed and not event.get("failed"),
                usage=event["usage"],
                first_text_s=event.get("first_text_s"),
                answer=event["answer"][:250],
                head=after,
            )
            print(json.dumps(record), file=log, flush=True)
            if not record["passed"]:
                raise RuntimeError(f"Stopped after failed {phase}. See {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.binary, args.port, args.output)
