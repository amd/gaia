# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Evidence validation for the offline learning report."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from learning_advanced import TOOLBOX, TOOLBOX_ARMS, plan, rotation
from learning_cases import CATALOGUE, FOLLOWUPS, group, make_case
from learning_continuity import ARMS as CONTINUITY_ARMS
from learning_continuity import RELEARN, SCHEDULE, cases
from learning_dashboard import (
    FAMILIES,
    REPLAY_FAMILIES,
    VARIANTS,
    bounds,
    catalogue_summary,
    checked,
    complete,
    continuity_run,
    continuous,
    draft_results,
    handoff_check,
    illustrative_requests,
    marginal_effects,
    one_view,
    previous_study,
    prior_names,
    question_digest,
    read,
    recipe_replay,
    recovery_reference,
    refresh,
    reviewed_comparison,
    safe_json,
    sensitivity,
    session_ledger,
    teams_check,
    toolbox_run,
    totals,
    transfer_check,
    verify_catalogue,
)
from learning_lifecycle import DRAFTS, TRANSFER, WORDING, draft_subject


class ReportEvidence(unittest.TestCase):
    def sample(self, arm, seed=21, passed=True, task="meeting"):
        return dict(
            arm=arm,
            task=task,
            group="reads",
            seed=seed,
            question="Test",
            type="probe",
            exposures=0,
            steps=2,
            total_tokens=400,
            cached_tokens=180,
            fresh_tokens=220,
            elapsed=1.2,
            wall=1.3,
            passed=passed,
            errors=[] if passed else ["missing"],
        )

    def test_public_mapping_binds_each_id_and_suite_without_using_answers(self):
        published = verify_catalogue()
        self.assertEqual([30, 10, 17, 8], [len(x) for x in published.values()])
        published["smoke"] = ["excluded"]
        published["developer"].reverse()
        verify_catalogue(published)
        published["everyday"][0] = published["developer"][0]
        with self.assertRaisesRegex(ValueError, "each published"):
            verify_catalogue(published)

    def test_public_breakdown_excludes_native_cases_and_keeps_lost_answers(self):
        rows = [
            self.sample(arm, passed=arm == "cold", task=name)
            for name in list(CATALOGUE) + ["handoff"]
            for arm in ("cold", "full")
        ]
        groups = catalogue_summary(rows)
        self.assertEqual(65, sum(g["lost"] for g in groups.values()))
        self.assertEqual(17, sum(g["variants"] for g in groups.values()))
        self.assertEqual(48, sum(g["components"] for g in groups.values()))
        with self.assertRaisesRegex(ValueError, "Missing local tasks"):
            catalogue_summary(rows[2:])

    def test_reviews_count_outcomes_and_charge_the_extra_step(self):
        rows = [self.sample("full", i, passed=i != 1) for i in range(3)]
        for row in rows[:2]:
            row.update(learning={"format_repair": True}, steps=3)
        stats = totals(rows)
        self.assertEqual(2, stats["format_reviews"])
        self.assertEqual(1, stats["passed_after_review"])
        self.assertEqual(8, stats["steps"])
        self.assertEqual(2, stats["passed"])

    def test_assignment_example_is_separate_from_attempt_and_correct_result(self):
        rows = [self.sample("full", i, passed=i == 2) for i in range(4)]
        for i in range(3):
            rows[i]["learning"] = dict(
                assignment_reminder=True,
                helper_feedback=True,
                in_turn_feedback=True,
                helpers={"runs": 2 if i else 0},
            )
        t = totals(rows)
        self.assertEqual(3, t["assignment_telemetry"])
        self.assertEqual(3, t["assignment_reminders"])
        self.assertEqual(2, t["resumed_handoffs"])
        self.assertEqual(1, t["passed_after_handoff"])
        for item in [
            {"helper_feedback": False},
            {"in_turn_feedback": False},
            {"version": 1},
        ]:
            with (
                self.subTest(item=item),
                self.assertRaisesRegex(ValueError, "Assignment example"),
            ):
                totals([dict(rows[0], learning={**rows[0]["learning"], **item})])

    def test_local_skill_formatting_is_not_a_model_retry(self):
        rows = [self.sample("full"), self.sample("full")]
        rows[0]["learning"] = dict(skill_format_check=True, local_format=True)
        rows[1]["learning"] = dict(skill_format_check=True, format_repair=True)
        stats = totals(rows)
        self.assertEqual(2, stats["skill_checks"])
        self.assertEqual(1, stats["local_formats"])
        self.assertEqual(1, stats["format_reviews"])

    def test_explicit_handoff_check_does_not_count_as_a_learned_cue(self):
        row = self.sample("cold")
        row["learning"] = dict(
            assignment_reminder=True,
            explicit_call_reminder=True,
            in_turn_feedback=True,
            assignment_review=True,
            helpers=dict(runs=2),
        )
        stats = totals([row])
        self.assertEqual(1, stats["explicit_reminders"])
        self.assertEqual(0, stats["earlier_direct_reads"])
        for field in ("prior_parent_first", "helper_feedback"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                totals([dict(row, learning=dict(row["learning"], **{field: True}))])

    def test_pre_read_cue_requires_an_example_to_credit_a_review(self):
        request = self.sample("full")
        request["learning"] = dict(
            assignment_reminder=True,
            prior_parent_first=True,
            in_turn_feedback=True,
            assignment_review=True,
            helpers=dict(runs=2),
        )
        stats = totals([request])
        self.assertEqual(1, stats["earlier_direct_reads"])
        self.assertEqual(1, stats["assignment_reviews"])
        self.assertEqual(1, stats["recovered_assignments"])
        self.assertEqual(
            0, totals([dict(request, passed=False)])["recovered_assignments"]
        )
        request["learning"]["assignment_reminder"] = False
        with self.assertRaisesRegex(ValueError, "Assignment review"):
            totals([request])

    def test_held_out_handoffs_require_complete_matching_inputs_and_builds(self):
        from learning_cases import HANDOFF_TRANSFER

        first = dict(
            self.manifest()[0],
            tasks=HANDOFF_TRANSFER,
            repeats=4,
            model="same",
            binary_sha256="control",
            exposures=2,
        )
        second = dict(first, binary_sha256="candidate")
        rows = [first]
        for profile, name, seed in plan(HANDOFF_TRANSFER, 21, 4, 2, False):
            for j, arm in enumerate(["teach"] if name == profile else ["cold", "full"]):
                row = self.sample(arm, seed, task=name)
                row.update(
                    type="teach" if arm == "teach" else "probe",
                    group=profile,
                    input_sha256="e" * 64,
                    order=j,
                    exposures=seed if arm == "teach" else 0 if arm == "cold" else 2,
                )
                rows.append(row)
        rows.append(dict(type="complete"))
        reference = self.store(rows)
        rows[0] = second
        report = teams_check([reference, self.store(rows)], first, second)
        self.assertEqual(report["current"]["before"]["n"], 48)
        for where, change in [
            (0, dict(binary_sha256="control")),
            (0, dict(model="different")),
            (2, dict(input_sha256="a" * 64)),
            (4, dict(order=0)),
            (7, dict(question="changed")),
        ]:
            mutated = rows.copy()
            mutated[where] = dict(mutated[where], **change)
            with self.subTest(where=where), self.assertRaises(ValueError):
                teams_check([reference, self.store(mutated)], first, second)

    def test_handoff_replay_requires_matching_demonstrations_and_probe_order(self):
        from learning_cases import TASKS, group

        tasks = [name for name in TASKS if group(name) == "delegation"]
        meta = dict(
            self.manifest()[0],
            tasks=tasks,
            repeats=2,
            model="same",
            binary_sha256="one",
            exposures=2,
        )
        rows = [meta]
        for profile, name, seed in plan(tasks, 21, 2, 2, False):
            for j, arm in enumerate(["teach"] if name == profile else ["cold", "full"]):
                row = self.sample(arm, seed, task=name)
                row.update(
                    type="teach" if arm == "teach" else "probe",
                    group=profile,
                    input_sha256="e" * 64,
                    order=j,
                    exposures=seed if arm == "teach" else 0 if arm == "cold" else 2,
                )
                rows.append(row)
        rows.append(dict(type="complete"))
        previous = self.store(rows)
        primary = dict(meta, binary_sha256="two", seed=500)
        rows[0] = dict(meta, binary_sha256="two")
        result = handoff_check(previous, self.store(rows), primary)
        self.assertEqual(2, result["current"]["practice"]["n"])
        self.assertEqual(2 * len(tasks), result["earlier"]["after"]["n"])
        for index, change in [
            (0, dict(binary_sha256="one")),
            (1, dict(question="Other lesson")),
            (2, dict(input_sha256="a" * 64)),
            (3, dict(order=1)),
        ]:
            invalid = rows.copy()
            invalid[index] = dict(rows[index], **change)
            with self.subTest(index=index), self.assertRaises(ValueError):
                handoff_check(previous, self.store(invalid), primary)

    def test_distinguishes_parent_rereads_from_later_advice_and_old_traces(self):
        rows = [self.sample("full", i, passed=i != 1) for i in range(3)]
        rows[1].update(learning=dict(whole_quotes=True, parent_reread=True))
        rows[2].update(
            learning=dict(
                whole_quotes=True, prior_reread_hint=True, handoff_ceiling=2048
            )
        )
        t = totals(rows)
        self.assertEqual(2, t["handoff_telemetry"])
        self.assertEqual(2, t["whole_quotes"])
        self.assertEqual(1, t["compact_handoffs"])
        self.assertEqual(1, t["prior_reread_hints"])
        self.assertEqual(1, t["parent_rereads"])
        for field in ("parent_reread", "prior_reread_hint"):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "without complete quotes"),
            ):
                totals([dict(rows[0], learning={field: True})])

    def store(self, rows):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        file = Path(root.name) / "run.jsonl"
        file.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf8")
        return file

    def test_drafts_distinguish_retries_missed_reviews_and_off_topic_text(self):
        rows = [
            dict(
                type="draft",
                task=name,
                unchanged=True,
                failed=False,
                elapsed=1,
                steps=3,
                total_tokens=500,
                wording="",
                displayed=0,
                on_topic=False,
                calls=["inspect_learning_prompt"],
            )
            for name in DRAFTS
        ]
        for i in range(3):
            sentence = "Return only the requested fields."
            rows[i].update(
                wording=sentence,
                displayed=1,
                on_topic=draft_subject(rows[i]["task"], sentence),
            )
            rows[i]["calls"].append("edit_learning_prompt")
        rows[2]["calls"].append("edit_learning_prompt")
        samples = [
            dict(type="metadata", parent=4),
            *rows,
            dict(type="complete", checks=len(rows)),
        ]
        _, records = draft_results(self.store(samples), 4)
        self.assertEqual(sum(r["first_attempt"] for r in records), 2)
        self.assertEqual(sum(r["on_topic"] for r in records), 1)
        self.assertTrue(draft_subject("sources", "Pair each fact with its source."))
        self.assertFalse(draft_subject("sources", "Group all resources."))
        for key, value in [
            ("unchanged", False),
            ("displayed", 2),
            ("task", "sources"),
            ("on_topic", False),
            ("calls", ["shell"]),
            ("elapsed", 0),
        ]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                draft_results(
                    self.store(
                        [samples[0], dict(rows[0], **{key: value}), *samples[2:]]
                    ),
                    4,
                )
        with self.assertRaises(ValueError):
            draft_results(self.store(samples), 5)

    def test_session_timelines_exclude_future_retired_and_control_revisions(self):
        rows = []
        for i in range(3):
            trial = dict(version=1, state="retired" if i else "trial", reason="example")
            for arm in ["online", "cold"]:
                active = arm == "online"
                rows.append(
                    dict(
                        self.sample(arm, seed=i),
                        prior_sessions=i if active else 0,
                        persisted_sessions=i + 1 if active else 1,
                        after=[trial] if active else [],
                        learning=dict(
                            version=int(i == 1 and active),
                            helpers=dict(runs=2, steps=3, repairs=1),
                        ),
                    )
                )
        rows[2]["receipt"] = dict(
            version=1, steps=2, tokens=400, fresh=220, millis=1200, helpers=2, ok=1
        )
        rows[2]["learning"].update(
            whole_quotes=True, prior_reread_hint=True, handoff_ceiling=2048
        )
        trace = session_ledger(rows)
        self.assertEqual(2048, trace[1]["handoff_ceiling"])
        self.assertTrue(trace[1]["prior_reread_hint"])
        self.assertFalse(trace[0]["whole_quotes"])
        with self.assertRaisesRegex(ValueError, "work disagree"):
            altered = dict(rows[2], receipt=dict(rows[2]["receipt"], steps=1))
            session_ledger(rows[:2] + [altered] + rows[3:])
        self.assertEqual([0, 1, 0], [r["version"] for r in trace])
        self.assertEqual([1, 1, 0], [len(r["changes"]) for r in trace])
        self.assertEqual(3, trace[1]["helper_steps"])
        for i in [0, 1, 4]:
            with self.subTest(i=i), self.assertRaises(ValueError):
                copy = list(rows)
                copy[i] = dict(rows[i], learning=dict(version=1))
                session_ledger(copy)

    def test_changed_workspace_requires_fresh_assignments_and_rejects_old_values(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            previous = None
            for i, profile, phase, chat, case in cases(folder, 83):
                self.assertEqual(SCHEDULE[i], (profile, phase, chat))
                self.assertEqual(phase != "missing", (folder / "east.txt").is_file())
                self.assertEqual(
                    phase == "renamed", (folder / "west-current.txt").is_file()
                )
                a, b = case.facts
                text = f"West {a}, East {b}"
                learning = dict(
                    helpers=dict(ok=2, runs=2, assigned_readers=2, assigned_files=2)
                )
                self.assertEqual([], case.score(text, list(case.tools), learning))
                self.assertTrue(
                    case.score(f"West {b}, East {a}", list(case.tools), learning)
                )
                if previous:
                    self.assertIn(
                        "forbidden " + str(previous),
                        case.score(
                            text + f". Prior {previous}", list(case.tools), learning
                        ),
                    )
                previous = a

    def test_reopened_chats_and_control_are_isolated_in_continuity_run(self):
        rows = [dict(type="metadata", arms=CONTINUITY_ARMS, seed=21)]
        seen = set()
        for i, (profile, phase, chat) in enumerate(SCHEDULE):
            seen.add(chat)
            for arm in CONTINUITY_ARMS:
                rows.append(
                    dict(
                        self.sample(arm),
                        phase=phase,
                        task=f"{phase}-{i+1}",
                        chat=chat,
                        group=profile,
                        learning=dict(version=0),
                        after=[],
                        input_sha256="d" * 64,
                        persisted_sessions=len(seen),
                    )
                )
        rows.append(dict(type="complete"))
        _, summary = continuity_run(self.store(rows))
        self.assertEqual(len(SCHEDULE), summary["before"]["passed"])
        for index, change in (
            (1, dict(learning=dict(version=3))),
            (2, dict(learning=dict(version=1))),
            (4, dict(input_sha256="e" * 64)),
            (10, dict(persisted_sessions=5)),
        ):
            with self.subTest(index=index), self.assertRaises(ValueError):
                copy = rows.copy()
                copy[index] = dict(rows[index], **change)
                continuity_run(self.store(copy))
        # Even a legitimate revision published before resumption cannot replace
        # the pinned base of an earlier chat.
        rows[8]["after"] = [dict(version=1, state="trial")]
        rows[10]["learning"]["version"] = 1
        with self.assertRaisesRegex(ValueError, "changed pin"):
            continuity_run(self.store(rows))

    def test_relearning_uses_unseen_paths_and_an_independent_input_set(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            observed = set()
            for i, profile, phase, chat, case in cases(folder, 774, extended=True):
                self.assertEqual(RELEARN[i], (profile, phase, chat))
                if phase == "relearn":
                    names = {file.name for file in folder.iterdir()}
                    self.assertEqual(2, len(names))
                    self.assertTrue(names.isdisjoint(observed))
                    self.assertTrue(all(name in case.question for name in names))
                    observed.update(names)
                if phase == "reopen":
                    self.assertEqual(
                        {"west.txt", "east.txt"},
                        {file.name for file in folder.iterdir()},
                    )
                    self.assertIn(chat, {1, 2, 5, 6})
                stale = case.banned
                self.assertEqual(i * 2, len(stale))
                self.assertTrue(set(case.facts).isdisjoint(stale))
            self.assertEqual(len(observed), 44)

    def test_retired_pin_cannot_reactivate_or_adopt_a_replacement_on_reopen(self):
        rows = [dict(type="metadata", arms=CONTINUITY_ARMS, seed=21, extended=True)]
        seen = set()
        history = {}
        for i, (profile, phase, chat) in enumerate(RELEARN, 1):
            seen.add(chat)
            if i == 3:
                history[1] = dict(version=1, rule="read_together", state="trial")
            current = 1 if i in (7, 9, 12) else 2 if i in (39,) else 0
            if i == 12:
                history[1] = dict(history[1], state="retired")
            if i == 33:
                history[2] = dict(version=2, rule="read_together", state="trial")
            for arm in CONTINUITY_ARMS:
                rows.append(
                    dict(
                        self.sample(arm),
                        phase=phase,
                        task=f"{phase}-{i}",
                        chat=chat,
                        group=profile,
                        learning=dict(version=current if arm == "full" else 0),
                        after=list(history.values()) if arm == "full" else [],
                        input_sha256="e" * 64,
                        persisted_sessions=len(seen),
                    )
                )
        rows.append(dict(type="complete"))
        _, summary = continuity_run(self.store(rows), extended=True)
        self.assertEqual(44, len(summary["rows"]))
        self.assertEqual(1, summary["rows"][-4]["pin"])
        self.assertEqual(0, summary["rows"][-4]["version"])
        self.assertEqual(22, summary["phases"]["relearn"]["before"]["n"])
        with self.assertRaisesRegex(ValueError, "Incomplete continuity"):
            continuity_run(self.store(rows))
        for index, change in (
            (82, dict(learning=dict(version=1))),
            (82, dict(learning=dict(version=2))),
            (78, dict(after=[dict(history[1], state="accepted"), history[2]])),
            (78, dict(after=[history[2]])),
            (78, dict(after=[history[1], dict(history[2], rule="divide_evidence")])),
            (78, dict(after=[history[1], history[2], history[2]])),
            (80, dict(learning=dict(version=2))),
        ):
            with (
                self.subTest(index=index, change=change),
                self.assertRaises(ValueError),
            ):
                copy = rows.copy()
                copy[index] = dict(rows[index], **change)
                continuity_run(self.store(copy), extended=True)

    def test_recovery_binaries_must_replay_the_same_sessions_and_content(self):
        def record(extended, sha, marker="f", seed=321):
            rows = [
                dict(
                    type="metadata",
                    arms=CONTINUITY_ARMS,
                    extended=extended,
                    model="same",
                    binary_sha256=sha,
                    seed=seed,
                )
            ]
            seen = set()
            for i, (profile, phase, chat) in enumerate(
                RELEARN if extended else SCHEDULE, 1
            ):
                seen.add(chat)
                for arm in CONTINUITY_ARMS:
                    rows.append(
                        dict(
                            self.sample(arm, seed),
                            phase=phase,
                            task=f"{phase}-{i}",
                            chat=chat,
                            group=profile,
                            learning=dict(version=0),
                            after=[],
                            input_sha256=marker * 64,
                            persisted_sessions=len(seen),
                        )
                    )
            rows.append(dict(type="complete"))
            return self.store(rows)

        older = [record(False, "old"), record(True, "old", seed=322)]
        newer = [record(False, "new"), record(True, "new", seed=322)]
        prior = recovery_reference(older, newer)
        self.assertEqual(38, len({r["chat"] for r in prior["relearn"]["rows"]}))
        self.assertEqual(18, prior["continuity"]["after"]["passed"])
        for other in [
            record(False, "new"),
            record(False, "alt"),
            record(False, "old", "a"),
            record(False, "old", seed=333),
        ]:
            with self.subTest(other=other), self.assertRaises(ValueError):
                recovery_reference([other, older[1]], newer)

    def test_rank_regrade_is_symmetric_preserves_attempts_and_never_waives_denials(
        self,
    ):
        with tempfile.TemporaryDirectory() as root:
            task = make_case("flights", Path(root), 21)
        x, y = task.facts
        rows = [
            dict(
                self.sample(arm, task="flights"),
                question=task.question,
                calls=["file_read"],
                answer=f"{y} 100% {x} 50%. Again {y} 100% {x} 50%.",
            )
            for arm in ("cold", "full")
        ]
        rows.append(
            dict(
                rows[0],
                errors=["permission denied", "missing relationship old"],
                passed=False,
                answer=f"{x} 50% {y} 100%.",
            )
        )
        result = read(self.store(rows))
        for row in result[:2]:
            self.assertFalse(row["passed"])
            self.assertTrue(row["original_passed"])
            self.assertEqual(["airline order or rate"], row["errors"])
        self.assertEqual(["permission denied"], result[2]["errors"])
        self.assertFalse(result[2]["passed"])

    def test_transfer_check_requires_identical_new_inputs_in_both_builds(self):
        rows = self.manifest()
        rows[0].update(tasks=FOLLOWUPS, repeats=2, model="model", binary_sha256="old")
        first = rows[0]
        primary = dict(first, seed=70)
        rows = (
            [first]
            + [
                dict(
                    self.sample(arm, seed, task=task),
                    group=group(task),
                    input_sha256="d" * 64,
                )
                for seed in (21, 22)
                for task in FOLLOWUPS
                for arm in ("cold", "full")
            ]
            + [rows[-1]]
        )
        old = self.store(rows)
        with self.assertRaisesRegex(ValueError, "two builds"):
            transfer_check([old, old], primary)
        rows[0] = dict(first, binary_sha256="new")
        new = self.store(rows)
        result = transfer_check([old, new], primary)
        self.assertEqual(2 * len(FOLLOWUPS), result["between"]["after"]["passed"])
        with self.assertRaisesRegex(ValueError, "two builds"):
            transfer_check([old, new], dict(primary, seed=22))
        rows[1]["input_sha256"] = rows[2]["input_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "different files"):
            transfer_check([old, self.store(rows)], primary)

    def test_replay_checks_every_teaching_turn_and_preserves_losses_and_loads(self):
        def run(tasks, sha):
            rows = [
                dict(
                    tasks=tasks,
                    model="local",
                    binary_sha256=sha,
                    balanced=True,
                    checkpoints=[0, 1],
                    seed=10,
                    repeats=2,
                )
            ]
            for task in tasks:
                for phase, seed, n in [
                    ("teach", 0, 0),
                    ("probe", 10, 0),
                    ("probe", 10, 1),
                    ("probe", 11, 0),
                    ("probe", 11, 1),
                ]:
                    passed = not (sha == "new" and task == "files" and seed == 10)
                    rows.append(
                        dict(
                            self.sample("on", seed=seed, passed=passed),
                            phase=phase,
                            exposures=n,
                            family=task,
                            first_input=300,
                            first_cached=200,
                            input_sha256="a" * 64,
                            calls=["load_skill"] * (3 if sha == "old" else 1),
                        )
                    )
            return rows

        older = self.store(run([*FAMILIES, *VARIANTS], "old"))
        fresh = run(list(REPLAY_FAMILIES), "new")
        s = recipe_replay(older, self.store(fresh), fresh[0])
        self.assertEqual(1, s["lost"])
        self.assertEqual([4, 0], s["repeated_loads"])
        self.assertEqual(10, s["before"]["n"])
        self.assertEqual(2000, s["after"]["first_cached"])
        doc_before = run(["documents", "lease", "missing", "audit", "misquote"], "old")
        doc_after = run(["documents", "lease", "missing", "audit", "misquote"], "new")
        doc_after[2]["learning"] = {"document_filter_retry": True}
        doc_after[3]["learning"] = {"document_filter_retry": True}

        def compare():
            return recipe_replay(
                self.store(doc_before), self.store(doc_after), fresh[0], documents=True
            )

        result = compare()
        self.assertEqual(10, result["current"]["after"]["n"])
        self.assertEqual(1, result["current"]["before"]["doc_retries"])
        self.assertEqual(1, result["current"]["after"]["doc_retries"])
        self.assertEqual(0, result["earlier"]["after"]["doc_retries"])
        self.assertEqual(2, result["current"]["families"]["lease"]["after"]["n"])
        doc_after[1]["input_sha256"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "Different replay"):
            compare()
        with self.assertRaisesRegex(ValueError, "both builds"):
            recipe_replay(
                older, self.store(fresh), dict(fresh[0], binary_sha256="wrong")
            )
        fresh[3]["first_cached"] = None
        with self.assertRaisesRegex(ValueError, "cache measurements"):
            recipe_replay(older, self.store(fresh), fresh[0])
        fresh[3]["first_cached"] = 200
        fresh[1]["input_sha256"] = "c" * 64
        with self.assertRaisesRegex(ValueError, "Different replay"):
            recipe_replay(older, self.store(fresh), fresh[0])

    def test_optional_four_way_replication_preserves_the_prior_file_contract(self):
        self.assertEqual(("advanced", "core", "online"), prior_names([1, 2, 3]))
        self.assertEqual("ablation", prior_names([1, 2, 3, 4])[-1])
        for count in (0, 1, 2, 5):
            with self.assertRaisesRegex(ValueError, "optionally ablation"):
                prior_names([None] * count)

    def test_guide_transfer_pairs_order_and_does_not_count_retries_as_first_attempts(
        self,
    ):
        import hashlib

        from learning_dashboard import guide_study
        from learning_lifecycle import GUIDE_ARMS, GUIDE_REQUESTS, rewrite_request

        header = dict(
            type="guides",
            model="model",
            parent=12,
            binaries=dict(words="a" * 64, phrases="b" * 64),
        )
        expected = dict(model="model", binary_sha256="b" * 64)
        rows = [header]
        wording = "Return only the requested fields."
        self.assertEqual(len({brief for _, _, brief in GUIDE_REQUESTS}), 28)
        self.assertTrue(
            {brief for _, _, brief in GUIDE_REQUESTS}.isdisjoint(
                {brief for brief, _ in DRAFTS.values()}
            )
        )
        for i, (task, goals, brief) in enumerate(GUIDE_REQUESTS):
            for arm in rotation(GUIDE_ARMS, i):
                calls = ["inspect_learning_prompt"] + ["edit_learning_prompt"] * (
                    2 if arm == "words" else 1
                )
                rows.append(
                    dict(
                        type="draft",
                        arm=arm,
                        task=task,
                        wording=wording,
                        calls=calls,
                        question_sha256=hashlib.sha256(
                            rewrite_request(brief).encode()
                        ).hexdigest(),
                        unchanged=True,
                        failed=False,
                        displayed=1,
                        steps=3,
                        total_tokens=90,
                        cached_tokens=17,
                        first_input=30,
                        first_cached=12,
                        elapsed=3.4,
                        on_topic=all(draft_subject(goal, wording) for goal in goals),
                    )
                )
        rows.append(dict(type="complete", checks=56))
        proof = guide_study(self.store(rows), expected, 12)
        self.assertEqual(proof["single"]["before"]["n"], 21)
        self.assertGreater(proof["single"]["gained"], 0)
        self.assertEqual(proof["multiple"]["after"]["n"], 7)
        self.assertEqual(proof["multiple"]["after"]["passed"], 0)
        self.assertEqual(proof["overall"]["before"]["first"], 0)
        self.assertEqual(proof["overall"]["after"]["first"], 28)
        self.assertLess(proof["overall"]["after"]["passed"], 28)
        for index, change in [
            (0, dict(binaries=dict(words="b" * 64, phrases="b" * 64))),
            (0, dict(parent=13)),
            (1, dict(arm="phrases")),
            (2, dict(question_sha256="1" * 64)),
            (2, dict(unchanged=False)),
            (2, dict(on_topic=False)),
            (2, dict(first_cached=40)),
            (4, dict(calls=["update_memory"])),
            (5, dict(total_tokens=15)),
            (6, dict(steps=0)),
            (-1, dict(checks=28)),
        ]:
            bad = rows.copy()
            bad[index] = dict(rows[index], **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                guide_study(self.store(bad), expected, 12)

    def test_offline_guide_uses_archive_names_only(self):
        from types import SimpleNamespace

        from learning_dashboard import replay_guide

        paths = [Path("private-folder/user.jsonl"), Path("private-folder/other.jsonl")]
        args = SimpleNamespace(
            base="abcd",
            core=paths[0],
            document_check=paths,
            package=Path("private-folder/zip"),
            verification=Path("private-folder/evidence"),
            prior=None,
        )
        guide = replay_guide(
            args, dict(zip(["core", "documents/new"], paths, strict=True))
        )
        self.assertNotIn("private-folder", guide)
        self.assertIn("--core build/evidence/core.jsonl", guide)
        self.assertIn(
            "--document-check build/evidence/core.jsonl build/evidence/documents/new.jsonl",
            guide,
        )
        self.assertIn("--verification build/evidence/verification", guide)
        self.assertNotIn("--prior", guide)
        args.base = "unsafe\nextra"
        with self.assertRaises(ValueError):
            replay_guide(args, {})

    def test_new_seeds_must_actually_change_the_verification_inputs(self):
        from learning_dashboard import distinct_inputs

        source = [dict(type="probe", task="a", seed=90, input_sha256="f" * 64)]
        trials = [dict(source[0], seed=103, input_sha256="e" * 64)]
        trials.append(dict(trials[0], arm="second"))
        trials.append(dict(trials[0], seed=104, input_sha256="d" * 64))
        self.assertEqual(distinct_inputs([source], [trials]), 2)
        for bad in (dict(trials[-1], seed=105), dict(source[0], seed=106)):
            with self.assertRaisesRegex(ValueError, "repeated"):
                distinct_inputs([source], [trials, [bad]])

    def test_earlier_study_cannot_reuse_the_same_inputs_or_binary(self):
        rows = self.manifest()
        rows[0].update(model="shared", binary_sha256="different")
        path = self.store(rows)
        for seed, sha in [(21, "current"), (181, "different")]:
            with (
                self.subTest(seed=seed),
                self.assertRaisesRegex(ValueError, "different binary"),
            ):
                previous_study(
                    [path] * 3,
                    {"advanced": dict(rows[0], seed=seed, binary_sha256=sha)},
                )

    def manifest(self):
        return [
            dict(
                type="metadata",
                online=False,
                tasks=["meeting"],
                seed=21,
                repeats=1,
                arms=["cold", "full"],
                exposures=0,
            ),
            self.sample("cold"),
            self.sample("full"),
            dict(type="complete"),
        ]

    def test_common_tool_menu_requires_identical_inputs_and_independent_histories(self):
        reference = dict(
            self.manifest()[0],
            online=True,
            mixed=True,
            arms=["cold", "online"],
            model="model",
            binary_sha256="a" * 64,
            repeats=3,
        )
        rows = [dict(reference, arms=TOOLBOX_ARMS, toolbox=TOOLBOX)]
        for i in range(3):
            for order, arm in enumerate(rotation(TOOLBOX_ARMS, i)):
                rows.append(
                    dict(
                        self.sample(arm, 21 + i),
                        exposures=i if arm != "cold" else 0,
                        prior_sessions=i if arm != "cold" else 0,
                        persisted_sessions=i + 1 if arm != "cold" else 1,
                        order=order,
                        after=[],
                        learning={},
                        receipt=None,
                        input_sha256="c" * 64,
                    )
                )
        rows.append(dict(type="complete"))
        evidence = toolbox_run(self.store(rows), reference, rows[1:-1])
        self.assertEqual(evidence["saved"], 3)
        self.assertEqual(evidence["observed"], 3)
        self.assertEqual(evidence["fromObserve"]["after"]["n"], 3)
        for index, change in [
            (0, dict(toolbox=TOOLBOX[:-1])),
            (0, dict(fresh_folders=True)),
            (0, dict(binary_sha256="b" * 64)),
            (1, dict(order=2)),
            (2, dict(after=[{"version": 1}])),
            (2, dict(learning={"prompt_applied": True})),
            (5, dict(persisted_sessions=1)),
            (6, dict(question="Different")),
        ]:
            invalid = rows.copy()
            invalid[index] = dict(rows[index], **change)
            with (
                self.subTest(index=index, change=change),
                self.assertRaises(ValueError),
            ):
                toolbox_run(self.store(invalid), reference, rows[1:-1])
        other = [dict(r, input_sha256="d" * 64) for r in rows[1:-1]]
        with self.assertRaises(ValueError):
            toolbox_run(self.store(rows), reference, other)

    def test_rejects_missing_duplicate_or_different_cases(self):
        records = self.manifest()
        self.assertEqual(2, len(complete(self.store(records))[1]))
        for bad in (
            records[:-1],
            records[:1] + records[-1:],
            records[:1] + records[2:],
            records[:1] + records[1:2] + records[1:],
            [*records[:2], dict(records[2], question="Another"), records[-1]],
        ):
            with self.assertRaises(ValueError):
                complete(self.store(bad))

    def test_missing_or_duplicate_manifest_is_not_evidence(self):
        for key, value in (
            ("tasks", []),
            ("tasks", ["meeting"] * 2),
            ("repeats", 0),
            ("arms", ["cold", "full", "full"]),
            ("exposures", -1),
        ):
            rows = self.manifest()
            rows[0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                complete(self.store(rows))

    def test_prompt_measurement_requires_every_turn_to_use_the_reviewed_lineage(self):
        versions = {"accepted": 3, "edited": 5}
        phases = [
            dict(phase="review-denied", current=3),
            dict(phase="review-accepted", current=5),
        ]
        header = dict(
            self.manifest()[0],
            arms=list(versions),
            versions=versions,
            tasks=TRANSFER,
            repeats=2,
        )
        rows = (
            [header]
            + [
                dict(
                    self.sample(arm, seed, task=task),
                    learning=dict(version=version, prompt_applied=True),
                    source_rule=(
                        "read_together"
                        if arm == "accepted"
                        else "reviewed:sha256:"
                        + hashlib.sha256(WORDING.encode()).hexdigest()
                    ),
                )
                for task in TRANSFER
                for seed in (21, 22)
                for arm, version in versions.items()
            ]
            + [dict(type="complete")]
        )
        meta, stats = reviewed_comparison(self.store(rows), phases)
        self.assertEqual(2 * len(TRANSFER), stats["before"]["n"])
        self.assertEqual(versions, meta["versions"])
        with self.assertRaises(ValueError):
            reviewed_comparison(
                self.store([header, dict(rows[1], source_rule="wrong"), *rows[2:]]),
                phases,
            )
        wording = "Give only requested fields."
        rule = "reviewed:sha256:" + hashlib.sha256(wording.encode()).hexdigest()
        variant = dict(
            header,
            arms=["accepted", "edited", "authored"],
            versions=dict(versions, authored=5),
            draft=dict(
                approved=True,
                cards=[True],
                calls=["inspect_learning_prompt", "edit_learning_prompt"],
                wording=wording,
                rule=rule,
                version=5,
            ),
        )
        extra = [
            dict(r, arm="authored", source_rule=rule)
            for r in rows[1:-1]
            if r["arm"] == "edited"
        ]
        _, comparison = reviewed_comparison(
            self.store([variant, *rows[1:-1], *extra, rows[-1]]), phases
        )
        self.assertEqual(36, comparison["authored"]["after"]["n"])
        with self.assertRaises(ValueError):
            reviewed_comparison(
                self.store([variant, *rows[1:-1], *extra[:-1], rows[-1]]), phases
            )
        for attr in (
            dict(version=5, prompt_applied=True),
            dict(version=3, prompt_applied=False),
            {},
        ):
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                reviewed_comparison(
                    self.store([header, dict(rows[1], learning=attr), *rows[2:]]),
                    phases,
                )
        with self.assertRaises(ValueError):
            reviewed_comparison(
                self.store(rows), [phases[0], dict(phases[1], current=6)]
            )

    def test_sensitivity_does_not_mix_or_discard_the_two_arms(self):
        rows = [
            dict(self.sample(arm, task=task), group=scope, elapsed=delay)
            for task, scope, delay in (
                ("meeting", "reads", 1),
                ("weights", "tables", 5),
                ("stores", "tables", 300),
            )
            for arm in ("cold", "full")
        ]
        result = sensitivity(rows)
        for side in ("before", "after"):
            self.assertEqual(6, result["withoutLargest"][side]["elapsed"])
            self.assertEqual(1, result["withoutTables"][side]["elapsed"])

    def test_slow_tail_is_ranked_on_joint_time_and_excluded_as_pairs(self):
        rows = []
        for i in range(40):
            for arm in ("cold", "full"):
                delay = 1
                if i == 3 and arm == "cold":
                    delay = 50
                if i == 9 and arm == "full":
                    delay = 100
                if i == 31:
                    delay = 20
                rows.append(
                    dict(
                        self.sample(arm, i, task="stores" if i == 9 else "meeting"),
                        group="tables" if i == 9 else "reads",
                        elapsed=delay,
                    )
                )
        t = sensitivity(rows)["withoutTail"]
        for side in ("before", "after"):
            self.assertEqual(t[side]["n"], 38)
            self.assertEqual(t[side]["elapsed"], 57)

    def test_shared_history_visits_every_workflow_before_returning_and_tracks_versions(
        self,
    ):
        jobs = list(
            plan(
                ["meeting", "daily", "lease", "handoff", "loads", "typo"],
                21,
                2,
                0,
                True,
            )
        )
        self.assertEqual(len(jobs), 12)
        self.assertEqual(len(set(profile for profile, _, _ in jobs[:5])), 5)
        rows = [
            dict(
                self.manifest()[0],
                online=True,
                mixed=True,
                arms=["cold", "online"],
                tasks=["meeting", "daily", "lease", "handoff", "loads", "typo"],
                repeats=2,
            )
        ]
        for i, (profile, name, seed) in enumerate(jobs):
            for arm in ("cold", "online"):
                prior = sum(1 for k, _, _ in jobs[:i] if k == profile)
                rows.append(
                    dict(
                        self.sample(arm, seed, task=name),
                        group=profile,
                        exposures=prior if arm == "online" else 0,
                        prior_sessions=i if arm == "online" else 0,
                        persisted_sessions=i + 1 if arm == "online" else 1,
                        after=(
                            [
                                dict(
                                    version=1,
                                    state="trial",
                                    rule="check_coverage.repeat",
                                    reason="demo",
                                )
                            ]
                            if i >= 6 and arm == "online"
                            else []
                        ),
                    )
                )
        rows.append(dict(type="complete"))
        _, measured = complete(self.store(rows), online=True)
        windows, changes = continuous(measured)
        self.assertEqual(
            [dict(profile="documents", version=1, state="trial", reason="demo")],
            changes,
        )
        self.assertEqual(10, windows["0–1"]["before"]["n"])
        rows[-2]["persisted_sessions"] = 1
        with self.assertRaisesRegex(ValueError, "SQLite"):
            complete(self.store(rows), online=True)
        rows[-2]["prior_sessions"] = 0
        with self.assertRaises(ValueError):
            complete(self.store(rows), online=True)

    def test_unsaved_model_failures_stay_in_the_ledger_but_never_increment_memory(self):
        rows = []
        for i in range(3):
            for arm in ("cold", "online"):
                missing = i == 1
                row = self.sample(arm, seed=50 + i, passed=not missing)
                row.update(
                    prior_sessions=i if arm == "online" else 0,
                    persisted_sessions=(
                        [1, 1, 2][i] if arm == "online" else int(not missing)
                    ),
                    unsaved_failure=missing,
                )
                if missing:
                    row.update(errors=["agent reported a failed turn"], steps=7)
                rows.append(row)
        trace = session_ledger(rows)
        self.assertEqual([1, 2, 3], [r["session"] for r in trace])
        self.assertEqual([1, 1, 2], [r["saved_sessions"] for r in trace])
        self.assertEqual([7, 7], trace[1]["steps"])
        self.assertEqual([False, False], trace[1]["verdicts"])
        self.assertEqual(2, totals(rows)["unsaved"])
        for changes in [
            dict(passed=True),
            dict(errors=["answer mismatch"]),
            dict(receipt={"version": 1}),
        ]:
            with self.assertRaisesRegex(ValueError, "Invalid unsaved"):
                session_ledger(rows[:3] + [dict(rows[3], **changes)] + rows[4:])
        with self.assertRaisesRegex(ValueError, "Non-continuous"):
            session_ledger(rows[:-1] + [dict(rows[-1], persisted_sessions=3)])

    def test_redacted_evidence_retains_exact_pair_checks(self):
        rows = self.manifest()
        for row in rows[1:-1]:
            row["question_sha256"] = question_digest(row)
            del row["question"]
        self.assertEqual(2, len(complete(self.store(rows))[1]))
        rows[1]["question_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "different tasks"):
            complete(self.store(rows))
        rows[1].pop("question_sha256")
        with self.assertRaisesRegex(ValueError, "digest"):
            complete(self.store(rows))

    def test_examples_are_standalone_synthetic_requests(self):
        samples = illustrative_requests()
        self.assertEqual(len(samples), 85)
        self.assertTrue(all(q and "://" not in q for q in samples.values()))
        self.assertIn("helpers", samples["threeway"])

    def test_four_arm_report_checks_receipts_before_attributing_costs(self):
        rows = [
            dict(
                self.sample(arm),
                learning=dict(
                    version=int(arm != "observe"),
                    prompt_applied=arm in ("prompt", "full"),
                ),
            )
            for arm in ("observe", "actions", "prompt", "full")
        ]
        for index, altered, issue in [
            (0, {"version": 1}, "selection"),
            (1, {"prompt_applied": True}, "selection"),
            (2, {"version": 2}, "different revisions"),
            (3, {"version": 1, "prompt_applied": False}, "selection"),
        ]:
            damaged = rows.copy()
            damaged[index] = dict(
                rows[index], learning={**rows[index]["learning"], **altered}
            )
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, issue):
                marginal_effects(damaged)

    def test_marginal_prompt_costs_hold_the_action_path_fixed(self):
        rows = [
            dict(
                self.sample(arm, seed, passed=seed == (21 if edited else 22)),
                steps=1 if action else 2,
                first_input=300,
                first_cached=220 if edited else 250,
                learning=dict(
                    version=int(seed == 21 and arm != "observe"),
                    prompt_applied=seed == 21 and edited,
                ),
            )
            for arm, edited, action in [
                ("observe", False, False),
                ("actions", False, True),
                ("prompt", True, False),
                ("full", True, True),
            ]
            for seed in (21, 22)
        ]
        # Practice and probes need separate denominators, even with a matching arm.
        rows.append(dict(self.sample("full"), type="teach", steps=100))
        effects = marginal_effects(rows)
        self.assertEqual(4, len(effects))
        for row in effects[:2]:
            self.assertEqual((1, 1), (row["gained"], row["lost"]))
            self.assertEqual(row["before"]["steps"], row["after"]["steps"])
            self.assertEqual(440, row["after"]["first_cached"])
            applied = row["selection"]["applied"]
            absent = row["selection"]["absent"]
            self.assertEqual((1, 0), (applied["gained"], applied["lost"]))
            self.assertEqual((0, 1), (absent["gained"], absent["lost"]))
            self.assertEqual(applied["before"]["n"] + absent["before"]["n"], 2)
            self.assertEqual([0, 0], row["ci"]["passed"])
        for row in effects[2:]:
            self.assertEqual((0, 0), (row["gained"], row["lost"]))
            self.assertEqual([-50, -50], row["ci"]["steps"])
        with self.assertRaisesRegex(ValueError, "Unmatched"):
            marginal_effects(rows[1:])

    def test_a_new_pass_cannot_cancel_a_lost_answer_in_the_consistency_check(self):
        records = [
            self.sample("cold", 21),
            self.sample("cold", 22, False),
            dict(
                self.sample("full", 21, False),
                steps=1,
                total_tokens=350,
                fresh_tokens=170,
                elapsed=1,
            ),
            dict(
                self.sample("full", 22),
                steps=1,
                total_tokens=350,
                fresh_tokens=170,
                elapsed=1,
            ),
        ]
        verdict = one_view(records, "cold", "full")["consistency"]
        self.assertTrue(verdict["cheaper"])
        self.assertEqual(0, verdict["net_passes"])
        self.assertFalse(verdict["kept_all"])
        self.assertEqual(0, verdict["strict"])
        self.assertEqual(["reads"], verdict["regressions"])

    def test_capsule_must_be_valid_metered_data(self):
        for edits in [
            dict(steps=0),
            dict(wall=float("inf")),
            dict(fresh_tokens=-2),
            dict(errors=["unexpected"]),
            dict(infrastructure_failure=True),
            dict(cached_tokens=400),
        ]:
            with self.assertRaises(ValueError):
                checked(dict(self.sample("cold"), **edits))

    def test_cluster_bootstrap_keeps_repeated_seeds_together(self):
        pairs = [
            (self.sample("cold", s), self.sample("full", s, passed=(s % 2 == 1)))
            for s in [21, 22]
        ]
        result = bounds(pairs, rounds=100)
        self.assertEqual(result["passed"], [-50.0, -50.0])
        self.assertEqual(result["steps"], [0, 0])

    def test_regression_counts_even_when_another_case_improves(self):
        rows = [
            self.sample("cold"),
            self.sample("full", passed=False),
            self.sample("cold", 22, False),
            self.sample("full", 22),
        ]
        v = one_view(rows, "cold", "full")
        self.assertEqual((1, 1), (v["lost"], v["gained"]))
        self.assertEqual(800, v["after"]["total_tokens"])
        self.assertEqual(2, len(v["tasks"][0]["failed"]))

    def test_embedded_data_cannot_terminate_script_and_refresh_is_idempotent(self):
        text = '<script id="measurements" type="application/json">{}</script>'
        payload = {"value": "</script><script>alert(3)</script>&"}
        value = refresh(text, payload)
        self.assertEqual(value.count("</script>"), 1)
        self.assertEqual(value, refresh(value, payload))
        self.assertEqual(payload, json.loads(safe_json(payload)))
        with self.assertRaises(ValueError):
            refresh(text + text, payload)


if __name__ == "__main__":
    unittest.main()
