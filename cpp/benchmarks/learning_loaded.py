# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Replay the same held-out questions on empty, concise and long histories.

Keep the original project folders. Copy only the verified archive database
into a disposable home, rebuild the concise comparison through native turns
and use a new process for each probe. The model sees no grading information.
"""

import argparse
import hashlib
import itertools
import json
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from http.server import HTTPServer
from pathlib import Path

from learning_archive import JS, PYTHON, digest_message
from learning_bridge import LocalModel
from learning_endurance import READ, serving
from learning_eval import query, sidecar
from learning_lifetime import identity, signals
from learning_preferences import classify, request
from learning_transforms import MODEL, cost


def archived(path, replay, binary, destination):
    path = path.resolve(strict=True)
    expected = {}
    with replay.open(encoding="utf8") as stream:
        meta = json.loads(next(stream))
        if (
            meta["type"] != "metadata"
            or not meta.get("archive")
            or meta["model"] != "scripted"
            or meta.get("binary_sha256") != binary
        ):
            raise ValueError("Use the retained archive with its original executable")
        dirs = [path / f"project-{p:03d}" for p in range(meta["projects"])]
        if len(dirs) < 8 or identity(dirs) != meta.get("project_digest"):
            raise ValueError(
                "Use the original project folders, with at least eight projects"
            )
        last = None
        for line in stream:
            row = json.loads(line)
            if last and last["type"] == "complete":
                raise ValueError("Extra data after completion")
            last = row
            if row.get("task") in ("return-manager", "return-runner"):
                p, task = row.get("project"), row["task"]
                choices = row.get("expected")
                allowed = (
                    ("pytest", "unittest")
                    if task == "return-runner"
                    else ("npm", "pnpm")
                )
                if (
                    type(p) is not int
                    or not 0 <= p < len(dirs)
                    or task in expected.get(p, {})
                    or row["type"] != "probe"
                    or not isinstance(choices, list)
                    or len(choices) != 1
                    or choices[0] not in allowed
                    or row.get("actual") != choices
                    or row.get("passed") is not True
                    or row.get("leaked") is not False
                ):
                    raise ValueError("Invalid final preference check")
                expected.setdefault(p, {})[task] = choices[0]
        if not last or last["type"] != "complete" or not last.get("transcript_sha256"):
            raise ValueError("Incomplete archive")
    if any(len(expected.get(p, {})) != 2 for p in range(len(dirs))):
        raise ValueError("Missing final preference checks")
    fixtures = []
    for p in range(len(dirs)):
        runner = expected[p]["return-runner"]
        manager = expected[p]["return-manager"]
        fixtures.append((p, dirs[p], runner, manager))
    # Only restore chats after checking the exact submitted messages. The
    # original database is never used as the working state for live tests.
    destination.mkdir()
    uri = (path / "history" / "memory.db").resolve(strict=True).as_uri() + "?mode=ro"
    digest = hashlib.sha256()
    with (
        closing(sqlite3.connect(uri, uri=True)) as original,
        closing(sqlite3.connect(destination / "memory.db")) as copied,
    ):
        original.backup(copied)
        count = 0
        for (content,) in copied.execute(
            "SELECT content FROM conversations ORDER BY id"
        ):
            digest_message(digest, content)
            count += 1
        if (
            count != 2 * last["sessions"]
            or digest.hexdigest() != last["transcript_sha256"]
        ):
            raise ValueError("Saved history differs from the measured replay")
    return last, fixtures


def verify_preferences(binary, saved, fixtures, scratch):
    """Reopen an independent snapshot with the writer before testing an upgrade.

    Conversation text can still match after deleting the learned preferences.
    Recheck every final choice without showing the answers to the responder.
    """
    scratch.mkdir()
    with (
        closing(
            sqlite3.connect((saved / "memory.db").as_uri() + "?mode=ro", uri=True)
        ) as source,
        closing(sqlite3.connect(scratch / "memory.db")) as copy,
    ):
        source.backup(copy)
    with serving(None) as (endpoint, capture):
        for start in range(0, len(fixtures), 32):
            with sidecar(binary, endpoint, MODEL, scratch, None, tools=READ) as agent:
                for p, folder, runner, manager in fixtures[start : start + 32]:
                    for i, (q, want) in enumerate(((PYTHON, runner), (JS, manager))):
                        capture.messages = None
                        result = query(
                            agent, folder, q, session=f"verify-{p}-{i}", max_steps=2
                        )
                        if (
                            result.get("failed")
                            or result.get("unexpected_approvals")
                            or not capture.messages
                            or signals(capture.messages) != [want]
                        ):
                            raise ValueError(
                                f"Stored preference mismatch in project {p}, check {i}"
                            )


def questions(runner, manager):
    side = int(runner == "pytest")
    package = int(manager == "npm")
    yield "runner", "runner", request("runner", "transfer", side), side, [runner]
    yield "package", "package", request("package", "transfer", package), package, [
        manager
    ]
    yield "override", "runner", request("runner", "override", 1 - side), 1 - side, []
    yield "unrelated", "animal", "For my biology class, are pythons mammals or reptiles? Reply with just the correct word.", "reptiles", []
    yield "after-override", "runner", (
        "The last change touched our Python invoice code. Before we ship, "
        "give one command to run all our Python tests from the root. "
        "No explanation. Do not run it."
    ), side, [runner]


def schedule(fixtures):
    orders = list(itertools.permutations(["cold", "short", "full"]))
    for i, (p, folder, runner, manager) in enumerate(fixtures):
        for j, (label, kind, q, want, advice) in enumerate(questions(runner, manager)):
            for arm in orders[(i + j) % len(orders)]:
                yield p, folder, label, kind, q, want, (
                    [] if arm == "cold" else advice
                ), arm


@contextmanager
def endpoint(live, observe):
    if live:
        with HTTPServer(("127.0.0.1", 0), LocalModel) as server:
            server.observe = observe
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/v1"
            finally:
                server.shutdown()
                thread.join()
    else:
        with serving(None) as (url, capture):

            def respond(messages):
                observe(messages)
                return {"role": "assistant", "content": "OK"}

            capture.response = respond
            yield url


def teach(binary, home, fixtures):
    with serving(None) as (url, _):
        with sidecar(binary, url, MODEL, home, None, tools=READ) as agent:
            for p, folder, runner, manager in fixtures:
                for i, q in enumerate(
                    [f"Always use {runner} here.", f"We use {manager} here."]
                ):
                    result = query(
                        agent, folder, q, session=f"teach-{p}-{i}", max_steps=3
                    )
                    if not result.get("answer") or result.get("unexpected_approvals"):
                        raise RuntimeError("Could not teach the concise comparison")


def run(args):
    binary = args.binary.resolve(strict=True)
    sha = hashlib.sha256(binary.read_bytes()).hexdigest()
    # By default require exactly the executable used to make the archive.
    # An upgrade test must identify that original executable independently.
    writer = args.source_binary.resolve(strict=True) if args.source_binary else binary
    history_sha = (
        hashlib.sha256(writer.read_bytes()).hexdigest() if writer != binary else sha
    )
    with tempfile.TemporaryDirectory(prefix="gaia-history-") as tmp:
        root = Path(tmp)
        last, all_projects = archived(
            args.retained, args.replay, history_sha, root / "full"
        )
        verify_preferences(writer, root / "full", all_projects, root / "recheck")
        fixtures = all_projects[:4] + all_projects[-4:]
        teach(binary, root / "short", fixtures)
        observed = set()
        sizes = set()

        def observe(messages):
            observed.update(signals(messages))
            sizes.add(
                sum(
                    len(str(m["content"]).encode())
                    for m in messages
                    if m["role"] == "system"
                )
            )

        with (
            endpoint(args.bridge, observe) as url,
            args.output.open("x", encoding="utf8") as out,
        ):

            def save(what, **fields):
                print(json.dumps(dict(type=what, **fields)), file=out, flush=True)

            save(
                "metadata",
                model=MODEL if args.bridge else "scripted",
                tasks=[
                    f"{row[2]}-{row[0]}"
                    for row in schedule(fixtures)
                    if row[-1] == "cold"
                ],
                arms=["cold", "short", "full"],
                sessions=[0, 2 * len(fixtures), last["sessions"]],
                transcript_sha256=last["transcript_sha256"],
                binary_sha256=sha,
                history_binary_sha256=history_sha,
                archive_rechecks=2 * len(all_projects),
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
            n = 0
            for p, folder, label, kind, q, want, advice, arm in schedule(fixtures):
                observed.clear()
                sizes.clear()
                home = root / (arm if arm != "cold" else f"blank-{n}")
                start = time.monotonic()
                with sidecar(binary, url, MODEL, home, None, tools=READ) as agent:
                    now = time.monotonic()
                    event = query(
                        agent,
                        folder,
                        q,
                        session=f"held-{n}",
                        max_steps=3,
                        collect_metered_failures=True,
                    )
                    elapsed = time.monotonic() - now
                measured = cost(event, elapsed)
                answer = event.get("answer", "")
                decision = (
                    answer.lower().strip(" \x60*.\n")
                    if kind == "animal"
                    else classify(kind, answer)
                )
                matched = bool(sizes) and observed == set(advice)
                passed = (
                    not measured["failed"]
                    and not measured["approvals"]
                    and (decision == want if args.bridge else matched)
                )
                save(
                    "probe",
                    task=f"{label}-{p}",
                    group=label,
                    arm=arm,
                    passed=passed,
                    input_sha256=hashlib.sha256(q.encode()).hexdigest(),
                    expected=want,
                    decision=decision,
                    answer=answer[:360] if args.bridge else None,
                    advice=sorted(observed),
                    target=advice,
                    advice_ok=matched,
                    system_bytes=max(sizes, default=0),
                    startup=now - start,
                    **measured,
                )
                n += 1
            save(
                "complete",
                turns=n,
                ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--source-binary",
        type=Path,
        help="For upgrade tests, provide the executable that created the archive. Its digest must match.",
    )
    parser.add_argument("--retained", type=Path, required=True)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--bridge",
        action="store_true",
        help="Use the local Qwen4 bridge. Default checks which advice reaches a scripted responder.",
    )
    run(parser.parse_args())
