# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private stdio adapter for one gaiacpp chat. The agent owns all approvals."""

from __future__ import annotations

from gaia import developer_mode
from gaia.engineering import coder
from gaia.engineering.findings import Finding, Findings
from gaia.engineering.observations import Proposals
from gaia.engineering.repairs import FAILURES, Repairs, failure_reason
from gaia.engineering.self_test import SUITES, SelfTests
from gaia.engineering.service import EngineeringService
from gaia.native_service import run_service, serve_requests


class EngineeringHost:
    """Keep background fixes and pending consent scoped to the launching chat."""

    def __init__(self, service=None, *, explicit=False):
        self.service = service or EngineeringService(developer_mode=True)
        self.findings = Findings(self.service.root)
        self.repairs = Repairs(self.service, explicit=explicit)
        self.fixes = set()
        self.tests = set()
        self.observed = set()
        self.pending = None

    def observe(self, events):
        result = Proposals(self.repairs).observe(events)
        self.observed.update(event.code for event in events)
        if result:
            self.fixes.add(result["fix_id"])

    def prepare(self, name, args, previous=None, *, inbox_skill=False):
        # Build the entire approval from known fields. Ignore any model-supplied
        # disclosure, revision, recipient or grant, even on a repeated call.
        self.pending = None
        if name == "share_engineering_context":
            if args["backend"] not in ("claude", "codex"):
                raise ValueError("Choose claude or codex")
            summary, context = Finding.handoff(args["context"], args["summary"])
            shown = dict(backend=args["backend"], summary=summary, context=context)
            shown["disclosure"] = (
                "Share this synthetic reproduction with the coding app and its configured model provider."
            )
        elif name == "start_gaia_self_test":
            suite = args["suite"]
            repair = args.get("repair", False)
            if suite not in SUITES or not isinstance(repair, bool):
                raise ValueError("Select quick, ui or all and an optional repair flag")
            scope = "Fetch official GAIA source and run synthetic tests with your account permissions."
            if suite in ("ui", "all"):
                scope += " Install UI dependencies and Chromium, then capture six local fixture screenshots."
            if repair:
                scope += " Send a synthetic reproduction and public source to DeepSeek on Fireworks and run up to two fix attempts with tests."
            shown = dict(suite=suite, repair=repair, scope=scope + " No push.")
        elif name == "start_gaia_fix":
            finding = Finding.feedback(
                args["problem"],
                Finding.from_code(previous) if previous else None,
                inbox_skill=inbox_skill,
            )
            chosen = args.get("coder") or developer_mode.saved_coder()
            _, model = coder.coder_command(chosen, "", None, coder.DEFAULT_TIME_LIMIT_S)
            shown = dict(
                finding=finding.code,
                problem=finding.task(),
                coder=chosen,
                model=model,
                scope=(
                    "Send this synthetic task and public source to Fireworks. Allow up to two local repair attempts. "
                    "Run builds and tests with your account permissions in a disposable profile. "
                    "Publication requires separate review."
                    if chosen == coder.GAIA
                    else "Share this synthetic task with the selected coding CLI. It runs with your permissions. "
                    "GAIA cannot publish its changes."
                ),
            )
        elif name in (
            "append_engineering_context",
            "approve_engineering_code",
            "revoke_engineering_context",
            "open_engineering_app",
        ):
            job = self.service.status(args["job_id"])
            shown = dict(
                job_id=job["id"],
                recipient=job["backend"],
                revision=job["revision"],
                summary=job["summary"],
            )
            if name == "append_engineering_context":
                shown.update(
                    context=Finding.handoff(args["context"])[1],
                    disclosure="Share this additional synthetic reproduction with the coding app and its model provider.",
                )
            elif name == "approve_engineering_code":
                shown.update(
                    diagnosis=job["diagnosis"],
                    scope="Allow coding in a GAIA worktree. Public disclosure requires separate review.",
                )
        else:
            raise ValueError("Unknown engineering action")
        self.pending = (name, shown.copy())
        return shown

    def _fix_status(self, key):
        # This result can become model input. Keep review digests, PR links,
        # screenshots and any locally stored diagnostic text on the host.
        record = self.repairs.get(key)
        fields = (
            "fix_id",
            "finding",
            "coder",
            "status",
            "changed",
            "attempts",
            "duration_s",
            "checks",
            "timed_out",
            "automatic",
        )
        result = {k: record[k] for k in fields if k in record}
        if result["status"] == "failed":
            result["error"] = FAILURES.get(
                failure_reason(record),
                "Repair failed. Check Developer prerequisites and review locally.",
            )
        return result

    def execute(self, name, args):
        if name == "engineering_status":
            job = args.get("job_id")
            if job:
                return self.service.status(job)
            tests = [SelfTests(self.repairs).get(key) for key in sorted(self.tests)]
            self.fixes.update(item["fix_id"] for item in tests if item.get("fix_id"))
            return {
                "status": "ready",
                "self_tests": [
                    {
                        k: item[k]
                        for k in ("test_id", "suite", "status", "checks", "fix_id")
                        if k in item
                    }
                    for item in tests
                ],
                "findings": [
                    Finding.from_code(code).summary() for code in sorted(self.observed)
                ],
                "message": "Engineering service ready. Use Developer settings to review a repair.",
            }
        if name == "gaia_fix_status":
            key = args.get("fix_id")
            if not key:
                return {
                    "status": "ok",
                    "fixes": [self._fix_status(k) for k in sorted(self.fixes)],
                }
            if key not in self.fixes:
                raise ValueError("No such fix in this chat")
            return self._fix_status(key)
        pending, self.pending = self.pending, None
        if pending != (name, args):
            raise PermissionError(
                "Engineering action changed or has no pending approval"
            )
        if name == "share_engineering_context":
            return self.service.share(args["backend"], args["summary"], args["context"])
        if name == "start_gaia_self_test":
            result = SelfTests(self.repairs).start(args["suite"], repair=args["repair"])
            self.tests.add(result["test_id"])
            return result
        if name == "start_gaia_fix":
            finding = Finding.from_code(args["finding"])
            self.findings.record([finding])
            result = self.repairs.start(finding, args["coder"], args["model"])
            self.fixes.add(result["fix_id"])
            return result
        job = args["job_id"]
        if name == "approve_engineering_code":
            return self.service.approve_code(job, expected_revision=args["revision"])
        if name == "append_engineering_context":
            return self.service.append(job, args["context"])
        if name == "revoke_engineering_context":
            return self.service.revoke(job)
        if name == "open_engineering_app":
            return self.service.open(job)
        raise ValueError("Unknown engineering action")


def serve(reader, writer):
    host = None

    def dispatch(method, params):
        nonlocal host
        if not developer_mode.is_requested() or not developer_mode.is_developer_model(
            params["model"]
        ):
            raise PermissionError("Developer mode requires DeepSeek on Fireworks")
        if host is None:
            host = EngineeringHost()
        if method == "observe":
            codes = params["codes"]
            if not isinstance(codes, list) or not 1 <= len(codes) <= 12:
                raise ValueError("Invalid observation batch")
            host.observe([Finding.from_code(code) for code in codes])
            return {"recorded": True}
        if method == "prepare":
            return host.prepare(
                params["name"],
                params["args"],
                params.get("previous"),
                inbox_skill=params.get("inbox_skill") is True,
            )
        if method == "execute":
            return host.execute(params["name"], params["args"])
        raise ValueError("Unknown engineering operation")

    try:
        serve_requests(reader, writer, dispatch)
    finally:
        if host is not None:
            # The native helper has six seconds after EOF. Leave time for
            # warnings and interpreter shutdown after cancelling active jobs.
            host.repairs.workers.close(timeout=5)


if __name__ == "__main__":
    run_service(serve)
