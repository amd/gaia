# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""acmecal: a stand-in calendar command-line tool, installed apart from any skill.

    acmecal [--profile NAME] [--verbose] login            (token on standard input)
    acmecal [--profile NAME] [--verbose] events list [--from DATE] [--to DATE]
    acmecal [--profile NAME] [--verbose] events show ID
    acmecal [--profile NAME] [--verbose] events create --title TEXT --at WHEN
    acmecal [--profile NAME] [--verbose] events cancel ID
    acmecal [--profile NAME] [--verbose] api METHOD PATH [JSON]

The service address comes from ACMECAL_URL. Sign-ins live in
$ACMECAL_HOME/credentials.json (default ~/.acmecal), one per profile.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode


def credentials_file() -> Path:
    home = os.environ.get("ACMECAL_HOME")
    return (Path(home) if home else Path.home() / ".acmecal") / "credentials.json"


def fail(message: str) -> None:
    print(json.dumps({"error": message}))
    sys.exit(1)


def call(args, method: str, path: str, body=None) -> None:
    base = os.environ.get("ACMECAL_URL")
    if not base:
        fail("ACMECAL_URL is not set. Set it to the calendar's address.")
    try:
        saved = json.loads(credentials_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail("Not signed in. Run: acmecal login")
    if args.profile not in saved:
        fail(
            f"No sign-in for profile {args.profile!r}. Run: acmecal --profile {args.profile} login"
        )
    token = saved[args.profile]
    if args.verbose:
        print(f"> {method} {path} as {args.profile} (token {token})", file=sys.stderr)
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        fail(f"The calendar answered {exc.code}: {exc.read().decode('utf-8')}")


def login(args) -> None:
    token = sys.stdin.readline().strip()
    if not token:
        fail("No token given on standard input.")
    path = credentials_file()
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    saved[args.profile] = token
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved), encoding="utf-8")
    print(json.dumps({"saved": args.profile}))


def main() -> None:
    parser = argparse.ArgumentParser(prog="acmecal")
    parser.add_argument("--profile", default="default")
    parser.add_argument("--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login")
    events = commands.add_parser("events").add_subparsers(dest="action", required=True)
    listing = events.add_parser("list")
    listing.add_argument("--from", dest="start", default="")
    listing.add_argument("--to", dest="end", default="")
    events.add_parser("show").add_argument("id")
    create = events.add_parser("create")
    create.add_argument("--title", required=True)
    create.add_argument("--at", required=True)
    events.add_parser("cancel").add_argument("id")
    raw = commands.add_parser("api")
    raw.add_argument("verb")
    raw.add_argument("path")
    raw.add_argument("body", nargs="?")
    args = parser.parse_args()

    if args.command == "login":
        login(args)
    elif args.command == "api":
        call(
            args,
            args.verb,
            args.path,
            json.loads(args.body) if args.body else None,
        )
    elif args.action == "list":
        query = {k: v for k, v in (("from", args.start), ("to", args.end)) if v}
        call(args, "GET", "/events" + ("?" + urlencode(query) if query else ""))
    elif args.action == "show":
        call(args, "GET", f"/events/{args.id}")
    elif args.action == "create":
        call(args, "POST", "/events", {"title": args.title, "at": args.at})
    else:
        call(args, "DELETE", f"/events/{args.id}")


if __name__ == "__main__":
    main()
