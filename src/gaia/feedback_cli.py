# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CLI for ``gaia feedback``: send a bug, an idea or a comment to the GAIA team."""

from __future__ import annotations

import argparse
import json
import sys

from gaia.feedback import HELP_EMAIL


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``gaia feedback``."""
    p = subparsers.add_parser(
        "feedback",
        help="Send a bug report, an idea or a comment to the GAIA team",
        description=(
            "Send feedback to the GAIA team at amd-gaia.ai. The message is sent with "
            "the GAIA version, OS and harness and this install's random feedback ID; "
            "secrets and your home folder are taken out first. No chat is included."
        ),
        epilog=f"Issues, collaboration or feature requests? Email {HELP_EMAIL}.",
    )
    p.add_argument(
        "message",
        nargs="?",
        help="What happened or what you'd like; omit to read it from stdin",
    )
    p.add_argument("--kind", choices=("bug", "idea", "comment"), help="What it is")
    p.add_argument("--email", help="Where the team may reply (optional)")
    p.add_argument(
        "--system",
        action="store_true",
        help="Include this PC's specs and GAIA's settings (config.json), redacted",
    )
    p.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Send without asking first (needed when not run from a terminal)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be sent and send nothing",
    )
    ident = p.add_argument_group(
        "feedback ID",
        "A random ID, made on this PC the first time you send feedback, groups your "
        "reports for the team. It isn't made from anything about you or this PC.",
    )
    ident.add_argument(
        "--show-id", action="store_true", help="Print this install's feedback ID"
    )
    ident.add_argument(
        "--reset-id",
        action="store_true",
        help="Replace the feedback ID with a new random one (past reports keep the old one)",
    )
    ident.add_argument(
        "--forget-id",
        action="store_true",
        help="Delete the feedback ID from this PC; the next report makes a new one",
    )
    ident.add_argument(
        "--delete-my-reports",
        action="store_true",
        help="Delete every report sent under the current ID from amd-gaia.ai "
        "(with --reset-id or --forget-id, before the ID changes). Can't be undone",
    )
    p.set_defaults(action="feedback")


def handle(args: argparse.Namespace) -> None:
    """Handle ``gaia feedback``."""
    from gaia import feedback, feedback_identity

    if args.show_id or args.reset_id or args.forget_id or args.delete_my_reports:
        if args.message is not None:
            print(
                "❌ Send feedback and change the feedback ID in separate commands.",
                file=sys.stderr,
            )
            sys.exit(2)
        try:
            _identity(args, feedback, feedback_identity)
        except (feedback.FeedbackError, feedback_identity.FeedbackIdentityError) as e:
            print(f"❌ {e}", file=sys.stderr)
            sys.exit(1)
        return

    message = args.message
    if message is None:
        if sys.stdin.isatty():
            print(
                '❌ Write the feedback after the command: gaia feedback "what happened"',
                file=sys.stderr,
            )
            sys.exit(2)
        message = sys.stdin.read()
    try:
        payload = feedback.build_payload(
            message,
            kind=args.kind,
            email=args.email,
            system=feedback.system_details() if args.system else None,
            meta=feedback.system_meta("cli"),
            identity=feedback_identity.ensure(),
        )
        shown = json.dumps(payload, indent=2, ensure_ascii=False)
        if args.dry_run:
            print(f"Would send to {feedback.feedback_url()}:")
            print(shown)
            return
        if not args.yes:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                print(
                    "❌ Not sent: gaia feedback shows what it sends and asks first. "
                    "Run it in a terminal, or add --yes to send without asking "
                    "(--dry-run prints what would go).",
                    file=sys.stderr,
                )
                sys.exit(2)
            print(f"This will be sent to {feedback.feedback_url()}:")
            print(shown)
            if input("Send it? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Not sent.")
                return
        result = feedback.send(payload)
    except (feedback.FeedbackError, feedback_identity.FeedbackIdentityError) as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(1)
    note = " (you already sent this one)" if result.duplicate else ""
    print(f"✅ Thanks! Your feedback was sent as #{result.id}{note}.")
    from gaia.ui.feedback_prompt import FeedbackPromptError, mark_asked

    try:
        mark_asked()
    except FeedbackPromptError as e:
        # Sent; only the Agent UI's once-per-version ask may still come.
        print(f"⚠️  {e}", file=sys.stderr)


def _confirm(question: str, args: argparse.Namespace) -> bool:
    if args.yes:
        return True
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "❌ Not done: this asks first. Run it in a terminal, or add --yes.",
            file=sys.stderr,
        )
        sys.exit(2)
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _identity(args: argparse.Namespace, feedback, feedback_identity) -> None:
    """--show-id, --reset-id, --forget-id and --delete-my-reports."""
    if args.reset_id and args.forget_id:
        print("❌ Choose --reset-id or --forget-id, not both.", file=sys.stderr)
        sys.exit(2)
    found = feedback_identity.current()
    if args.show_id:
        print(found.id if found else "No feedback ID yet; sending feedback makes one.")
    if args.delete_my_reports:
        if found is None:
            print("No feedback ID on this PC, so there are no reports to delete by it.")
        elif _confirm(
            f"Delete every report sent under {found.id} from amd-gaia.ai? "
            "This can't be undone.",
            args,
        ):
            deleted = feedback.delete_reports(found)
            print(f"✅ Deleted {deleted} report(s) sent under {found.id}.")
        else:
            print("Nothing deleted.")
            return
    if args.reset_id:
        made = feedback_identity.renew()
        print(f"✅ New feedback ID: {made.id}")
        if found and not args.delete_my_reports:
            print("Reports already sent keep the old ID.")
    if args.forget_id:
        feedback_identity.forget()
        print("✅ Feedback ID deleted; the next report makes a new one.")
        if found and not args.delete_my_reports:
            print("Reports already sent keep the old ID.")
