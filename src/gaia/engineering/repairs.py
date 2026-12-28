# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Host-owned repair records shared by the native agent, UI and CLI."""

from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from pathlib import Path

from gaia import developer_mode
from gaia.engineering import coder, preflight
from gaia.engineering.candidate import capture, current
from gaia.engineering.check_runner import (
    MAIL_READ_CONTRACT,
    mail_hint,
    requires_browser_regression,
    verified_checks,
)
from gaia.engineering.findings import INBOX_SKILL_SCOPE, MAIL_HTTP, Finding
from gaia.engineering.isolation import Workers, while_enabled
from gaia.engineering.observations import Proposals
from gaia.engineering.repository import OFFICIAL_REMOTE, repository_lock
from gaia.engineering.service import EngineeringService
from gaia.engineering.store import atomic_json, private_directory, read_job

ID = re.compile("[a-f0-9]{32}")

FAILURES = {
    "no_changes": "GAIA finished without a patch. Describe which feature failed and what you expected.",
    "limit": "GAIA reached its step limit. No patch was verified. Narrow the report to one symptom.",
    "timeout": "GAIA reached its time limit. No patch was verified. Narrow the report to one symptom.",
    "source_or_privacy": "The source or privacy check blocked this patch. Nothing was published.",
}


def failure_reason(record: dict) -> str | None:
    """Only a fixed host category may explain a failed repair to another surface."""
    kind = record.get("failure_kind")
    if record.get("status") == "failed" and isinstance(kind, str) and kind in FAILURES:
        return kind
    return None


def _correction_reason(record: dict) -> str | None:
    """Classify test outcomes locally. Never append test output to the prompt."""
    if (
        record.get("status") not in ("checking", "failed_checks")
        or record.get("attempts") != 1
    ):
        return None
    failures = set()
    for check in record.get("checks", []):
        status = check["status"]
        if status == "passed":
            continue
        if check["suite"] in ("host", "revision"):
            return None
        failures.add(status)
    if not failures or not failures <= {
        "failed",
        "assertion",
        "changed_test",
        "wrong_scope",
        "no_tests",
        "not_reproduced",
    }:
        return None
    if "wrong_scope" in failures:
        return (
            "The patch went outside the approved skill. Restore unrelated edits. "
            + INBOX_SKILL_SCOPE
        )
    if "changed_test" in failures:
        if requires_browser_regression(record):
            return (
                "Restore the original browser suite exactly. Put the regression in a "
                "separate .test.tsx file. Keep the visual fixtures and probes intact."
            )
        if record.get("case") or record.get("finding", "").startswith("inbox-skill/"):
            return (
                "Restore the original failing suite exactly. Add separate regression tests. "
                "Never edit an existing self-test or a skill's existing tests."
            )
        return (
            "The host rejected changes to an existing test suite before running tests. "
            "Restore the original test structure. A positive line count in an existing Python "
            "test points to extra code. Move every added assertion, import or helper into a new "
            "tests/unit/test_*.py file or the new regression you already wrote. "
            "Only in a Python == assertion, keep an updated expected literal if the old value "
            "contradicts the requested behavior. "
            "Do not change the implementation to match an obsolete expectation."
        )
    if "not_reproduced" in failures:
        return "The new test did not demonstrate the bug on the unchanged parent. Test the original behavior directly."
    if "no_tests" in failures:
        return "The host found no runnable focused regression test. Add one."
    if "assertion" in failures and record.get("finding", "").startswith("inbox-skill/"):
        return (
            "An assertion in the new skill test failed. Read that file and the changed "
            "Markdown side by side. Check wrapping, case, backticks and punctuation. "
            "Normalize whitespace and correct the mismatch without weakening the test. "
            "Fix the test you added on the first attempt. Do not add another test file."
        )
    for check in record["checks"]:
        if check["suite"] == "mail_privacy" and check["status"] == "failed":
            return (
                "The independent mail check could not complete. Handle invalid ID types such as a list "
                "without raising in the error handler. Check the mock transport and preserve HTTP logs "
                "for non-mail requests. Do not include account paths or example URLs."
            )
        if check["suite"] == "mail_privacy" and check["status"] == "assertion":
            if "finding" in check:
                code = check["finding"]
                hint = mail_hint(code, check.get("mail_probe", ""))
                if hint is None:
                    return None
                # A failed read in a chat can expose a different problem in
                # verification. Supply that operation's safe fixture and log
                # guidance unless the original task already contains it.
                exercise = (
                    MAIL_HTTP[code]
                    if code == record.get("finding") and code in MAIL_HTTP
                    else Finding.from_code(code).task()
                )
                return f"{hint} {exercise}" if hint else exercise
            return MAIL_READ_CONTRACT
    if "failed" in failures:
        return (
            "A check could not complete. Inspect test imports, fixtures and calls against "
            "the actual API. Check literal error assertions against the implementation."
        )
    return "An independent test failed. Check your assertions against the implementation and correct the defect."


def can_correct(record: dict) -> bool:
    """Later corrections can reconstruct only a categorized, reviewed task."""
    return bool(
        record.get("status") == "failed_checks"
        and record.get("coder") == coder.GAIA
        and record.get("revision")
        and record.get("committed") is False
        and not record.get("commit")
        and record.get("finding") != "source"
        and not record.get("case")
        and _correction_reason(record)
    )


class Repairs:
    """Only opaque IDs cross chat boundaries. Never persist prompts or model responses."""

    def __init__(
        self,
        service: EngineeringService,
        *,
        explicit: bool = False,
        workers: Workers | None = None,
    ):
        self.service = service
        self.explicit = explicit
        self.workers = workers or Workers()
        self.require()
        self.root = private_directory(service.root / "repairs")

    def require(self):
        self.workers.require()
        developer_mode.require(explicit=self.explicit)

    def path(self, key: str) -> Path:
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise ValueError("Invalid fix ID")
        return self.root / f"{key}.json"

    def get(self, key: str) -> dict:
        self.require()
        path = self.path(key)
        if not path.exists():
            raise ValueError("No such repair")
        record = read_job(path)
        if record.get("fix_id") != key:
            raise ValueError("Invalid repair record")
        if record.get("status") == "verified":
            from gaia.engineering.checks import VERIFICATION_VERSION

            # A past result can remain on disk, but must not advertise a
            # preview or submission until it passes today's checks.
            current_rules = record.get("verification_version") == VERIFICATION_VERSION
            if not current_rules or not verified_checks(
                record.get("checks"), record.get("changed_expectations", 0)
            ):
                record.update(status="edited", verified=None, checks=[], scenes=[])
        return record

    def list(self) -> list[dict]:
        self.require()
        files = sorted(
            self.root.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
        )
        return [self.get(p.stem) for p in files[:25] if ID.fullmatch(p.stem)]

    def create(self, finding: Finding | None, chosen: str) -> dict:
        self.require()
        key = uuid.uuid4().hex
        record = dict(
            fix_id=key,
            status="running",
            coder=developer_mode.check_coder(chosen),
            finding=finding.code if finding else "source",
        )
        atomic_json(self.path(key), record)
        return record

    def save(self, record: dict, **updates) -> dict:
        record.update(updates)
        atomic_json(self.path(record["fix_id"]), record)
        return record

    def edit(
        self,
        record: dict,
        task: str,
        *,
        model=None,
        time_limit_s=coder.DEFAULT_TIME_LIMIT_S,
        previous_tree=None,
        run_tests=False,
    ) -> coder.FixResult:
        """Use only a locally constructed task or an explicitly public CLI source brief."""
        self.require()
        result = coder.start_fix(
            task,
            coder=record["coder"],
            model=model,
            fix_id=record["fix_id"],
            service=self.service,
            time_limit_s=time_limit_s,
            explicit=self.explicit,
            previous_tree=previous_tree,
            expected_base=record.get("expected_base"),
            require_grant=(
                Proposals(self).require
                if record.get("automatic") and not previous_tree
                else self.workers.require
            ),
        )
        revision = None
        if not result.exit_code and record["coder"] == coder.GAIA:
            try:
                candidate = capture(
                    self.service.repository, record["fix_id"], result.base_commit
                )
                revision = candidate.tree
            except (OSError, RuntimeError, ValueError):
                result.exit_code = 1
                result.failure_kind = "source_or_privacy"
                result.answer = "Candidate failed source or privacy checks. Review the worktree locally."
                record["error"] = result.answer
        result.attempts = 2 if previous_tree else 1
        # An edited proposal is a terminal state for polling clients. Claim
        # verification in the same write as the revision for a chained check.
        ready = "checking" if run_tests else "edited"
        self.save(
            record,
            status=ready if not result.exit_code else "failed",
            revision=revision,
            base=result.base_commit,
            changed=len(result.changed_files),
            attempts=result.attempts,
            duration_s=round(record.get("duration_s", 0) + result.duration_s, 2),
            steps=record.get("steps", 0) + result.steps,
            input_tokens=record.get("input_tokens", 0) + result.input_tokens,
            output_tokens=record.get("output_tokens", 0) + result.output_tokens,
            cached_tokens=record.get("cached_tokens", 0) + result.cached_tokens,
            peak_context_tokens=max(
                record.get("peak_context_tokens", 0), result.peak_context_tokens
            ),
            tool_counts=dict(
                Counter(record.get("tool_counts", {})) + Counter(result.tool_counts)
            ),
            tool_seconds=dict(
                Counter(record.get("tool_seconds", {})) + Counter(result.tool_seconds)
            ),
            llm_retries=record.get("llm_retries", 0) + result.llm_retries,
            rate_limited=record.get("rate_limited", False) or result.rate_limited,
            failure_kind=result.failure_kind,
            timed_out=result.timed_out,
            committed=result.committed,
        )
        return result

    def repair(
        self,
        record: dict,
        task: str,
        *,
        model=None,
        time_limit_s=coder.DEFAULT_TIME_LIMIT_S,
        run_tests: bool = False,
    ) -> coder.FixResult:
        key = record["fix_id"]
        with (
            while_enabled(self.require),
            repository_lock(self.path(key).with_suffix(".active"), timeout=0),
        ):
            if self.get(key)["status"] != "running":
                raise ValueError("Start a new repair for this issue")
            return self._repair(
                record,
                task,
                model=model,
                time_limit_s=time_limit_s,
                run_tests=run_tests,
            )

    def _repair(
        self, record, task, *, model, time_limit_s, run_tests
    ) -> coder.FixResult:
        """At most one correction, using a finite failure category, never process output."""
        from gaia.engineering.checks import verify

        if run_tests and record["coder"] != coder.GAIA:
            raise ValueError("Independent verification requires the native GAIA coder")
        result = self.edit(
            record, task, model=model, time_limit_s=time_limit_s, run_tests=run_tests
        )
        if not run_tests or result.exit_code:
            return result
        outcome = verify(self, record["fix_id"], record["revision"], pending=record)
        # The UI, CLI and self-test exception handlers hold this same object.
        # Keep it current when verification loads a separate copy from disk.
        record.update(outcome)
        if _correction_reason(record):
            return self._correct(record, task, model, time_limit_s)
        if record["status"] == "checking":
            self.save(record, status="failed_checks")
        return self._verdict(result, record)

    @staticmethod
    def _verdict(result: coder.FixResult, outcome: dict) -> coder.FixResult:
        result.verification = {"status": outcome["status"], "checks": outcome["checks"]}
        if outcome["status"] != "verified":
            result.exit_code = 1
        return result

    def correct(self, key: str, revision: str, *, started=None) -> dict:
        """One separately approved attempt after checking a proposal. Never a chat action."""
        with (
            while_enabled(self.require),
            repository_lock(self.path(key).with_suffix(".active"), timeout=0),
        ):
            record = self.get(key)
            if (
                not revision
                or not can_correct(record)
                or developer_mode.saved_coder() != coder.GAIA
                or self.service.repository.remote != OFFICIAL_REMOTE
            ):
                raise ValueError(
                    "Select an eligible first attempt and GAIA as the coder"
                )
            task = Finding.from_code(record["finding"]).task()
            current(self, key, revision)
            # A missing prerequisite must not consume the only correction.
            preflight.repair_binary()
            preflight.fireworks_key()
            try:
                self._correct(
                    record, task, developer_mode.saved_coder_model(), 180, started
                )
            except Exception:
                if record.get("attempts") == 2:
                    self.save(
                        record,
                        status="failed",
                        error="Correction failed. Check Developer prerequisites.",
                    )
                raise
            return record

    def _correct(
        self, record, task, model, time_limit_s, started=None
    ) -> coder.FixResult:
        from gaia.engineering.checks import paired_tests, verify

        key = record["fix_id"]
        with repository_lock(self.path(key).with_suffix(".lock"), timeout=0):
            reason = _correction_reason(record)
            if not reason or self.get(key) != record:
                raise ValueError("The previous test result changed. Review it again.")
            previous_tree = record["revision"]
            if record.get("paired"):
                # Resolve paths from the pinned Git parent, never a stored string.
                snapshot = current(self, key, previous_tree)
                paired = paired_tests(self.service.repository, snapshot)
                reason += (
                    " Inspect the existing assertions in " + ", ".join(paired[:6]) + "."
                )
            self.save(
                record,
                status="running",
                attempts=2,
                first_checks=record["checks"],
                checks=[],
                scenes=[],
                paired=[],
                changed_expectations=0,
                changed=0,
                verified=None,
                verification_version=None,
                revision=None,
                check_seconds=0,
            )
        # Releasing the verification lock lets the host check the new tree.
        # The job's active lock stays held for both the edit and the tests.
        if started is not None:
            started(record)
        if requires_browser_regression(record):
            test_plan = "Keep the regression in a separate .test.tsx file."
        elif record.get("finding", "").startswith("inbox-skill/"):
            test_plan = "Keep the new skill regression in one file."
        else:
            test_plan = (
                "For Python or skill changes use a new tests/unit/test_*.py regression. "
                "Never append to existing Python tests. "
                "For C++ use an existing cpp/tests/test_*.cpp suite. For Agent UI use a focused .test.tsx file."
            )
        guidance = (
            "This is the final correction attempt. "
            + reason
            + " Review the existing worktree edits. "
            "Preserve every existing test. " + test_plan
        )
        result = self.edit(
            record,
            task + "\n\n" + guidance,
            model=model,
            time_limit_s=time_limit_s,
            previous_tree=previous_tree,
            run_tests=True,
        )
        if result.exit_code:
            return result
        outcome = verify(self, key, record["revision"], pending=record)
        record.update(outcome)
        return self._verdict(result, outcome)

    def start(
        self,
        finding: Finding,
        chosen: str,
        model: str,
        *,
        run_tests: bool = True,
        automatic: bool = False,
    ) -> dict:
        if automatic:
            Proposals(self).require()
            if (
                run_tests
                or chosen != coder.GAIA
                or model != developer_mode.saved_coder_model()
            ):
                raise PermissionError(
                    "Automatic proposals only allow file edits by GAIA"
                )
        record = self.create(finding, chosen)
        if automatic:
            self.save(record, automatic=True)

        def work():
            try:
                self.repair(
                    record,
                    finding.task(),
                    model=model,
                    time_limit_s=120 if automatic else 180,
                    run_tests=run_tests and chosen == coder.GAIA,
                )
            except Exception:
                # Provider and Git exceptions can contain personal data, e.g. a checkout path.
                message = "Cannot run the repair. Check Developer prerequisites."
                self.save(record, status="failed", error=message)
                logging.getLogger(__name__).error(message)

        self.workers.start("gaia-repair", work)
        return dict(fix_id=record["fix_id"], status="running")
