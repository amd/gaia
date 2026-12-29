# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CLI for ``gaia feedback``: send a bug, an idea or a comment to the GAIA team."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from gaia.feedback import HELP_EMAIL, META_FIELDS

#: Runs whose output another program reads.
_HEADLESS_FLAGS = ("-p", "--print", "--json", "json", "stream-json")
_HEADLESS_COMMANDS = ("mcp", "api", "daemon", "eval", "feedback")


def suggest_feedback(exc: BaseException, argv: Sequence[str]) -> None:
    """After an unexpected error, print one line naming ``gaia feedback``."""
    from gaia.config import GaiaConfig, GaiaConfigError
    from gaia.feedback import blocked_by
    from gaia.unexpected import is_unexpected

    if not sys.stderr.isatty() or not is_unexpected(exc):
        return
    if argv and argv[0] in _HEADLESS_COMMANDS:
        return
    if any(
        a.partition("=")[2] in _HEADLESS_FLAGS or a in _HEADLESS_FLAGS for a in argv
    ):
        return
    try:
        # Local only and Offline refuse the command it names.
        offer = GaiaConfig.load().feedback_after_errors and not blocked_by()
    except GaiaConfigError:
        # The setting can't be read, so its answer might be no.
        return
    if offer:
        print(
            'This looks like a bug in GAIA. To report it: gaia feedback "what happened" '
            "(`gaia config set feedback_after_errors false` turns this line off)",
            file=sys.stderr,
        )


def suggest_after_crash(exc: BaseException, argv: Sequence[str]) -> None:
    """The same line, printed below the traceback of an error nothing caught."""
    show = sys.excepthook

    def hook(kind, value, tb):
        show(kind, value, tb)
        if value is exc:
            suggest_feedback(exc, argv)

    sys.excepthook = hook


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``gaia feedback``."""
    p = subparsers.add_parser(
        "feedback",
        help="Send a bug report, an idea or a comment to the GAIA team",
        description=(
            "Send feedback to the GAIA team at amd-gaia.ai. The message is sent with "
            "the GAIA version, OS, agent program and the fact that you used the "
            "command line. Use --leave-out surface to omit that last detail. "
            "GAIA removes recognized keys and your home folder first. "
            "No chat, log or ID is included."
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
    p.add_argument(
        "--leave-out",
        action="append",
        default=[],
        choices=META_FIELDS,
        metavar="DETAIL",
        help=f"Leave out one app detail ({', '.join(META_FIELDS)}); repeat for more",
    )
    p.set_defaults(action="feedback")


def handle(args: argparse.Namespace) -> None:
    """Handle ``gaia feedback``."""
    from gaia import feedback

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
            meta={
                k: v
                for k, v in feedback.system_meta("cli").items()
                if k not in args.leave_out
            },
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
    except feedback.FeedbackError as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(1)
    note = " (you already sent this one)" if result.duplicate else ""
    print(f"✅ Thanks! Your feedback was sent as #{result.id}{note}.")
