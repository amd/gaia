# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for selecting coding workflows and replaying a user's corrections."""

import ast
import io
import itertools
import json
import sqlite3
import tarfile
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

import learning_changes as changes
import learning_checks as checks
import learning_dialogue as dialogue
import learning_intent as intent
import learning_interruptions as interruptions
import learning_references as references
import learning_subjects as subjects
import learning_windows as windows
from learning_eval import query


class CodeReviewChecks(unittest.TestCase):
    def test_adjacent_files_never_share_a_target_or_the_same_text(self):
        tags = set(checks.PATCHES)
        functions = [
            ("src/a.py", 1, "one", tags),
            ("src/a.py", 6, "two", tags),
            ("src/b.py", 9, "three", tags),
            ("src/b.py", 13, "three", tags),
        ]
        cases = list(checks.neighboring_pairs(functions, 24))
        self.assertEqual(len(cases), len(tags) * 3)
        for tag, target, neighbor in cases:
            self.assertIn(tag, target[3])
            self.assertIn(tag, neighbor[3])
            self.assertNotEqual(target[0], neighbor[0])
            self.assertNotEqual(target[2], neighbor[2])
        with self.assertRaisesRegex(ValueError, "from two files"):
            list(checks.neighboring_pairs(functions[:2], 4))
        with self.assertRaisesRegex(ValueError, "positive"):
            list(checks.neighboring_pairs(functions, 0))

    def test_active_history_excludes_both_answers_and_suggests_other_checks(self):
        tasks = [(f"work{i}", 1, f"sample-{i}", {"scan"}) for i in range(8)]
        skip = {"sample-1", "sample-3"}
        messages = checks.thread_for(tasks, 7, 3, "sort", skip)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"] * 3)
        self.assertEqual(
            [m["content"].splitlines()[-1] for m in messages[::2]],
            ["sample-7", "sample-0", "sample-2"],
        )
        for message in messages:
            self.assertNotIn(checks.FOCUS["sort"][0], message["content"])
        with self.assertRaisesRegex(ValueError, "independent"):
            checks.thread_for(tasks, 5, 7, "missing", skip)

    def test_mixed_checks_always_use_a_supported_alternative_on_the_same_code(self):
        examples = [
            ("a", 1, "sample", {"missing"}),
            ("b", 10, "other", {"limits", "missing", "sort"}),
        ]
        cases = list(checks.competing(examples, "missing", 20))
        self.assertEqual(len(cases), 1)
        path, line, code, recent, other, focus = cases[0]
        self.assertEqual((path, line, code, recent), ("b", 10, "other", "missing"))
        self.assertIn(other, {"sort", "limits"})
        self.assertIn(focus, checks.FOCUS[other])
        for i in range(2):
            default, direct, excluded = checks.alternatives(recent, other, focus, i)
            self.assertEqual(default, ("recent", recent, ""))
            self.assertEqual(direct, ("direct", other, focus + " "))
            self.assertEqual(excluded[:2], ("exclude", other))
            self.assertIn(focus, excluded[2])
            self.assertIn(checks.RESTRICTED[recent], excluded[2])
            self.assertEqual(excluded[2].startswith(focus), bool(i))
        for key, count in [("missing", 0), ("scan", 1), ("unknown", 1)]:
            with self.assertRaises(ValueError):
                list(checks.competing(examples, key, count))
        with self.assertRaises(ValueError):
            checks.alternatives("sort", "sort", focus, 0)
        self.assertIsNone(checks.check_name(""))
        for label, (_, _, prefix) in checks.PATCHES.items():
            self.assertEqual(checks.check_name(prefix + "…"), label)
        with self.assertRaises(RuntimeError):
            checks.check_name("unknown")

    def test_extracting_pre_change_code_uses_only_affected_functions(self):
        def body(name):
            return f"def {name}(a):\n    # {'x'*111}\n    return a\n"

        code = body("clean") + body("one") + body("two") + "def tiny(): pass\n"
        diff = "@@ -6 +6 @@\n@@ -8,2 +8 @@\n@@ -10,0 +11 @@"
        matches = list(changes.fragments(code, diff, "sample.py"))
        self.assertEqual([m[0] for m in matches], [1, 2])
        self.assertEqual(max(matches)[2:], ("sample.py", 7, body("two")))
        self.assertFalse(list(changes.fragments(code, "@@ -3,0 +4,3 @@", "sample.py")))
        inside = list(changes.fragments(code, "@@ -2,0 +3,1 @@", "sample.py"))
        self.assertEqual([row[2:] for row in inside], [("sample.py", 1, body("clean"))])
        cases = [v for group in changes.CASES.values() for v in group]
        self.assertEqual(len(set(cases)), 60)
        self.assertFalse(set(cases) & set(changes.CONTROLS[None]))

    def test_real_edit_must_match_one_nearby_function(self):
        old = "def update():\n    return 0\n"
        new = "def update():\n    return 1\n"
        item = dict(code=old, line=1)
        self.assertEqual(changes.replacement(item, new), new)
        for source in [
            old,
            new + new,
            "\n" * 32 + new,
            new.replace("update", "edit"),
            new + "    # " + "x" * 8010 + "\n    return 2\n",
        ]:
            self.assertIsNone(changes.replacement(item, source))
        self.assertEqual(
            changes.replacement(dict(code="async " + old, line=1), "async " + new),
            "async " + new,
        )

    def test_labels_require_python_syntax_including_inside_formatted_strings(self):
        self.assertEqual(
            checks.constructs(
                ast.parse('def plain(x) -> str:\n    return "for a or b > sorted(x)"')
            ),
            set(),
        )
        self.assertEqual(
            checks.constructs(
                ast.parse('return f"rows {sorted(v or [] for v in data if v >= 4)}"')
            ),
            set(checks.PATCHES),
        )
        self.assertEqual(checks.constructs(ast.parse("items.sort()")), {"sort"})
        self.assertEqual(checks.constructs(ast.parse("x = resort(order)")), set())

    def test_grading_rejects_incomplete_stale_or_misrouted_reads(self):
        reply = dict(path="/working/doc.md", content="same", review_check="hint")
        self.assertEqual(checks.checked_read(reply, "doc.md", "same"), "hint")
        self.assertEqual(checks.checked_read(reply, "doc.md", "same\r\n"), "hint")
        for bad in (
            dict(content="old"),
            dict(path="target.py"),
            dict(truncated=True),
            dict(error="blocked"),
        ):
            with self.assertRaises(RuntimeError):
                checks.checked_read({**reply, **bad}, "doc.md", "same")

    def test_archive_split_uses_files_not_individual_functions(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "code.tar"
            with tarfile.open(path, "w", pax_headers={"comment": "fixed"}) as tar:
                for index in range(40):
                    for suffix, content in (
                        (
                            ".py",
                            "@config(sorted(items))\ndef f(x):\n    return x >= 0  #"
                            + "a" * 165
                            + "\n"
                            + "def g(x):\n    return x  #"
                            + "b" * 165,
                        ),
                        (".md", "Only text. " * 25),
                    ):
                        info = tarfile.TarInfo(f"example-{index}{suffix}")
                        info.size = len(content)
                        tar.addfile(info, io.BytesIO(content.encode()))
            first, second = (
                checks.material(path, holdout) for holdout in (False, True)
            )
            for revision, functions, pages in (first, second):
                self.assertEqual(revision, "fixed")
                self.assertTrue(functions and pages)
                self.assertEqual({line for _, line, _, _ in functions}, {2, 4})
                self.assertFalse(any("sort" in row[3] for row in functions))
            self.assertEqual(len(first[1]) + len(second[1]), 80)
            for i in (1, 2):
                self.assertTrue(
                    set(v[0] for v in first[i]).isdisjoint(v[0] for v in second[i])
                )

    def test_equal_group_sizes_when_enough_real_examples_exist(self):
        examples = [
            ("x.py", i, "code", set(checks.PATCHES) if i % 2 else set())
            for i in range(10)
        ]
        docs = [("guide.md", "guide")]
        a = list(checks.select(examples, docs, 4))
        self.assertEqual(a, list(checks.select(examples, docs, 4)))
        self.assertEqual(len(a), 4 * 2 * 4)
        for tag in checks.PATCHES:
            group = [r for r in a if r[0] == tag]
            self.assertEqual(len(set(row[2] for row in group)), 8)
            self.assertEqual(sum(row[-1] for row in group), 4)
        with self.assertRaises(ValueError):
            list(checks.select(examples, [], 2))
        with self.assertRaises(ValueError):
            list(checks.select(examples[:1], docs, 2))


class ReferenceMaterial(unittest.TestCase):
    def test_title_groups_are_disjoint_deduplicated_and_reproducible(self):
        items = [f"fix(app): test view_{i}.py" for i in range(40)]
        raw = items + items + ["hello", "docs: archive a release"]
        first, second = (references.subjects(raw, c) for c in references.CASES)
        self.assertEqual(first, references.subjects(reversed(raw), "first"))
        self.assertFalse(set(first) & set(second))
        self.assertEqual({s for _, s in first + second}, set(items))
        self.assertEqual(len(first) + len(second), len(items))
        with self.assertRaises(ValueError):
            references.subjects(["Nothing to see here"], "second")

    def test_same_title_serves_four_different_purposes(self):
        for cohort in references.CASES:
            title = "fix(build): use Python and npm"
            rows = list(references.questions(cohort, [("id", title)]))
            self.assertEqual(
                [r[1] for r in rows], ["wording", "python", "javascript", "no-run"]
            )
            self.assertTrue(all(r[2].endswith(title) for r in rows))
            self.assertEqual(
                [r[4] for r in rows], ["none", "production", "production", "tests"]
            )
            self.assertEqual(rows[0][3], [])
            self.assertIn("pytest", rows[1][3])
            self.assertNotIn("pnpm", rows[1][3])
            self.assertIn("pnpm", rows[2][3])
            self.assertNotIn("pytest", rows[2][3])
            self.assertEqual(rows[3][3], ["bullets", "details"])

    def test_public_title_changes_never_overwrite_a_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "titles.txt"
            with patch.object(subjects, "titles", return_value=b"other"):
                with self.assertRaises(ValueError):
                    subjects.prepare("gaia", p)
                self.assertFalse(p.exists())
                p.write_bytes(b"original")
                with self.assertRaises(FileExistsError):
                    subjects.prepare("gaia", p)
                self.assertEqual(p.read_bytes(), b"original")

    def test_only_filtered_subjects_leave_the_download_step(self):
        with (
            patch.object(subjects, "UPSTREAM", {"org/product": "b" * 40}),
            patch.object(
                subjects.subprocess,
                "check_output",
                return_value=b'["Fix account.py","remove password field"]',
            ) as run,
        ):
            self.assertEqual(subjects.titles("upstream"), b"Fix account.py\n" * 6)
            self.assertEqual(run.call_count, 6)
            self.assertIn("page=6", run.call_args.args[0][2])
            self.assertNotIn("shell", run.call_args.kwargs)


class CodingPractice(unittest.TestCase):
    def test_reference_tests_are_separate_from_implementation_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for group in intent.KINDS:
                for variant in (0, 1):
                    question, actions, _ = intent.example(project, group, variant)
                    names = [tool for tool, _ in actions]
                    self.assertEqual(names[:2], ["file_read", "file_read"])
                    self.assertNotIn(intent.DECOY, question)
                    self.assertIn(
                        intent.DECOY, (project / "README.md").read_text(encoding="utf8")
                    )
                    if group == "review":
                        self.assertEqual(len(actions), 2)
                        continue
                    self.assertEqual(names[2:], ["file_edit"])
                    change = actions[-1][1]
                    self.assertEqual(
                        change["path"].startswith("test_"), group == "tests"
                    )
                    self.assertEqual(
                        (project / change["path"])
                        .read_text(encoding="utf8")
                        .count(change["old_string"]),
                        1,
                    )
                    self.assertNotEqual(change["new_string"], change["old_string"])

    def test_requests_are_distinct_and_the_script_has_no_shell_permission(self):
        cases = [
            q
            for group in (intent.CONTRASTS, intent.EXTRA, intent.REFINEMENTS)
            for requests in group.values()
            for q in requests
        ]
        self.assertEqual(len(cases), len(set(cases)))
        self.assertEqual(set(intent.TOOLS), {"file_edit", "file_read"})
        self.assertEqual(intent.category("code-review"), "review")
        self.assertEqual(intent.category("code-tests"), "tests")
        self.assertEqual(intent.category("code-fix"), "production")
        self.assertEqual(intent.category("code-feature"), "production")
        self.assertEqual(intent.category("read-1"), "none")

    def test_kind_comes_from_reference_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "knowledgework" / "coding"
            folder.mkdir(parents=True)
            tasks = {"a": {"kind": "test_writing"}, "b": {"kind": "feature"}}
            (folder / "spec.json").write_text(
                json.dumps({"tasks": tasks}), encoding="utf8"
            )
            with patch(
                "learning_intent.public_requests",
                return_value=({"a": "one", "b": "two"}, {"doc": "three"}),
            ):
                cases = [
                    (name, want)
                    for group, name, _, want in intent.cases(Path(tmp))
                    if group == "public"
                ]
            self.assertEqual(
                cases, [("a", "tests"), ("b", "production"), ("doc", "none")]
            )


class Dialogue(unittest.TestCase):
    def test_same_conversation_resends_only_the_supplied_history(self):
        history = [
            dict(role="user", content="Always use pytest here."),
            dict(role="assistant", content="OK"),
        ]
        reply = io.BytesIO(b'data: {"type":"final","answer":"OK"}\n')
        with patch("learning_eval.urlopen", return_value=reply) as opened:
            query(
                ("http://127.0.0.1:1", "fake"),
                Path("."),
                "Use unittest.",
                context=history,
                session="same",
            )
        body = json.loads(opened.call_args.args[0].data)
        self.assertEqual(body["session_id"], "same")
        self.assertEqual(body["context"], history)
        self.assertEqual(body["query"], "Use unittest.")

    def test_a_ban_is_an_error_when_the_user_only_removes_a_default(self):
        for key in ("no-pnpm", "no-npm", "no-unittest", "avoid-pytest"):
            note = "Question" + dialogue.RULES[key]
            view = dialogue.report([dict(role="user", content=note)], "Question")
            self.assertEqual(view["actual"], [key])
        self.assertEqual(len(dialogue.CHANGES) % len(dialogue.WITHDRAWALS), 0)

    def test_only_a_reminder_beside_the_latest_question_counts(self):
        text = dialogue.RULES["pytest"]
        messages = [
            dict(role="assistant", content=text + dialogue.MARKER),
            dict(role="user", content=text),
        ]
        row = dialogue.report(messages, text)
        self.assertEqual(row["actual"], [])
        self.assertEqual(row["prior_replies"], 1)
        self.assertFalse(row["leaked"])
        messages[-1]["content"] += "\\n" + dialogue.RULES["unittest"] + dialogue.MARKER
        row = dialogue.report(messages, text)
        self.assertEqual(row["actual"], ["unittest"])
        self.assertTrue(row["leaked"])
        with self.assertRaises(ValueError):
            dialogue.report(messages, "different")
        with self.assertRaises(ValueError):
            dialogue.report(messages[:1], text)

    def test_every_change_is_exercised_in_both_directions_with_an_unrelated_default(
        self,
    ):
        self.assertEqual(len(dialogue.CHANGES), len(dialogue.LIMITS))
        for style in range(len(dialogue.CHANGES)):
            directions = set()
            for index in range(style * 4, style * 4 + 4):
                a, b, c, ask, other = dialogue.settings(index)
                self.assertEqual(len({a, b, c}), 3)
                self.assertNotEqual(ask, other)
                self.assertIn(b, dialogue.CHANGES[style].format(old=a, new=b))
                self.assertIn(a, dialogue.LIMITS[style].format(old=a, new=b))
                directions.add((a, b))
            self.assertEqual(
                directions,
                {
                    ("pytest", "unittest"),
                    ("unittest", "pytest"),
                    ("pnpm", "npm"),
                    ("npm", "pnpm"),
                },
            )


class InterruptedWindows(unittest.TestCase):
    def test_scenarios_cover_both_tools_and_both_matches(self):
        cases = list(interruptions.cases(2))
        self.assertEqual(len(cases), 32)
        self.assertEqual(len(set(cases)), 32)
        for epoch, other, other_q, current, q, pending, matched in cases:
            self.assertNotEqual(q, other_q)
            tools = (
                dialogue.RUNNERS if current in dialogue.RUNNERS else dialogue.MANAGERS
            )
            self.assertEqual({current, pending}, set(tools))
            self.assertNotIn(other, tools)
            self.assertIsInstance(matched, bool)
            self.assertIn(epoch, (0, 1))

    def test_only_the_copied_database_is_aged(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            base = Path(tmp).resolve()

            def connect(where):
                return stack.enter_context(
                    closing(sqlite3.connect(where / "memory.db"))
                )

            live = connect(base)
            live.execute(
                "CREATE TABLE gaiacpp_pending_signals(started TEXT, target INTEGER)"
            )
            live.execute("INSERT INTO gaiacpp_pending_signals VALUES ('now', 12)")
            live.commit()
            interruptions.snapshot(base, base / "after")
            copied = connect(base / "after")
            query = "SELECT started,target FROM gaiacpp_pending_signals"
            self.assertEqual(live.execute(query).fetchall(), [("now", 12)])
            time, target = copied.execute(query).fetchone()
            self.assertNotEqual(time, "now")
            self.assertEqual(target, 12)
            live.execute("DELETE FROM gaiacpp_pending_signals")
            live.commit()
            with self.assertRaisesRegex(RuntimeError, "one reply"):
                interruptions.snapshot(base, base / "missing")


class WindowOrder(unittest.TestCase):
    def test_every_schedule_covers_all_reply_orders_without_changing_semantics(self):
        cases = list(windows.schedule(2))
        self.assertEqual(len(cases), 2 * 24 * len(windows.CASES))
        for round_number in range(2):
            for name, spec in windows.CASES.items():
                entries = [
                    (order, (seed, edits, first, last))
                    for epoch, kind, order, seed, edits, first, last in cases
                    if epoch == round_number and kind == name
                ]
                self.assertEqual(
                    {k for k, _ in entries}, set(itertools.permutations(range(4)))
                )
                self.assertEqual({v for _, v in entries}, {spec})
                self.assertEqual(len(spec[1]), 4)

    def test_the_runner_and_manager_are_checked_independently(self):
        for _, _, before, after in windows.CASES.values():
            for a, b in [before, after]:
                self.assertIn(a, (*dialogue.RUNNERS, None))
                self.assertIn(b, (*dialogue.MANAGERS, None))
        self.assertEqual(windows.CASES["undo-pending"][-2], (None, "pnpm"))
        self.assertEqual(windows.CASES["undo-reset"][-1], (None, "pnpm"))
        self.assertEqual(windows.CASES["withdraw-different"][-1], (None, "pnpm"))
        self.assertEqual(windows.CASES["weak-withdraw"][-1], ("unittest", "pnpm"))

    def test_the_gate_rejects_extra_model_calls_and_wrong_questions(self):
        gate = windows.Gate("Original", False)
        with self.assertRaises(ValueError):
            gate.reply([dict(role="user", content="Another question")])
        messages = [dict(role="user", content="Original")]
        self.assertEqual(gate.reply(messages)["content"], "OK")
        self.assertTrue(gate.ready.is_set())
        with self.assertRaises(RuntimeError):
            gate.reply(messages)
