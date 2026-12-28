# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Test cross-session evidence accounting without a model or personal memory."""

import copy
import json
import sqlite3
import tempfile
import unittest
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from learning_advanced import rotation
from learning_dashboard import scope_run
from learning_scopes import ARMS, Journal, conversation, input_digests, schedule, verify


def study():
    meta = dict(type="scopes", seed=1903, model="test", binary_sha256="test")
    inputs = input_digests(meta["seed"])
    rows = [meta]
    sessions, origins, scopes, sources = (
        defaultdict(set),
        {},
        defaultdict(dict),
        defaultdict(list),
    )
    for i, (account, folder, group, phase) in enumerate(schedule()):
        key = conversation(folder, group, phase)
        sessions[account].add(key)
        identity = (account, folder, group)
        scope = scopes[account].setdefault(identity, 1 + len(scopes[account]))
        for arm in rotation(ARMS, i):
            version = (
                scope if arm == "full" and phase in ("third", "fourth", "return") else 0
            )
            row = dict(
                type="probe",
                index=i,
                seed=i,
                task=f"scope-{i}",
                input_sha256=inputs[i],
                account=account,
                group=group,
                phase=phase,
                folder=folder,
                arm=arm,
                persisted_sessions=len(sessions[account]),
                learning=dict(version=version, profile=group),
                passed=True,
                errors=[],
                steps=1,
                total_tokens=4,
                fresh_tokens=3,
                cached_tokens=1,
                elapsed=0.25,
                wall=0.3,
                receipt=None,
            )
            if arm == "full":
                row["pin_origin"] = origins.setdefault((account, key), i)
                if phase != "resume":
                    row["scope_index"] = scope
                    row["receipt"] = dict(
                        version=version,
                        ok=1,
                        steps=1,
                        tokens=4,
                        fresh=3,
                        millis=250,
                        helpers=0,
                    )
                if version:
                    row["examples"] = sources[identity].copy()
                if phase in ("first", "second"):
                    sources[identity].append(i)
            rows.append(row)
    return [*rows, dict(type="complete")]


class ScopeStudyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = study()

    def test_reopen_chats_and_allow_identical_local_ids_in_two_accounts(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "study.jsonl"
            path.write_text("\n".join(map(json.dumps, self.rows)), encoding="utf8")
            result = scope_run(path, self.rows[0])
        self.assertEqual(result["sessions"], 48)
        self.assertEqual(result["after"]["n"], 56)
        self.assertEqual(result["verified"], 24)
        self.assertEqual(result["versions"], 8)
        self.assertEqual(result["scopes"], 16)
        self.assertEqual(result["phases"]["resume"]["after"]["revisions"], 0)
        self.assertEqual(result["phases"]["unseen"]["after"]["revisions"], 0)
        self.assertEqual(result["revisits"]["after"]["revisions"], 24)

    def test_reject_missing_or_modified_observations(self):
        def entry(data, **attrs):
            return next(r for r in data if all(r.get(k) == v for k, v in attrs.items()))

        for fault in (
            "profile",
            "pin",
            "baseline",
            "observer",
            "new",
            "account",
            "folder",
            "same",
            "future",
            "failed",
            "renumber",
            "collision",
            "version",
            "counter",
            "meter",
            "seed",
            "edited",
            "order",
            "end",
        ):
            with self.subTest(fault=fault):
                data = copy.deepcopy(self.rows)
                r = entry(
                    data,
                    arm="full",
                    phase="third",
                    account="A",
                    folder="west",
                    group="reads",
                )
                if fault == "profile":
                    r["learning"]["profile"] = "delegation"
                elif fault == "pin":
                    entry(data, arm="full", phase="resume")["pin_origin"] = 999
                elif fault == "baseline":
                    entry(data, arm="full", phase="first")["examples"] = r["examples"]
                elif fault == "observer":
                    entry(data, arm="observe", phase="third")["learning"][
                        "prepared"
                    ] = 1
                elif fault == "new":
                    entry(data, arm="full", phase="unseen")["learning"]["version"] = 1
                elif fault in ("account", "folder"):
                    other = entry(
                        data,
                        arm="full",
                        phase="first",
                        group="reads",
                        account="B" if fault == "account" else "A",
                        folder="east" if fault == "folder" else "west",
                    )
                    r["examples"][0] = other["index"]
                elif fault == "same":
                    r["examples"][0] = r["examples"][1]
                elif fault == "future":
                    r["examples"][0] = r["index"]
                elif fault == "failed":
                    entry(data, arm="full", index=r["examples"][0])["receipt"]["ok"] = 0
                elif fault == "renumber":
                    r["scope_index"] = 888
                elif fault == "collision":
                    entry(
                        data, arm="full", phase="first", account="A", group="delegation"
                    )["scope_index"] = r["scope_index"]
                elif fault == "version":
                    r["learning"]["version"] = r["receipt"]["version"] = 2
                elif fault == "counter":
                    r["persisted_sessions"] += 1
                elif fault == "meter":
                    r["receipt"]["steps"] += 1
                elif fault == "seed":
                    data[0]["seed"] += 1
                elif fault == "edited":
                    for row in data:
                        if row.get("index") == 0:
                            row["input_sha256"] = "a" * 64
                elif fault == "order":
                    data[1], data[2] = data[2], data[1]
                elif fault == "end":
                    data.pop()
                with self.assertRaises(ValueError):
                    if fault == "meter":
                        with tempfile.TemporaryDirectory() as root:
                            path = Path(root) / "study.jsonl"
                            path.write_text(
                                "\n".join(map(json.dumps, data)), encoding="utf8"
                            )
                            scope_run(path, self.rows[0])
                    else:
                        verify(data, self.rows[0])

    def test_audit_joins_real_rows_and_rejects_another_scopes_example(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE conversations(id,session_id,role);
                CREATE TABLE gaiacpp_prompt_sessions(turn_id,profile,version);
                CREATE TABLE gaiacpp_prompt_trials(turn_id,scope,version,ok);
                CREATE TABLE gaiacpp_prompt_versions(id,scope,first_turn,second_turn);
                INSERT INTO conversations VALUES (15,'west-reads-third','user');
                INSERT INTO gaiacpp_prompt_sessions VALUES (15,'reads',1);
                INSERT INTO gaiacpp_prompt_trials VALUES (3,'west',0,1),(9,'west',0,1),(15,'west',1,1);
                INSERT INTO gaiacpp_prompt_versions VALUES (1,'west',3,9);
            """)
            trial = dict(
                index=19,
                arm="full",
                group="reads",
                folder="west",
                phase="third",
                learning=dict(version=1),
                receipt=dict(version=1),
            )

            def audit():
                journal = Journal()
                journal.users = {3: 0, 9: 10}
                journal.audit(db, trial)

            audit()
            self.assertEqual(trial["examples"], [0, 10])
            self.assertEqual(trial["pin_origin"], 19)
            db.execute("UPDATE gaiacpp_prompt_trials SET scope='east' WHERE turn_id=3")
            with self.assertRaisesRegex(ValueError, "demonstrations"):
                audit()
            db.execute("UPDATE gaiacpp_prompt_sessions SET version=0")
            with self.assertRaisesRegex(ValueError, "pin"):
                audit()
