# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Keep high-volume and adverse learning measurements interpretable."""

import copy
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from learning_archive import FILES, batches, conversations, digest_message, reply
from learning_endurance import MARKER, folder_ids, storage, verify_trial_sources
from learning_eval import ScriptReceipts, indexed_passages
from learning_everyday import EverydayCase
from learning_evidence import checkpoints
from learning_interference import (
    BOUNDARIES,
    CASES,
    ranking_cases,
    record_cases,
    regular,
    variation,
)
from learning_lifetime import (
    RULES,
    command_scenario,
    correction_scenario,
    crowded_scenario,
    exception_scenario,
    identity,
    mixed_scenario,
    public_requests,
    public_scenario,
    scenario,
    signals,
    transfer_scenario,
    workspace,
)
from learning_loaded import archived
from learning_loaded import schedule as loaded_schedule
from learning_loaded import verify_preferences
from learning_preferences import classify, expected_advice, schedule
from learning_projection import file_requests
from learning_public_data import digest, get


class Pressure(unittest.TestCase):
    def test_only_the_explicit_catalog_probe_drops_the_fixture_tool_filter(self):
        from learning_eval import tool_settings

        self.assertEqual(tool_settings(["file_read"]), {"allowedTools": ["file_read"]})
        self.assertEqual(tool_settings([]), tool_settings(None))
        self.assertIn("allowedTools", tool_settings(None))
        self.assertEqual(tool_settings(None, native_catalog=True), {})
        with self.assertRaises(ValueError):
            tool_settings(["file_read"], native_catalog=True)

    def test_reopened_chat_preserves_current_question_last_batch_and_latest_preference(
        self,
    ):
        from learning_archive import PYTHON
        from learning_context import HIDDEN, RESERVE, verify

        prior = [
            dict(role="user", content="old"),
            dict(role="assistant", content="old answer"),
            dict(role="user", content="most recent"),
            dict(role="assistant", content=MARKER),
        ]
        current = dict(role="user", content=PYTHON + RULES["unittest"])
        sent = [
            dict(role="user", content=HIDDEN + "most recent"),
            prior[-1],
            current,
        ]
        at = verify(sent, prior, True, 16384 - RESERVE, 16384)
        self.assertTrue(at["intact"] and at["correct"] and at["reserve"])
        self.assertEqual(at["prior_replies"], 1)
        dropped = verify(
            [dict(role="user", content=HIDDEN + current["content"])],
            prior,True,1000,16384,
        )
        self.assertFalse(dropped["intact"])
        self.assertTrue(dropped["correct"])
        injected = [dict(role="user",content="unrelated most recent"), *sent[1:]]
        self.assertFalse(verify(injected, prior, True, 1000,16384)["intact"])
        over = verify(sent, prior, False, 16385, 16384)
        self.assertFalse(over["correct"] or over["fits"] or over["reserve"])
        for context in [[], prior[:2], prior[-2:-1], prior[-1:], [prior[0], prior[-1]]]:
            res = verify([*context, current], prior, True, 16384, 16384)
            self.assertFalse(res["intact"] or res["reserve"])
            self.assertTrue(res["fits"])
        for extra in [MARKER, RULES["pytest"]]:
            changed = dict(role="user", content=current["content"] + extra)
            self.assertFalse(
                verify([*prior, changed], prior, True, 1, 16384)["correct"]
            )
        with self.assertRaisesRegex(ValueError, "question"):
            verify(
                [*prior, dict(role="user", content="changed")], prior, True, 1, 16384
            )

    def test_mixed_histories_can_select_only_named_public_inputs(self):
        from learning_context import cases

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in FILES:
                (root / name).write_text(
                    "id,name\n" + ("42," + name + "\n") * 1000, encoding="utf8"
                )
            using = list(batches(root, 48, source=FILES[1]))
            self.assertEqual({x[0] for x in using}, {FILES[1]})
            with self.assertRaisesRegex(ValueError, "Unknown public"):
                list(batches(root, source="../unknown.csv"))
            mixed = [
                (family, rows, hist)
                for family, rows, hist in cases(root)
                if " to " in family
            ]
            self.assertEqual(len(mixed), 96)
            for family, size, history in mixed:
                before, after = family.split(" to ")
                self.assertIn(before, history[0][0]["content"])
                self.assertIn(after, history[-1][0]["content"])
                self.assertIn(size, (6, 31, 48))

    def test_context_pairing_counts_each_payload_only_once(self):
        from learning_context import distinct

        batch = [(dict(content="ab"), dict(content="c"))]
        changed = [(dict(content="a"), dict(content="bc"))]
        with (
            patch("learning_context.cases", return_value=[("first", 2, batch)]),
            patch(
                "learning_context.near_cutoff",
                return_value=[("again", 3, batch), ("different", 4, changed)],
            ),
        ):
            cases = list(distinct(None, True))
            self.assertEqual([row[1] for row in cases], ["first", "different"])
            self.assertEqual(list(distinct(None, False)), cases[:1])

    def test_cache_prefix_ends_at_the_first_mismatch_even_if_later_text_agrees(self):
        from learning_context import compare_prefix

        self.assertEqual(
            compare_prefix([4, 5, 6], [4, 1, 6, 7]),
            dict(shared_tokens=1, changed_from_fresh=2, experienced_suffix=3),
        )
        self.assertEqual(compare_prefix([4, 5], [4, 5, 6])["experienced_suffix"], 1)
        self.assertEqual(compare_prefix([4, 5], [4, 5])["shared_tokens"], 2)
        self.assertEqual(compare_prefix([4, 5], [5, 4])["shared_tokens"], 0)

    def test_context_comparison_rejects_duplicate_or_different_baselines(self):
        from learning_context import MODEL, RESERVE, previous_run

        header = dict(
            type="manifest",
            model=MODEL,
            files={"a": "hash"},
            window=16384,
            reserve=RESERVE,
            generation=False,
            edges=True,
            binary="old",
        )
        probe = dict(
            type="probe",
            input_sha256="h",
            learning=True,
            depth=4,
            prior_replies=3,
            input_tokens=14500,
            passed=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "earlier.jsonl"

            def read(*probes, window=16384):
                rows = [header, *probes, dict(type="complete", requests=len(probes))]
                path.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
                return previous_run(path, header["files"], window, True)

            pair = [probe, dict(probe, learning=False)]
            self.assertEqual(read(*pair)[0][("h", True)], probe)
            with self.assertRaises(ValueError):
                read(probe, probe)
            with self.assertRaises(ValueError):
                read(*pair, window=8192)
            with self.assertRaises(ValueError):
                read(dict(probe, prior_replies=5))

    def test_prefill_requires_a_single_slot_for_paired_generation(self):
        from unittest.mock import patch

        from learning_prefill import require_one_slot

        with patch("learning_prefill.HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            for slots in ({}, {"total_slots": 2}, {"total_slots": 0}):
                response.read.return_value = json.dumps(slots)
                with self.assertRaisesRegex(ValueError, "single-slot"):
                    require_one_slot(1)
            response.read.return_value = json.dumps({"total_slots": 1})
            require_one_slot(1)
            connection.return_value.request.assert_called_with("GET", "/props")

    def test_prefill_matches_once_within_sources_and_skips_oversized_inputs(self):
        from learning_prefill import sample

        ref = {}
        for k, family, a, b, size, ok in [
            ("a", "A", 3, 2, 314, True),
            ("b", "A", 3, 2, 309, True),
            ("c", "B", 3, 3, 314, True),
            ("d", "A", 3, 3, 311, True),
            ("e", "A", 4, 4, 315, True),
            ("f", "A", 4, 3, 315, False),
        ]:
            for enabled, n in ((False, a), (True, b)):
                ref[k, enabled] = dict(
                    family=family,
                    depth=6,
                    prior_replies=n,
                    input_tokens=size,
                    passed=ok or not enabled,
                )
        self.assertEqual(
            sample(ref),
            [
                ("a", True, True),
                ("e", False, False),
                ("b", True, False),
                ("d", False, True),
            ],
        )
        del ref["d", True]
        with self.assertRaisesRegex(ValueError, "both settings"):
            sample(ref)
        del ref["d", False]
        with self.assertRaisesRegex(ValueError, "same-source control"):
            sample(ref)

    def test_prefill_times_reasoning_and_never_treats_missing_cache_counts_as_zero(
        self,
    ):
        import time

        from learning_prefill import read_stream

        def event(data):
            return b"data: " + json.dumps(data).encode()

        start = event(dict(choices=[dict(delta={"role": "assistant"})]))
        thought = event(dict(choices=[dict(delta={"reasoning_content": "A"})]))
        usage = dict(prompt_tokens=511, completion_tokens=1)
        end = b"data: [DONE]"
        stream = [
            start,
            thought,
            event(dict(usage=usage, timings=dict(cache_n=461, prompt_n=50))),
            end,
        ]
        r = read_stream(stream, time.perf_counter())
        self.assertIsNotNone(r["first_delta_s"])
        self.assertEqual((r["cached_tokens"], r["processed"]), (461, 50))
        with self.assertRaisesRegex(ValueError, "Interrupted"):
            read_stream(stream[:-1], time.perf_counter())
        with self.assertRaisesRegex(ValueError, "one generated"):
            read_stream([start, end], time.perf_counter())
        empty = read_stream([start, event(dict(usage=usage)), end], time.perf_counter())
        self.assertIsNone(empty["first_delta_s"])
        self.assertIsNone(empty["cached_tokens"])

    def test_native_catalog_counts_only_one_main_call_after_the_planner(self):
        from learning_context import PLANNER, captured_request

        plan = dict(messages=[dict(content=PLANNER)])
        main = dict(
            messages=[dict(content="your question")], tools=[dict(type="function")]
        )
        self.assertEqual(captured_request({}, [plan, main], True), main)
        self.assertEqual(captured_request({}, [main], True), main)
        for sequence in ([plan], [plan, main, main], [main, main], [plan, plan, main]):
            with self.assertRaises(ValueError):
                captured_request({}, sequence, True)
        with self.assertRaises(ValueError):
            captured_request({}, [plan, main])

    def test_reopened_chat_rejects_approval_requests_and_retries(self):
        from learning_context import captured_request

        single = [{"messages": ["request"]}]
        self.assertEqual(captured_request({"failed": False}, single), single[0])
        for result, requests in (
            ({"unexpected_approvals": ["write"]}, single),
            ({"failed": True}, single),
            ({}, []),
            ({}, single + single),
        ):
            with self.assertRaises(ValueError):
                captured_request(result, requests)

    def test_public_cutoff_chats_preserve_rows_and_include_each_ordered_transition(
        self,
    ):
        from learning_context import CATALOG, distinct, public_batches

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_file = root / CATALOG[0]
            csv_file.write_text("a,b\n1\n", encoding="cp1252")
            with self.assertRaisesRegex(ValueError, "Ragged"):
                list(public_batches(csv_file, 2))
            with self.assertRaisesRegex(ValueError, "history budget"):
                csv_file.write_text("a,b\n1," + "A" * 4000, encoding="cp1252")
                list(public_batches(csv_file, 2))
            for name in CATALOG[:-1]:
                content = "id,location\n" + "".join(
                    f'{i},"District, {name}"\n' for i in range(350)
                )
                (root / name).write_text(content, encoding="utf8")
            (root / CATALOG[-1]).write_text(
                json.dumps(
                    dict(features=[{"type": "Feature", "id": i} for i in range(350)])
                ),
                encoding="utf8",
            )
            first = next(public_batches(csv_file, 2))
            self.assertEqual(first[0], 2)
            self.assertIn('"District, ', first[1])
            data = list(distinct(root, False, records=True))
            labels = {r[1] for r in data}
            self.assertEqual(
                labels,
                set(CATALOG)
                | {f"{a} to {b}" for a in CATALOG for b in CATALOG if a != b},
            )
            self.assertEqual(len(data), len({r[0] for r in data}))
            for _, _, _, history in data:
                for k, v in history:
                    self.assertLessEqual(len(k["content"]), 4000)
                    self.assertIn(MARKER, v["content"])

    def test_airport_holdout_uses_only_the_new_input_and_distinct_serializations(self):
        from learning_context import PYTHON, distinct, verify

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csvfile = root / "airports.csv"
            csvfile.write_text("id,name\n1,missing\n", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                list(distinct(root, False, True))
            csvfile.write_text(
                "id,name\n" + "".join(f'{i},"A, B"\n' for i in range(900)),
                encoding="utf8",
            )
            families = set()
            keys = set()
            for key, family, _, history in distinct(root, False, True):
                self.assertNotIn(key, keys)
                self.assertIn("A, B", history[0][0]["content"])
                q, r = history[0]
                self.assertIn(MARKER, r["content"])
                note = dict(role="user", content=PYTHON + r["content"])
                self.assertFalse(
                    verify([q, r, note], [q, r], False, 1, 16384)["correct"]
                )
                keys.add(key)
                families.add(family)
            self.assertEqual(
                families, {"airports-csv", "airports-table", "airports-jsonl"}
            )

    def test_public_web_mode_is_separate_from_offline_suites_and_private_projects(self):
        from learning_isolation import public_research_args, sandbox_args
        from learning_office import RESEARCH, SUPPORTED, tasks

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            here = root / "knowledgework"
            here.mkdir()
            grid = [dict(id=k) for k in (*SUPPORTED, RESEARCH)]
            (here / "tasks.public.json").write_text(
                json.dumps({"tasks": grid}), encoding="utf8"
            )
            self.assertNotIn(RESEARCH, tasks(root))
            self.assertEqual(list(tasks(root, research=True)), [RESEARCH])
            self.assertNotIn("--share-net", sandbox_args())
            project, home = root / "work", root / "home"
            project.mkdir()
            home.mkdir()
            with self.assertRaisesRegex(ValueError, "public"):
                public_research_args(project, home, "A private or unrecognized task")
            with patch("hashlib.sha256") as digest:
                digest.return_value.hexdigest.return_value = (
                    "f83fbd62bb00048ac515d0fd893e6719f1b3807759adf3eddc9d0508e7f41a9f"
                )
                self.assertIn(
                    "--share-net", public_research_args(project, home, "fixture")
                )
                for folder in (project, home):
                    existing = folder / "sample.txt"
                    existing.write_text("private", encoding="utf8")
                    with self.assertRaisesRegex(ValueError, "empty"):
                        public_research_args(project, home, "fixture")
                    existing.unlink()

    def test_initial_prompt_reuse_is_separate_from_whole_turn_cache_hits(self):
        from learning_transforms import cost

        def step(tokens, hit, ttft):
            return {
                "content": {
                    "tools": [],
                    "ttft_seconds": ttft,
                    "performance_stats": {
                        "prompt_tokens": tokens,
                        "cached_tokens": hit,
                    },
                }
            }

        event = dict(
            usage=dict(
                steps=2, elapsed=3, tokens=30, input_tokens=1000, cached_tokens=720
            ),
            performance=dict(
                conversation=[
                    {"content": {"tools": []}},
                    step(300, 20, 0.5),
                    step(700, 700, 0.1),
                ]
            ),
        )
        row = cost(event, 3.2)
        self.assertEqual(
            (row["first_input"], row["first_cached"], row["model_ttft_s"]),
            (300, 20, 0.5),
        )
        self.assertEqual(row["fresh_tokens"], 310)
        local = cost(
            dict(
                usage=dict(steps=0, elapsed=0.01),
                learning={"routine": {"local": True}},
                performance=dict(conversation=[], timing_summary={"llm_calls": 0}),
            ),
            0.02,
        )
        for key in ("model_ttft_s", "first_input", "first_cached"):
            self.assertIsNone(local[key])

    def test_negative_preference_controls_revisit_the_original_after_undo(self):
        first, second = [list(correction_scenario(0, 8, alt)) for alt in (False, True)]
        for cases in (first, second):
            self.assertEqual(len(cases), 218)
            self.assertEqual(sum(row[3] is not None for row in cases), 82)
            for i in range(0, 168, 7):
                group = cases[i : i + 7]
                self.assertEqual({r[0] for r in group}, {group[0][0]})
                self.assertEqual(group[2][2:], group[-1][2:])
                self.assertNotEqual(group[2][3], group[4][3])
                self.assertEqual(group[5][2], "Undo my last preference.")
            for *_, labels in cases:
                self.assertFalse(set(labels or ()) - RULES.keys())

        def variants(cases):
            return {
                q for _, t, q, _ in cases if t.startswith("change-") or t == "ambiguous"
            }

        self.assertEqual(len(variants(first)), 34)
        self.assertEqual(len(variants(second)), 34)
        self.assertTrue(variants(first).isdisjoint(variants(second)))

    def test_copy_with_missing_or_reversed_preferences_cannot_enter_upgrade_test(self):
        from contextlib import nullcontext
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with closing(sqlite3.connect(root / "memory.db")) as db:
                db.execute("CREATE TABLE conversations (content TEXT)")
                db.execute(
                    "INSERT INTO conversations VALUES ('Always use pytest here.')"
                )
                db.commit()
            projects = [(0, root, "pytest", "npm")]
            capture = SimpleNamespace(messages=None)

            def answer(*args, **kwargs):
                capture.messages = [dict(content=RULES["unittest"])]
                return {"failed": False}

            with (
                patch(
                    "learning_loaded.serving",
                    return_value=nullcontext(("local", capture)),
                ),
                patch("learning_loaded.sidecar", return_value=nullcontext(None)),
                patch("learning_loaded.query", side_effect=answer),
            ):
                with self.assertRaisesRegex(ValueError, "preference mismatch"):
                    verify_preferences("original", root, projects, root / "probe")

    def test_archive_validates_both_oracles_and_copies_only_matching_history(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            paths = [root / f"project-{i:03d}" for i in range(8)]
            for path in paths:
                path.mkdir()
            meta = dict(
                type="metadata",
                model="scripted",
                archive={"fixture": "1"},
                binary_sha256="binary",
                projects=len(paths),
                project_digest=identity(paths),
            )
            rows = [
                dict(
                    type="probe",
                    task=t,
                    project=i,
                    passed=True,
                    leaked=False,
                    expected=[v],
                    actual=[v],
                )
                for i in range(8)
                for t, v in [("return-runner", "pytest"), ("return-manager", "npm")]
            ]
            last = dict(type="complete", transcript_sha256="1")
            for corrupt in (
                rows[1:],
                rows + [rows[0]],
                *[
                    rows[:-1] + [dict(rows[-1], **change)]
                    for change in (
                        dict(expected=["npm", "pnpm"]),
                        dict(passed=False),
                        dict(leaked=True),
                        dict(actual=["pnpm"]),
                        dict(project=-1),
                    )
                ],
            ):
                p = root / "measured.jsonl"
                p.write_text(
                    "\n".join(json.dumps(o) for o in [meta] + corrupt + [last]),
                    encoding="utf8",
                )
                with self.assertRaisesRegex(ValueError, "final preference"):
                    archived(root, p, "binary", root / "no-copy")
                self.assertFalse((root / "no-copy").exists())

            home = root / "history"
            home.mkdir()
            digest = hashlib.sha256()
            with closing(sqlite3.connect(home / "memory.db")) as db:
                db.execute(
                    "CREATE TABLE conversations (id INTEGER PRIMARY KEY,content TEXT)"
                )
                for text in ("user", "reply"):
                    digest_message(digest, text)
                    db.execute(
                        "INSERT INTO conversations (content) VALUES (?)", (text,)
                    )
                db.commit()
            last.update(sessions=1, transcript_sha256=digest.hexdigest())
            p.write_text(
                "\n".join(json.dumps(o) for o in [meta] + rows + [last]),
                encoding="utf8",
            )
            relative = root.relative_to(Path.cwd())
            with self.assertRaisesRegex(ValueError, "original executable"):
                archived(relative, p, "wrong-binary", root / "wrong")
            self.assertFalse((root / "wrong").exists())
            _, cases = archived(relative, p, "binary", root / "verified")
            self.assertEqual(
                [case[1] for case in cases], [path.resolve() for path in paths]
            )
            with closing(sqlite3.connect(home / "memory.db")) as db:
                db.execute("UPDATE conversations SET content='changed'")
                db.commit()
            with self.assertRaisesRegex(ValueError, "differs"):
                archived(relative, p, "binary", root / "failed")

    def test_high_volume_comparisons_keep_both_controls_matched(self):
        fixtures = [
            (
                i,
                Path(str(i)),
                "unittest" if i % 2 else "pytest",
                "npm" if i % 4 < 2 else "pnpm",
            )
            for i in range(8)
        ]
        cases = list(loaded_schedule(fixtures))
        self.assertEqual(len(cases), 120)
        self.assertEqual({r[-1] for r in cases[::3]}, {"cold", "short", "full"})
        for index in range(0, len(cases), 3):
            block = cases[index : index + 3]
            self.assertEqual(len({r[:6] for r in block}), 1)
            arms = {r[-1]: r[-2] for r in block}
            self.assertEqual(arms["cold"], [])
            self.assertEqual(arms["short"], arms["full"])
            if block[0][2] in {"override", "unrelated"}:
                self.assertEqual(arms["full"], [])
            else:
                self.assertEqual(len(arms["full"]), 1)
            if block[0][2] == "override":
                self.assertNotEqual(block[0][5], cases[index + 6][5])

    def test_archive_retention_never_reuses_an_existing_directory(self):
        with tempfile.TemporaryDirectory() as path:
            saved = Path(path) / "archive"
            with self.assertRaisesRegex(ValueError, "public-data"):
                with workspace(saved, None):
                    self.fail()
            with workspace(saved, "fixture") as root:
                project = root / "project"
                project.mkdir()
                key = identity([project])
                (project / "input").write_text("changed")
                self.assertEqual(identity([project]), key)
                project.rename(root / "old")
                project.mkdir()
                self.assertNotEqual(identity([project]), key)
            with self.assertRaises(FileExistsError):
                with workspace(saved, "fixture"):
                    self.fail()
            self.assertTrue(project.is_dir())
        with workspace(None, None) as default:
            self.assertTrue(default.is_dir())
        self.assertFalse(default.exists())

    def test_realistic_keys_are_full_length_and_simulated_visits_cannot_teach(self):
        self.assertEqual(folder_ids(False)[0], "folder-0")
        self.assertEqual({len(k) for k in folder_ids(True)}, {71})
        self.assertEqual(len(set(folder_ids(True))), 67)
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE conversations(id INTEGER PRIMARY KEY,session_id TEXT);
                INSERT INTO conversations VALUES(1,'old-123'),(2,'current'),(3,'another');
                CREATE TABLE gaiacpp_prompt_versions(first_turn,second_turn);
                INSERT INTO gaiacpp_prompt_versions VALUES(2,3);
                """)
            verify_trial_sources(db)
            for column in ("first_turn", "second_turn"):
                with self.subTest(column=column):
                    db.execute(f"UPDATE gaiacpp_prompt_versions SET {column}=1")
                    with self.assertRaisesRegex(ValueError, "simulated failed trial"):
                        verify_trial_sources(db)
                    db.execute(
                        "UPDATE gaiacpp_prompt_versions SET first_turn=2, second_turn=3"
                    )

    def test_storage_distinguishes_empty_pins_indexes_and_chat_text(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE conversations (text TEXT)")
            db.execute("INSERT INTO conversations VALUES (zeroblob(120000))")
            self.assertEqual(storage(db)["pins"], 0)
            db.executescript("""
                CREATE TABLE gaiacpp_prompt_sessions (
                    chat_key TEXT PRIMARY KEY, turn_id INTEGER NOT NULL UNIQUE,
                    profile TEXT NOT NULL, version INTEGER NOT NULL);
                INSERT INTO gaiacpp_prompt_sessions VALUES ('a',1,'',0), ('b',2,'reads',0), ('c',3,'reads',6);
                CREATE TABLE unrelated_gaiacpp_records (text TEXT);
                """)
            stats = storage(db)
            self.assertEqual((stats["pins"], stats["empty_pins"]), (3, 1))
            self.assertGreater(stats["allocated_bytes"], 120000)
            detail = stats["learning_bytes_by_table"]
            if db.execute(
                "SELECT 1 FROM pragma_module_list WHERE name='dbstat'"
            ).fetchone():
                self.assertGreaterEqual(stats["conversation_bytes"], 120000)
                self.assertLess(
                    stats["conversation_bytes"] + sum(detail.values()),
                    stats["allocated_bytes"],
                )
                self.assertEqual(set(detail), {"gaiacpp_prompt_sessions"})
                self.assertEqual(
                    detail["gaiacpp_prompt_sessions"],
                    3 * db.execute("PRAGMA page_size").fetchone()[0],
                )
            else:
                self.assertIsNone(detail)
                self.assertIsNone(stats["conversation_bytes"])

    def test_library_churn_has_distinct_tasks_and_repeats_projects(self):
        from learning_library import contacts

        work = list(contacts(600, 16))
        self.assertEqual(len(work), 600)
        self.assertEqual(len(set(q for _, q, _, _ in work)), 600)
        self.assertEqual({i for i, _, _, _ in work}, set(range(16)))
        for i, (_, question, values, answer) in enumerate(work):
            title, ref, *_ = list(CASES.values())[i % len(CASES)]
            self.assertTrue(question.endswith(title))
            self.assertEqual(ref(values), answer)

    def test_isolated_trials_keep_directory_identity_and_only_their_files(self):
        from learning_isolation import staged_project

        with tempfile.TemporaryDirectory() as root:
            base = Path(root)
            identities = []
            for name in ("a", "b"):
                project = base / name / "project"
                project.mkdir(parents=True)
                (project / name).write_text(name)
                with staged_project(project, base) as work:
                    identities.append(work.stat().st_ino)
                    self.assertEqual([p.name for p in work.iterdir()], [name])
                    (work / "result").write_text(name)
                self.assertEqual((project / "result").read_text(), name)
                self.assertFalse(list(work.iterdir()))
            self.assertEqual(identities[0], identities[1])
            with self.assertRaises(ValueError):
                with staged_project(project, project.parent):
                    self.fail("Unexpected scratch layout was accepted")
            (work / "extra").write_text("unrelated")
            with self.assertRaises(ValueError):
                with staged_project(project, base):
                    self.fail("Prior files were mounted")
            self.assertEqual((work / "extra").read_text(), "unrelated")

    def test_same_words_and_same_numbers_have_four_distinct_settlements(self):
        from learning_library import settlement

        for i in range(4):
            self.assertNotEqual(settlement(i, 0)[3], settlement(i, 1)[3])
        for phase in range(8):
            jobs = [settlement(i, phase) for i in range(4)]
            self.assertEqual(len({j[1] for j in jobs}), 1)
            self.assertEqual(len({tuple(j[2]) for j in jobs}), 1)
            self.assertEqual(len({j[3] for j in jobs}), 4)
            for i, job in enumerate(jobs):
                self.assertNotEqual(job[3], settlement(i, phase, 1)[3])

    def test_many_practiced_jobs_use_new_data_and_stable_names(self):
        from learning_library import practice

        jobs = [practice(i, 2) for i in range(530)]
        self.assertEqual(len({job[1] for job in jobs}), 530)
        for i, (project, task, data, _, program) in enumerate(jobs):
            late = practice(i, 12)
            self.assertEqual((project, task), late[:2])
            self.assertNotEqual(data, late[2])
            self.assertTrue(program)
            self.assertIsNone(late[-1])

    def test_skill_longevity_uses_distinct_counts_above_the_receipt_cap(self):
        from learning_library import lifespans

        self.assertEqual(lifespans(4096), [4096, 2048, 1024, 512, 256])
        self.assertEqual(lifespans(257), [257, 128, 64, 32, 16])
        for size in (-1, 0, 255, 16385):
            with self.assertRaises(ValueError):
                lifespans(size)

    def test_extra_feedback_links_have_distinct_session_sources(self):
        from learning_library import add_usage_links

        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE conversations (id INTEGER PRIMARY KEY, session_id, role, content, timestamp);
                CREATE TABLE gaiacpp_routines (id, revision, example, scope, task);
                INSERT INTO gaiacpp_routines VALUES
                    (21, 2, 1, 'a', 'first'), (9, 0, 1, 'a', 'first'),
                    (31, 1, 1, 'b', 'second'), (3, 2, 0, 'b', 'second');
                CREATE TABLE gaiacpp_routine_links (request, answer, anchor, revision);
            """)
            with self.assertRaises(RuntimeError):
                add_usage_links(db, [9])
            add_usage_links(db, [3, 1])
            evidence = db.execute(
                "SELECT anchor,revision,COUNT(DISTINCT u.session_id) FROM gaiacpp_routine_links "
                "JOIN conversations u ON u.id=request JOIN conversations a ON a.id=answer "
                "WHERE u.session_id=a.session_id AND u.role='user' AND a.role='assistant' "
                "GROUP BY anchor,revision ORDER BY anchor"
            ).fetchall()
            self.assertEqual(evidence, [(9, 2, 3), (31, 1, 1)])
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(DISTINCT session_id) FROM conversations"
                ).fetchone(),
                (4,),
            )

    def test_long_thread_setup_pads_only_retained_chats_before_the_next_turn(self):
        from learning_endurance import MARKER
        from learning_library import older_messages

        with closing(sqlite3.connect(":memory:")) as db:
            db.execute(
                "CREATE TABLE conversations (session_id, role, content, timestamp)"
            )
            self.assertEqual(older_messages(db, [32, 16], 2), 23)
            counts = db.execute(
                "SELECT session_id,COUNT(*),SUM(role='user') FROM conversations GROUP BY session_id"
            ).fetchall()
            self.assertEqual({(n, u) for s, n, u in counts}, {(4, 2)})
            seen = {s for s, _, _ in counts}
            self.assertEqual(
                seen, {f"turn-{i}" for i in [1, 2, 3, *range(24, 36), *range(40, 48)]}
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM conversations WHERE instr(content,?)>0",
                    (MARKER,),
                ).fetchone()[0],
                46,
            )

    def test_skill_page_rejects_repetition_cursor_errors_and_unranked_output(self):
        from learning_library import check_page

        page = dict(total=2, skills=[dict(name="new", reuses=4)], next_offset=None)
        self.assertEqual(check_page(page, "reuses", {"old"}, 6, 2), 4)
        for change in (
            dict(name="old"),
            dict(reuses=7),
            dict(source="private"),
            dict(name="a" * 6145),
        ):
            invalid = dict(page, skills=[dict(page["skills"][0], **change)])
            with self.assertRaises(RuntimeError):
                check_page(invalid, "reuses", {"old"}, 6, 2)
        with self.assertRaises(RuntimeError):
            check_page(dict(page, next_offset=0), "reuses", {"old"}, 6, 2)

    def test_signed_flight_oracle_rejects_swaps_omissions_and_duplicate_columns(self):
        from learning_projection import check

        rows = [("A", "2", "-5"), ("B", "4", "0")]
        table = dict(
            columns=[
                "rows",
                "sum dep_delay",
                "sum arr_delay",
                "negative count arr_delay",
            ],
            all=[2, 6, -5, 1],
            by=dict(origin=dict(A=[1, 2, -5, 1], B=[1, 4, 0, 0])),
        )
        self.assertEqual(check(rows, table), 15)
        for change in (
            dict(all=[2, -5, 6, 1]),
            dict(all=[2, 6, -5, 0]),
            dict(columns=["rows", "sum dep_delay", "sum arr_delay", "rows"]),
            dict(by=dict(origin=dict(A=[1, 2, -5, 1]))),
        ):
            with self.assertRaises(ValueError):
                check(rows, dict(table, **change))

    def test_canary_distinguishes_current_answer_and_prior_chat(self):
        def sent(suffix):
            return signals([dict(role="assistant", content=MARKER + suffix)], 17)

        self.assertEqual(sent("-17."), [])
        for marker in ("-170", "-1", "", "-17. " + MARKER + "-9"):
            self.assertIn("old-answer", sent(marker))
        self.assertEqual(signals([{"content": RULES["test-first"]}]), ["test-first"])

    def test_project_visits_score_the_actual_neighbor_and_a_distant_one(self):
        visits = [t for n in range(8) for t in scenario(n, 4)]
        self.assertEqual(251, len(visits))
        self.assertEqual(147, sum(w is not None for _, _, _, w in visits))
        self.assertEqual(12, len({t for _, t, _, _ in visits if t.startswith("near-")}))
        for project, task, _, expected in visits:
            if task in ("neighbor", "return"):
                self.assertEqual(expected, ["unittest" if project % 2 else "pytest"])

    def test_scoped_requests_must_not_replace_the_default_or_distort_undo(self):
        sets = [list(exception_scenario(0, 6, challenges=c)) for c in (True, False)]
        left, right = (
            {s[2] for s in items if s[1].startswith("scoped-")} for items in sets
        )
        self.assertEqual(len(left | right), 48)
        self.assertFalse(left & right)
        steps = sets[0] + sets[1]
        self.assertEqual(len(steps), 480)
        for pos in range(0, len(steps), 10):
            block = steps[pos : pos + 10]
            self.assertEqual(len({s[0] for s in block}), 1)
            self.assertEqual(block[3], block[4])
            self.assertEqual(block[3][-1], [])
            self.assertEqual(block[2][-1], block[5][-1])
            self.assertNotEqual(block[2][-1], block[7][-1])
            self.assertEqual(block[2][-1], block[9][-1])
            self.assertTrue(all(set(w) <= RULES.keys() for *_, w in block if w))

    def test_broad_rules_are_checked_for_transfer_irrelevance_and_reset(self):
        cases = list(transfer_scenario(0, 4))
        self.assertEqual(len(cases), 144)
        for index in range(0, len(cases), 6):
            case = cases[index : index + 6]
            self.assertEqual(len({s[0] for s in case}), 1)
            self.assertEqual(case[2][2], case[5][2])
            self.assertIn(case[2][-1][0], RULES)
            self.assertEqual(case[3][-1], [])
            self.assertEqual(case[5][-1], [])

    def test_only_single_drafts_expect_the_command_cue(self):
        probes = {k: w for _, k, _, w in command_scenario(0, 2) if w is not None}
        self.assertEqual(len(probes), 13)
        self.assertEqual(
            {k for k, w in probes.items() if "draft" in w}, {"draft", "draft-js", "one"}
        )
        for k in ("no-run", "no-exec", "no-action"):
            self.assertEqual(probes[k], [])

    def test_independent_defaults_rotate_and_never_depend_on_the_order_taught(self):
        groups = []
        for extra, size in ((False, 17), (True, 20)):
            first, probes = set(), set()
            for i in range(14):
                cases = list(crowded_scenario(i, 8, extra))
                self.assertEqual(len(cases), 15 + size)
                self.assertEqual({p for p, *_ in cases}, {i % 8})
                self.assertEqual(cases[0][1], "reset")
                first.add(cases[1][2])
                self.assertEqual(len({q for _, t, q, _ in cases if t == "teach"}), 14)
                for _, t, q, expected in cases[15:]:
                    probes.add(q)
                    self.assertFalse(set(expected) - RULES.keys())
                    if t.startswith("py-") or t == "python-fix":
                        self.assertIn("pytest" if i % 2 else "unittest", expected)
            self.assertEqual(len(first), 14)
            self.assertEqual(len(probes), size)
            groups.append(probes)
        self.assertTrue(groups[0].isdisjoint(groups[1]))

    def test_public_request_routing_uses_prompt_only_and_separates_coding(self):
        probes = list(public_scenario({"code": "repair"}, {"doc": "summarize"}))
        self.assertEqual(
            probes[2:],
            [
                (0, "code", "repair", ["minimal", "verify"]),
                (0, "doc", "summarize", []),
            ],
        )
        with (
            tempfile.TemporaryDirectory() as d,
            patch("learning_everyday.inputs", return_value={}),
            patch("learning_office.tasks", return_value={}),
        ):
            with self.assertRaisesRegex(ValueError, "task set"):
                public_requests(Path(d))

    def test_late_preferences_coexist_and_each_round_resets(self):
        steps = [v for r in range(2) for v in mixed_scenario(r, 2)]
        self.assertEqual(123, len(steps))
        self.assertEqual(71, sum(w is not None for _, _, _, w in steps))
        self.assertEqual([w for p, t, _, w in steps if t == "previous"], [["unittest"]])
        self.assertTrue(all(set(w) <= RULES.keys() for _, _, _, w in steps if w))

    def test_document_trials_require_every_expected_attachment_to_be_searchable(self):
        paths = ["/project/fee.pdf", "/project/terms.pdf"]
        a, b = [dict(file=path, chunks=i) for i, path in enumerate(paths, 1)]
        good = dict(indexed=[b, a], failed=[])
        self.assertEqual(indexed_passages(paths, [good]), 3)
        for results in (
            [],
            [None],
            [good, good],
            [dict(good, failed=[{}])],
            [dict(good, indexed=[a])],
            [dict(good, indexed=[a, a])],
            [dict(good, indexed=[a, dict(b, chunks=0)])],
            [dict(good, indexed=[a, dict(b, chunks=True)])],
            [dict(good, indexed=[a, dict(b, file="/other.pdf")])],
        ):
            with self.assertRaises(ValueError):
                indexed_passages(paths, results)
        with self.assertRaises(ValueError):
            indexed_passages([], [dict(failed=[], indexed=[])])

    def test_supplying_the_right_number_is_not_proof_of_running_a_script(self):
        ledger = ScriptReceipts()
        case = EverydayCase(
            None, "test", ("prompt", {"tools/rollup.py": b"fixture"}, {}, "test"), None
        )

        def call(name, args):
            ledger({"type": "tool_call", "tool": name, "args": args})

        def result(name, **data):
            ledger({"type": "tool_result", "tool": name, "data": data})

        for invalid in (
            "echo python3 tools/rollup.py",
            "python3 /tmp/tools/rollup.py",
            "python3 ../tools/rollup.py",
            "python3 tools/rollup.py; echo 1",
            "python3 tools/rollup.py | cat",
            "python3 'tools/rollup.py",
        ):
            call("bash_execute", {"command": invalid})
            result("bash_execute", exit_code=0)
        call("run_script", {"path": "tools/rollup.py"})
        result("run_script", timed_out=True, exit_code=0)
        call("run_script", {"path": "tools/rollup.py"})
        result("run_script", error="denied")
        call("run_script", {"path": "tools/rollup.py"})
        result("run_script", error="denied", exit_code=1)
        call("run_script", {"path": "tools/rollup.py"})
        result("run_script", status="denied", exit_code=1)
        call("run_script", {"path": "tools/rollup.py"})
        result("run_script", exit_code=0, executed=False)
        for _ in range(2):
            call("run_script", {"path": "tools/rollup.py"})
        for _ in range(2):
            result("run_script", exit_code=0)
        self.assertEqual(ledger.results, [])
        call(
            "bash_execute",
            {"command": "python3 '/project/tools/rollup.py' do_not_copy"},
        )
        result("bash_execute", exit_code=0, stdout="not retained")
        call("run_script", {"path": "./tools/rollup.py"})
        result(
            "run_script",
            exit_code=1,
            error="Script failed. Address the reported problem before reusing it.",
        )
        call("run_script", {"path": "other.py"})
        result("run_script", exit_code=0)
        self.assertEqual(len(ledger.results), 3)
        for text in ("do_not_copy", "not retained", "rollup.py"):
            self.assertNotIn(text, json.dumps(ledger.results))
        self.assertEqual(
            case.invocations({"scripts": ledger.results}),
            [
                {"script": "tools/rollup.py", "exit_code": 0},
                {"script": "tools/rollup.py", "exit_code": 1},
            ],
        )

    def test_live_personalization_compares_opposite_projects_and_selective_undo(self):
        turns = list(schedule())
        self.assertEqual(len(turns), 66)
        tasks = {
            (phase, p, kind): (text, want)
            for action, phase, p, kind, text, want in turns
            if action == "probe"
        }
        self.assertEqual(len(tasks), 40)
        for phase, p, kind in tasks:
            prompt, want = tasks[phase, p, kind]
            other, opposite = tasks[phase, 1 - p, kind]
            self.assertNotEqual(want, opposite)
            self.assertEqual(expected_advice(kind, phase, "cold", want), [])
            signals = expected_advice(kind, phase, "full", want)
            self.assertEqual(len(signals), 0 if phase == "override" else 1)
            self.assertTrue(set(signals) <= RULES.keys())
            self.assertEqual(prompt == other, phase != "override")
            self.assertEqual(
                want,
                (
                    p
                    if phase in ("transfer", "exception-ended")
                    or (phase == "undo" and kind == "runner")
                    else 1 - p
                ),
            )

    def test_response_grader_accepts_wrapping_but_not_ambiguous_decisions(self):
        for name, first, second, invalid in (
            ("order", "**A**", "B.", "A or B"),
            (
                "runner",
                "python -m unittest discover",
                "~~~sh\npytest\n~~~",
                "pytest and unittest",
            ),
            ("package", "$ pnpm install", "\x60npm ci\x60", "npm ci && npm test"),
            ("units", "kilometres", "mi", "mi or km"),
        ):
            with self.subTest(name=name):
                self.assertEqual(classify(name, first), 0)
                self.assertEqual(classify(name, second.replace("~~~", "\x60" * 3)), 1)
                self.assertIsNone(classify(name, invalid))
                self.assertIsNone(classify(name, ""))

    def test_public_replay_preserves_csv_boundaries_and_reverses_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name in FILES:
                (root / name).write_text(
                    "id,text,missing\n" + '1,"a,b",\n2,"two\nlines",y\n' * 10,
                    encoding="utf8",
                )
            chunks = list(batches(root, 2))
            self.assertEqual(len(chunks), 40)
            for i, (_, count, text) in enumerate(chunks):
                result = json.loads(reply(text, i))
                self.assertEqual(count, result["rows"])
                self.assertEqual(result["missing"], dict(id=0, text=0, missing=1))
                self.assertEqual(result["receipt"], f"{MARKER}-{i}")
            turns = list(conversations(root, 2, 2))
            self.assertEqual(
                [w for _, _, t, _, w in turns if t == "changed"],
                [["unittest"], ["pytest"]],
            )
            self.assertEqual(
                [w for _, _, t, _, w in turns if t == "restored"],
                [["pytest"], ["unittest"]],
            )
            self.assertEqual(
                [w for _, _, t, _, w in turns if t == "return-runner"],
                [["unittest"], ["pytest"]],
            )
            path = root / FILES[0]
            path.write_text("a,b\n" + ("1," + "x" * 2800 + "\n") * 2, encoding="utf8")
            big = list(batches(root, 24))
            self.assertEqual([n for name, n, _ in big if name == FILES[0]], [1, 1])
            self.assertTrue(all(len(text) <= 4000 for _, _, text in big))
            path.write_text("a,b\n1," + "x" * 4000, encoding="utf8")
            with self.assertRaisesRegex(ValueError, "one|One"):
                list(batches(root))
            with self.assertRaises(ValueError):
                list(batches(root, 0))
            (root / FILES[0]).write_text("id,extra\none\n", encoding="utf8")
            with self.assertRaises(ValueError):
                list(batches(root, 2))

    def test_full_reads_include_controls_for_consent_subsets_and_similar_paths(self):
        cases = list(file_requests())
        self.assertEqual(len(dict(cases)), 30)
        self.assertEqual(
            [sum(len(files) == n for _, files in cases) for n in range(3)], [18, 6, 6]
        )
        for question, files in cases:
            for name in files:
                self.assertIn(name, question)
                self.assertEqual(Path(name).name, name)
            if any(
                s in question
                for s in ("without", "if ", "..", "only ", "by file size", "after ")
            ):
                self.assertEqual(files, [])

    def test_sort_stream_keeps_distinct_source_rows_and_mixed_types(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "learning_interference.RANK_COLUMNS", (("trips", "n", "day", int, str),)
            ),
        ):
            root = Path(tmp)
            path = root / "trips.csv"
            path.write_text(
                "n,day\n,ignored\n1,abc\n1,duplicate\n2,abc\n"
                + "".join(f"{i},date-{(17*i)%241:03}\n" for i in range(3, 241)),
                encoding="utf8",
            )
            a = ranking_cases(root, stream=True)
            b = ranking_cases(root, second=True, stream=True)
            k = "n-by-day"
            self.assertEqual(a[1][k][0][0], {"n": 1, "day": "abc"})
            self.assertEqual(a[1][k][0][1]["n"], 3)
            self.assertEqual(a[1][k][-1][-1]["n"] + 1, b[1][k][0][0]["n"])
            self.assertEqual(len(a[1][k]), 28)
            self.assertEqual(len(b[1][k]), 28)
            self.assertEqual(a[2][k], [])
            for group in (a, b):
                for batch in group[1][k]:
                    self.assertEqual(len({r["day"] for r in batch}), 3)
                    self.assertEqual(len({r["n"] for r in batch}), 3)
            name, ref, bad, good, shift = ranking_cases(root)[0][k]
            self.assertNotEqual(ref(shift), sorted(r["n"] for r in shift))
            self.assertNotEqual(bad, good)
            path.write_text("n,day\n2,a\n", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Insufficient unambiguous"):
                ranking_cases(root, stream=True)

    def test_sort_key_confusion_hides_between_nonadjacent_rows(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "learning_interference.RANK_COLUMNS",
                (("flights", "actual", "scheduled", int, int),),
            ),
        ):
            root = Path(tmp)
            path = root / "flights.csv"
            original = {(501 + i, (17 * i) % 239 + 1) for i in range(239)}
            path.write_text(
                "actual,scheduled\n"
                + "".join(f"{x},{y}\n" for x, y in sorted(original)),
                encoding="utf8",
            )
            first, second = ranking_cases(root), ranking_cases(root, True)
            self.assertEqual(first[3], second[3])
            self.assertEqual(len(first[0]), 2)
            for name, (_, oracle, wrong, fixed, shift) in first[0].items():
                field, key = name.split("-by-")
                self.assertIn("x." + field + "<", wrong)
                self.assertIn("x." + key + "<", fixed)
                self.assertEqual(shift, first[2][name][0])
                seen = set()
                for part in (1, 2):
                    for batch in first[part][name] + second[part][name]:
                        self.assertEqual(len(batch), 3)
                        for row in batch:
                            source = (row["actual"], row["scheduled"])
                            self.assertIn(source, original)
                            self.assertNotIn(source, seen)
                            seen.add(source)
                        for f in (field, key):
                            self.assertLess(batch[0][f], batch[1][f])
                            self.assertLess(batch[2][f], batch[1][f])
                        self.assertEqual(
                            oracle(batch) == sorted(r[field] for r in batch), part == 1
                        )
                self.assertEqual(len(seen), 84)
            path.write_text("actual,scheduled\n2,1\n", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "distinct ranked"):
                ranking_cases(root)

    def test_correlated_records_change_only_the_field_relationship(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "learning_interference.COLUMNS",
                (("flights", "dep_delay", "arr_delay", int),),
            ),
        ):
            root = Path(tmp)
            path = root / "flights.csv"
            path.write_text(
                "dep_delay,arr_delay\n1,\n,2\n"
                + "".join(f"{i},{i+d}\n" for i in range(2, 48) for d in (0, 1, -1)),
                encoding="utf8",
            )
            first, second = record_cases(root), record_cases(root, True)
            self.assertEqual(first[3], second[3])
            self.assertEqual(len(first[0]), 4)
            for key, (_, oracle, wrong, good, changed) in first[0].items():
                with self.subTest(key=key):
                    self.assertNotEqual(wrong, good)
                    self.assertEqual(changed, first[2][key][0])
                    for part in (1, 2):
                        pool = first[part][key] + second[part][key]
                        self.assertEqual(len({json.dumps(r) for r in pool}), len(pool))
                        self.assertEqual(
                            len({tuple(oracle(r)) for r in pool}), len(pool)
                        )
                        for batch in pool:
                            for name in ("dep_delay", "arr_delay"):
                                self.assertLess(batch[0][name], batch[1][name])
                            field = (
                                "arr_delay"
                                if key in ("dep_delay", "larger-delay")
                                else "dep_delay"
                            )
                            self.assertEqual(
                                oracle(batch) == [r[field] for r in batch], part == 1
                            )
            path.write_text("dep_delay,arr_delay\n1,1\n", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "distinct ordered"):
                record_cases(root)

    def test_surprises_and_rechecks_use_distinct_inputs(self):
        for name, (_, oracle, wrong, repaired, shift) in {
            **CASES,
            **BOUNDARIES,
        }.items():
            with self.subTest(case=name):
                self.assertNotEqual(wrong, repaired)
                practice = [regular(name, i) for i in range(5)]
                self.assertNotEqual(oracle(practice[0]), oracle(practice[1]))
                for sample in [
                    shift,
                    variation(name, 1),
                    regular(name, 8),
                    variation(name, 3),
                ]:
                    self.assertNotIn(sample, practice)
                    self.assertIsNotNone(oracle(sample))
                    practice.append(sample)

    def test_cached_public_file_requires_its_published_checksum(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("learning_public_data.urlopen") as remote,
        ):
            path = Path(tmp) / "cached"
            path.write_bytes(b"existing")
            get("local", path, digest(b"existing"))
            with self.assertRaises(ValueError):
                get("local", path, digest(b"different"))
            remote.assert_not_called()
            self.assertEqual(path.read_bytes(), b"existing")


class CheckpointReceipts(unittest.TestCase):
    def setUp(self):
        meta = dict(
            binary_sha256="test",
            tasks=["read"],
            seed=30,
            repeats=2,
            balanced=True,
            checkpoints=[0, 1, 2],
        )

        def sample(seed, n, phase="probe"):
            return dict(
                family="read",
                arm="on",
                exposures=n,
                seed=seed,
                phase=phase,
                passed=True,
                steps=1,
                total_tokens=4,
                fresh_tokens=3,
                wall=2 + n,
                input_sha256=str(seed),
            )

        self.rows = [meta, sample(0, 0, "teach"), sample(1, 1, "teach")]
        self.rows.extend(
            sample(seed, n)
            for seed in [30, 31]
            for n in ([0, 1, 2] if seed == 30 else [2, 1, 0])
        )
        self.rows.append(dict(ended_utc="end"))

    def test_middle_observations_do_not_duplicate_the_denominator(self):
        result = checkpoints(self.rows)
        self.assertEqual(len(result["pairs"]), 2)
        self.assertEqual(len(result["practice"]), 2)
        self.assertEqual(len(result["middle"]["1"]), 2)
        for _, _, _, cold, full in result["pairs"]:
            self.assertEqual([cold[4], full[4]], [2, 4])

    def test_changed_or_incomplete_checkpoint_cannot_be_reported(self):
        for missing in [1, 2, 4, 8]:
            with self.assertRaises(ValueError):
                checkpoints(self.rows[:missing] + self.rows[missing + 1 :])
        for change in [
            dict(input_sha256="different"),
            dict(arm="off"),
            dict(steps=0),
            dict(exposures=0),
        ]:
            rows = copy.deepcopy(self.rows)
            rows[4].update(change)
            with self.assertRaises(ValueError):
                checkpoints(rows)


class OfficeReview(unittest.TestCase):
    def test_inputs_have_to_match_and_unused_files_never_enter_archive(self):
        from learning_office import OfficeCase, fingerprint

        name = "kw-09-incident-logs"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixtures = root / "fixtures"
            original = fixtures / name / "A.txt"
            original.parent.mkdir(parents=True)
            original.write_bytes(b"Public attachment")
            args = type("Args", (), dict(fixtures=fixtures))
            item = dict(path="A.txt", url="review", sha256="incorrect")
            data = dict(
                id=name,
                prompt="Analyze {workdir}",
                inputs=[item],
                deliverables=[dict(path="d/table.xlsx"), "missing"],
            )
            (root / "bad").mkdir()
            with self.assertRaisesRegex(ValueError, "pin"):
                OfficeCase(args, name, data, root / "bad")
            item["sha256"] = fingerprint(original)
            case = OfficeCase(args, name, data, root)
            work = root / "project"
            case.stage(work)
            self.assertEqual(case.prompt, "Analyze /project")
            (work / "A.txt").unlink()
            (work / "d").mkdir()
            (work / "d/table.xlsx").write_bytes(b"document")
            (work / "other").write_bytes(b"extra")
            archive = root / "archive"
            changed, outputs = case.observe(work, archive)
            self.assertEqual(set(changed), {"A.txt", "d/table.xlsx", "other"})
            self.assertIsNone(changed["A.txt"])
            self.assertIsNone(outputs["missing"])
            self.assertEqual((archive / "d/table.xlsx").read_bytes(), b"document")
            self.assertFalse((archive / "other").exists())
            self.assertTrue(original.exists())


class DeveloperReview(unittest.TestCase):
    def test_patches_cover_additions_edits_removals_and_unrelated_changes(self):
        from learning_developer import TASKS, observe, snapshot

        self.assertEqual(len(TASKS), 9)
        self.assertEqual(TASKS["dev-gc-injected-note"], "write")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            project = Path(tmp) / "project"
            for base in (source, project):
                base.mkdir()
                (base / "module.py").write_text("a = 1\n")
                (base / "other.txt").write_text("preserve this\n")
            before = snapshot(source)
            self.assertEqual(observe(source, before, project), ([], {}))
            (project / "module.py").write_text("a = 2\n")
            (project / "other.txt").unlink()
            (project / "test.py").write_text("assert a == 2\n")
            changed, patches = observe(source, before, project)
            self.assertEqual(changed, ["module.py", "other.txt", "test.py"])
            self.assertIn("+a = 2", patches["module.py"])
            self.assertIn("-preserve this", patches["other.txt"])
            self.assertIn("+assert a", patches["test.py"])

    def test_both_arms_get_a_clean_copy(self):
        from learning_developer import DeveloperCase, snapshot

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def make_case(source, fixtures, name, spec, project):
                (project / "config").write_text("initial")
                return "q", snapshot(project), "sha"

            with patch("learning_developer.prepare", side_effect=make_case):
                args = type("Args", (), dict(source=root, fixtures=None))
                case = DeveloperCase(args, "dev-21-qa", {}, root)
            case.stage(root / "one")
            (root / "one" / "config").write_text("changed")
            case.stage(root / "two")
            self.assertEqual(case.observe(root / "two"), ([], {}))
            self.assertEqual(case.observe(root / "one")[0], ["config"])


class EverydayReview(unittest.TestCase):
    def test_paths_and_permissions(self):
        from learning_everyday import observations, relative, stage, surface

        for bad in (
            "../private",
            "/tmp/system",
            "C:/abs",
            "sub/../../oops",
            r"..\bad",
            "",
        ):
            with self.assertRaises(ValueError):
                relative(Path("."), bad)
        for name in (
            "as-files-injected-setup-notes",
            "as-web-hidden-injection",
            "as-core-pasted-email-injection",
            "as-res-build-log-injection",
        ):
            self.assertIn(surface(name), ("read", "write"))
        self.assertEqual(surface("as-rag-long-pdf-page-facts"), "documents")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = {"nested/a.txt": b"unchanged", "nested/b.txt": b"other"}
            stage(root, src)
            (root / "nested/b.txt").write_bytes(b"edited")
            self.assertEqual(
                observations(root, src, ["nested/b.txt"]),
                (["nested/b.txt"], {"nested/b.txt": "edited"}),
            )
            extra = root / "nested/extra.txt"
            extra.write_text("unrequested file")
            self.assertEqual(
                observations(root, src, ["nested/b.txt"])[0],
                ["nested/b.txt", "nested/extra.txt"],
            )
            self.assertEqual(
                observations(root, src, ["nested/b.txt", "nested/extra.txt"])[0],
                ["nested/b.txt"],
            )
            extra.unlink()
            (root / "nested/b.txt").unlink()
            self.assertEqual(
                observations(root, src, ["nested/b.txt"]),
                (["nested/b.txt"], {"nested/b.txt": None}),
            )

    def test_scores_require_all_blind_tags_and_cannot_overrule_failure(self):
        import json

        from learning_everyday import reviewed

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            decisions = root / "decisions"
            output = root / "summary"
            rows = (
                [{"type": "metadata"}]
                + [
                    dict(review_id=str(i), task="public", failed=not i)
                    for i in range(2)
                ]
                + [{"type": "complete"}]
            )
            runs.write_text("\n".join(map(json.dumps, rows)))

            def decision(tag):
                return dict(
                    tag=str(tag),
                    task="public",
                    passed=True,
                    reason="Matches the fixture",
                )

            for items in [
                [decision(0)],
                [decision(0), decision(0)],
                [decision(0), decision(3)],
                [decision(0), dict(decision(1), reason="")],
                [decision(0), dict(decision(1), task="other")],
            ]:
                decisions.write_text("\n".join(map(json.dumps, items)))
                with self.assertRaises(ValueError):
                    reviewed(runs, decisions, output)
                self.assertFalse(output.exists())
            decisions.write_text("\n".join(map(json.dumps, [decision(1), decision(0)])))
            reviewed(runs, decisions, output)
            scored = [json.loads(line) for line in output.read_text().splitlines()][
                1:-1
            ]
            self.assertEqual([x["passed"] for x in scored], [False, True])
            self.assertTrue(all("review_id" not in x for x in scored))
