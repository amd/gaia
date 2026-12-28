# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Hold four native replies until all windows have seen their requests.

Each process has an independent HTTP endpoint and shares one test memory.
Finish in each of the 24 possible orders. Check both preferences in a
different chat and again after restart and undo. No model weights are used.
"""

import argparse
import hashlib
import itertools
import json
import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path

from learning_archive import JS, PYTHON
from learning_dialogue import report
from learning_endurance import READ, serving
from learning_eval import query, sidecar
from learning_transforms import MODEL

PY = "Always use pytest here."
UNIT = "Always use unittest here."
PNPM = "Always use pnpm here."
NPM = "Always use npm here."
UNDO = "Undo my last preference."
RESET = "Reset learned preferences."
RUNNER = "Reset test runner."
NOTHING = ("Name the largest ocean.", "How many minutes are in a day?")
WITHDRAW = "Never assume I prefer pytest."
CASES = {
    # earlier saved choices, four concurrent requests, expected before/after undo
    "switch": ((), (PY, PNPM, UNIT, NPM), ("unittest", "npm"), ("unittest", "pnpm")),
    "local-reset": ((), (PY, PNPM, RUNNER, NPM), (None, "npm"), (None, "pnpm")),
    "reset": ((), (PY, PNPM, RESET, UNIT), ("unittest", None), (None, None)),
    "undo": (
        (UNIT, PNPM),
        (UNDO, PY, NPM, UNIT),
        ("unittest", "npm"),
        ("pytest", "npm"),
    ),
    "undo-pending": ((PNPM,), (PY, UNDO, *NOTHING), (None, "pnpm"), (None, None)),
    "withdraw-pending": (
        (PNPM,),
        (PY, WITHDRAW, *NOTHING),
        (None, "pnpm"),
        ("pytest", "pnpm"),
    ),
    "withdraw-different": (
        (PNPM,),
        (UNIT, WITHDRAW, *NOTHING),
        ("unittest", "pnpm"),
        (None, "pnpm"),
    ),
    "undo-reset": (
        (PNPM,),
        (PY, UNDO, RUNNER, NOTHING[1]),
        (None, "pnpm"),
        (None, "pnpm"),
    ),
    "two-weak": (
        (PNPM, RUNNER),
        ("Use unittest.", "Use unittest.", WITHDRAW, NOTHING[1]),
        ("unittest", "pnpm"),
        (None, "pnpm"),
    ),
    "weak-withdraw": (
        (PNPM, PY, WITHDRAW, "Use unittest.", "Use unittest."),
        ("Never assume I prefer unittest.", "Tell me a joke.", *NOTHING),
        (None, "pnpm"),
        ("unittest", "pnpm"),
    ),
    "restore": (
        (NPM,),
        (PY, WITHDRAW, UNDO, NOTHING[0]),
        ("pytest", "npm"),
        (None, "npm"),
    ),
    "reset-and-switch": (
        (NPM,),
        (PY, RUNNER, UNIT, NOTHING[1]),
        ("unittest", "npm"),
        (None, "npm"),
    ),
}


def schedule(rounds):
    for epoch in range(rounds):
        for order in itertools.permutations(range(4)):
            for kind, (seed, edits, first, last) in CASES.items():
                yield epoch, kind, order, seed, edits, first, last


class Gate:
    """Block the responder, never the data store, until the driver releases it."""

    def __init__(self, prompt, hold):
        self.prompt = prompt
        self.ready = threading.Event()
        self.release = threading.Event()
        if not hold:
            self.release.set()
        self.view = None

    def reply(self, messages):
        if self.view is not None:
            raise RuntimeError("Unexpected second request in a single turn")
        self.view = report(messages, self.prompt)
        self.ready.set()
        if not self.release.wait(40):
            raise TimeoutError("Concurrent test did not release a pending reply")
        return {"role": "assistant", "content": "OK"}


def checked(agent, project, prompt, session, gate):
    res = query(
        agent,
        project,
        prompt,
        session=session,
        max_steps=3,
        collect_metered_failures=True,
    )
    if (
        res.get("failed")
        or res.get("answer") != "OK"
        or res.get("unexpected_approvals")
        or not gate.view
    ):
        raise RuntimeError(f"Invalid turn {session}: {res.get('failed')}")
    event = res.get("learning", {}).get("routine", {}).get("event", "")
    return dict(event=event, **gate.view)


def parallel(agents, pool, project, edits, key, order):
    pending = []
    try:
        for i, (agent, capture) in enumerate(agents):
            gate = Gate(edits[i], True)
            capture.response = gate.reply
            future = pool.submit(
                checked, agent, project, edits[i], f"{key}-edit-{i}", gate
            )
            pending.append((gate, future))
            if not gate.ready.wait(20):
                if future.done():
                    future.result()
                raise TimeoutError(f"{key} request {i} did not reach the responder")
        for i in order:
            gate, future = pending[i]
            gate.release.set()
            yield i, future.result(timeout=20)
    finally:
        for gate, _ in pending:
            gate.release.set()


def run(binary, output, rounds):
    binary = binary.resolve(strict=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-overlap-") as tmp,
        output.open("x", encoding="utf8") as stream,
        ExitStack() as servers,
        ThreadPoolExecutor(4) as pool,
    ):
        root = Path(tmp)
        home = root / "saved"
        services = [servers.enter_context(serving(None)) for _ in range(4)]
        processes = 0
        turns = 0

        def save(tag, **values):
            print(json.dumps(dict(type=tag, **values)), file=stream, flush=True)

        save(
            "metadata",
            model="scripted",
            rounds=rounds,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        )

        def start(stack):
            nonlocal processes
            out = []
            for i, (url, capture) in enumerate(services):
                agent = stack.enter_context(
                    sidecar(binary, url, MODEL, home, None, tools=READ, worker=i)
                )
                processes += 1
                out.append((agent, capture))
            return out

        def single(agent, project, question, session):
            nonlocal turns
            connection, capture = agent
            gate = Gate(question, False)
            capture.response = gate.reply
            turns += 1
            return checked(connection, project, question, session, gate)

        def probe(agents, project, expected, phase, key, meta):
            for slot, (question, value) in enumerate(
                zip((PYTHON, JS), expected, strict=True)
            ):
                session = f"{key}-{phase}-{slot}"
                view = single(agents[3 - slot], project, question, session)
                want = [value] if value else []
                save(
                    "probe",
                    task=phase,
                    slot=slot,
                    expected=want,
                    passed=view["actual"] == want and not view["leaked"],
                    **view,
                    **meta,
                )

        with ExitStack() as workers:
            agents = start(workers)
            for index, (epoch, kind, order, seed, edits, first, last) in enumerate(
                schedule(rounds)
            ):
                key = f"work-{index}"
                project = root / key
                project.mkdir()
                meta = dict(kind=kind, order=order, index=index, epoch=epoch)
                for pos, prompt in enumerate(seed):
                    save(
                        "seed",
                        **single(agents[0], project, prompt, f"{key}-seed-{pos}"),
                        **meta,
                    )
                for i, view in parallel(agents, pool, project, edits, key, order):
                    turns += 1
                    save("edit", slot=i, **view, **meta)
                probe(agents, project, first, "latest", key, meta)
                workers.close()
                agents = start(workers)
                probe(agents, project, first, "reopened", key, meta)
                save("undo", **single(agents[1], project, UNDO, key + "-undo"), **meta)
                probe(agents, project, last, "restored", key, meta)
        with closing(sqlite3.connect(home / "memory.db")) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Memory integrity check failed")
            messages = db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            if messages != 2 * turns:
                raise RuntimeError(f"Expected {2*turns} messages, found {messages}")
        save(
            "complete",
            turns=turns,
            projects=index + 1,
            processes=processes,
            messages=messages,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("Choose a positive number of rounds")
    run(args.binary, args.output, args.rounds)
