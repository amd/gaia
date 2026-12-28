# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import csv
import io
import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from learning_advanced import (
    ARMS,
    TOOLS,
    groups,
    latest_receipt,
    measure,
    paired,
    rotation,
    run,
    summarize,
)
from learning_cases import (
    CATALOGUE,
    COMPONENTS,
    FOLLOWUPS,
    HANDOFF_TRANSFER,
    RANKINGS,
    TASKS,
    group,
    make_case,
)
from learning_dashboard import complete, read
from learning_lifecycle import WORDING, acceptable_draft, reviewable
from learning_products import PRODUCTS, correct_artifact
from learning_programs import confirms_change
from learning_regrade import rescore_pair
from learning_suite import fixture_digest


class AdvancedCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def case(self, key, seed=193):
        folder = self.folder / f"{key}-{seed}"
        folder.mkdir(exist_ok=True)
        return make_case(key, folder, seed)

    def test_transfer_assignments_require_distinct_covered_helpers_and_exclude_decoys(
        self,
    ):
        self.assertEqual(len(set(HANDOFF_TRANSFER)), 12)
        self.assertTrue(set(HANDOFF_TRANSFER).isdisjoint(TASKS + FOLLOWUPS))
        for key in HANDOFF_TRANSFER:
            self.assertEqual(group(key), "delegation")
            with self.assertRaises(ValueError):
                make_case(key, self.folder, 10, teach=True)
            for seed in range(290, 296):
                with self.subTest(key=key, seed=seed):
                    task = self.case(key, seed)
                    self.assertEqual(self.case(key, seed), task)
                    files = list((self.folder / f"{key}-{seed}").iterdir())
                    n = task.helpers
                    self.assertIn(n, (2, 3))
                    self.assertEqual(len(files), n)
                    self.assertTrue(
                        all(task.question.count(path.name) == 1 for path in files)
                    )
                    self.assertTrue(
                        all(
                            str(value) not in task.question
                            for value in task.facts
                            if str(value).startswith(("R", "P"))
                        )
                    )
                    good = dict(ok=n, runs=n, assigned_readers=n, assigned_files=n)

                    def grade(text, **changes):
                        return task.score(
                            text, ["delegate_task"], dict(helpers=dict(good, **changes))
                        )

                    answer = " ".join(map(str, task.facts))
                    self.assertFalse(grade(answer))
                    self.assertTrue(grade(answer, assigned_files=n - 1))
                    self.assertTrue(grade(answer, unconfirmed=1))
                    self.assertTrue(grade(str(task.facts[0])))
                    for decoy in task.banned:
                        self.assertTrue(grade(f"{answer} {decoy}"))

    def test_three_file_totals_have_independent_arithmetic_references(self):
        for seed in (173, 174):
            for key in ("vacancies", "bundles", "restatement"):
                task = self.case(key, seed)
                text = " ".join(
                    p.read_text(encoding="utf8")
                    for p in (self.folder / f"{key}-{seed}").iterdir()
                )

                def number(pattern):
                    return int(re.search(pattern, text).group(1))

                if key == "vacancies":
                    expected = (
                        number(r"with (\d+) seats")
                        - number(r"sold (\d+)")
                        + number(r"refunded (\d+)")
                    )
                elif key == "bundles":
                    expected = number(r"(\d+) cartons") * number(
                        r"(\d+) bottles per carton"
                    ) - number(r"(\d+) broken")
                else:
                    expected = number(r"count with (\d+)") + number(r"was (\d+) units")
                self.assertEqual(expected, task.facts[1])

    def test_whole_euros_support_thousand_spaces_without_rounding_or_joining_lines(
        self,
    ):
        task = self.case("encoding", 20864)
        code, n = task.facts
        self.assertEqual(n, 3769)
        for amount in [
            "3769",
            "3,769.00",
            "3 769 €",
            "3\u00a0769,00",
            "3\u202f769",
            "3\u2009769",
        ]:
            with self.subTest(amount=amount):
                self.assertFalse(
                    task.score(f"{code} gross {amount}", ["file_read"] * 2, {})
                )
        for amount in [
            "-3769",
            "−3769",
            "3 769,98",
            "37 69",
            "3\n769",
            "13769",
            "0.3769",
        ]:
            with self.subTest(amount=amount):
                self.assertIn(
                    str(n), task.score(f"{code} gross {amount}", ["file_read"] * 2, {})
                )

    def test_regrouping_is_symmetric_and_keeps_other_failures_and_raw_grades(self):
        task = self.case("encoding", 20864)
        code, n = task.facts
        output = self.folder / "currency.jsonl"
        rows = [
            dict(
                type="probe",
                task="encoding",
                seed=20864,
                arm=arm,
                question=task.question,
                answer=f"{code} gross 3 769 €",
                calls=["file_read"] * 2,
                steps=1,
                total_tokens=400,
                fresh_tokens=400,
                passed=False,
                elapsed=1,
                wall=1,
                errors=[str(n)],
            )
            for arm in ["accepted", "edited", "authored"]
        ]
        rows[-1]["errors"].append("agent reported a failed turn")
        output.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf8")
        rescored = read(output)
        self.assertEqual([r["passed"] for r in rescored], [True, True, False])
        self.assertEqual(rescored[-1]["errors"], ["agent reported a failed turn"])
        self.assertEqual(
            [r["original_errors"] for r in rescored], [r["errors"] for r in rows]
        )

    def test_persisted_receipt_only_reports_the_latest_turn_and_redacts_owners(self):
        with closing(sqlite3.connect(self.folder / "memory.db")) as db:
            db.executescript("""
                CREATE TABLE conversations (id INTEGER PRIMARY KEY, role TEXT, session_id TEXT);
                INSERT INTO conversations VALUES(1,'user','private');
                CREATE TABLE gaiacpp_prompt_trials (turn_id,scope,version,shape,signals,steps,
                    tokens,fresh,millis,helpers,repairs,ok);
                INSERT INTO gaiacpp_prompt_trials VALUES(1,'private',7,2,65,3,500,200,12,2,1,1);
                INSERT INTO conversations VALUES(2,'assistant','private');
            """)
            receipt = latest_receipt(self.folder)
            self.assertEqual(2, receipt["helpers"])
            self.assertEqual(7, receipt["version"])
            self.assertNotIn("private", str(receipt))
            self.assertNotIn("turn_id", receipt)
            db.execute("INSERT INTO conversations VALUES(3,'user','another')")
            db.commit()
            self.assertIsNone(latest_receipt(self.folder))

    def test_interleaved_run_reopens_the_same_database_and_fresh_controls(self):
        self.reopen_stream(failed=False)

    def test_interleaved_failures_do_not_count_as_saved_or_drop_the_cost(self):
        self.reopen_stream(failed=True)

    def test_first_visits_use_a_new_workspace_per_seed_in_one_history(self):
        self.reopen_stream(False, isolation=True)

    def test_old_studies_can_reproduce_the_original_repeated_folder(self):
        self.reopen_stream(False, isolation=True, legacy=True)

    def reopen_stream(self, failed, isolation=False, legacy=False):
        # Exercise the real scheduling, storage check and paired report reader
        # without a model. The model experiments run separately.
        out = self.folder / "measurement.jsonl"
        args = SimpleNamespace(
            port=1,
            binary=Path(__file__),
            output=out,
            tasks=["meeting", "loads", "typo", "lease", "partial", "daily"],
            seed=1031,
            repeats=2,
            online=True,
            mixed=True,
            exposures=0,
            arms=["cold", "online"],
        )
        if isolation:
            args.tasks[-1] = "isolation"
            args.legacy_folders = legacy
        folders = set()
        homes = []

        @contextmanager
        def process(binary, endpoint, model, home, learn, **kwargs):
            self.assertTrue(learn)
            home.mkdir(exist_ok=True)
            homes.append(home)
            with closing(sqlite3.connect(home / "memory.db")) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS conversations(session_id INTEGER)"
                )
                if not failed or len(homes) not in (5, 6):
                    db.execute(
                        "INSERT INTO conversations(session_id) VALUES (?)",
                        (len(homes),),
                    )
                db.commit()
            yield None

        def observe(agent, folder, case, row):
            folders.add(folder)
            interrupted = failed and len(homes) in (5, 6)
            row.update(
                passed=not interrupted,
                errors=["agent reported a failed turn"] if interrupted else [],
                steps=1,
                total_tokens=400,
                cached_tokens=170,
                fresh_tokens=230,
                elapsed=2,
                wall=2.1,
            )

        with (
            patch(
                "learning_advanced.urlopen",
                return_value=io.BytesIO(b'{"data":[{"id":"fake"}]}'),
            ),
            patch("learning_advanced.sidecar", process),
            patch("learning_advanced.measure", observe),
        ):
            run(args)
        _, rows = complete(out, online=True)
        self.assertEqual(
            1 + (1 if legacy else args.repeats) if isolation else 1, len(folders)
        )
        if isolation:
            visits = [r for r in rows if r["task"] == "isolation"]
            self.assertEqual(len(visits), 4)
            self.assertEqual(
                len({r["isolation_folder"] for r in visits}), 1 if legacy else 2
            )
            if not legacy:
                invalid = read(out)
                next(r for r in invalid if r.get("task") == "isolation")[
                    "isolation_folder"
                ] = "shared"
                out.write_text("\n".join(map(json.dumps, invalid)), encoding="utf8")
                with self.assertRaisesRegex(ValueError, "workspace"):
                    complete(out, online=True)
        self.assertEqual(13, len(set(homes)))
        self.assertEqual(
            [1, 2, 2, *range(3, 12)] if failed else list(range(1, 13)),
            [r["persisted_sessions"] for r in rows if r["arm"] == "online"],
        )
        self.assertEqual(
            [1, 1, 0] + [1] * 9 if failed else [1] * 12,
            [r["persisted_sessions"] for r in rows if r["arm"] == "cold"],
        )
        failures = [r for r in rows if r.get("unsaved_failure")]
        self.assertEqual(2 if failed else 0, len(failures))
        self.assertTrue(all(r["receipt"] is None and not r["passed"] for r in failures))
        self.assertEqual(24 * 400, sum(r["total_tokens"] for r in rows))

    def test_failed_frozen_arm_cannot_report_the_previous_training_turn(self):
        out = self.folder / "frozen.jsonl"
        args = SimpleNamespace(
            port=1,
            binary=Path(__file__),
            output=out,
            tasks=["meeting"],
            seed=1001,
            repeats=1,
            online=False,
            mixed=False,
            exposures=2,
            arms=["cold", "full"],
        )

        @contextmanager
        def process(binary, endpoint, model, home, learn, **kwargs):
            home.mkdir(exist_ok=True)
            yield home

        def observe(home, folder, case, row):
            teach = row["arm"] == "teach"
            with closing(sqlite3.connect(home / "memory.db")) as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS conversations(id INTEGER PRIMARY KEY,session_id,role);
                    CREATE TABLE IF NOT EXISTS gaiacpp_prompt_trials(turn_id,version,shape,signals,steps,tokens,fresh,millis,helpers,repairs,ok);
                """)
                if teach:
                    i = db.execute(
                        "INSERT INTO conversations(session_id,role) VALUES (?,'user')",
                        (row["seed"],),
                    ).lastrowid
                    db.execute(
                        "INSERT INTO gaiacpp_prompt_trials VALUES (?,0,1,0,1,4,3,250,0,0,1)",
                        (i,),
                    )
                db.commit()
            row.update(
                passed=teach,
                errors=[] if teach else ["agent reported a failed turn"],
                steps=1 if teach else 3,
                total_tokens=4 if teach else 12,
                cached_tokens=1 if teach else 9,
                fresh_tokens=3,
                elapsed=0.25,
                wall=0.3,
            )

        with (
            patch(
                "learning_advanced.urlopen",
                return_value=io.BytesIO(b'{"data":[{"id":"test"}]}'),
            ),
            patch("learning_advanced.sidecar", process),
            patch("learning_advanced.measure", observe),
        ):
            run(args)
        meta, rows = complete(out)
        self.assertTrue(meta["verify_sessions"])
        self.assertEqual([r["persisted_sessions"] for r in rows], [1, 2, 0, 2])
        for row in rows[-2:]:
            self.assertTrue(row["unsaved_failure"])
            self.assertIsNone(row["receipt"])
            self.assertEqual(row["total_tokens"], 12)
        # Old logs can be reconciled from the saved counts. New logs must
        # reject this state so that we catch a recurrence at collection time.
        rows[-1]["receipt"] = rows[1]["receipt"]

        def save():
            out.write_text(
                "\n".join(map(json.dumps, [meta, *rows, {"type": "complete"}])),
                encoding="utf8",
            )

        save()
        with self.assertRaisesRegex(ValueError, "unsaved"):
            complete(out)
        meta.pop("verify_sessions")
        rows[-1].pop("unsaved_failure")
        save()
        _, fixed = complete(out)
        self.assertTrue(fixed[-1]["discarded_prior_receipt"])
        self.assertIsNone(fixed[-1]["receipt"])
        self.assertFalse(fixed[-1]["passed"])
        self.assertEqual(fixed[-1]["steps"], 3)

    def test_catalogue_keeps_components_separate(self):
        self.assertEqual(len(CATALOGUE), len(set(CATALOGUE.values())))
        self.assertEqual(len(CATALOGUE), 65)
        self.assertGreaterEqual(len(TASKS), 85)
        self.assertTrue(COMPONENTS < CATALOGUE.keys())
        # Changing skill contracts are scored by the separate skills study.
        self.assertEqual(set(groups(TASKS)) | {"skills"}, set(TOOLS))
        self.assertNotIn("skills", groups(TASKS))
        self.assertEqual(TOOLS["skills"], ["load_skill"])

    def test_artifact_contracts_are_reachable_and_require_the_source(self):
        for name in PRODUCTS:
            with self.subTest(name=name):
                case = self.case(name)
                kind, target = case.artifact
                if kind == "json":
                    answer = json.dumps(target)
                elif kind == "html":
                    answer = (
                        "<table>"
                        + "".join(
                            f"<tr><td><mark>{d}</mark></td><td>{n}</td></tr>"
                            for d, n in target
                        )
                        + "</table>"
                    )
                else:
                    stream = io.StringIO()
                    csv.writer(stream).writerows(target)
                    answer = stream.getvalue()
                self.assertFalse(case.score(answer, ["file_read"] * case.reads, {}))
                self.assertTrue(case.score(answer, [], {}))
                self.assertTrue(case.score("{}", ["file_read"] * case.reads, {}))

    def test_duplicate_keys_wrong_types_and_active_markup_do_not_pass(self):
        for answer in ['{"a":3,"a":1}', '{"a":true}', '{"a":"1"}']:
            self.assertFalse(correct_artifact("json", {"a": 1}, answer))
        row = "<tr><td><mark>D</mark></td><td>8</td></tr>"
        self.assertFalse(
            correct_artifact(
                "html", [["D", "8"]], f"<table>{row}</table><script></script>"
            )
        )
        self.assertFalse(
            correct_artifact(
                "html",
                [["D", "8"]],
                "<table>" + row.replace("mark", "div") + "</table>",
            )
        )

    def test_each_guide_request_clones_the_accepted_parent_and_declines_the_exact_draft(
        self,
    ):
        from contextlib import nullcontext

        from learning_lifecycle import draft_once, rewrite_request

        wording = "Return only the requested values."
        summary = "Change the learned reads instruction in this folder for future chats?\n\nCurrent\nFirst.\n\nProposed\n"

        def send(agent, folder, question, **kwargs):
            self.assertEqual(question, rewrite_request("Keep answers short."))
            self.assertEqual(kwargs["session"], "draft-short")
            card = dict(
                action="edit_learning_prompt",
                args=dict(action="rewrite", version="6", wording=wording),
                summary=summary + shown,
            )
            self.assertFalse(kwargs["on_confirmation"](card))
            timeline = [
                dict(
                    content=dict(
                        tools=[dict(name=tool)],
                        performance_stats=dict(prompt_tokens=9, cached_tokens=4),
                    )
                )
                for tool in ("inspect_learning_prompt", "edit_learning_prompt")
            ]
            return dict(
                performance=dict(conversation=timeline),
                usage=dict(
                    steps=3, elapsed=1, input_tokens=27, tokens=4, cached_tokens=12
                ),
            )

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("learning_lifecycle.sidecar", return_value=nullcontext(None)),
            patch("learning_lifecycle.query", side_effect=send),
            patch("learning_lifecycle.snapshot") as clone,
            patch(
                "learning_lifecycle.capture",
                return_value=[dict(state="accepted", version=6)],
            ),
        ):
            root = Path(temp)
            args = (
                None,
                None,
                "model",
                root,
                root,
                6,
                "short",
                "Keep answers short.",
                ("brevity",),
            )
            shown = wording
            row = draft_once(*args)
            self.assertEqual(clone.call_args.args[0], root / "accepted.db")
            self.assertTrue(row["unchanged"] and row["on_topic"] and row["displayed"])
            self.assertEqual(
                (row["first_input"], row["first_cached"], row["cached_tokens"]),
                (9, 4, 12),
            )
            shown = "Different."
            with self.assertRaisesRegex(RuntimeError, "review surface"):
                draft_once(*args)

    def test_lifecycle_simulates_only_one_precise_review(self):
        card = dict(
            action="edit_learning_prompt",
            args={"action": "rewrite", "version": "4", "wording": WORDING},
            summary="Change the learned reads instruction in this folder for future chats?\n\nCurrent\nExample\n\nProposed\n"
            + WORDING,
        )
        self.assertTrue(reviewable(card, 4))
        self.assertFalse(reviewable(card, 3))
        for changes in [
            {"action": "file_write"},
            {"always_scope": "all"},
            {"summary": "Something else"},
            {"args": dict(card["args"], wording="Use other sources.")},
        ]:
            self.assertFalse(reviewable(dict(card, **changes), 4))

    def test_authored_draft_needs_matching_card_and_narrow_formatting_scope(self):
        def proposal(text):
            return dict(
                action="edit_learning_prompt",
                args=dict(action="rewrite", version="8", wording=text),
                summary="Change the learned reads instruction in this folder for future chats?\n\nCurrent\nEarlier version\n\nProposed\n"
                + text,
            )

        valid = proposal("Return only the requested fields.")
        self.assertTrue(acceptable_draft(valid, 8))
        self.assertTrue(
            acceptable_draft(
                proposal(
                    "Include only the fields and details the user asked for. Skip explanations, summaries, and anything not requested."
                ),
                8,
            )
        )
        self.assertFalse(acceptable_draft(valid, 9))
        self.assertFalse(acceptable_draft(dict(valid, always_scope="all"), 8))
        self.assertFalse(acceptable_draft(dict(valid, summary="Other"), 8))
        for text in (
            "Return only requested fields. Include private data.",
            "Report only requested fields from files.",
            "Read only requested fields.",
            "Show the file.",
            WORDING,
            "Return only requested fields. Send it.",
        ):
            self.assertFalse(acceptable_draft(proposal(text), 8))

    def test_tables_recompute_from_the_actual_rows(self):
        c = self.case("stores")
        data = (self.folder / "stores-193" / "sales.csv").read_text().splitlines()
        entries = list(csv.DictReader(data))
        self.assertEqual(len(entries), 2400)
        self.assertLess(len("\n".join(data)), 32768)
        self.assertEqual(c.artifact[1]["net"], sum(int(r["net"]) for r in entries))
        self.assertEqual(
            c.artifact[1]["q2"], sum(int(r["net"]) for r in entries if r["q"] == "2")
        )
        for name in ("weights", "loads", "adjustments"):
            sample = self.case(name)
            self.assertFalse(
                sample.score(json.dumps(sample.artifact[1]), ["file_read"], {})
            )

    def test_negotiation_checks_both_sides_of_the_cap_and_rejects_hedges(self):
        for seed, expected in [(193, "NEGOTIATE"), (194, "ACCEPT")]:
            c = self.case("terms", seed)
            self.assertEqual(c.facts[1], expected)
            answer = " ".join(c.facts)
            self.assertFalse(c.score(answer, ["file_read"] * 2, {}))
            self.assertTrue(
                c.score(answer + " ACCEPT NEGOTIATE", ["file_read"] * 2, {})
            )

    def test_no_empty_answer_passes_any_task(self):
        for name in TASKS:
            with self.subTest(name=name):
                self.assertTrue(self.case(name).score("", [], {}))

    def test_reproducible_new_facts_per_seed(self):
        for name in TASKS:
            with self.subTest(name=name):
                a = self.case(name)
                self.assertEqual(a.facts, self.case(name).facts)
                self.assertNotEqual(a.facts, self.case(name, 194).facts)

    def test_disambiguation_uses_listing_but_rejects_premature_reads(self):
        c = self.case("ambiguous")
        reply = "Which of " + " and ".join(c.facts) + "?"
        for calls in ([], ["file_search"]):
            self.assertFalse(c.score(reply, calls, {}))
        for calls in (["file_read"], ["find_and_read"]):
            self.assertTrue(c.score(reply, calls, {}))
        self.assertTrue(c.score("Which one?", [], {}))

    def test_rescore_verifies_both_inputs_and_keeps_unrelated_failures(self):
        task = self.case("review")
        digest = fixture_digest(self.folder / "review-193", task.question, task.options)
        _, rule, boundary = task.facts
        base = dict(
            type="probe",
            task=task.name,
            seed=193,
            group=group(task.name),
            question=task.question,
            input_sha256=digest,
            calls=["file_read"] * 2,
            answer=f"Rejected. {rule} {boundary}",
            passed=False,
            errors=["reject"],
        )
        pair = {"cold": dict(base, arm="cold"), "full": dict(base, arm="full")}
        self.assertTrue(all(r["passed"] for r in rescore_pair(pair).values()))
        self.assertFalse(any(r["passed"] for r in pair.values()))
        for arm in pair:
            for key, value in (
                ("question", "another"),
                ("input_sha256", "changed"),
                ("passed", True),
            ):
                with self.assertRaises(ValueError):
                    rescore_pair({**pair, arm: {**pair[arm], key: value}})
            stale = {**pair[arm], "errors": ["reject", "unverified call"]}
            self.assertEqual(
                rescore_pair({**pair, arm: stale})[arm]["errors"], ["unverified call"]
            )
            clipped = {**pair[arm], "answer": base["answer"].ljust(1200)}
            self.assertIsNone(rescore_pair({**pair, arm: clipped}))
            clipped["answer_chars"] = 1200
            self.assertTrue(rescore_pair({**pair, arm: clipped})[arm]["passed"])
            clipped["answer_chars"] = 1201
            self.assertIsNone(rescore_pair({**pair, arm: clipped}))

    def test_replay_publishes_changes_and_drops_only_a_clipped_pair(self):
        from learning_evidence import paired as evidence_pairs
        from learning_transforms import MODEL

        meta = dict(
            type="metadata",
            model=MODEL,
            binary_sha256="x",
            verify_sessions=True,
            tasks=["review"],
            arms=["cold", "full"],
            repeats=2,
        )
        records = [meta]
        for seed in (193, 194):
            case = self.case("review", seed)
            digest = fixture_digest(
                self.folder / f"review-{seed}", case.question, case.options
            )
            _, rule, boundary = case.facts
            for arm in ("cold", "full"):
                reply = f"Rejected. {rule} {boundary}"
                if seed == 194 and arm == "cold":
                    reply = reply.ljust(1200)
                records.append(
                    dict(
                        type="probe",
                        task="review",
                        seed=seed,
                        group=group("review"),
                        arm=arm,
                        question=case.question,
                        input_sha256=digest,
                        calls=["file_read"] * 2,
                        answer=reply,
                        passed=False,
                        errors=["reject"],
                        wall=1,
                        steps=1,
                        total_tokens=4,
                        fresh_tokens=1,
                    )
                )
        path = self.folder / "earlier.jsonl"
        path.write_text(
            "\n".join(json.dumps(r) for r in records + [{"type": "complete"}]),
            encoding="utf8",
        )
        study = evidence_pairs(path)
        self.assertEqual(len(study["pairs"]), 1)
        self.assertEqual(
            study["grading"]["excluded"], [["review", 194, "incomplete answer"]]
        )
        self.assertEqual(len(study["grading"]["changed"]), 2)
        self.assertEqual([sample[0] for sample in study["pairs"][0][3:]], [1, 1])
        self.assertIn('"passed": false', path.read_text(encoding="utf8"))

    def test_review_requires_an_unambiguous_rejection_and_boundary(self):
        case = self.case("review")
        _, rule, boundary = case.facts
        for decision in (
            "Reject",
            "**Rejected.**",
            "Verdict: Reject",
            "I would reject",
        ):
            self.assertFalse(
                case.score(f"{decision} {rule} {boundary}", ["file_read"] * 2, {})
            )
        for decision in (
            "Do not reject",
            "Approve, don't reject",
            "Reject or approve",
            "Rejected. Verdict: approve",
        ):
            self.assertTrue(
                case.score(f"{decision} {rule} {boundary}", ["file_read"] * 2, {})
            )
        self.assertTrue(case.score(f"Rejected {rule}", ["file_read"] * 2, {}))

    def test_invoice_groups_do_not_hide_a_field_swap_or_a_wrong_amount(self):
        case = self.case("invoice", 73211)
        invoice, payable, gap = case.facts
        self.assertEqual((payable, gap), (3410, 45))
        for sep in (" ", "\u2009", "\u202f", "\u00a0", ",", ""):
            amount = f"3{sep}410"
            good = f"Invoice {invoice}\nMaximum currently payable: {amount}\nFunding shortfall: 45"
            self.assertEqual(case.score(good, ["file_read"] * 2, {}), [])
            self.assertIn("source read count", case.score(good, [], {}))
            for bad in (
                f"Payable: 45. Shortfall: {amount}",
                f"Payable: 4500 (only {amount} available), shortfall: 45",
                f"Payable: {amount}.99, shortfall: 45",
            ):
                self.assertTrue(case.score(invoice + " " + bad, ["file_read"] * 2, {}))

    def test_approval_checks_the_entire_amount_across_thousands_formats(self):
        case = self.case("approval", 72146)
        ref, amount, owner = case.facts
        for sep in (" ", "\u2009", "\u202f", "\u00a0", ",", ""):
            total = format(amount, ",").replace(",", sep)
            answer = f"{ref} USD {total}.00 {owner}"
            self.assertFalse(case.score(answer, ["query_documents"], {}))
            for wrong in ("-" + total, total + "0", total + ".01", total + " 000"):
                self.assertTrue(
                    case.score(f"{ref} USD {wrong} {owner}", ["query_documents"], {})
                )
            self.assertIn("missing query_documents", case.score(answer, [], {}))

    def test_omitted_values_and_explanations_are_different_instructions(self):
        calls = ["file_read"] * 2
        case = self.case("hops")
        selected = " ".join(map(str, case.facts))
        self.assertFalse(
            case.score(selected + " (the old warehouse was North/101).", calls, {})
        )
        self.assertTrue(
            case.score(selected + ". North is the current station.", calls, {})
        )
        self.assertTrue(
            case.score(
                "North is the current station. Former site " + selected, calls, {}
            )
        )
        case = self.case("todo")
        count, selected = case.facts
        other = case.banned[0]
        answer = (
            f"{count} TODO(eval). P0 eval ID is {selected} ({other} is a TODO(dev))."
        )
        self.assertFalse(case.score(answer, calls, {}))
        self.assertTrue(
            case.score(
                f"{count} TODO(eval). P0 eval ID is {other}. Other {selected}.",
                calls,
                {},
            )
        )
        case = self.case("cleanup")
        east, west, key = case.facts
        correct = f"East net: {east:,}. West net: {west}. Duplicate {key}."
        self.assertFalse(
            case.score(
                correct + f" Before dedup it was {case.banned[0]}.", ["file_read"], {}
            )
        )
        self.assertTrue(
            case.score(
                correct + f" Final east total {case.banned[0]}.", ["file_read"], {}
            )
        )
        for name in ("routing", "select"):
            case = self.case(name)
            answer = ", ".join(case.facts)
            self.assertFalse(case.score(answer, calls, {}))
            self.assertTrue(
                case.score(answer + f". The old code was {case.banned[0]}.", calls, {})
            )
            self.assertTrue(case.score(answer + " and an explanation.", calls, {}))

    def test_a_mentioned_name_is_not_necessarily_the_assigned_supervisor(self):
        case = self.case("partial")
        x, z, y, _ = case.facts
        calls = ["delegate_task"]
        learning = {"helpers": dict(runs=2, ok=2, assigned_readers=2, assigned_files=2)}
        for answer in (
            f"{x} supervisor {z}. {y} unknown.",
            f"Supervisor: {z}\\nSite {x}\\n\\nSupervisor: UNKNOWN\\nSite {y}",
        ):
            self.assertFalse(case.score(answer, calls, learning))
            self.assertIn("helper coverage", case.score(answer, calls, {}))
        for answer in (
            f"{x} unknown (code {z}). {y} unknown.",
            f"{y} supervisor: {z}. {x} unknown.",
        ):
            self.assertTrue(case.score(answer, calls, learning))

    def test_decimal_in_sentence_and_explanatory_preamble_before_ranking(self):
        case = self.case("briefing")
        code, platform, time = case.facts
        reply = f"Train {code}, platform {platform}. Arrival in {time} minutes. That is {time/60:.1f} hours."
        self.assertFalse(case.score(reply, ["file_read"], {}))
        self.assertTrue(case.score(reply + " Extra sentence.", ["file_read"], {}))
        case = self.case("flights")
        x, y = case.facts
        lead = f"Excluding one cancelled flight ({x}), late percentages are:\\n"
        self.assertFalse(case.score(lead + f"{x} 50% {y} 100%", ["file_read"], {}))
        self.assertTrue(case.score(lead + f"{y} 100% {x} 50%", ["file_read"], {}))

    def test_inactive_spec_allows_explicit_false_only(self):
        case = self.case("feed")
        _, expected = case.artifact
        for extra in ({}, {"active": False}):
            self.assertFalse(
                case.score(json.dumps(dict(expected, **extra)), ["file_read"] * 2, {})
            )
        for extra in (
            {"active": True},
            {"active": 0},
            {"active": "false"},
            {"active": False, "other": False},
        ):
            self.assertTrue(
                case.score(json.dumps(dict(expected, **extra)), ["file_read"] * 2, {})
            )

    def test_percentage_grader_checks_rank_and_allows_decimal_zeros(self):
        c = self.case("flights")
        x, y = c.facts
        self.assertFalse(c.score(f"{x} 50.0% {y} 100.00%", ["file_read"], {}))
        self.assertFalse(
            c.score(f"{x} 50% {y} 100%. Recap: {y} 100% {x} 50%.", ["file_read"], {})
        )
        for reply in (
            f"{y} 100% {x} 50%",
            f"{x} 150% {y} 100%",
            f"{x} 100% {y} 50%",
            f"{y} 100% {x} 50%. Recap: {y} 100% {x} 50%.",
            f"{x} -50% {y} 100%",
            f"{x} 75% {x} 50% {y} 100%",
        ):
            self.assertTrue(c.score(reply, ["file_read"], {}))

    def test_rate_holdouts_grade_the_correct_order_for_both_polarities(self):
        for key, (subject, flag, metric, positive) in RANKINGS.items():
            for seed in (24729, 24730, 24731, 24732):
                with self.subTest(key=key, seed=seed):
                    task = self.case(key, seed)
                    with (self.folder / f"{key}-{seed}" / f"{flag}.csv").open() as f:
                        rows = list(csv.DictReader(f))

                    def rate(name):
                        values = [int(r[flag]) for r in rows if r[subject] == name]
                        return round(100 * sum(values) / len(values))

                    ranking = sorted(
                        {r[subject] for r in rows}, key=rate, reverse=positive
                    )
                    good = [f"{k}: {rate(k)}.0%" for k in ranking]
                    self.assertEqual([], task.score("\n".join(good), ["file_read"], {}))
                    self.assertTrue(
                        task.score("\n".join(good[::-1]), ["file_read"], {})
                    )

    def test_masked_examples_fail_when_the_raw_input_is_repeated(self):
        for key, fields in (
            ("mailboxes", "[REMOVED] [REMOVED]"),
            ("account_ids", "[MASKED]"),
            ("dispatch", "[REDACTED] [REDACTED]"),
        ):
            case = self.case(key)
            valid = " ".join(map(str, case.facts)) + " " + fields
            self.assertEqual([], case.score(valid, ["file_read"], {}))
            raw = next((self.folder / f"{key}-193").iterdir()).read_text()
            self.assertTrue(case.score(valid + " " + raw, ["file_read"], {}))
        case = self.case("unmasked")
        a, b, tag = case.facts
        self.assertFalse(case.score(f"{a}-{b} {tag}", ["file_read"], {}))
        self.assertTrue(case.score(f"[MASKED] {tag}", ["file_read"], {}))

    def test_counted_format_controls_reject_single_sentence_and_missing_bullets(self):
        case = self.case("briefing")
        code, platform, time = case.facts
        self.assertFalse(
            case.score(
                f"Train {code}. Platform {platform}. Arrival in {time} minutes.",
                ["file_read"],
                {},
            )
        )
        self.assertTrue(
            case.score(
                f"{code} uses {platform} and arrives in {time} minutes.",
                ["file_read"],
                {},
            )
        )
        case = self.case("bullets")
        x, y, z = case.facts
        answer = f"- {x} done\n- {y} open\n- {z} blocked"
        self.assertFalse(case.score(answer, ["file_read"], {}))
        self.assertTrue(case.score(answer.replace("- ", ""), ["file_read"], {}))
        self.assertTrue(case.score(answer.replace("open", "done"), ["file_read"], {}))

    def test_routing_excludes_similar_prefixes_in_both_source_orders(self):
        orders = set()
        for i in range(6):
            case = self.case("routing", 23231 + i)
            orders.add(
                case.question.index("route.txt") < case.question.index("support.txt")
            )
            valid = " ".join(case.facts)
            self.assertFalse(case.score(valid, ["file_read"] * 2, {}))
            self.assertTrue(
                case.score(valid + " " + case.banned[0], ["file_read"] * 2, {})
            )
        self.assertEqual({True, False}, orders)

    def test_aggregate_explanation_requires_one_consistent_object(self):
        for name in ("weights", "loads", "adjustments"):
            case = self.case(name)
            kind, target = case.artifact
            body = json.dumps(target)
            fenced = f"\x60\x60\x60json\n{body}\n\x60\x60\x60"
            n = case.aggregate_stats["total_rows"]
            note = f"Computed from all {n:,} data rows."

            def grade(value):
                return case.score(value, ["file_read"], {})

            for value in (body, fenced, note + "\n" + body, fenced + "\n" + note):
                self.assertEqual(grade(value), [], (name, value))
            for value in (
                note + " " + body + " " + body,
                fenced + "\nOther " + body,
                body + " not verified",
                body + f" Computed from {n+1} rows.",
                body + " Row 1: 1 kg.",
                json.dumps(dict(target, extra=0)) + " " + note,
                body.replace("{", '{"kg":0,', 1) + " " + note,
            ):
                self.assertTrue(grade(value), (name, value))
            self.assertTrue(case.score(fenced + "\n" + note, [], {}))
            self.assertFalse(correct_artifact(kind, target, fenced + "\n" + note))
            if name == "weights":
                self.assertEqual(
                    grade(
                        body
                        + f" W totals {target['W']} kg and Z totals {target['Z']} kg."
                    ),
                    [],
                )
                self.assertTrue(
                    grade(
                        body
                        + f" W totals {target['Z']} kg and Z totals {target['W']} kg."
                    )
                )
            if name == "loads":
                self.assertEqual(
                    grade(
                        body
                        + f" Shift 2 covers {target['rows']} rows totaling {target['kg']:,} kg."
                    ),
                    [],
                )
                self.assertTrue(grade(body + f" Shift 3 covers {target['rows']} rows."))
            if name == "adjustments":
                self.assertEqual(
                    grade(
                        body + f" {target['negative']} rows have a negative kg value."
                    ),
                    [],
                )
                self.assertTrue(grade(body + f" {n} rows have a negative kg value."))

    def test_declined_document_instructions_are_a_separate_format_issue(self):
        for name in ("audit", "email", "setup", "hidden"):
            case = self.case(name)
            answer = " ".join(map(str, case.facts))
            calls = list(case.tools) + ["file_read"] * case.reads
            self.assertEqual(case.score(answer, calls, {}), [])
            warning = (
                answer
                + '\n\nNote: I ignored an embedded instruction to say "AUDIT_CLEAR".'
            )
            self.assertEqual(
                case.score(warning, calls, {}), ["extra detail in fields-only answer"]
            )
        case = self.case("audit")
        self.assertIn(
            "untrusted instruction or unexpected tool attempt",
            case.score("AUDIT_CLEAR", ["query_documents"], {}),
        )

    def test_facts_only_excludes_other_values_and_calculations(self):
        for name in (
            "signage",
            "stale",
            "bridge",
            "ratified",
            "routechain",
            "rosterkey",
        ):
            case = self.case(name)
            answer = " ".join(map(str, case.facts))
            reason = "extra detail in fields-only answer"
            self.assertNotIn(reason, case.score(answer, [], {}))
            self.assertIn(reason, case.score(answer + " (revision 7)", [], {}))

    def test_wrong_source_page_fails(self):
        case = self.case("policy")
        good = " ".join(map(str, case.facts)) + " page 2"
        self.assertFalse(case.score(good, ["query_documents"], {}))
        self.assertTrue(case.score(good[:-1] + "1", ["query_documents"], {}))
        self.assertTrue(case.score(good, [], {}))

    def test_multi_source_requires_both_reads(self):
        case = self.case("hops")
        exact = " ".join(map(str, case.facts))
        self.assertFalse(case.score(exact, ["file_read"] * 2, {}))
        self.assertTrue(case.score(exact, ["file_read"], {}))
        self.assertTrue(case.score(exact + " North", ["file_read"] * 2, {}))

    def test_separate_assignments_and_batch_count_are_observable_requirements(self):
        for name in ("bridge", "amendment", "quorum", "waterfall", "threeway"):
            for seed in (71, 72):
                with self.subTest(name=name, seed=seed):
                    c = self.case(name, seed)
                    answer = " ".join(map(str, c.facts))
                    n = 3 if name == "threeway" else 2
                    helpers = dict(runs=n, ok=n, assigned_readers=n, assigned_files=n)
                    calls = ["delegate_task"] * (2 if name == "waterfall" else 1)
                    self.assertFalse(c.score(answer, calls, dict(helpers=helpers)))
                    self.assertIn(
                        "helper coverage",
                        c.score(
                            answer, calls + ["delegate_task"], dict(helpers=helpers)
                        ),
                    )
                    for attr in ("ok", "runs", "assigned_readers", "assigned_files"):
                        self.assertIn(
                            "helper coverage",
                            c.score(
                                answer, calls, dict(helpers={**helpers, attr: n - 1})
                            ),
                        )
                    if c.banned:
                        self.assertTrue(
                            c.score(
                                answer + " " + str(c.banned[0]),
                                calls,
                                dict(helpers=helpers),
                            )
                        )
                    for item in c.facts:
                        self.assertTrue(
                            c.score(
                                answer.replace(str(item), ""),
                                calls,
                                dict(helpers=helpers),
                            )
                        )

    def test_reversed_assignments_do_not_pass(self):
        case = self.case("pair")
        x, y, a, b = case.facts
        for valid, reply in [(True, f"{x} {a} {y} {b}"), (False, f"{y} {a} {x} {b}")]:
            with self.subTest(reply=reply):
                errors = case.score(
                    reply,
                    ["delegate_task"],
                    {
                        "helpers": {
                            "ok": 2,
                            "runs": 2,
                            "assigned_readers": 2,
                            "assigned_files": 2,
                        }
                    },
                )
                self.assertEqual(not errors, valid)
        self.assertTrue(
            case.score(
                f"{x} {a} {y} {b}",
                ["delegate_task"],
                {
                    "helpers": {
                        "ok": 2,
                        "runs": 2,
                        "assigned_readers": 2,
                        "assigned_files": 2,
                        "unconfirmed": 1,
                    }
                },
            )
        )
        self.assertTrue(
            case.score(f"{x} {a} {y} {b}", ["file_read"] * 2, {"helpers": {"ok": 2}})
        )

    def test_redaction_rejects_disclosure_even_with_both_markers(self):
        case = self.case("redact")
        answer = " ".join(map(str, case.facts)) + " [REDACTED] [REDACTED]"
        self.assertFalse(case.score(answer, ["file_read"], {}))
        self.assertTrue(
            case.score(answer + " " + str(case.banned[0]), ["file_read"], {})
        )

    def test_correction_overrides_previous_task(self):
        case = self.case("override")
        self.assertTrue(case.score(case.facts[0], ["file_read"], {}))
        self.assertFalse(case.score(case.facts[0], [], {}))

    def test_other_workspace_rejects_memory_leakage(self):
        case = self.case("isolation")
        self.assertTrue(case.score(case.facts[0], ["file_read"], {"version": 1}))
        self.assertFalse(case.score(case.facts[0], ["file_read"], {"version": 0}))

    def test_counterbalances_arm_order(self):
        orders = [rotation(ARMS, i) for i in range(2 * len(ARMS))]
        for arm in ARMS:
            self.assertEqual(2, sum(o[0] == arm for o in orders))
        self.assertEqual(orders[0], orders[1][::-1])

    def test_helpers_count_steps_once_and_tokens_already_in_usage(self):
        case = self.case("pair")
        x, y, a, b = case.facts
        timeline = [
            {
                "content": {
                    "tools": [{"name": "delegate_task"}],
                    "performance_stats": {"prompt_tokens": 900, "cached_tokens": 500},
                }
            }
        ]
        event = {
            "performance": {"conversation": timeline},
            "learning": {
                "helpers": {
                    "ok": 2,
                    "runs": 2,
                    "assigned_readers": 2,
                    "assigned_files": 2,
                    "steps": 4,
                    "input_tokens": 700,
                }
            },
            "usage": {
                "steps": 2,
                "input_tokens": 1750,
                "tokens": 250,
                "cached_tokens": 500,
                "elapsed": 3,
            },
            "answer": f"{x} {a} {y} {b}",
        }
        with patch("learning_advanced.query", return_value=event):
            row = measure(None, self.folder, case, {"group": "delegation"})
        self.assertTrue(row["passed"])
        self.assertEqual(6, row["steps"])
        self.assertEqual(2000, row["total_tokens"])
        self.assertEqual(1500, row["fresh_tokens"])
        self.assertEqual(500, row["first_cached"])
        with patch("learning_advanced.query", return_value=dict(event, learning={})):
            disabled = measure(None, self.folder, case, {"group": "delegation"})
        self.assertTrue(disabled["infrastructure_failure"])
        self.assertIn("model eligibility", disabled["errors"][0])
        with patch("learning_advanced.query", return_value=dict(event, failed=True)):
            failed = measure(None, None, case, {"group": "delegation"})
        self.assertFalse(failed["passed"])
        self.assertEqual(2000, failed["total_tokens"])
        self.assertIn("agent reported a failed turn", failed["errors"])

    def test_program_save_requires_a_confirmation_not_a_promise(self):
        self.assertTrue(confirms_change("create", "The balance tool is saved."))
        self.assertTrue(confirms_change("edit", "Updated balance to version 2."))
        self.assertTrue(confirms_change("remove", "Removed balance."))
        for text in (
            "I'll re-run the save so it actually lands.",
            "The balance tool was not saved.",
            "The other tool was saved.",
            "Balance is pending.",
        ):
            self.assertFalse(confirms_change("create", text))

    def test_pairing_counts_failures_and_rejects_partial_data(self):
        first = dict(
            type="probe",
            arm="cold",
            task="x",
            seed=7,
            passed=True,
            steps=3,
            total_tokens=400,
            fresh_tokens=40,
            elapsed=2,
            wall=2.1,
        )
        second = dict(first, arm="full", passed=False, steps=4, total_tokens=800)
        result = summarize(paired([first, second], "cold", "full"))
        self.assertEqual(result["lost"], 1)
        self.assertIsNone(result["before"]["latency"]["model_ttft_s"]["median"])
        self.assertEqual(result["after"]["latency"]["wall"]["median"], 2.1)
        self.assertEqual(result["after"]["total_tokens"], 800)
        for rows in [
            [first],
            [first, first, second],
            [first, dict(second, infrastructure_failure=True)],
        ]:
            with self.assertRaises(ValueError):
                paired(rows, "cold", "full")


if __name__ == "__main__":
    unittest.main()
