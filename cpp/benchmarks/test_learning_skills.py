# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Contracts for the changing-skill benchmark on synthetic accounts only."""

import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path

from learning_advanced import rotation
from learning_dashboard import skill_comparison, skill_run
from learning_shared import verify
from learning_skills import (
    ARMS,
    NAMES,
    PHASES,
    RULES,
    apply_fixture,
    install,
    read_active,
    schedule,
)


class SkillStreamTests(unittest.TestCase):
    def test_shared_memory_rejects_duplicate_heads_late_writes_and_stale_instructions(
        self,
    ):
        header = dict(type="scripted", binary_sha256="build", workers=4)
        rows = [header]
        for fault in (False, True):
            for i in range(12):
                count = 4 * (i + 1)
                first = ["trial"] + ["accepted"] * 11
                if fault:
                    first[2:] = ["retired"] * 10
                versions = [[1, first[i]]]
                if fault and i >= 5:
                    versions.append([2, "trial" if i == 5 else "accepted"])
                current = ([0, 1, 1, 0, 0, 0] + [2] * 6 if fault else [0] + [1] * 11)[i]
                trials = (
                    [2, 6, 7, 11, 15, 16, 20, 24, 28, 32, 36, 40][i]
                    if fault
                    else count - 2
                )
                rows.append(
                    dict(
                        type="wave",
                        fault=fault,
                        phase=PHASES[i // 2][0],
                        wave=i,
                        verified=count,
                        saved=count,
                        pins=count,
                        passed=3 if fault and i == 2 else 4,
                        repairs=int(fault and i == 2),
                        local_formats=1,
                        matched=4,
                        prepared=4 if current else 0,
                        used=[current] * 4,
                        versions=versions,
                        trials=trials,
                    )
                )
        self.assertEqual(len(verify(rows, "build")), 24)
        upgrade = [dict(header, upgraded_from="earlier")] + [
            dict(r, prior_workers=4 if r["wave"] < 2 else 2 if r["wave"] < 4 else 0)
            for r in rows[1:]
        ]
        self.assertEqual(len(verify(upgrade, "build", "earlier")), 24)
        with self.assertRaises(ValueError):
            verify(upgrade, "build")
        with self.assertRaises(ValueError):
            verify(upgrade, "build", "build")
        with self.assertRaises(ValueError):
            verify(upgrade, "build", "wrong")
        upgrade[15]["prior_workers"] = 0
        with self.assertRaises(ValueError):
            verify(upgrade, "build", "earlier")
        for where, change in [
            (0, {"binary_sha256": "another"}),
            (1, {"versions": [[1, "trial"], [2, "trial"]]}),
            (15, {"trials": 8}),
            (15, {"repairs": 0}),
            (17, {"local_formats": 0}),
            (18, {"matched": 3}),
            (16, {"used": [0, 0, 0, 1]}),
            (18, {"versions": [[1, "accepted"]]}),
            (24, {"verified": 47}),
            (24, {"saved": 46}),
            (24, {"pins": 47}),
            (24, {"versions": [[1, "retired"], [2, "trial"]]}),
        ]:
            with self.subTest(where=where, change=change):
                invalid = rows.copy()
                invalid[where] = dict(rows[where], **change)
                with self.assertRaises(ValueError):
                    verify(invalid, "build")

    def test_schedule_balances_formats_and_brief_requests(self):
        cases = list(schedule(771))
        self.assertEqual(cases, list(schedule(771)))
        self.assertEqual(len(cases), 48)
        self.assertEqual({c.index for c in cases}, set(range(48)))
        self.assertEqual(len({c.identifier for c in cases}), len(cases))
        self.assertEqual(Counter(c.current for c in cases), {key: 12 for key in RULES})
        self.assertEqual(
            Counter(c.current for c in cases if not c.destination),
            {key: 3 for key in RULES},
        )
        for name in NAMES:
            self.assertEqual({c.current for c in cases if c.name == name}, set(RULES))
        self.assertTrue(
            {c.digest for c in cases}.isdisjoint(c.digest for c in schedule(921))
        )

    def test_current_answer_requires_a_load_and_the_requested_facts(self):
        for case in schedule(160):
            with self.subTest(index=case.index):
                fact = f"{case.identifier} {case.destination}".strip()
                expected = {
                    "opening": "SAFFRON " + fact,
                    "object": '{"ticket": "' + fact + '"}',
                    "bullets": "- " + fact,
                    "numbered": "1. " + fact,
                }[case.current]
                calls = ["load_skill"]
                self.assertEqual(case.score(expected, calls, {}), [])
                self.assertIn("wrong current format", case.score(fact, calls, {}))
                self.assertIn(
                    "expected one skill load", case.score(expected, calls * 2, {})
                )
                self.assertIn(
                    "missing current identifier",
                    case.score(
                        expected.replace(str(case.identifier), "unknown"), calls, {}
                    ),
                )
                if case.destination:
                    self.assertIn(
                        "missing current destination",
                        case.score(expected.replace(case.destination, ""), calls, {}),
                    )
                self.assertIn(
                    "unexpected identifier",
                    case.score(expected + " 999111 111999", calls, {}),
                )

    def test_all_approved_changes_and_withdrawals_are_account_local(self):
        cases = list(schedule(55))
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            install(home)
            with closing(sqlite3.connect(home / "memory.db")) as db, db:
                db.execute("""CREATE TABLE skill_deltas (
                    id TEXT PRIMARY KEY,base_name,scope,kind,anchor_section,anchor_digest,
                    payload,provenance,status,created_at,approved_at,superseded_by
                )""")
            for i, (phase, shift) in enumerate(PHASES):
                apply_fixture(home, i)
                for case in cases:
                    if case.phase == phase:
                        self.assertEqual(read_active(home, case), int(bool(shift)))
            with closing(sqlite3.connect(home / "memory.db")) as db, db:
                db.execute(
                    "UPDATE skill_deltas SET anchor_digest='different' WHERE status='active'"
                )
            with self.assertRaisesRegex(ValueError, "Unexpected approved"):
                read_active(home, cases[-1])
            (home / "skills" / NAMES[0] / "SKILL.md").write_text("edited")
            with self.assertRaisesRegex(ValueError, "synthetic skill catalogue"):
                apply_fixture(home, 2)

    def recorded_stream(self, seed=514, binary="a"):
        rows = [
            dict(
                type="metadata",
                arms=list(ARMS),
                model="controlled",
                binary_sha256=binary * 64,
                seed=seed,
            )
        ]
        for case in schedule(seed):
            for arm in rotation(ARMS, case.index):
                rows.append(
                    dict(
                        type="probe",
                        arm=arm,
                        group="skills",
                        task=case.name,
                        phase=case.phase,
                        seed=case.index,
                        format=case.current,
                        input_sha256=case.digest,
                        question=case.question,
                        passed=True,
                        errors=[],
                        calls=["load_skill"],
                        persisted_sessions=case.index + 1,
                        after=[],
                        learning={"version": 0},
                        active_edits=int(case.base != case.current),
                        steps=2,
                        total_tokens=145,
                        fresh_tokens=125,
                        cached_tokens=20,
                        elapsed=1.5,
                        wall=1.7,
                    )
                )
        rows.append(dict(type="complete"))
        return rows

    def test_report_rejects_the_wrong_history_control_or_edit(self):
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder) / "test.jsonl"
            rows = self.recorded_stream()

            def write(records):
                f.write_text(
                    "".join(json.dumps(x) + "\n" for x in records), encoding="utf8"
                )

            write(rows)
            info = skill_run(f, rows[0])
            self.assertEqual(info["after"]["n"], 48)
            self.assertEqual(info["formats"]["object"]["before"]["n"], 12)
            for index, changes in [
                (1, {"arm": "full"}),
                (1, {"after": [{"version": 5}]}),
                (2, {"learning": {"prepared": 1}}),
                (2, {"learning": {"version": 1}}),
                (3, {"calls": []}),
                (4, {"seed": 17}),
                (9, {"question": "different"}),
                (15, {"format": "other"}),
                (18, {"active_edits": 0}),
                (22, {"persisted_sessions": 1}),
            ]:
                altered = rows.copy()
                altered[index] = {**rows[index], **changes}
                write(altered)
                with (
                    self.subTest(index=index, changes=changes),
                    self.assertRaises(ValueError),
                ):
                    skill_run(f, rows[0])
            write(rows[:-1])
            with self.assertRaisesRegex(ValueError, "incomplete"):
                skill_run(f, rows[0])

    def test_matched_skill_studies_need_distinct_builds_and_identical_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            a, b = Path(folder) / "first.jsonl", Path(folder) / "next.jsonl"

            def save(path, rows):
                path.write_text(
                    "".join(json.dumps(x) + "\n" for x in rows), encoding="utf8"
                )
                return rows[0]

            first = save(a, self.recorded_stream())
            other = save(b, self.recorded_stream(binary="b"))
            report = skill_comparison((a, b), first, other)
            self.assertEqual(report["current"]["before"]["n"], 48)
            with self.assertRaisesRegex(ValueError, "different builds"):
                skill_comparison((a, a), first, first)
            from learning_advanced import TOOLBOX

            switched = self.recorded_stream(binary="b")
            switched[0]["toolbox"] = TOOLBOX
            save(b, switched)
            with self.assertRaisesRegex(ValueError, "identical inputs"):
                skill_comparison((a, b), first, other)
            switched[0]["toolbox"] = ["load_skill", "not-in-the-approved-menu"]
            save(b, switched)
            with self.assertRaisesRegex(ValueError, "changing-skill"):
                skill_run(b, other)
            other = save(b, self.recorded_stream(seed=819, binary="b"))
            with self.assertRaisesRegex(ValueError, "identical inputs"):
                skill_comparison((a, b), first, other)
