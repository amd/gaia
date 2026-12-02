# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CLI for ``gaia feedback``: send a bug, an idea or praise to the GAIA team."""

from __future__ import annotations

import argparse
import json
import sys

from gaia.feedback import HELP_EMAIL


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``gaia feedback``."""
    p = subparsers.add_parser(
        "feedback",
        help="Send a bug report, an idea or praise to the GAIA team",
        description=(
            "Send feedback to the GAIA team at amd-gaia.ai. The message is sent with "
            "the GAIA version, OS and harness; secrets and your home folder are "
            "taken out first. No chat is included."
        ),
        epilog=f"Issues, collaboration or feature requests? Email {HELP_EMAIL}.",
    )
    p.add_argument(
        "message",
        nargs="?",
        help="What happened or what you'd like; omit to read it from stdin",
    )
    p.add_argument("--kind", choices=("bug", "idea", "praise"), help="What it is")
    p.add_argument("--email", help="Where the team may reply (optional)")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be sent and send nothing",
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
            meta=feedback.system_meta("cli"),
        )
        if args.dry_run:
            print(f"Would send to {feedback.feedback_url()}:")
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return
        result = feedback.send(payload)
    except feedback.FeedbackError as e:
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
