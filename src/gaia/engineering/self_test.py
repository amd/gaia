# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run a fixed set of synthetic GAIA scenarios on a clean source export."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, replace
from pathlib import Path

from gaia import developer_mode
from gaia.engineering import checks, visual
from gaia.engineering.candidate import export_tree
from gaia.engineering.check_runner import (
    CASES,
    MAIL_READ_CONTRACT,
    UI_TEST,
)
from gaia.engineering.findings import Finding, Findings
from gaia.engineering.isolation import (
    isolated_profile,
    temporary_directory,
    while_enabled,
)
from gaia.engineering.repairs import ID, Repairs
from gaia.engineering.repository import repository_lock
from gaia.engineering.store import atomic_json, private_directory, read_job

SUITES = ("quick", "ui", "all")


def regression(finding: Finding, scenes=()) -> str:
    if finding.area in CASES:
        return (
            f"An assertion in {CASES[finding.area]} failed on the clean source. "
            "Read this suite and its implementation first. Fix the implementation. "
            "Leave this suite unchanged and add a separate focused regression."
        )
    # The worker receives a pointer into public source, never an image, DOM
    # value, raw test name or exception. Even the viewport comes from the host.
    where = {
        "developer": "Advanced settings at 1280x800.",
        "chat": "Desktop chat at 1280x800.",
        "phone": "Mobile chat at 390x844.",
    }
    signals = {
        "heading": "The center of #developer-mode-title is off screen or covered after scrolling it into view.",
        "composer": "At the bottom of .messages-scroll the last reply must end above the visible .composer.",
        "layout": "A visible control or message extends past the viewport or cuts off its text.",
        "keyboard": "Tab left focus on the page body.",
        "theme": "The dominant screenshot background does not match the selected theme.",
        "empty": "The fixture rendered no visible content.",
        "runtime": "The browser reported an uncaught error during render.",
    }
    evidence = f"A collected test in {checks.UI}{UI_TEST} failed."
    for scene in scenes:
        name = scene.get("scene")
        if name not in visual.SCENES:
            continue
        failures = [
            description
            for code, description in signals.items()
            if code in scene["issues"]
        ]
        if failures:
            page, theme = name.split("-")
            if page == "developer":
                target = "settings/DeveloperSettings.tsx and its CSS."
            elif "composer" in scene["issues"]:
                target = (
                    "Composer.tsx at the boxRef element first. Check its positioning "
                    "and narrow-screen styles. Render Composer as in __tests__/Composer.test.tsx "
                    "with window.innerWidth set to the affected width. Assert on the "
                    "rendered DOM or style. Avoid regex tests on source or CSS text."
                )
            else:
                target = "MessageBubble.tsx and its CSS."
            evidence = (
                f"Browser failure in the {theme} theme. {where[page]} {failures[0]}"
                f" Inspect src/gaia/apps/webui/src/components/{target}"
            )
            break
    return (
        evidence + " Keep the original tests, visual fixtures and probes intact. "
        "Fix the component and add a separate focused Vitest .test.tsx regression under "
        "src/gaia/apps/webui/src. Follow existing tests and use a stable DOM assertion."
    )


def reproduce(item, scenes):
    if item.suite == "mail_privacy" and item.status == "assertion":
        if isinstance(item, checks.MailFailure):
            return Finding.from_code(item.finding)
        return Finding("mail-read", "failed")
    if item.suite in CASES and item.status == "assertion":
        return Finding(item.suite, "failed")
    if item.suite == "vitest" and item.status == "assertion":
        return Finding("interface", "failed")
    if item.suite == "ui" and item.status == "failed":
        for scene in scenes:
            if "layout" in scene["issues"]:
                return Finding("interface", "layout")
            if "keyboard" in scene["issues"]:
                return Finding("interface", "accessibility")
            if set(scene["issues"]) & {"theme", "runtime", "empty"}:
                return Finding("interface", "failed")
    return None


class SelfTests:
    """Share small verdicts between the CLI and Developer settings, never test logs."""

    def __init__(self, repairs: Repairs):
        self.repairs = repairs
        self.repairs.require()
        self.root = private_directory(repairs.service.root / "self-tests")

    def path(self, key: str) -> Path:
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise ValueError("Invalid self-test ID")
        return self.root / f"{key}.json"

    def get(self, key):
        self.repairs.require()
        result = read_job(self.path(key), self_test=True)
        if result.get("test_id") != key:
            raise ValueError("Invalid self-test record")
        return result

    def list(self):
        self.repairs.require()
        files = sorted(
            self.root.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
        )
        return [self.get(p.stem) for p in files[:10] if ID.fullmatch(p.stem)]

    def _create(self, suite, repair):
        self.repairs.require()
        if suite not in SUITES or type(repair) is not bool:
            raise ValueError("Select a self-test suite")
        record = dict(
            test_id=uuid.uuid4().hex,
            suite=suite,
            repair=repair,
            status="running",
            checks=[],
            scenes=[],
            findings=[],
        )
        atomic_json(self.path(record["test_id"]), record)
        return record

    def start(self, suite, *, repair=False):
        record = self._create(suite, repair)
        self.repairs.workers.start("gaia-self-test", self._work, record)
        return dict(test_id=record["test_id"], status="running")

    def run(self, suite="quick", *, repair=False):
        return self._work(self._create(suite, repair))

    def _work(self, record):
        with repository_lock(
            self.path(record["test_id"]).with_suffix(".active"), timeout=0
        ):
            return self._run(record)

    def _run(self, record):
        start = time.monotonic()
        try:
            with (
                while_enabled(self.repairs.require),
                repository_lock(self.root / "suite.lock", timeout=0),
            ):
                self._check(record)
        except Exception:
            # Environment and subprocess exceptions can contain private information.
            record.update(
                status="error",
                error="Cannot complete self-tests. Check prerequisites and retry one suite at a time.",
            )
        record["duration_s"] = round(time.monotonic() - start, 2)
        atomic_json(self.path(record["test_id"]), record)
        return record

    def _check(self, record):
        key = record["test_id"]
        repo = self.repairs.service.repository
        self.repairs.require()
        record["base"] = repo.ensure_clone()["head"]
        results = []
        with temporary_directory("gaia-self-") as tmp:
            folder = Path(tmp) / "source"
            export_tree(repo, record["base"], folder)
            if record["suite"] in ("quick", "all"):
                # Prioritize a reproduced privacy failure over other issues.
                self.repairs.require()
                probe = checks.mail_privacy(folder)
                results.append(probe)
                record["checks"].append(asdict(probe))
                atomic_json(self.path(key), record)
                for name, path in CASES.items():
                    self.repairs.require()
                    with isolated_profile() as env:
                        item = replace(
                            checks.python_tests(folder, [path], env), suite=name
                        )
                    results.append(item)
                    record["checks"].append(asdict(item))
                    atomic_json(self.path(key), record)
            if record["suite"] in ("ui", "all"):
                self.repairs.require()
                with isolated_profile() as env:
                    items = visual.check_ui(
                        folder, [UI_TEST], env, self.root / key, repo.root / "tools"
                    )
                results.extend(items)
                record["checks"].extend(asdict(item) for item in items)
                record["scenes"] = visual.assessments(self.root / key)
        self.repairs.require()
        passed = bool(results) and all(
            item.status == "passed" and item.passed > 0 for item in results
        )
        # The host probe and an upstream unit test can reproduce the same
        # problem. Keep one finding, with the first, most specific exercise.
        problems = {}
        for item in results:
            if finding := reproduce(item, record["scenes"]):
                problems.setdefault(finding, item)
        if problems:
            Findings(self.repairs.service.root).record(list(problems))
            record["findings"] = [finding.code for finding in problems]
            if record["repair"]:
                finding = next(iter(problems))
                # Keep a host diagnosis specific to the failing operation.
                # Never append exception messages, logs or provider output.
                problem = problems[finding]
                if isinstance(problem, checks.MailFailure):
                    task = finding.task()
                elif problem.suite == "mail_privacy":
                    task = MAIL_READ_CONTRACT
                elif problem.suite == "ui":
                    # Prefer the measured failure to the generic long-label
                    # exercise used for a report with no browser evidence.
                    task = regression(finding, record["scenes"])
                else:
                    task = finding.task() + "\n" + regression(finding, record["scenes"])
                job = self.repairs.create(finding, developer_mode.CODER_GAIA)
                # search_email lives in the message suite. Preserve the
                # specific finding without inventing a separate test path.
                suite = "mail-read" if finding.area == "mail-search" else finding.area
                self.repairs.save(job, case=suite, expected_base=record["base"])
                record["fix_id"] = job["fix_id"]
                atomic_json(self.path(key), record)
                try:
                    self.repairs.repair(
                        job,
                        task,
                        model=developer_mode.saved_coder_model(),
                        run_tests=True,
                    )
                except Exception:
                    self.repairs.save(
                        job,
                        status="failed",
                        error="Could not complete the self-test repair.",
                    )
                    raise
        # A candidate can pass while upstream is still broken. Keep both results.
        record["status"] = "passed" if passed else "failed"
