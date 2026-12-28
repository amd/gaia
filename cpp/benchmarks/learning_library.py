# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Can one-off work crowd working tools out of the native skill library?"""

import argparse
import hashlib
import json
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from learning_endurance import MARKER, READ, payload, serving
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


SORTS = dict(
    frequency="reuses",
    reliability="reliability_lower_bound",
    durability="sessions",
    usefulness="usefulness",
    overall="rating",
)


def practice(i, phase):
    name = list(CASES)[i % len(CASES)]
    title, ref, _, program, _ = CASES[name]
    values = regular(name, i * 16 + phase + 10)
    return (
        0,
        f"Account acct{i:05d}. {title}",
        values,
        ref(values),
        program if phase == 2 else None,
    )


def check_page(page, metric, seen, last, total):
    """Require a full ranking, not a correct first page and a broken cursor."""
    items = page["skills"]
    if page["total"] != total or not 0 < len(items) <= 12:
        raise RuntimeError("Invalid ranking page size")
    size = 0
    for item in items:
        size += len(
            json.dumps(item, separators=(",", ":"), ensure_ascii=False).encode()
        )
        name = item["name"]
        score = item[metric] if item[metric] is not None else -1
        if name in seen or score > last:
            raise RuntimeError("Unstable skill ranking")
        if any(k in item for k in ("source", "task_key", "head_id", "origin_id")):
            raise RuntimeError("Private field in a ranking")
        seen.add(name)
        last = score
    if (
        size > 6144
        or len(seen) > total
        or page["next_offset"] != (len(seen) if len(seen) < total else None)
    ):
        raise RuntimeError("Oversized page or inconsistent cursor")
    return last


def rankings(agent, folder, capture, save, total):
    durability = []
    known = set()
    for order, metric in SORTS.items():
        seen, last = set(), float("inf")
        while len(seen) < total:
            calls = []

            def reply(messages):
                calls.append(messages)
                if len(calls) > 1:
                    return dict(role="assistant", content="Inspected.")
                return dict(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        dict(
                            type="function",
                            id="list",
                            function=dict(
                                name="inspect_learned_skills",
                                arguments=json.dumps(
                                    dict(sort_by=order, offset=len(seen))
                                ),
                            ),
                        )
                    ],
                )

            capture.response = reply
            start = time.monotonic()
            event = query(
                agent,
                folder,
                f"Rank my skills by {order}. Start at offset {len(seen)}.",
                session=f"inspect-{order}-{len(seen)}",
                max_steps=3,
                collect_metered_failures=True,
            )
            elapsed = time.monotonic() - start
            if (
                event.get("failed")
                or event.get("unexpected_approvals")
                or len(calls) != 2
            ):
                raise RuntimeError("Skill inspection unavailable")
            if MARKER in json.dumps(calls):
                raise RuntimeError(
                    "Unrelated saved conversation entered a ranking request"
                )
            payload = next(
                m["content"] for m in reversed(calls[-1]) if m["role"] == "tool"
            )
            page = json.loads(payload)
            last = check_page(page, metric, seen, last, total)
            if order == "durability":
                durability.extend(item["sessions"] for item in page["skills"])
            save(
                "inspection",
                order=order,
                count=len(page["skills"]),
                size=len(payload.encode()),
                elapsed=elapsed,
            )
        if known and known != seen:
            raise RuntimeError("Different skills across rankings")
        known = seen
    return durability


def lifespans(peak):
    """Place the oldest skill last by recency, first by distinct conversations."""
    if not 256 <= peak <= 16384:
        raise ValueError("Expected 256–16,384 sessions for the oldest skill")
    return [peak >> shift for shift in range(5)]


def add_usage_links(db, counts):
    """Simulate more independent chats for a retrieval test only."""
    anchors = db.execute(
        "SELECT MIN(id),MAX(revision) FROM gaiacpp_routines "
        "WHERE example=1 GROUP BY scope,task ORDER BY MIN(id)"
    ).fetchall()
    if len(anchors) != len(counts):
        raise RuntimeError("Expected one teaching lineage for each skill")
    for i, ((anchor, version), count) in enumerate(zip(anchors, counts)):
        for index in range(count):
            sid = f"simulated-{i}-{index}"
            evidence = []
            for role, content in zip(("user", "assistant"), payload(index, 6)):
                row = db.execute(
                    "INSERT INTO conversations(session_id,role,content,timestamp) VALUES(?,?,?,datetime('now'))",
                    (sid, role, content),
                )
                evidence.append(row.lastrowid)
            db.execute(
                "INSERT INTO gaiacpp_routine_links(request,answer,anchor,revision) VALUES(?,?,?,?)",
                (*evidence, anchor, version),
            )


def older_messages(db, counts, turns):
    """Lengthen the chats that will support retained teaching and use records."""
    first = 0
    sessions = []
    for count in counts:
        # The first native turn initializes the schema. Leave that chat alone.
        indexes = set(range(4)) | set(range(count - 8, count))
        sessions.extend(f"turn-{first+n}" for n in sorted(indexes) if first + n)
        first += count
    db.executemany(
        "INSERT INTO conversations(session_id,role,content,timestamp) VALUES(?,?,?,datetime('now'))",
        (
            (session, role, text)
            for i, session in enumerate(sessions)
            for j in range(turns)
            for role, text in zip(("user", "assistant"), payload(i * turns + j, 2))
        ),
    )
    return len(sessions)


def longevity(
    binary, endpoint, home, project, capture, turn, save, peak, synthetic, depth, source
):
    """Independent session counts, even after the full receipts have aged out."""
    expected = lifespans(peak)
    starts = 0
    for i, count in enumerate(expected):
        for first in range(0, count, 64):
            starts += 1
            with sidecar(
                source or binary, endpoint, MODEL, home, None, tools=READ
            ) as agent:
                for phase in range(first, min(first + 64, count)):
                    if i == 0 and phase == 1 and depth:
                        with closing(sqlite3.connect(home / "memory.db")) as db, db:
                            padded = older_messages(db, expected, depth)
                        save("thread_history", sessions=padded, turns=padded * depth)
                    event = turn(agent, "practice", *practice(i, phase))
                    if event in (None, "retired", "ignored", "failed"):
                        raise RuntimeError(
                            f"No usable evidence at skill {i}, turn {phase}"
                        )
        save("checkpoint", sessions=count, **measure(home))
    if synthetic:
        extra = [synthetic >> i for i in range(len(expected))]
        with closing(sqlite3.connect(home / "memory.db")) as db, db:
            add_usage_links(db, extra)
        expected = [n + more for n, more in zip(expected, extra)]
        save("simulated", added=sum(extra), **measure(home))
    with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
        actual = rankings(agent, project, capture, save, len(expected))
    with closing(sqlite3.connect(home / "memory.db")) as db:
        links = db.execute("SELECT COUNT(*) FROM gaiacpp_routine_links").fetchone()[0]
        receipts = db.execute("SELECT COUNT(*) FROM gaiacpp_routines").fetchone()[0]
    save(
        "complete",
        starts=starts + 1,
        expected=expected,
        actual=actual,
        passed=actual == expected,
        links=links,
        receipts=receipts,
        **measure(home),
    )
    if actual != expected:
        raise RuntimeError(f"Expected {expected} supporting sessions, got {actual}")


def settlement(i, phase, version=0):
    """The same words and input shape, but different per-project agreements."""
    name = ["highest", "lowest", "signed", "zero"][(i + version) % 4]
    _, reference, _, program, _ = CASES[name]
    # Vary length too. A count that never changes must not earn local execution.
    values = [50 + phase, 19 + phase, 72 + phase] + [31] * (phase % 2)
    return (
        i,
        "Compute the daily settlement under this department's agreement.",
        values,
        reference(values),
        program if phase == 2 else None,
    )


def replacements(binary, endpoint, home, projects, turn, save, recycle=False):
    # Use every agreement at least twice before reusing a pathname. Each
    # pass starts another native process. All work is under the temporary root.
    def batch(stage, phase, version=0):
        with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
            for i in range(len(projects)):
                turn(agent, stage, *settlement(i, phase, version))

    for phase in range(4):
        batch("teach", phase)
    batch("known", 4)
    batch("restart", 5)
    with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
        for i in range(len(projects)):
            _, title, values, *_ = settlement(i, 6)
            turn(
                agent,
                "similar",
                i,
                title.replace("daily", "monthly"),
                values,
                {"need": "terms"},
            )

    reused = 0
    for i, folder in enumerate(projects):
        # A rename rules out inode reuse. Deleting the empty directory
        # instead lets the filesystem recycle inode numbers immediately.
        root = home.resolve().parent
        previous = root / f"previous-{i}"
        if (
            folder.resolve().parent != root
            or previous.exists()
            or previous.resolve().parent != root
        ):
            raise RuntimeError("Expected isolated workspace")
        before = folder.stat()
        if recycle:
            folder.rmdir()
        else:
            folder.rename(previous)
        folder.mkdir()
        reused += before.st_ino == folder.stat().st_ino
    batch("replaced", 7, 1)
    save("complete", reused_ids=reused, **measure(home))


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
            largest_project=db.execute(
                "SELECT MAX(n) FROM (SELECT COUNT(DISTINCT task) AS n FROM gaiacpp_routines "
                "WHERE task!='preference' AND revision>0 GROUP BY scope)"
            ).fetchone()[0],
            single=sum(s.get("revision") == 0 for s in states),
            active=sum("source" in s and not s.get("shadow") for s in states),
            retired=sum(bool(s.get("retired")) for s in states),
            messages=db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
            disk_bytes=(home / "memory.db").stat().st_size,
        )


def run(args):
    if not (1 <= args.projects <= 128 and 1 <= args.noise <= 10000):
        raise ValueError("Expected 1–128 projects and 1–10,000 distractions")
    if not 0 <= args.practiced <= 2048:
        raise ValueError("Expected 0–2048 additional practiced tasks")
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

        stale = 0

        def save(kind, **row):
            nonlocal stale
            if kind == "replaced" and (row["local"] or not row["correct"]):
                stale += 1
            if kind == "complete" and args.replacements:
                row["stale_answers"] = stale
            print(json.dumps(dict(type=kind, **row)), file=stream, flush=True)

        def respond(messages):
            capture.calls += 1
            capture.system = sum(
                len(m["content"].encode()) for m in messages if m["role"] == "system"
            )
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
            capture.system = None
            capture.calls = 0
            capture.program = program
            capture.answer = answer
            start = time.monotonic()
            question = title + " Return only JSON. Data: " + json.dumps(values)
            event = query(
                agent,
                projects[folder],
                question,
                session=f"turn-{index}",
                max_steps=4,
                collect_metered_failures=True,
            )
            correct = decode(event.get("answer", "")) == answer
            if event.get("failed") or event.get("unexpected_approvals"):
                raise RuntimeError(f"Unexpected agent result at {index}")
            if not correct and phase != "replaced":
                raise RuntimeError(f"Wrong response at {index} in {phase}")
            info = event.get("learning", {}).get("routine", {})
            local = bool(info.get("local"))
            if local != (capture.calls == 0):
                raise RuntimeError("Local execution counter mismatch")
            if phase in ("known", "restart") and not local:
                raise RuntimeError(
                    f"No working baseline in project {folder} at {phase}"
                )
            if phase == "similar" and local:
                raise RuntimeError(
                    f"Changed instruction reused a daily rule in project {folder}"
                )
            save(
                phase,
                index=index,
                project=folder,
                calls=capture.calls,
                correct=correct,
                local=local,
                event=info.get("event"),
                task=title,
                system_bytes=capture.system,
                elapsed=time.monotonic() - start,
            )
            index += 1
            return info.get("event")

        save(
            "metadata",
            model="scripted",
            noise=0 if args.replacements or args.longevity else args.noise,
            longevity=args.longevity,
            simulated=args.simulated,
            thread_turns=args.thread_turns,
            source_sha256=(
                hashlib.sha256(args.source_binary.read_bytes()).hexdigest()
                if args.source_binary
                else None
            ),
            practiced=0 if args.replacements else args.practiced,
            frequent=args.frequent,
            replacements=args.replacements,
            recycle=args.recycle,
            projects=args.projects,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        )

        if args.longevity:
            return longevity(
                binary,
                endpoint,
                home,
                projects[0],
                capture,
                turn,
                save,
                args.longevity,
                args.simulated,
                args.thread_turns,
                args.source_binary,
            )

        if args.replacements:
            return replacements(
                binary, endpoint, home, projects, turn, save, args.recycle
            )

        def check(phase, label=None):
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for i, (name, (title, ref, _, program, _)) in enumerate(CASES.items()):
                    values = regular(name, phase)
                    event = turn(
                        agent,
                        label
                        or (
                            "train"
                            if phase < 4
                            else "before" if phase == 4 else "after"
                        ),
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
        if args.frequent:
            for extra in (10, 11):
                check(extra, "frequent")
        # All extra jobs share one project and differ by a short identifier.
        # Practice sequentially, with a real local run before moving on.
        for offset in range(0, args.practiced, 12):
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for i in range(offset, min(offset + 12, args.practiced)):
                    for phase in range(5 + (i % 3 if i % 7 == 0 else 0)):
                        event = turn(agent, "practice", *practice(i, phase))
                        if phase == 4 and event != "reused":
                            raise RuntimeError(f"No transfer for account {i}: {event}")
            if offset % 120 == 0:
                save("growth", **measure(home))
        if args.practiced:
            stats = measure(home)
            if stats["active"] != min(512, len(CASES) + args.practiced):
                raise RuntimeError("Practiced skills collided or disappeared early")
            save("filled", **stats)
            # Saturation can legitimately evict the oldest practiced tasks.
            # Count all losses. Retrieve before introducing further churn.
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                # Job zero holds every extra task, making it the largest
                # workspace. Count the actual retained entries independently.
                rankings(agent, projects[0], capture, save, stats["largest_project"])
            capture.response = respond
        source = iter(contacts(args.noise, args.projects))
        for offset in range(0, args.noise, 32):
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for _ in range(min(32, args.noise - offset)):
                    if turn(agent, "noise", *next(source)) != "observed":
                        raise RuntimeError(f"The distraction at {index} was not stored")
        save("checkpoint", **measure(home))
        check(5)
        for offset in range(0, args.practiced, 32):
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                for j in range(offset, min(offset + 32, args.practiced)):
                    turn(agent, "revisit", *practice(args.practiced - j - 1, 12))
        save("complete", **measure(home))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--projects", type=int, default=16)
    parser.add_argument(
        "--frequent",
        action="store_true",
        help="Return to the ten initial tools twice more before the library fills",
    )
    parser.add_argument("--noise", type=int, default=600)
    parser.add_argument(
        "--practiced",
        type=int,
        default=0,
        help="Additional distinct skills trained through use before the one-off tasks",
    )
    parser.add_argument(
        "--replacements",
        action="store_true",
        help="Instead run conflicting agreements and replace each directory at its old path",
    )
    parser.add_argument(
        "--recycle",
        action="store_true",
        help="For --replacements, remove and recreate each empty scratch directory",
    )
    parser.add_argument(
        "--longevity",
        type=int,
        default=0,
        help="Compare five skills with descending numbers of independent chats in one project",
    )
    parser.add_argument(
        "--simulated",
        type=int,
        default=0,
        help="For --longevity only, directly insert extra uses for the oldest skill and half as many for each newer skill",
    )
    parser.add_argument(
        "--thread-turns",
        type=int,
        default=0,
        help="For --longevity, seed earlier message pairs inside the supporting chats",
    )
    parser.add_argument(
        "--source-binary",
        type=lambda name: Path(name).resolve(strict=True),
        help="Use a previous build to create the --longevity profile, then rank with BINARY",
    )
    args = parser.parse_args()
    if not 0 <= args.thread_turns <= 8192 or (
        (args.thread_turns or args.source_binary) and not args.longevity
    ):
        parser.error(
            "Thread depth and previous builds require --longevity and at most 8,192 earlier turns per chat"
        )
    if not 0 <= args.simulated <= 524288 or (args.simulated and not args.longevity):
        parser.error("--simulated requires --longevity and at most 524,288 extra uses")
    if args.longevity:
        if args.replacements or args.practiced or args.frequent:
            parser.error("--longevity is a separate study")
        args.projects = 1
    if args.recycle and not args.replacements:
        parser.error("--recycle requires --replacements")
    run(args)
