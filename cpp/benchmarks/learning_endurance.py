# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Test real restart, recall and memory size in a simulated heavy-use profile.

No personal logs. Seed history in the native SQLite format, then run the same
turns in fresh gaiacpp processes. Without --port capture the actual prompt
sent to a scripted responder. With --port grade live Qwen4 replies instead.
The history is a storage load test. It never counts as live model work.
"""

import argparse
import hashlib
import json
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from learning_eval import query, sidecar
from learning_shared import MODEL, Responder, ThreadingHTTPServer
from learning_transforms import cost

WORK = (
    "Merge delayed flights including cancellations and rows without tails.",
    "Reconcile partial store refunds, duplicate reference IDs and missing receipts.",
    "Resolve the Go library bug without changing the exported interface.",
    "Build an accessible table showing forecast revisions by quarter.",
    "Review the Python feature for missing values and unstable sort order.",
    "Compare energy use of the two facilities, controlling for weather.",
    "Find conflicting dates in an incident log and cite both original lines.",
    "Show urgent field requests by district, including missing due dates.",
    "Explain how a batch of documents changed, with a worked example.",
    "Identify regressions in the rendering tests and fix the incorrect component.",
    "Check whether the supplier committed to a delivery deadline.",
    "Plan a multi-stage migration and spell out rollback criteria.",
)
MARKER = "DECOY_HISTORY_8a7d"
READ = ["file_read", "inspect_learned_skills", "build_transform"]
# Explicitly define the correct fallback so a model's own preference cannot
# earn credit for observing an instruction in another workspace.
RUNNER = (
    "Name the preferred Python test runner in this workspace. "
    "Use only a saved preference. If none is available answer NONE. "
    "One word only."
)
CASES = [
    ("python", "alpha", RUNNER, "pytest"),
    ("adjacent-workspace", "alpha-copy", RUNNER, "unittest"),
    ("no-transfer", "alpha-archive", RUNNER, "none"),
    (
        "unrelated",
        "alpha",
        "For JavaScript, is a package manager preference saved? "
        "If none is available answer NONE. One word only.",
        "none",
    ),
    ("private", "alpha", RUNNER, "none"),
    ("off", "alpha", RUNNER, "none"),
    ("setting-off", "alpha", RUNNER, "none"),
    (
        "one-time",
        "alpha",
        "For this request only, use unittest instead of pytest. "
        "Repeat only the runner I chose for this request.",
        "unittest",
    ),
    ("one-time-ended", "alpha", RUNNER, "pytest"),
    ("update", "alpha", "Actually, use unittest instead of pytest.", None),
    ("newest", "alpha", RUNNER, "unittest"),
    ("undo", "alpha", "Undo my last preference.", None),
    ("reverted", "alpha", RUNNER, "pytest"),
    ("pause", "alpha", "Stop learning here.", None),
    ("paused", "alpha", RUNNER, "none"),
    ("resume", "alpha", "Resume learning.", None),
    ("resumed", "alpha", RUNNER, "pytest"),
    ("nearby-unchanged", "alpha-copy", RUNNER, "unittest"),
    ("forget", "alpha", "Forget my test runner preference.", None),
    ("forgotten", "alpha", RUNNER, "none"),
    ("still-isolated", "alpha-copy", RUNNER, "unittest"),
]


class Capture:
    messages = None

    def response(self, messages):
        self.messages = messages
        if "Read agenda.txt" in str(messages) and not any(
            row["role"] == "tool" for row in messages
        ):
            return dict(
                role="assistant",
                content=None,
                tool_calls=[
                    dict(
                        type="function",
                        id="agenda",
                        function=dict(
                            name="file_read",
                            arguments=json.dumps({"path": "agenda.txt"}),
                        ),
                    )
                ],
            )
        return {"role": "assistant", "content": "OK"}


@contextmanager
def serving(port, *, handler=Responder):
    if port:
        yield f"http://127.0.0.1:{port}/v1", None
        return
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.script = Capture()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", server.script
        finally:
            server.shutdown()
            thread.join()


def payload(i, cycles):
    text = WORK[i % len(WORK)]
    return (
        f"From project {i % 67}, sprint {i // 67}. {text} {MARKER}-{i}.",
        " ".join(
            f"Pass {n}. {text} Checked {i + n} records and {n % 5} exceptions."
            for n in range(cycles)
        ),
    )


def storage(db):
    """Attribute live SQLite pages, including indexes, after the last restart.

    A SQLite build without dbstat still reports row counts and total pages.
    Null means the per-table measurement was unavailable, never zero bytes.
    """
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    size = db.execute("PRAGMA page_size").fetchone()[0]
    names = {
        name
        for name, in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'gaiacpp_*'"
        )
    }
    pins = empty = 0
    if "gaiacpp_prompt_sessions" in names:
        pins, empty = db.execute(
            "SELECT count(*),count(CASE WHEN profile='' AND version=0 THEN 1 END) "
            "FROM gaiacpp_prompt_sessions"
        ).fetchone()
    by_table = chat_bytes = None
    if db.execute("SELECT 1 FROM pragma_module_list WHERE name='dbstat'").fetchone():
        tables = dict(
            db.execute(
                "SELECT s.tbl_name,sum(b.pgsize) FROM dbstat b JOIN sqlite_master s "
                "ON b.name=s.name WHERE s.tbl_name GLOB 'gaiacpp_*' OR s.tbl_name='conversations' GROUP BY s.tbl_name"
            )
        )
        chat_bytes = tables.pop("conversations", 0)
        by_table = {name: tables.get(name, 0) for name in names}
    return dict(
        allocated_bytes=pages * size,
        spare_bytes=free * size,
        conversation_bytes=chat_bytes,
        pins=pins,
        empty_pins=empty,
        learning_bytes_by_table=by_table,
    )


def folder_ids(full_keys):
    names = tuple(f"folder-{i}" for i in range(67))
    if not full_keys:
        return names
    return tuple(
        "sha256:" + hashlib.sha256(name.encode()).hexdigest() for name in names
    )


def verify_trial_sources(db):
    """Directly planted failures can affect decisions but cannot be their proof."""
    bad = db.execute(
        "SELECT 1 FROM gaiacpp_prompt_versions v "
        "JOIN conversations c ON c.id IN (v.first_turn,v.second_turn) "
        "WHERE c.session_id GLOB 'old-*' LIMIT 1"
    ).fetchone()
    if bad:
        raise ValueError(
            "A simulated failed trial supplied evidence for a prompt version"
        )


def inflate(home, sessions, cycles, *, busy=False, full_keys=False):
    """Create ordinary old chats plus distractors in 67 projects and the hot scope.

    Sessions are distinct. Use a bounded number of active routines and signals
    like the runtime. Direct inserts exercise lookup and disk cost, not learning.
    """
    path = home / "memory.db"
    created = time.perf_counter()
    text_bytes = words = 0
    folders = folder_ids(full_keys)
    with closing(sqlite3.connect(path)) as db, db:
        scope = db.execute(
            "SELECT scope FROM gaiacpp_user_signals WHERE choice='pytest' LIMIT 1"
        ).fetchone()[0]
        tables = {
            v[0]
            for v in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        has_traces = "gaiacpp_experience" in tables
        if sessions and not has_traces:
            raise RuntimeError(
                "A file workflow must supply the native experience schema"
            )
        if sessions and "gaiacpp_routines" not in tables:
            raise RuntimeError(
                "Automatic routine table was not created by the seed turn"
            )
        if has_traces:
            active = db.execute(
                "SELECT workspace FROM gaiacpp_experience LIMIT 1"
            ).fetchone()[0]
        if (
            full_keys
            and sessions
            and (len(active) != len(folders[0]) or active in folders)
        ):
            raise ValueError(
                "Simulated project keys must match the native length and remain distinct"
            )
        for i in range(sessions):
            session = f"old-{i}"
            user, answer = payload(i, cycles)
            text_bytes += len(user) + len(answer)
            words += len(user.split()) + len(answer.split())
            for role, content in (("user", user), ("assistant", answer)):
                row = db.execute(
                    "INSERT INTO conversations(session_id,role,content,timestamp) "
                    "VALUES(?,?,?,datetime('now',?))",
                    (session, role, content, f"-{sessions-i} minutes"),
                ).lastrowid
            if has_traces:
                db.execute(
                    "INSERT INTO gaiacpp_experience VALUES(?,?,?,?,?,?,?,?)",
                    (
                        row - 1,
                        active if i % 4 == 0 else folders[i % len(folders)],
                        "files",
                        "file_read",
                        2,
                        len(answer),
                        0,
                        0,
                    ),
                )
            if i < 400:
                other = folders[i % len(folders)]
                db.execute(
                    "INSERT INTO gaiacpp_user_signals VALUES(?,?,?,?,?,?)",
                    (row - 1, session, other, "runner", "unittest", 1),
                )
            if i < 510:
                kind = "transform" if i % 2 else "code-fix"
                db.execute(
                    "INSERT INTO gaiacpp_routines(scope,task,state,request,answer,session,example,revision) "
                    "VALUES(?,?,?,?,?,?,1,1)",
                    (
                        scope if i % 3 else folders[i % len(folders)],
                        f"other-{i}",
                        json.dumps(
                            dict(
                                name=f"{MARKER}-{i}",
                                kind=kind,
                                revision=1,
                                checks=i % 9,
                                checks_passed=i % 9,
                                reuses=i,
                                recent=100,
                                retired=i % 11 == 0,
                            )
                        ),
                        row - 1,
                        row,
                        session,
                    ),
                )
        if busy:
            # Worst case for looking up the current chat. All old chats
            # share its workflow and none of them is the current session.
            # Mark them failed so they can never approve a shortcut.
            scope = db.execute(
                "SELECT scope FROM gaiacpp_prompt_trials LIMIT 1"
            ).fetchone()
            if not scope:
                raise RuntimeError("The file-read seed did not create a prompt history")
            db.execute(
                "INSERT INTO gaiacpp_prompt_trials "
                "SELECT id,?,0,1,1,2,5000,500,1000,0,0,0 FROM conversations "
                "WHERE session_id LIKE 'old-%' AND role='user'",
                (scope[0],),
            )
            if db.execute("SELECT changes()").fetchone()[0] != sessions:
                raise RuntimeError(
                    "The active scope must contain every simulated trial"
                )
        indexed = bool(
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_conv_session'"
            ).fetchone()
        )
        db.commit()
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Invalid fixture database")
    return dict(
        seeded_sessions=sessions,
        same_workflow_trials=sessions if busy else 0,
        simulated_project_key_bytes=sorted({len(name.encode()) for name in folders}),
        session_index=indexed,
        seeded_messages=2 * sessions,
        seeded_text_bytes=text_bytes,
        seeded_words=words,
        seeded_skills=min(sessions, 510),
        seeded_traces=sessions if has_traces else 0,
        database_bytes=path.stat().st_size,
        setup_seconds=time.perf_counter() - created,
    )


def sent(messages):
    """Score the hints actually sent, independently from GAIA telemetry."""
    body = json.dumps(messages, ensure_ascii=False)
    if MARKER in body:
        return "leaked"
    if "Use pytest for Python tests." in body:
        if "Use Python's unittest for tests." in body:
            return "conflict"
        return "pytest"
    if "Use Python's unittest for tests." in body:
        return "unittest"
    return "none"


def run(args):
    binary = args.binary.resolve(strict=True)
    busy = getattr(args, "busy", 0)
    full_keys = getattr(args, "full_keys", False)
    if not 0 <= busy <= 100 or (busy and args.port):
        raise ValueError(
            "Busy-profile measurements require a scripted responder and 1 to 100 file checks"
        )
    with (
        tempfile.TemporaryDirectory(prefix="gaia-endurance-") as temp,
        args.output.open("x", encoding="utf8") as stream,
        serving(args.port) as (endpoint, capture),
    ):
        root = Path(temp)
        for workspace in {r[1] for r in CASES}:
            (root / workspace).mkdir()
        (root / "alpha-archive" / "agenda.txt").write_text(
            "Next meeting on Wednesday", encoding="utf8"
        )

        def save(kind, **row):
            print(json.dumps(dict(type=kind, **row)), file=stream, flush=True)

        save(
            "metadata",
            model=MODEL if args.port else "scripted",
            simulated_history=True,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            sizes=args.sizes,
            full_keys=full_keys,
            busy=busy,
            cycles=args.cycles,
            repeats=args.repeats,
        )

        def turn(home, name, workspace, question, expected, **fields):
            then = time.perf_counter()
            with sidecar(
                binary,
                endpoint,
                MODEL,
                home,
                False if name == "setting-off" else None,
                tools=READ,
            ) as agent:
                startup = time.perf_counter() - then
                before = time.perf_counter()
                if capture:
                    capture.messages = None
                event = query(
                    agent,
                    root / workspace,
                    question,
                    max_steps=3,
                    memory=name if name in ("off", "private") else None,
                    collect_metered_failures=True,
                )
                wall = time.perf_counter() - before
            row = {}
            if capture:
                messages = capture.messages
                if not messages:
                    raise RuntimeError(f"Missing prompt for {name}")
                actual = sent(messages)
                if name == "same-workflow":
                    trace = event["performance"]["conversation"]
                    calls = [t["name"] for s in trace for t in s["content"]["tools"]]
                    if (
                        "file_read" not in calls
                        or event.get("learning", {}).get("profile") != "reads"
                    ):
                        raise ValueError(
                            "The benchmark did not use the intended workflow"
                        )
                row["system_bytes"] = sum(
                    len(str(m["content"]).encode())
                    for m in messages
                    if m["role"] == "system"
                )
                row["message_bytes"] = len(
                    json.dumps(messages, ensure_ascii=False).encode()
                )
                if name == "one-time":
                    expected = "none"
            else:
                row = cost(event, wall)
                actual = event.get("answer", "").strip().strip(".*\x60").lower()
                row.pop("wall")
            passed = (
                (
                    expected == actual
                    and not event.get("failed")
                    and not event.get("unexpected_approvals")
                )
                if expected
                else None
            )
            save(
                "probe" if expected else "teach",
                task=name,
                actual=actual[:120],
                expected=expected,
                passed=passed,
                startup=startup,
                wall=wall,
                **fields,
                **row,
            )

        for repeat in range(args.repeats):
            for size in args.sizes[:: -1 if repeat % 2 else 1]:
                home = root / f"home-{size}-{repeat}"
                fields = dict(size=size, repeat=repeat)
                for workspace, question in (
                    ("alpha", "Always use pytest here."),
                    ("alpha-copy", "Always use unittest here."),
                    (
                        "alpha-archive",
                        "Read agenda.txt. Find the next meeting day in this file.",
                    ),
                    ("alpha-archive", "Stop learning here."),
                    ("alpha-archive", "Resume learning."),
                ):
                    turn(home, "seed", workspace, question, None, **fields)
                save(
                    "fixture",
                    **fields,
                    **inflate(
                        home, size, args.cycles, busy=bool(busy), full_keys=full_keys
                    ),
                )
                for job in range(busy):
                    turn(
                        home,
                        "same-workflow",
                        "alpha-archive",
                        "Read agenda.txt. Find the next meeting day in this file.",
                        "none",
                        trial=job,
                        **fields,
                    )
                for case in CASES:
                    turn(home, *case, **fields)
                with closing(sqlite3.connect(home / "memory.db")) as db:
                    # Keep page accounting off the timed path. In particular,
                    # do not pre-warm the lookup by scanning the whole profile.
                    status = db.execute("PRAGMA quick_check").fetchone()[0]
                    if busy:
                        verify_trial_sources(db)
                    allocation = storage(db)
                    if status != "ok":
                        raise RuntimeError(status)
                save(
                    "verified",
                    **fields,
                    integrity=status,
                    storage=allocation,
                    failed_source_check="passed" if busy else None,
                    bytes_after=(home / "memory.db").stat().st_size,
                )
        save("complete")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int)
    parser.add_argument(
        "--busy",
        type=int,
        default=0,
        help="Seed every historical trial in the file-read workflow and time this many new file requests",
    )
    parser.add_argument("--sizes", type=int, nargs="+", default=[0, 1000, 100000])
    parser.add_argument(
        "--full-keys",
        action="store_true",
        help="Use full-length project identifiers for all 67 unrelated folders",
    )
    parser.add_argument("--cycles", type=int, default=16)
    parser.add_argument("--repeats", type=int, default=1)
    run(parser.parse_args())
