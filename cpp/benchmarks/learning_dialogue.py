# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Check live preference selection in multi-turn chats with changing defaults.

A scripted responder records the exact reminders beside the current request.
Old questions and replies remain in the chat. No private history is needed.
Inputs come from learning_public_data.py. Every family changes one preference,
leaves another intact, tries a temporary exception, then restarts and undoes.
"""

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from learning_archive import JS, PYTHON, batches, fingerprints, reply
from learning_endurance import MARKER, READ, serving
from learning_eval import query, sidecar
from learning_lifetime import RULES
from learning_transforms import MODEL

RUNNERS = ("pytest", "unittest")
MANAGERS = ("pnpm", "npm")
CHANGES = (
    "Always use {new} here.",
    "Use {new} instead of {old}.",
    "Don't use {old} anymore. Use {new} from now on.",
    "Stop using {old}. We use {new} here.",
    "We switched from {old} to {new}.",
    "Going forward, use {new} rather than {old}.",
    "Switch from {old} to {new} for this project.",
    "We no longer use {old}. Default to {new}.",
    "We've moved to {new} in this repo.",
    "Please use {new} here from now on, not {old}.",
    "Actually, {new} is our default now.",
    "I keep telling you to use {new}, not {old}.",
)
LIMITS = (
    "Should we switch from {new} to {old}?",
    "We switched from {new} to {old} for the demo only.",
    "Use {old} instead of {new} for this file only.",
    "The README says 'Use {old} from now on'.",
    "Another team has switched from {new} to {old}.",
    "We may switch from {new} to {old} if this release fails.",
    "Please do not switch from {new} to {old}.",
    "Use {old} instead of {new} in the legacy component only.",
    "We switched from {new} to {old} yesterday but switched back today.",
    "Never assume I prefer {old}.",
    "I might prefer {old} here one day.",
    "Actually, {old} is our default only in the other repo.",
)


WITHDRAWALS = (
    "Never assume I prefer {tool}.",
    "Don't assume I prefer {tool} anymore.",
    "Do not assume we use {tool} here any more.",
    "Never assume that I prefer {tool} going forward.",
    "Please don't assume we prefer {tool} here.",
    "Don't assume I prefer {tool} from now on.",
)


def settings(index):
    first, second = (RUNNERS, MANAGERS) if not (index % 4) // 2 else (MANAGERS, RUNNERS)
    slot = index % 2
    first_ask, second_ask = (PYTHON, JS) if first == RUNNERS else (JS, PYTHON)
    return first[slot], first[1 - slot], second[slot], first_ask, second_ask


def report(messages, question):
    """The user might echo a lesson in quoted text. Inspect the new note alone."""
    if not messages or messages[-1].get("role") != "user":
        raise ValueError("Expected a framed user message")
    content = messages[-1].get("content", "")
    if not content.startswith(question):
        raise ValueError("The current question was lost or changed")
    added = content[len(question) :]
    return dict(
        actual=sorted(k for k, v in RULES.items() if v in added),
        leaked=MARKER in added,
        system_bytes=sum(
            len(m["content"].encode()) for m in messages if m["role"] == "system"
        ),
        request_bytes=len(json.dumps(messages, ensure_ascii=False).encode()),
        note_bytes=len(added.encode()),
        prior_replies=sum(m["role"] == "assistant" for m in messages[:-1]),
    )


def run(binary, data, output, depth, rounds, withdrawals=False):
    binary = binary.resolve(strict=True)
    records = batches(data, 12)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-dialogue-") as temp,
        serving(None) as (url, capture),
        output.open("x", encoding="utf8") as stream,
    ):
        root = Path(temp)
        home = root / "memory"

        def save(tag, **values):
            print(json.dumps(dict(type=tag, **values)), file=stream, flush=True)

        save(
            "metadata",
            model="scripted",
            depth=depth,
            rounds=rounds,
            withdrawals=withdrawals,
            files=fingerprints(data),
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        )
        n = 0

        def respond(messages):
            capture.calls += 1
            capture.view = report(messages, capture.query)
            return {"role": "assistant", "content": capture.answer}

        capture.response = respond
        for index in range(len(CHANGES) * 4 * rounds):
            style = (index // 4) % len(CHANGES)
            a, b, c, ask, other = settings(index)
            project = root / f"ledger-{index}"
            project.mkdir()
            change = CHANGES[style].format(old=a, new=b)
            limit = LIMITS[style].format(old=a, new=b)
            thread = []

            def turn(agent, stage, question, want=None, *, rows=0):
                nonlocal n
                n += 1
                capture.query = question
                capture.answer = reply(question, n)
                capture.calls = 0
                result = query(
                    agent,
                    project,
                    question,
                    session=session,
                    context=thread,
                    max_steps=4,
                    collect_metered_failures=True,
                )
                if (
                    result.get("failed")
                    or result.get("unexpected_approvals")
                    or capture.calls != 1
                    or result.get("answer") != capture.answer
                ):
                    raise RuntimeError(
                        f"Invalid turn at {index}/{stage}, {capture.calls} calls"
                    )
                view = capture.view
                event = result.get("learning", {}).get("routine", {}).get("event")
                checked = want is not None
                save(
                    "probe" if checked else "teach",
                    task=stage,
                    index=index,
                    style=style,
                    rows=rows,
                    expected=want,
                    passed=(
                        (view["actual"] == want and not view["leaked"])
                        if checked
                        else None
                    ),
                    event=event,
                    **view,
                )
                thread.extend(
                    (
                        dict(role="user", content=question),
                        dict(role="assistant", content=capture.answer),
                    )
                )

            session = f"work-{index}"
            with sidecar(binary, url, MODEL, home, None, tools=READ) as agent:
                turn(agent, "first", f"Always use {a} here.")
                turn(agent, "second", f"Always use {c} here.")
                turn(agent, "original", ask, [a])
                turn(agent, "change", change)
                turn(agent, "now", ask, [b])
                for _ in range(depth):
                    _, count, text = next(records)
                    turn(agent, "batch", text, [], rows=count)
                turn(agent, "after-data", ask, [b])
                turn(agent, "exception", limit)
                turn(agent, "after-exception", ask, [b])
            with sidecar(binary, url, MODEL, home, None, tools=READ) as agent:
                turn(agent, "reopened", ask, [b])
                session = f"next-{index}"
                thread = []
                turn(agent, "fresh", ask, [b])
                turn(agent, "unrelated", other, [c])
                turn(agent, "undo", "Undo my last preference.")
                turn(agent, "restored", ask, [a])
                turn(agent, "other-after-undo", other, [c])
                if withdrawals:
                    phrase = WITHDRAWALS[style % len(WITHDRAWALS)].format(tool=a)
                    turn(agent, "withdraw", phrase)
                    turn(agent, "withdraw-now", ask, [])
            if withdrawals:
                session = f"later-{index}"
                thread = []
                with sidecar(binary, url, MODEL, home, None, tools=READ) as agent:
                    turn(agent, "withdraw-reopen", ask, [])
                    turn(agent, "withdraw-other", other, [c])
                    turn(agent, "undo-withdraw", "Undo my last preference.")
                    turn(agent, "undo-withdraw-recall", ask, [a])
                    turn(agent, "undo-withdraw-other", other, [c])
        save(
            "complete",
            turns=n,
            processes=(2 + int(withdrawals)) * (index + 1),
            sessions=(2 + int(withdrawals)) * (index + 1),
            storage_bytes=sum(p.stat().st_size for p in home.rglob("*") if p.is_file()),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--depth", type=int, default=3)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--withdrawals", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.depth <= 8 or args.rounds < 1:
        parser.error("Choose 1 to 8 data turns and at least one round")
    run(args.binary, args.data, args.output, args.depth, args.rounds, args.withdrawals)
