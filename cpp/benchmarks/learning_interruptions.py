# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Can an unfinished choice consume an undo the next day?

Hold one reply, withdraw a named preference from another chat, then copy
the test database while the first window is still busy. Reopen that copy
with a fresh process and age only the pending timestamp. No process on the
host needs to crash. Only temporary profiles are read or changed.
"""

import argparse
import hashlib
import itertools
import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from learning_archive import JS, PYTHON
from learning_dialogue import MANAGERS, RUNNERS
from learning_endurance import READ, serving
from learning_eval import sidecar
from learning_transforms import MODEL
from learning_windows import UNDO, Gate, checked


def cases(rounds):
    for i in range(rounds):
        for runner, manager, use_python, match in itertools.product(
            RUNNERS, MANAGERS, (True, False), (False, True)
        ):
            other, question = (manager, JS) if use_python else (runner, PYTHON)
            choices = RUNNERS if use_python else MANAGERS
            current = runner if use_python else manager
            pending = next(t for t in choices if t != current)
            yield i, other, question, current, (
                PYTHON if use_python else JS
            ), pending, match


def snapshot(home, recovered):
    recovered.mkdir()
    src = (home / "memory.db").as_uri() + "?mode=ro"
    with (
        closing(sqlite3.connect(src, uri=True)) as source,
        closing(sqlite3.connect(recovered / "memory.db")) as copy,
    ):
        source.backup(copy)
        if copy.execute("SELECT count(*) FROM gaiacpp_pending_signals").fetchone() != (
            1,
        ):
            raise RuntimeError("Expected one reply in flight")
        # Only the clock changes. Let the agent decide what should expire.
        copy.execute(
            "UPDATE gaiacpp_pending_signals SET started=datetime('now','-2 days')"
        )
        copy.commit()


def run(binary, output, rounds):
    binary = binary.resolve(strict=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-interruption-") as tmp,
        serving(None) as (waiting, held),
        serving(None) as (url, capture),
        output.open("x", encoding="utf8") as stream,
        ThreadPoolExecutor(1) as pool,
    ):
        root = Path(tmp)
        home = root / "saved"
        turns = 0
        processes = 0

        def persist(tag, **data):
            print(json.dumps(dict(type=tag, **data)), file=stream, flush=True)

        def start(folder, worker=0):
            nonlocal processes
            processes += 1
            return sidecar(
                binary,
                waiting if worker else url,
                MODEL,
                folder,
                None,
                tools=READ,
                worker=worker,
            )

        def ask(agent, project, prompt):
            nonlocal turns
            turns += 1
            gate = Gate(prompt, False)
            capture.response = gate.reply
            return checked(agent, project, prompt, f"fresh-{turns}", gate)

        persist(
            "metadata",
            model="scripted",
            rounds=rounds,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        )
        with start(home) as quick, start(home, 1) as slow:
            for index, (
                epoch,
                other,
                unrelated,
                current,
                question,
                pending,
                match,
            ) in enumerate(cases(rounds)):
                project = root / f"client-{index}"
                project.mkdir()
                for choice in (other, current):
                    if (
                        ask(quick, project, f"Always use {choice} here.")["event"]
                        != "preference"
                    ):
                        raise RuntimeError("Missing earlier choice")
                prompt = f"Always use {pending} here."
                gate = Gate(prompt, True)
                held.response = gate.reply
                future = pool.submit(
                    checked, slow, project, prompt, f"slow-{index}", gate
                )
                turns += 1
                recovered = root / f"recovered-{index}"
                try:
                    if not gate.ready.wait(20):
                        raise TimeoutError("Pending turn did not reach responder")
                    named = current if match else pending
                    response = ask(quick, project, f"Never assume I prefer {named}.")
                    if response["event"] != "preference":
                        raise RuntimeError("Conditional withdrawal was lost")
                    snapshot(home, recovered)
                finally:
                    gate.release.set()
                future.result(timeout=30)

                with start(recovered) as fresh:
                    for phase, expect in (
                        ("before", None if match else current),
                        ("undo", current if match else None),
                    ):
                        if phase == "undo":
                            ask(fresh, project, UNDO)
                        for target, q, want in [
                            ("changed", question, expect),
                            ("other", unrelated, other),
                        ]:
                            view = ask(fresh, project, q)
                            expected = [want] if want else []
                            persist(
                                "probe",
                                index=index,
                                epoch=epoch,
                                matched=match,
                                phase=phase,
                                task=target,
                                expected=expected,
                                passed=view["actual"] == expected
                                and not view["leaked"],
                                **view,
                            )
                with closing(
                    sqlite3.connect(
                        (recovered / "memory.db").as_uri() + "?mode=ro", uri=True
                    )
                ) as db:
                    if db.execute(
                        "SELECT count(*) FROM gaiacpp_pending_signals"
                    ).fetchone() != (0,):
                        raise RuntimeError("Expired reservation survived")
                    if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                        raise RuntimeError("Profile did not pass an integrity check")
        persist("complete", projects=index + 1, turns=turns, processes=processes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("Use a positive number of repetitions")
    run(args.binary, args.output, args.rounds)
