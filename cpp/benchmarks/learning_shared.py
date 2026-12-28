# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Race four native sidecars sharing one disposable memory store.

Responses and model costs are scripted. Never use these as live measurements.
The first four requests synchronize before any can publish a revision. On
the rollback path, three workers hold old results until retirement commits.
"""

import argparse
import hashlib
import json
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from learning_advanced import measure, persisted_sessions
from learning_eval import sidecar
from learning_skills import (
    NAMES,
    PHASES,
    RULES,
    apply_fixture,
    install,
    read_active,
    schedule,
)

MODEL = "Qwen4-35B-A3B-GGUF"
WIDTH = len(NAMES)
FAULT = 2 * WIDTH


class Script:
    def __init__(self, seed, fault):
        self.tasks = list(schedule(seed))
        self.fault = fault
        self.gate = threading.Barrier(WIDTH, timeout=30)
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.seen = set()
        self.checked = set()

    def response(self, messages):
        task = next(t for t in self.tasks if t.question in str(messages))
        with self.lock:
            first = task.index not in self.seen
            self.seen.add(task.index)
        if first:
            self.gate.wait()
            if self.fault and FAULT < task.index < FAULT + WIDTH:
                if not self.release.wait(timeout=30):
                    raise RuntimeError(
                        "Timed out waiting for the failed turn to commit"
                    )
        # Keep measured wall time dominated by a fixed cost per call. The
        # native policy compares elapsed time as well as steps and tokens.
        time.sleep(0.15)
        results = [str(m.get("content")) for m in messages if m["role"] == "tool"]
        if not results:
            call = dict(
                id="load_once",
                type="function",
                function=dict(
                    name="load_skill", arguments=json.dumps(dict(name=task.name))
                ),
            )
            return dict(role="assistant", content=None, tool_calls=[call])
        if [k for k, v in RULES.items() if v in results[-1]] != [task.current]:
            raise ValueError("Missing, extra or obsolete instruction in model input")
        with self.lock:
            self.checked.add(task.index)
        text = f"{task.identifier} {task.destination}".strip()
        answers = {
            "bullets": "- " + text,
            "numbered": "1. " + text,
            # Real streaming hosts must save the bare object even when
            # the provisional tokens contained a single Markdown fence.
            "object": "```json\n" + json.dumps(dict(note=text)) + "\n```",
            "opening": "SAFFRON " + text,
        }
        # Deliberately miss the format again when the reviewer requests a repair.
        return dict(
            role="assistant",
            content=(
                text if self.fault and task.index == FAULT else answers[task.current]
            ),
        )

    def solve(self, agent, folder, task):
        row = dict(group="skills")
        try:
            measure(agent, folder, task, row)
        finally:
            if self.fault and task.index == FAULT:
                self.release.set()
        expected = (
            ["wrong current format"] if self.fault and task.index == FAULT else []
        )
        if row.get("infrastructure_failure") or row["errors"] != expected:
            raise ValueError(
                f"Unexpected verdict for request {task.index}: {row['errors']}"
            )
        return row


class Responder(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def reply(self, data, stream=False):
        body = (data if stream else json.dumps(data)).encode()
        self.send_response(200)
        self.send_header(
            "Content-Type", "text/event-stream" if stream else "application/json"
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply({"data": [{"id": MODEL, "labels": ["tool-calling"]}]})

    def respond(self, data):
        return self.server.script.response(data["messages"])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "messages" not in data:
            self.reply({})
            return
        msg = self.respond(data)
        usage = dict(
            prompt_tokens=5021,
            completion_tokens=40,
            total_tokens=5061,
            prompt_tokens_details=dict(cached_tokens=3000),
        )
        finish = "tool_calls" if "tool_calls" in msg else "stop"
        if not data.get("stream"):
            self.reply(
                dict(
                    id="sim",
                    model=MODEL,
                    object="chat.completion",
                    choices=[dict(index=0, finish_reason=finish, message=msg)],
                    usage=usage,
                )
            )
            return
        if msg.get("tool_calls"):
            msg["tool_calls"][0]["index"] = 0

        def frame(delta, reason=None):
            choice = dict(index=0, delta=delta, finish_reason=reason)
            return (
                "data: "
                + json.dumps(
                    dict(
                        id="sim",
                        model=MODEL,
                        object="chat.completion.chunk",
                        choices=[choice],
                        usage=usage,
                    )
                )
                + "\n\n"
            )

        self.reply(frame(msg) + frame({}, finish) + "data: [DONE]\n\n", True)


def snapshot(home, tasks, rows):
    """Check first-writer ownership and journal consistency after each wave."""
    with closing(
        sqlite3.connect((home / "memory.db").as_uri() + "?mode=ro", uri=True)
    ) as db:
        if (
            db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
            or db.execute("PRAGMA foreign_key_check").fetchall()
        ):
            raise ValueError("Shared database integrity failure")
        # A streamed fragment is provisional. Check what a later session
        # can actually retrieve, including the worker that failed twice.
        for task, row in zip(tasks, rows, strict=True):
            saved = db.execute(
                "SELECT a.content FROM conversations u JOIN conversations a "
                "ON u.session_id = a.session_id WHERE u.role='user' "
                "AND a.role='assistant' AND u.content=?",
                (task.question,),
            ).fetchall()
            if saved != [(row["answer"],)]:
                raise ValueError(
                    f"Final event and memory differ at request {task.index}"
                )
        pins, trials = db.execute(
            "SELECT (SELECT COUNT(*) FROM gaiacpp_prompt_sessions), (SELECT COUNT(*) FROM gaiacpp_prompt_trials)"
        ).fetchone()
        versions = db.execute(
            "SELECT id,state FROM gaiacpp_prompt_versions ORDER BY id"
        ).fetchall()
        if db.execute(
            "SELECT 1 FROM gaiacpp_prompt_trials t LEFT JOIN gaiacpp_prompt_sessions s ON t.turn_id=s.turn_id WHERE s.version IS NULL OR s.version<>t.version LIMIT 1"
        ).fetchone():
            raise ValueError("A trial was attributed to another chat or revision")
    stats = [r["learning"] for r in rows]
    return dict(
        saved=persisted_sessions(home),
        matched=len(rows),
        pins=pins,
        trials=trials,
        versions=versions,
        used=[s["version"] for s in stats],
        prepared=sum(s["prepared"] for s in stats),
        passed=sum(r["passed"] for r in rows),
        repairs=sum(s["format_repair"] for s in stats),
        local_formats=sum(s["local_format"] for s in stats),
    )


def prior_workers(phase):
    # One phase on the old build, a mixed phase, then the upgrade is complete.
    return WIDTH if phase == 0 else WIDTH // 2 if phase == 1 else 0


def race(server, binary, seed, fault, previous=None):
    script = server.script = Script(seed, fault)
    url = f"http://127.0.0.1:{server.server_port}/v1"
    with tempfile.TemporaryDirectory(prefix="gaia-shared-") as temp:
        home = Path(temp).resolve() / "account"
        folder = home.parent / "work"
        folder.mkdir()
        install(home)
        for phase, (label, _) in enumerate(PHASES):
            old_count = prior_workers(phase) if previous else 0
            apply_fixture(home, phase)
            with ExitStack() as stack, ThreadPoolExecutor(WIDTH) as pool:
                agents = [
                    stack.enter_context(
                        sidecar(
                            previous if i >= WIDTH - old_count else binary,
                            url,
                            MODEL,
                            home,
                            True,
                            tools=["load_skill"],
                            learning_mode="full",
                            worker=i,
                        )
                    )
                    for i in range(WIDTH)
                ]
                if len({a[0] for a in agents}) != WIDTH:
                    raise ValueError("Workers did not get distinct native endpoints")
                for wave in (2 * phase, 2 * phase + 1):
                    tasks = script.tasks[wave * WIDTH : (wave + 1) * WIDTH]
                    pending = [
                        pool.submit(script.solve, a, folder, t)
                        for a, t in zip(agents, tasks, strict=True)
                    ]
                    rows = [job.result() for job in pending]
                    if any(
                        read_active(home, t) != int(t.base != t.current) for t in tasks
                    ):
                        raise ValueError("Approved edit changed during a request")
                    yield dict(
                        type="wave",
                        fault=fault,
                        phase=label,
                        wave=wave,
                        verified=len(script.checked),
                        **({"prior_workers": old_count} if previous else {}),
                        **snapshot(home, tasks, rows),
                    )


def verify(rows, digest, previous=None):
    """Reject incomplete or mislabeled evidence. Only return checked wave summaries."""
    header, *waves = rows
    count = len(PHASES) * 2
    expected_header = dict(type="scripted", binary_sha256=digest, workers=WIDTH)
    if previous:
        if previous == digest:
            raise ValueError("An upgrade requires two different binaries")
        expected_header["upgraded_from"] = previous
    if header != expected_header or len(waves) != 2 * count:
        raise ValueError("Incomplete concurrent study or wrong build")
    for offset, row in enumerate(waves):
        scenario, wave = divmod(offset, count)
        failure = bool(scenario and wave == 2)
        n = (wave + 1) * WIDTH
        # In the first wave two examples publish v1. Two late writers
        # must not score that revision. Retirement blocks three more.
        # After eight new demonstrations the next result publishes v2
        # and the three remaining v0 writers are stale too.
        expected = 0 if not wave else 1
        trials = n - (WIDTH - 2)
        versions = [[1, "trial" if wave == 0 else "accepted"]]
        if scenario and wave >= 2:
            trials -= WIDTH - 1
            versions = [[1, "retired"]]
            if wave > 2:
                expected = 0
            if wave >= 5:
                trials -= WIDTH - 1
                versions.append([2, "trial" if wave == 5 else "accepted"])
                if wave > 5:
                    expected = 2
        if (
            row["type"] != "wave"
            or row.get("prior_workers")
            != (prior_workers(wave // 2) if previous else None)
            or row["fault"] != bool(scenario)
            or row["phase"] != PHASES[wave // 2][0]
            or row["wave"] != wave
            or not (row["verified"] == row["saved"] == row["pins"] == n)
            or row["passed"] != WIDTH - int(failure)
            or row["repairs"] != int(failure)
            or row.get("local_formats") != 1
            or row.get("matched") != WIDTH
            or row["prepared"] != (WIDTH if expected else 0)
            or row["used"] != [expected] * WIDTH
            or [list(item) for item in row["versions"]] != versions
            or row["trials"] != trials
        ):
            raise ValueError(
                f"Concurrent learning invariant failed at wave {offset} with {row!r}"
            )
    return waves


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--upgrade-from",
        type=Path,
        help="Begin on this earlier build and replace two workers at a time",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    binary = args.binary.resolve()
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    rows = [dict(type="scripted", binary_sha256=digest, workers=WIDTH)]
    previous = args.upgrade_from.resolve() if args.upgrade_from else None
    old_digest = None
    if previous:
        old_digest = hashlib.sha256(previous.read_bytes()).hexdigest()
        if old_digest == digest:
            parser.error("--upgrade-from requires a different executable")
        rows[0]["upgraded_from"] = old_digest
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with (
        args.output.open("x", encoding="utf8") as output,
        ThreadingHTTPServer(("127.0.0.1", 0), Responder) as server,
    ):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for fault in (False, True):
                rows.extend(race(server, binary, 73131, fault, previous))
            verify(rows, digest, old_digest)
            for row in rows:
                print(json.dumps(row), file=output)
        finally:
            server.shutdown()
            thread.join()
    print(
        "Validated scripted concurrent replay, including one deliberate format failure."
    )


if __name__ == "__main__":
    main()
