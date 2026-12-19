# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CLI for ``gaia computer-use {status|enable|disable}``: GAIA's control of this PC.

Only a person at their own terminal who types the confirmation turns it on.
A terminal GAIA's agent can type into does not count: ``enable`` refuses when
it was started by GAIA (``gaia.computer.origin``).
"""

from __future__ import annotations

import argparse
import sys


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``gaia computer-use`` and its actions."""
    parser = subparsers.add_parser(
        "computer-use",
        help="Show, turn on or turn off GAIA's control of this PC",
    )
    actions = parser.add_subparsers(
        dest="computer_use_action", help="Computer-use action to perform"
    )
    actions.add_parser(
        "status", help="Show whether computer use is on, and at what level"
    )
    enable = actions.add_parser(
        "enable", help="Keep computer use on (asks you to type a confirmation)"
    )
    enable.add_argument(
        "--level",
        choices=["system", "apps"],
        default="system",
        help=(
            "system: settings, windows, apps, devices and media; apps: also the "
            "controls inside app windows you allow (default: system)"
        ),
    )
    actions.add_parser("disable", help="Turn computer use off")


def handle(args) -> int:
    """Run ``gaia computer-use``; return the exit code."""
    from gaia.computer import action_log_path
    from gaia.computer.errors import ComputerError
    from gaia.computer.gate import LOCK_ENV, Gate, PersonApproval
    from gaia.computer.model import LEVEL_SUMMARY, Level
    from gaia.computer.origin import started_inside_gaia
    from gaia.computer.providers import supported
    from gaia.computer.store import saved_store

    action = getattr(args, "computer_use_action", None) or "status"
    store = saved_store()
    gate = Gate(store)

    try:
        if action == "status":
            print(f"Computer use: {store.read_saved().value}")
            if Gate.locked_off():
                print(f"  Locked off on this PC by {LOCK_ENV}=off.")
            if not supported():
                print("  Not available on this operating system.")
            print(f"  Action log: {action_log_path()}")
            return 0

        if action == "disable":
            gate.set_level(
                Level.OFF, PersonApproval("gaia computer-use disable"), keep=True
            )
            print("Computer use is off.")
            return 0

        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(
                "❌ `gaia computer-use enable` needs a person at an interactive "
                "terminal, and this one is not. Nothing changed.",
                file=sys.stderr,
            )
            return 2
        # A terminal the agent types into is a terminal too: ask who started this.
        inside_gaia = started_inside_gaia()
        if inside_gaia:
            print(f"❌ {inside_gaia} Nothing changed.", file=sys.stderr)
            return 2
        if not supported():
            print(
                "❌ Computer use is not available on this operating system "
                "(it is supported on Windows).",
                file=sys.stderr,
            )
            return 1
        if Gate.locked_off():
            print(
                f"❌ Computer use is locked off on this PC by {LOCK_ENV}=off. "
                f"Unset {LOCK_ENV} to turn it on.",
                file=sys.stderr,
            )
            return 1
        level = Level(args.level)
        print(f"This keeps computer use on at the '{level.value}' level for every")
        print("GAIA chat on this PC, until you run `gaia computer-use disable`.")
        print(f"GAIA may {LEVEL_SUMMARY[level]}.")
        print("It still asks you before anything that can't be undone.")
        try:
            typed = input("Type 'enable' to keep it on: ")
        except (EOFError, KeyboardInterrupt):
            print("\nNothing changed.")
            return 1
        if typed.strip().lower() != "enable":
            print("Nothing changed.")
            return 1
        gate.set_level(level, PersonApproval("gaia computer-use enable"), keep=True)
    except ComputerError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    print(f"Computer use is on at the '{level.value}' level.")
    return 0
