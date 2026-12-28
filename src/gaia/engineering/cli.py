# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Explicit developer commands for pairing, sharing and recovering handoffs."""

from __future__ import annotations

import json
from pathlib import Path


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "engineering", help="Developer mode for GAIA repairs and coding-app handoffs"
    )
    parser.add_argument(
        "--developer-mode",
        action="store_true",
        help="Explicitly enable engineering capabilities",
    )
    parser.add_argument(
        "--root", type=Path, help="Separate engineering profile directory"
    )
    commands = parser.add_subparsers(dest="engineering_action", required=True)
    commands.add_parser(
        "doctor", help="Check Git, gaiacpp, Fireworks and your GitHub login and fork"
    )
    commands.add_parser("setup", help="Prepare the official repository cache")
    benchmark = commands.add_parser(
        "benchmark",
        help="Benchmark historical fixes or compare a verified inbox skill on Fireworks",
    )
    benchmark.add_argument("--trials", default=1, type=int, choices=range(1, 6))
    task = benchmark.add_mutually_exclusive_group()
    task.add_argument("--case", choices=["gf-9251", "gf-6726", "gf-7659"])
    task.add_argument(
        "--inbox",
        metavar="FIX_ID",
        help="Compare the original and repaired inbox-triage skill on synthetic mail. Two Fireworks runs per trial.",
    )
    benchmark.add_argument(
        "--allow-code",
        action="store_true",
        required=True,
        help="Permit the benchmark to run locally. Historical cases execute generated tests.",
    )
    tester = commands.add_parser(
        "self-test",
        help="Run synthetic GAIA checks against a clean copy of official main",
    )
    tester.add_argument("--suite", choices=("quick", "ui", "all"), default="quick")
    tester.add_argument(
        "--repair",
        action="store_true",
        help="Ask GAIA on Fireworks to repair the first reproduced fault and run its tests. No push.",
    )
    for action, help_text in (
        ("review", "Show the complete local patch"),
        ("verify", "Run the repair's focused tests in an isolated profile"),
        ("reconcile", "Check GitHub for an interrupted submission after an upgrade"),
        (
            "correct",
            "Review a failed proposal, request one correction on Fireworks and retest",
        ),
        ("publish", "Review the exact patch, create a commit and open one draft PR"),
    ):
        sub = commands.add_parser(action, help=help_text)
        sub.add_argument("fix_id")
        if action == "verify":
            sub.add_argument(
                "--allow-code",
                action="store_true",
                help="Allow test code to run with your account permissions",
            )
    commands.add_parser("findings", help="List local, categorized developer findings")
    commands.add_parser("repairs", help="List recent managed repairs")
    auto = commands.add_parser(
        "proposals",
        help="Allow up to two synthetic Fireworks proposals per day for repeated errors. No test execution or push.",
    )
    auto.add_argument("state", choices=["on", "off", "status"])
    report = commands.add_parser(
        "report", help="Classify feedback locally without sending it"
    )
    report.add_argument(
        "problem", help="Short description, or - to read privately from standard input"
    )
    dismiss = commands.add_parser("dismiss", help="Forget a finding and its count")
    dismiss.add_argument("code", help="Finding code from the findings command")
    connect = commands.add_parser(
        "connect", help="Write a private MCP configuration for a coding app"
    )
    connect.add_argument("backend", choices=["claude", "codex"])
    share = commands.add_parser(
        "share",
        help="Classify feedback locally and share a reviewed synthetic reproduction",
    )
    share.add_argument("backend", choices=["claude", "codex"])
    share.add_argument("--summary", required=True)
    share.add_argument("--context-file", type=Path, required=True)
    fix = commands.add_parser(
        "fix",
        help="Run a coding agent on a problem in a worktree of this GAIA's source",
    )
    fix.add_argument(
        "problem",
        help="Describe the symptom for local classification, or - to read from standard input",
    )
    source = fix.add_mutually_exclusive_group()
    source.add_argument(
        "--finding", action="store_true", help="Use an exact code from findings"
    )
    source.add_argument(
        "--public-task",
        action="store_true",
        help="Send this developer-written public source brief verbatim. Never use for feedback, logs or private information.",
    )
    fix.add_argument(
        "--coder",
        choices=["gaia", "claude-code"],
        help="Who does the work: GAIA on DeepSeek, or the Claude Code CLI "
        "(default: the coder chosen on the Developer screen, else gaia)",
    )
    fix.add_argument(
        "--model",
        help="The coder's model (default: saved GAIA route or DeepSeek Flash Ultra-fast on Fireworks, "
        "claude-opus-5-5 for claude-code)",
    )
    fix.add_argument(
        "--repo",
        type=Path,
        help="A GAIA clone to fix (default: a separate cache of official main)",
    )
    fix.add_argument(
        "--worktrees-dir",
        type=Path,
        help="Worktree folder for an explicit --repo (default: ~/gaia-fixes)",
    )
    fix.add_argument(
        "--time-limit",
        type=int,
        default=1800,
        help="Seconds the coder may run (default: 1800)",
    )
    fix.add_argument("--json", action="store_true", help="Print the result as JSON")
    fix.add_argument(
        "--test",
        action="store_true",
        help="Run builds and tests with your permissions and allow one focused correction. Managed GAIA fixes only.",
    )
    for action in ("status", "revoke", "approve-code", "open", "append"):
        child = commands.add_parser(action)
        child.add_argument("job_id")
        if action == "append":
            child.add_argument("--context-file", type=Path, required=True)


def _consent(backend: str, content: str) -> None:
    print(
        f"Share with {backend} and its configured provider. The native app retains its existing filesystem/network permissions. Shared data cannot be recalled."
    )
    print(
        "Review the synthetic reproduction. The original text stays local.\n" + content
    )
    if input("Type SHARE to approve this snapshot: ").strip() != "SHARE":
        raise PermissionError("Sharing declined; no data sent")


def _problem(value):
    if value == "-":
        import sys

        return sys.stdin.read(4097)
    return value


def _fix(args) -> None:
    from gaia import developer_mode
    from gaia.engineering import coder
    from gaia.engineering.findings import Finding
    from gaia.engineering.privacy import public_task
    from gaia.engineering.repairs import Repairs
    from gaia.engineering.service import EngineeringService

    developer_mode.require(explicit=args.developer_mode)
    problem = _problem(args.problem)
    if args.public_task:
        task = public_task(problem)
        finding = None
    else:
        finding = (
            Finding.from_code(problem) if args.finding else Finding.feedback(problem)
        )
        task = finding.task()
    if args.repo:
        if args.test:
            raise ValueError("Use --test only with GAIA's managed source cache")
        result = coder.start_fix(
            task,
            coder=args.coder,
            model=args.model,
            repo=args.repo,
            worktrees_dir=args.worktrees_dir,
            time_limit_s=args.time_limit,
            explicit=args.developer_mode,
        )
    else:
        if args.worktrees_dir:
            raise ValueError(
                "--worktrees-dir requires --repo. Use --root to move the managed cache."
            )
        repairs = Repairs(
            EngineeringService(args.root, developer_mode=True),
            explicit=args.developer_mode,
        )
        record = repairs.create(finding, args.coder or developer_mode.saved_coder())
        try:
            result = repairs.repair(
                record,
                task,
                model=args.model,
                time_limit_s=args.time_limit,
                run_tests=args.test,
            )
        except (OSError, RuntimeError, ValueError):
            repairs.save(record, status="failed")
            raise
    if args.json:
        print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))
    else:
        print("\n".join(coder.describe(result)))
        if result.answer:
            print("\n" + result.answer)
        if result.verification:
            print(json.dumps(result.verification, indent=2))
    if result.exit_code:
        raise SystemExit(1)


def _review(args):
    import sys

    from gaia import developer_mode
    from gaia.engineering import candidate, checks, publication
    from gaia.engineering.repairs import Repairs
    from gaia.engineering.service import EngineeringService

    developer_mode.require(explicit=args.developer_mode)
    repairs = Repairs(
        EngineeringService(args.root, developer_mode=True), explicit=args.developer_mode
    )
    key = args.fix_id
    if args.engineering_action == "reconcile":
        result = publication.reconcile(repairs, key)
        if result["status"] == "published":
            print("Found the existing pull request.", result["pr"])
        else:
            print(
                "No pull request found. Verify the fix and review it again before publishing."
            )
        return
    if args.engineering_action in (
        "verify",
        "publish",
    ) and publication.needs_reconciliation(repairs.get(key)):
        raise ValueError(
            "Checks have changed. Run gaia engineering reconcile FIX_ID to look for the previous submission."
        )
    if args.engineering_action == "correct":
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise PermissionError(
                "Review the correction in an interactive terminal or Developer settings."
            )
        snapshot = candidate.current(repairs, key)
        print(snapshot.diff)
        if (
            input(
                "Type CORRECT to send the reviewed changes and synthetic task to DeepSeek "
                "on Fireworks for one correction and run the updated code with your permissions. "
            ).strip()
            != "CORRECT"
        ):
            raise PermissionError("Correction declined. Nothing sent.")
        result = repairs.correct(key, snapshot.tree)
        print(json.dumps(result, indent=2))
        if result["status"] != "verified":
            raise SystemExit(1)
        return
    if args.engineering_action == "publish":
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise PermissionError(
                "Publication needs a person in an interactive terminal or Developer settings."
            )
        review = publication.preview(repairs, key)
        print(review["diff"])
        print(
            json.dumps(
                {k: v for k, v in review.items() if k not in ("diff", "approval")},
                indent=2,
            )
        )
        if (
            input(
                "Confirm this public patch contains no personal data. Type PUBLISH to send it to GitHub. "
            ).strip()
            != "PUBLISH"
        ):
            raise PermissionError("Publication declined. Nothing sent.")
        print(publication.publish(repairs, key, review["approval"])["pr"])
        return
    snapshot = candidate.current(repairs, key)
    if args.engineering_action == "review" or not args.allow_code:
        print(snapshot.diff)
        if args.engineering_action == "review":
            return
        if (
            input(
                "Type TEST to execute this code with your permissions in a disposable profile. "
            ).strip()
            != "TEST"
        ):
            raise PermissionError("Testing declined")
    result = checks.verify(repairs, key, snapshot.tree)
    print(json.dumps(result, indent=2))
    if result["status"] != "verified":
        raise SystemExit(1)


def run(args) -> None:
    from gaia import developer_mode

    if args.engineering_action == "benchmark":
        developer_mode.require(explicit=args.developer_mode)
        from gaia.engineering import benchmark
        from gaia.engineering.service import EngineeringService

        service = EngineeringService(args.root, developer_mode=True)

        def emit(row):
            print(json.dumps(row), flush=True)

        if args.inbox is not None:
            from gaia.engineering import inbox_benchmark
            from gaia.engineering.repairs import Repairs

            results = inbox_benchmark.run(
                Repairs(service, explicit=args.developer_mode),
                args.inbox,
                args.trials,
                emit=emit,
            )
        else:
            results = benchmark.run(
                service,
                explicit=args.developer_mode,
                trials=args.trials,
                only=args.case,
                emit=emit,
            )
        if not all(row["passed"] for row in results):
            raise SystemExit(1)
        return

    if args.engineering_action == "self-test":
        developer_mode.require(explicit=args.developer_mode)
        from gaia.engineering.repairs import Repairs
        from gaia.engineering.self_test import SelfTests
        from gaia.engineering.service import EngineeringService

        tests = SelfTests(
            Repairs(
                EngineeringService(args.root, developer_mode=True),
                explicit=args.developer_mode,
            )
        )
        result = tests.run(args.suite, repair=args.repair)
        print(json.dumps(result, indent=2))
        if result["status"] != "passed":
            raise SystemExit(1)
        return

    if args.engineering_action in (
        "review",
        "verify",
        "correct",
        "publish",
        "reconcile",
    ):
        _review(args)
        return

    if args.engineering_action in (
        "findings",
        "repairs",
        "report",
        "dismiss",
        "proposals",
    ):
        developer_mode.require(explicit=args.developer_mode)
        from gaia.engineering.findings import Finding, Findings
        from gaia.engineering.observations import Proposals
        from gaia.engineering.repairs import Repairs
        from gaia.engineering.service import EngineeringService

        service = EngineeringService(args.root, developer_mode=True)
        findings = Findings(service.root)
        if args.engineering_action == "repairs":
            result = Repairs(service, explicit=args.developer_mode).list()
        elif args.engineering_action == "proposals":
            proposals = Proposals(Repairs(service, explicit=args.developer_mode))
            result = (
                proposals.status()
                if args.state == "status"
                else proposals.configure(args.state == "on")
            )
        else:
            if args.engineering_action == "report":
                findings.record([Finding.feedback(_problem(args.problem))])
            elif args.engineering_action == "dismiss":
                Proposals(Repairs(service, explicit=args.developer_mode)).dismiss(
                    args.code
                )
            result = findings.list()
        print(json.dumps(result, indent=2))
        return
    if args.engineering_action in ("doctor", "setup"):
        developer_mode.require(explicit=args.developer_mode)
        if args.engineering_action == "doctor":
            from gaia.engineering.preflight import readiness

            print(json.dumps(readiness(check_github=True), indent=2))
            return
    if args.engineering_action == "fix":
        _fix(args)
        return
    from gaia.engineering.findings import Finding
    from gaia.engineering.service import EngineeringService

    action = args.engineering_action
    service = EngineeringService(
        args.root, developer_mode=args.developer_mode or action == "setup"
    )
    if action == "setup":
        result = service.setup()
    elif action == "connect":
        result = service.connection(args.backend)
    elif action == "share":
        summary, content = Finding.handoff(
            args.context_file.read_text(encoding="utf-8"), args.summary
        )
        _consent(args.backend, summary + "\n" + content)
        result = service.share(args.backend, summary, content)
    elif action == "append":
        _, content = Finding.handoff(args.context_file.read_text(encoding="utf-8"))
        _consent(service.status(args.job_id)["backend"], content)
        result = service.append(args.job_id, content)
    elif action == "approve-code":
        status = service.status(args.job_id)
        print(
            json.dumps(
                {"scope": status["summary"], "diagnosis": status["diagnosis"]}, indent=2
            )
        )
        if input("Type CODE to approve a worktree for this scope: ").strip() != "CODE":
            raise PermissionError("Code scope declined")
        result = service.approve_code(args.job_id, expected_revision=status["revision"])
    else:
        result = getattr(service, action)(args.job_id)
    print(json.dumps(result, indent=2, ensure_ascii=False))
