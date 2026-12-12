# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia account {list|add|remove|use|unlock|reset-admin}``.

Adding and removing accounts asks for the administrator's PIN or passphrase,
as the app does. ``reset-admin`` clears a forgotten one; it works from a
terminal on this PC because the lock only ever stopped people at GAIA's
screens, not someone with this OS user's files.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from typing import Callable, Optional, TextIO

from gaia.accounts import locks, registry
from gaia.accounts.migrate import MigrationError, ensure_accounts

_RESTRICTION_FLAGS = (
    ("--allow-full-access", "full_access", True),
    ("--no-internet", "internet", False),
    ("--no-cloud-models", "cloud_models", False),
    ("--no-connectors", "connectors", False),
    ("--no-skill-installs", "skill_installs", False),
)


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``gaia account`` and its subcommands."""
    p = subparsers.add_parser(
        "account",
        help="Separate GAIAs on this PC: list, add, remove and switch accounts",
        description=(
            "Each account keeps its own chats, memory, documents, connectors "
            "and settings; models and machine settings are shared. Any gaia "
            "command takes --account NAME to run for one account."
        ),
    )
    sub = p.add_subparsers(dest="account_action", metavar="<subcommand>")

    p_list = sub.add_parser("list", help="List the accounts on this PC")
    p_list.add_argument("--json", action="store_true", dest="as_json")

    p_add = sub.add_parser("add", help="Add a guest account (administrator)")
    p_add.add_argument("name", help="The new account's name")
    p_add.add_argument("--color", default=None, help="Avatar colour, #rrggbb")
    for flag, _key, _value in _RESTRICTION_FLAGS:
        p_add.add_argument(flag, action="store_true")
    p_add.add_argument(
        "--pin",
        action="store_true",
        help="Ask for a PIN for the new account (it can also set its own later)",
    )

    p_remove = sub.add_parser(
        "remove", help="Remove a guest account and everything it keeps"
    )
    p_remove.add_argument("name", help="The account to remove")
    p_remove.add_argument(
        "--confirm",
        default=None,
        metavar="NAME",
        help="Type the account name here when no terminal can ask for it",
    )

    p_use = sub.add_parser(
        "use", help="Make an account the default for gaia commands and the app"
    )
    p_use.add_argument("name", help="The account to use")

    p_unlock = sub.add_parser(
        "unlock",
        help="Check an account's PIN or passphrase (the terminal UI asks through this)",
    )
    p_unlock.add_argument("name", help="The account to unlock")

    sub.add_parser(
        "reset-admin",
        help="Clear the administrator's forgotten PIN or passphrase",
    )


def _ask_secret(prompt: str, *, stdin: Optional[TextIO] = None) -> str:
    stdin = stdin or sys.stdin
    if not stdin.isatty():
        raise registry.AccountsError(
            f"{prompt.rstrip(': ')} is needed, and this isn't a terminal that "
            "can ask for it. Run the command in a terminal."
        )
    return getpass.getpass(prompt)


def _new_secret(prompt: str, ask: Callable[[str], str]) -> "tuple[str, str]":
    """A new PIN or passphrase, typed twice: ``(kind, secret)``."""
    secret = ask(f"{prompt} (4-12 digits for a PIN, or a passphrase): ")
    if ask("Type it again: ") != secret:
        raise registry.InvalidAccountChange("The two entries don't match.")
    kind = (
        locks.KIND_PIN
        if secret.isascii() and secret.isdigit()
        else locks.KIND_PASSPHRASE
    )
    locks.check_secret(kind, secret)
    return kind, secret


def _verify_admin(
    doc: registry.AccountsDoc, ask: Callable[[str], str]
) -> registry.Account:
    admin = doc.admin()
    if admin.has_lock:
        registry.verify(admin.id, ask(f"PIN or passphrase of {admin.name}: "))
    return admin


def _when(ts: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "never"


def _list(args, out: TextIO) -> int:
    from gaia.home import current_account_id

    doc = registry.require()
    current = current_account_id()
    if args.as_json:
        rows = [{**a.public(), "current": a.id == current} for a in doc.ordered()]
        out.write(json.dumps(rows, indent=2) + "\n")
        return 0
    for account in doc.ordered():
        marks = []
        if account.id == current:
            marks.append("in use")
        if account.has_lock:
            marks.append("locked")
        role = "administrator" if account.is_admin else "guest"
        extra = f" ({', '.join(marks)})" if marks else ""
        out.write(
            f"{account.name}{extra}\n    {role}, id {account.id}, last used "
            f"{_when(account.last_used_at)}\n"
        )
    return 0


def handle(
    args: argparse.Namespace,
    *,
    out: Optional[TextIO] = None,
    err: Optional[TextIO] = None,
    ask: Optional[Callable[[str], str]] = None,
) -> int:
    """Run ``gaia account``; returns the exit status."""
    # Looked up per call: a stream bound at import outlives a swapped sys.stdout.
    out = out or sys.stdout
    err = err or sys.stderr
    ask = ask or _ask_secret
    action = getattr(args, "account_action", None)
    if action is None:
        err.write(
            "gaia account: choose list, add, remove, use, unlock or reset-admin.\n"
        )
        return 2
    try:
        ensure_accounts()
        if action == "list":
            return _list(args, out)
        doc = registry.require()
        if action == "add":
            admin = _verify_admin(doc, ask)
            if not admin.has_lock:
                out.write(
                    "The administrator account needs a lock before it has guests, "
                    "so no guest can open it.\n"
                )
                kind, secret = _new_secret(
                    f"New PIN or passphrase for {admin.name}", ask
                )
                registry.set_lock(admin.id, admin.id, kind, secret)
            values = {
                key: value
                for flag, key, value in _RESTRICTION_FLAGS
                if getattr(args, flag.lstrip("-").replace("-", "_"))
            }
            guest_lock = None
            if args.pin:
                guest_lock = locks.hash_secret(
                    *_new_secret(f"PIN or passphrase for {args.name}", ask)
                )
            account = registry.add_guest(
                admin.id,
                args.name,
                args.color,
                restrictions=registry.Restrictions.from_doc(values),
                lock=guest_lock,
            )
            from gaia.accounts import service

            service.prepare_new_account(account)
            out.write(f"Added {account.name} (id {account.id}).\n")
            return 0
        if action == "remove":
            target = doc.find(args.name)
            admin = _verify_admin(doc, ask)
            confirm = args.confirm
            if confirm is None:
                if not sys.stdin.isatty():
                    raise registry.AccountsError(
                        f'Pass --confirm "{target.name}" to remove it without a terminal.'
                    )
                out.write(
                    f"This deletes {target.name}'s chats, memory, documents, "
                    "sign-ins and schedules. Export them first from the app "
                    "(Settings → Accounts) if you want a copy.\n"
                )
                confirm = input(f"Type {target.name} to remove it: ")
            from gaia.accounts import service

            registry.remove(
                admin.id, target.id, confirm, before_delete=service.before_remove
            )
            out.write(f"Removed {target.name}.\n")
            return 0
        if action == "use":
            target = doc.find(args.name)
            if target.has_lock:
                registry.verify(target.id, ask(f"PIN or passphrase of {target.name}: "))
            registry.mark_used(target.id)
            out.write(
                f"{target.name} is now the default for gaia commands and opens "
                "next in the app.\n"
            )
            return 0
        if action == "unlock":
            target = doc.find(args.name)
            if target.has_lock:
                registry.verify(target.id, ask(f"PIN or passphrase of {target.name}: "))
            return 0
        if action == "reset-admin":
            admin = registry.reset_admin()
            out.write(
                f"Cleared the lock of {admin.name}. Set a new one in the app "
                "(Settings → My account) before you switch away: while there "
                "are guests, the administrator needs one.\n"
            )
            return 0
    except (
        registry.AccountsError,
        locks.LockSecretError,
        locks.TooManyTries,
        MigrationError,
    ) as e:
        err.write(f"gaia account: {e}\n")
        return 1
    err.write(f"gaia account: unknown subcommand {action!r}\n")
    return 2
