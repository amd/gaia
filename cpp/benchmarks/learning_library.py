# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Can one-off work crowd working tools out of the native skill library?"""

import argparse
import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from learning_endurance import READ, serving
from learning_eval import query, sidecar
from learning_interference import CASES, regular
from learning_transforms import MODEL, decode


def contacts(noise, width):
    """Alternate changing instructions in the hot project and unrelated folders."""
    for i in range(noise):
        name = list(CASES)[i % len(CASES)]
        title, ref, *_ = CASES[name]
        values = regular(name, i + 10)
        yield i % width, f"Department dept{i:05d}. {title}", values, ref(values)


def measure(home):
    with closing(sqlite3.connect(home / "memory.db")) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Invalid database")
        heads = db.execute(
            "SELECT state FROM gaiacpp_routines WHERE id IN ("
            "SELECT MAX(id) FROM gaiacpp_routines WHERE task!='preference' GROUP BY scope,task)"
        ).fetchall()
        states = [json.loads(row[0]) for row in heads]
        return dict(
            histories=len(states),
            single=sum(s.get("revision") == 0 for s in states),
            active=sum("source" in s and not s.get("shadow") for s in states),
            retired=sum(bool(s.get("retired")) for s in states),
            messages=db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
            disk_bytes=(home / "memory.db").stat().st_size,
        )


def run(args):
    if not (1 <= args.projects <= 128 and 1 <= args.noise <= 10000):
        raise ValueError("Expected 1–128 projects and 1–10,000 distractions")
    binary = args.binary.resolve(strict=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-overflow-") as temp,
        args.output.open("x", encoding="utf8") as stream,
        serving(None) as (endpoint, capture),
    ):
        root = Path(temp)
        home = root / "memory"
        projects = [root / f"job-{i}" for i in range(args.projects)]
        for project in projects:
            project.mkdir()

        def save(kind, **row):
            print(json.dumps(dict(type=kind, **row)), file=stream, flush=True)

        def respond(messages):
            capture.calls += 1
            if capture.program and capture.calls == 1:
                return dict(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        dict(
                            type="function",
                            id="build",
                            function=dict(
                                name="build_transform",
                                arguments=json.dumps({"code": capture.program}),
                            ),
                        )
                    ],
                )
            return dict(role="assistant", content=json.dumps(capture.answer))

        index = 0
        capture.response = respond

        def turn(agent, phase, folder, title, values, answer, program=None):
            nonlocal index
            capture.calls = 0
            capture.program = program
            capture.answer = answer
            question = title + " Return only JSON. Data: " + json.dumps(values)
            event = query(
                agent,
                projects[folder],
                question,
                session=f"turn-{index}",
                max_steps=4,
                collect_metered_failures=True,
            )
            if (
                event.get("failed")
                or event.get("unexpected_approvals")
                or decode(event.get("answer", "")) != answer
            ):
                raise RuntimeError(f"Unexpected agent result at {index}")
            info = event.get("learning", {}).get("routine", {})
            local = bool(info.get("local"))
            if local != (capture.calls == 0):
                raise RuntimeError("Local execution counter mismatch")
            save(
                phase,
                index=index,
                project=folder,
                calls=capture.calls,
                local=local,
                event=info.get("event"),
                task=title,
            )
            index += 1
            return info.get("event")

        save(
            "metadata",
            model="scripted",
            noise=args.noise,
            projects=args.projects,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        )

        def check(phase):
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for i, (name, (title, ref, _, program, _)) in enumerate(CASES.items()):
                    values = regular(name, phase)
                    event = turn(
                        agent,
                        "train" if phase < 4 else "before" if phase == 4 else "after",
                        i % args.projects,
                        title,
                        values,
                        ref(values),
                        program if phase == 2 else None,
                    )
                    if phase == 4 and event != "reused":
                        raise RuntimeError(f"Tool {name} never proved useful")

        for i in range(5):
            check(i)
        save("checkpoint", **measure(home))
        source = iter(contacts(args.noise, args.projects))
        for offset in range(0, args.noise, 32):
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for _ in range(min(32, args.noise - offset)):
                    if turn(agent, "noise", *next(source)) != "observed":
                        raise RuntimeError(f"The distraction at {index} was not stored")
        save("checkpoint", **measure(home))
        check(5)
        save("complete", **measure(home))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--projects", type=int, default=16)
    parser.add_argument("--noise", type=int, default=600)
    run(parser.parse_args())
