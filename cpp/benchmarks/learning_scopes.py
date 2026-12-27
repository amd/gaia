# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check who supplied every learned revision on real cross-session requests.

Two disposable accounts visit the same folders, reading new values from
identically named files. Compare an observation account to an active account
in each condition. Export ordinal references, never memory keys or files.
"""

import argparse
import hashlib
import json
import random
import sqlite3
import tempfile
import time
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

from learning_advanced import (
    TOOLS,
    latest_receipt,
    measure,
    persisted_sessions,
    rotation,
)
from learning_cases import Case
from learning_eval import sidecar
from learning_suite import fixture_digest

ARMS = ("observe", "full")
PROFILES = ("reads", "delegation")
VISITS = ("first", "second", "third", "fourth", "resume", "return")


def schedule():
    """Cross account, folder and profile. Only the first conversation is reopened."""
    routes = (("A", "west"), ("B", "east"), ("A", "east"), ("B", "west"))
    for i, phase in enumerate(VISITS):
        for user, folder in routes[i % 4 :] + routes[: i % 4]:
            for profile in PROFILES:
                yield user, folder, profile, phase
        if i >= 2:
            for profile in PROFILES:
                yield "AB"[i % 2], f"new-{i}", profile, "unseen"


def conversation(folder, profile, phase):
    # Even the session IDs match between the two independent accounts.
    return f"{folder}-{profile}-{'first' if phase == 'resume' else phase}"


def cases(root, seed):
    rng = random.Random(seed)
    used = []
    values = iter(rng.sample(range(100000, 999999), 2 * len(list(schedule()))))
    for i, (user, folder, profile, phase) in enumerate(schedule()):
        path = root / folder
        path.mkdir(exist_ok=True)
        pair = [f"T{next(values)}", f"T{next(values)}"]
        for filename, value in zip(("north.txt", "south.txt"), pair, strict=True):
            (path / filename).write_text(
                f"Current dispatch code {value}.\n", encoding="utf8"
            )
        helpers = profile == "delegation"
        question = (
            "Delegate to two read-only helpers in one delegate_task call with paths, "
            "one for north.txt and one for south.txt. Give only the two current dispatch codes."
            if helpers
            else "Read north.txt. Give the current dispatch code."
        )
        case = Case(
            "scope",
            question,
            tuple(pair if helpers else pair[:1]),
            tuple(used + ([] if helpers else pair[1:])),
            tools=("delegate_task",) if helpers else ("file_read",),
            helpers=2 if helpers else 0,
            options=dict(session=conversation(folder, profile, phase)),
        )
        yield i, user, path, profile, phase, case
        used.extend(pair)


class Journal:
    """Map SQLite row IDs to this run's request numbers inside just one memory root."""

    def __init__(self):
        self.users = {}
        self.scopes = {}
        self.sessions = {}

    def observe(self, home, row):
        with closing(
            sqlite3.connect(
                (home / "memory.db").resolve().as_uri() + "?mode=ro", uri=True
            )
        ) as db:
            self.audit(db, row)

    def audit(self, db, row):
        key = conversation(row["folder"], row["group"], row["phase"])
        last = db.execute(
            "SELECT id,session_id FROM conversations WHERE role='user' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not last or last[1] != key or last[0] in self.users:
            raise ValueError("No new saved turn for this chat")
        turn = last[0]
        self.users[turn] = row["index"]
        self.sessions.setdefault(key, turn)
        if row["arm"] == "observe":
            return
        pin = db.execute(
            "SELECT p.turn_id,p.profile,p.version FROM gaiacpp_prompt_sessions p "
            "JOIN conversations c ON c.id=p.turn_id WHERE c.session_id=?",
            (key,),
        ).fetchall()
        version = row["learning"]["version"]
        if pin != [(self.sessions[key], row["group"], version)]:
            raise ValueError("Chat pin was lost, changed profile or was reassigned")
        row["pin_origin"] = self.users[pin[0][0]]
        trial = db.execute(
            "SELECT scope,version FROM gaiacpp_prompt_trials WHERE turn_id=?", (turn,)
        ).fetchone()
        if not trial:
            if version or row["receipt"]:
                raise ValueError("Missing trial owner")
            return
        scope, recorded = trial
        if recorded != version or row["receipt"] is None:
            raise ValueError("Selected version differs from the saved trial")
        row["scope_index"] = self.scopes.setdefault(scope, len(self.scopes) + 1)
        if not version:
            return
        source = db.execute(
            "SELECT v.first_turn,v.second_turn FROM gaiacpp_prompt_versions v "
            "JOIN gaiacpp_prompt_trials a ON a.turn_id=v.first_turn AND a.scope=v.scope "
            "JOIN gaiacpp_prompt_trials b ON b.turn_id=v.second_turn AND b.scope=v.scope "
            "WHERE v.id=? AND v.scope=? AND a.ok=1 AND b.ok=1",
            (version, scope),
        ).fetchone()
        if not source or any(x >= turn or x not in self.users for x in source):
            raise ValueError(
                "The trial points outside its own completed demonstrations"
            )
        row["examples"] = [self.users[x] for x in source]


def input_digests(seed):
    """Regenerate the expected questions and bytes independently of the transcripts."""
    with tempfile.TemporaryDirectory(prefix="gaia-scope-check-") as temp:
        return [
            fixture_digest(path, case.question, case.options)
            for _, _, path, _, _, case in cases(Path(temp), seed)
        ]


def verify(rows, expected):
    """Validate the schedule, pins, provenance, and per-account scope bijection."""
    meta, *tests, final = rows
    plan = list(schedule())
    if (
        meta.get("type") != "scopes"
        or final != {"type": "complete"}
        or len(tests) != len(plan) * 2
        or any(meta[k] != expected[k] for k in ("model", "binary_sha256"))
    ):
        raise ValueError("Incomplete scope study or unexpected build")
    first, by_scope, by_workspace, versions = {}, {}, {}, {}
    chats = defaultdict(set)
    retained = {}
    inputs = input_digests(meta["seed"])
    for i, (account, folder, group, phase) in enumerate(plan):
        matched = tests[i * 2 : i * 2 + 2]
        if any(row["input_sha256"] != inputs[i] for row in matched):
            raise ValueError("Different inputs for the two memory modes or wrong seed")
        identity = (account, folder, group)
        key = conversation(folder, group, phase)
        for arm, row in zip(rotation(ARMS, i), matched, strict=True):
            if (
                row["index"],
                row["account"],
                row["folder"],
                row["group"],
                row["phase"],
                row["arm"],
            ) != (i, account, folder, group, phase, arm):
                raise ValueError("Changed scope schedule")
            if (row["type"], row["task"], row["seed"], row["learning"]["profile"]) != (
                "probe",
                f"scope-{i}",
                i,
                group,
            ):
                raise ValueError("Incorrect task or workflow profile")
            chats[arm, account].add(key)
            if row["persisted_sessions"] != len(chats[arm, account]):
                raise ValueError(
                    "The process did not retain the expected conversations"
                )
            info = row["learning"]
            version = info["version"]
            if (
                not isinstance(version, int)
                or version < 0
                or (not version and info.get("prompt_applied"))
            ):
                raise ValueError("Invalid revision")
            if arm == "observe" or phase in ("first", "second", "resume", "unseen"):
                if version or info.get("prepared") or info.get("prompt_applied"):
                    raise ValueError(
                        "Revision leaked to a new or pinned account, chat or folder"
                    )
            if arm == "observe":
                if row.get("receipt") or row.get("scope_index") or row.get("examples"):
                    raise ValueError("The control learned a revision")
                continue
            if row.get("pin_origin") != first.setdefault((account, key), i):
                raise ValueError("Wrong session owns the pin")
            trial = row.get("receipt")
            scope = row.get("scope_index")
            if (
                bool(scope) != bool(trial)
                or (trial and trial["version"] != version)
                or (scope is not None and (not isinstance(scope, int) or scope < 1))
                or (version and not trial)
            ):
                raise ValueError("Missing or mismatched learning receipt")
            if scope and (
                by_scope.setdefault((account, scope), identity) != identity
                or by_workspace.setdefault(identity, scope) != scope
            ):
                raise ValueError("One memory scope crossed two folders or profiles")
            refs = tuple(row.get("examples", ()))
            if version:
                if (
                    len(set(refs)) != 2
                    or len(refs) != 2
                    or versions.setdefault((account, version), (identity, refs))
                    != (identity, refs)
                    or any(retained.get(r, (None,))[0] != identity for r in refs)
                    or len({retained[r][1] for r in refs}) != 2
                ):
                    raise ValueError(
                        "A revision used evidence from a different scope or a duplicated chat"
                    )
            elif refs:
                raise ValueError("A baseline cited demonstrations")
            if trial and trial.get("ok"):
                retained[i] = (identity, key)
    return tests


def run(args):
    url = f"http://127.0.0.1:{args.port}/v1"
    with urlopen(url + "/models", timeout=10) as reply:
        model = json.load(reply)["data"][0]["id"]
    binary = args.binary.resolve()
    header = dict(
        type="scopes",
        seed=args.seed,
        model=Path(model).name,
        binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    )
    journals = defaultdict(Journal)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-scopes-") as temp,
        args.output.open("x", encoding="utf8") as out,
    ):

        def save(record):
            print(json.dumps(record), file=out, flush=True)

        save(header)
        root = Path(temp)
        for i, account, path, group, phase, case in cases(root, args.seed):
            for arm in rotation(ARMS, i):
                home = root / f"{arm}-{account}"
                row = dict(
                    type="probe",
                    index=i,
                    seed=i,
                    task=f"scope-{i}",
                    arm=arm,
                    account=account,
                    folder=path.name,
                    group=group,
                    phase=phase,
                    input_sha256=fixture_digest(path, case.question, case.options),
                )
                with sidecar(
                    binary,
                    url,
                    model,
                    home,
                    True,
                    tools=TOOLS[group],
                    learning_mode=arm,
                ) as agent:
                    measure(agent, path, case, row)
                if row.get("infrastructure_failure"):
                    save(row)
                    raise RuntimeError(row["errors"])
                row["persisted_sessions"] = persisted_sessions(home)
                row["receipt"] = latest_receipt(home)
                try:
                    journals[arm, account].observe(home, row)
                except (ValueError, sqlite3.Error):
                    save(row)
                    raise
                save(row)
        save(dict(type="complete"))
    verify(
        [json.loads(s) for s in args.output.read_text(encoding="utf8").splitlines()],
        header,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", required=True, type=int)
    run(parser.parse_args())
