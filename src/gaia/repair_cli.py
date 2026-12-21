# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""CLI for ``gaia repair {chats|settings}``: set a damaged GAIA file aside."""

import argparse
import json
import sys

from gaia.home_repair import (
    CHATS,
    SETTINGS,
    RepairError,
    RepairResult,
    repair_chats,
    repair_settings,
)


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "repair",
        help="Set a damaged chat list or settings file aside so GAIA can start",
        description=(
            "Set a damaged GAIA file aside so GAIA can start. The damaged file is "
            "kept beside the new one under a dated name. A file that isn't damaged "
            "is left alone. Close GAIA before you run this."
        ),
    )
    parser.add_argument(
        "file",
        choices=(CHATS, SETTINGS),
        help="chats: recover what the chat list still holds; "
        "settings: start with default settings",
    )
    parser.add_argument(
        "--json", action="store_true", dest="as_json", help="Print the result as JSON"
    )


def _describe(result: RepairResult) -> str:
    if result.kept_at is None:
        return f"GAIA's {result.kind} are not damaged, so nothing was changed."
    if result.kind == SETTINGS:
        done = "GAIA will start with default settings."
    elif result.recovered.get("sessions"):
        done = (
            f"Recovered chats: {result.recovered['sessions']}, messages: "
            f"{result.recovered.get('messages', 0)}. Some may be missing."
        )
    else:
        done = "No chats could be recovered, so the chat list starts empty."
    return f"{done}\nThe damaged file is kept at {result.kept_at}"


def handle(args: argparse.Namespace) -> int:
    try:
        result = repair_chats() if args.file == CHATS else repair_settings()
    except RepairError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result.as_json()) if args.as_json else _describe(result))
    return 0
