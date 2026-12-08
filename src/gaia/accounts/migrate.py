# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Turn the data GAIA kept before accounts into the first account, once.

Everything at the top of the machine home that belongs to a person moves into
``accounts/<id>/``; what the PC shares (models, Lemonade, installed programs,
machine settings, logs) stays where it is. ``config.json`` is split: the keys
that belong to a person move to the account's own ``config.json``.

A journal records the account being made, so a migration stopped half way
(a file still open on Windows, a power cut) carries on at the next launch
instead of making a second account. Nothing is copied: each entry is renamed
within the same disk, which either happens whole or not at all.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from pathlib import Path
from typing import List, Optional

from gaia.accounts import registry
from gaia.accounts.keys import ACCOUNT_CONFIG_KEYS
from gaia.home import (
    ACCOUNTS_FILE_NAME,
    ACCOUNTS_SUBDIR,
    account_home,
    accounts_file,
    check_account_id,
    default_gaia_home,
    forget_accounts_cache,
    machine_home,
)
from gaia.utils.file_lock import file_lock, write_text_atomic

log = logging.getLogger(__name__)

JOURNAL_NAME = ".migration.json"

#: What stays at the top of the machine home: shared by every account. Any
#: other entry is a person's and moves. Keep in step with the machine/account
#: table in docs/guides/accounts.mdx.
MACHINE_ENTRIES = frozenset(
    {
        ACCOUNTS_SUBDIR,
        ACCOUNTS_FILE_NAME,
        "config.json",
        # Models and the model server.
        "lemonade",
        "models",
        # Installed programs.
        "bin",
        "agents",
        "agent-manifest.json",
        "venv",
        "seeder",
        "catalog-cache.json",
        "mcp",
        # The daemon, which serves every account.
        "host",
        # Account backends the desktop app keeps running.
        "backends",
        # The frozen core an AppImage copies out of its mount before it runs;
        # moving it into an account would leave the copy the app spawns gone.
        "app-core",
        # Machine settings, setup and updates.
        "gpu_memory.json",
        "setup-report.json",
        "electron-install-state.json",
        "update-config.json",
        "update-attempt.json",
        "last-working-version.json",
        "tray-config.json",
        "crash-log.json",
        "backend-pids",
        "backend.pid",
        # The Agent UI's API token: one per PC, so the desktop app reaches
        # every account's backend; accounts are kept apart by their locks.
        "agent-ui-token",
        # Logs.
        "logs",
        # Developer tooling.
        "eval",
    }
)

_MACHINE_PATTERNS = (
    re.compile(r"^gaia\.log(\..*)?$"),
    re.compile(r"^electron-.*\.log(\..*)?$"),
    re.compile(r"^diagnostics-.*\.tgz$"),
    # Another process's lock or wait queue; recreated wherever it is needed.
    re.compile(r".*\.lock$"),
    re.compile(r".*\.lock\.d$"),
)

DEFAULT_FIRST_NAME = "Me"


class MigrationError(RuntimeError):
    """The first account could not be made from today's data."""


def is_machine_entry(name: str) -> bool:
    return name in MACHINE_ENTRIES or any(p.match(name) for p in _MACHINE_PATTERNS)


def entries_to_move(home: Path) -> List[Path]:
    """The person's entries still at the top of *home*."""
    if not home.is_dir():
        return []
    return sorted(p for p in home.iterdir() if not is_machine_entry(p.name))


_NAME_PATTERNS = (
    re.compile(r"\b(?i:my name is) ([A-Z][\w'-]{1,30})"),
    re.compile(r"\b(?i:call me|I'm|I am) ([A-Z][\w'-]{1,30})\b"),
    re.compile(r"\b(?i:user's name is|user name is) ([A-Z][\w'-]{1,30})"),
    re.compile(r"^(?i:name|preferred name):\s*([A-Z][\w'-]{1,30})"),
)


def name_from_memory(memory_db: Path) -> Optional[str]:
    """The person's first name, if their memory states it; None otherwise.

    Only the profile and fact entries about the user are read, read-only.
    """
    if not memory_db.is_file():
        return None
    uri = f"{memory_db.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error as e:
        log.warning("accounts: couldn't open %s to read a name: %s", memory_db, e)
        return None
    try:
        rows = conn.execute(
            "SELECT content FROM knowledge WHERE category IN ('profile', 'fact') "
            "AND superseded_by IS NULL AND COALESCE(sensitive, 0) = 0 "
            "ORDER BY CASE category WHEN 'profile' THEN 0 ELSE 1 END, "
            "updated_at DESC LIMIT 200"
        ).fetchall()
    except sqlite3.Error as e:
        # An older memory schema, or none: the account is called "Me".
        log.info("accounts: no name in %s (%s)", memory_db, e)
        return None
    finally:
        conn.close()
    for (content,) in rows:
        for pattern in _NAME_PATTERNS:
            match = pattern.search(str(content or ""))
            if match and match.group(1).casefold() not in ("not", "a", "an", "the"):
                return match.group(1)
    return None


def split_config(home: Path, dest: Path) -> None:
    """Move the person's keys of ``home/config.json`` into ``dest/config.json``."""
    source = home / "config.json"
    if not source.is_file():
        return
    with file_lock(source):
        try:
            doc = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            raise MigrationError(
                f"GAIA's settings at {source} can't be read ({e}), so they can't "
                "be split between the PC and your account. Fix or delete the "
                "file, then open GAIA again."
            ) from e
        if not isinstance(doc, dict):
            raise MigrationError(
                f"GAIA's settings at {source} are not a JSON object. Fix or "
                "delete the file, then open GAIA again."
            )
        moved = {k: v for k, v in doc.items() if k in ACCOUNT_CONFIG_KEYS}
        if not moved:
            return
        target = dest / "config.json"
        existing = {}
        if target.is_file():
            existing = json.loads(target.read_text(encoding="utf-8"))
        existing.update(moved)
        write_text_atomic(target, json.dumps(existing, indent=2) + "\n")
        kept = {k: v for k, v in doc.items() if k not in ACCOUNT_CONFIG_KEYS}
        write_text_atomic(source, json.dumps(kept, indent=2) + "\n")


def _journal(home: Path) -> Path:
    return home / ACCOUNTS_SUBDIR / JOURNAL_NAME


def _move_entries(home: Path, dest: Path) -> None:
    for entry in entries_to_move(home):
        target = dest / entry.name
        if target.exists() or target.is_symlink():
            raise MigrationError(
                f"Both {entry} and {target} exist, so GAIA can't tell which to "
                "keep for your account. Move one of them out of the way, then "
                "open GAIA again."
            )
        try:
            os.replace(entry, target)
        except OSError as e:
            raise MigrationError(
                f"GAIA couldn't move {entry} into your account ({e}). Close "
                "every GAIA window, the terminal UI and `gaia` commands, then "
                "open GAIA again; it carries on where it stopped."
            ) from e


#: Entries that never sit in a folder GAIA owns: their presence means the
#: machine home points at someone's real home or another program's folder.
_NOT_GAIAS = (
    ".ssh",
    ".bashrc",
    ".profile",
    "Desktop",
    "Documents",
    "Downloads",
    "AppData",
)


def check_movable(home: Path) -> None:
    """Refuse to move anything out of a folder GAIA doesn't own.

    Raises:
        MigrationError: *home* is a filesystem root, a user's home, or holds
            what only a user's home holds.
    """
    from gaia.config import unsafe_gaia_home_reason

    resolved = home.resolve()
    user_home = Path.home().resolve()
    default = default_gaia_home()
    if unsafe_gaia_home_reason(resolved, user_home) is not None:
        raise MigrationError(
            f"GAIA's folder resolves to {resolved}, which is a filesystem root or "
            "holds your home folder, so GAIA won't move anything in it into an "
            "account. Point GAIA_HOME at a folder of GAIA's own (the default is "
            f"{default}) and open GAIA again."
        )
    found = [name for name in _NOT_GAIAS if (home / name).exists()]
    if found:
        raise MigrationError(
            f"{resolved} holds {', '.join(found)}, so it doesn't look like GAIA's "
            "own folder, and GAIA won't move anything in it into an account. "
            f"Point GAIA_HOME at a folder of GAIA's own (the default is {default}) "
            "and open GAIA again."
        )


def needs_migration(home: Optional[Path] = None) -> bool:
    home = home if home is not None else machine_home()
    return not accounts_file(home).exists() or _journal(home).exists()


def ensure_accounts(home: Optional[Path] = None) -> str:
    """Make sure this PC has accounts; return the administrator's id.

    The first call makes the administrator from today's data; an interrupted
    one is finished. Later calls only read.

    Raises:
        MigrationError: an entry couldn't be moved; the message says what to do.
    """
    home = home if home is not None else machine_home()
    if not needs_migration(home):
        return registry.require(home).admin().id
    home.mkdir(parents=True, exist_ok=True)
    check_movable(home)
    (home / ACCOUNTS_SUBDIR).mkdir(exist_ok=True, mode=0o700)
    with file_lock(accounts_file(home)):
        forget_accounts_cache()
        journal = _journal(home)
        if accounts_file(home).exists() and not journal.exists():
            return registry.require(home).admin().id
        if journal.exists():
            state = json.loads(journal.read_text(encoding="utf-8"))
            account_id = check_account_id(state["account_id"])
            name = state["name"]
        else:
            account_id = registry.new_account_id()
            name = name_from_memory(home / "memory.db") or DEFAULT_FIRST_NAME
            write_text_atomic(
                journal, json.dumps({"account_id": account_id, "name": name}) + "\n"
            )
        dest = account_home(account_id, home)
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        _move_entries(home, dest)
        split_config(home, dest)
        if not accounts_file(home).exists():
            registry.create_first(name, home, account_id=account_id)
        journal.unlink()
    log.info("accounts: made the first account %s from GAIA's data", account_id)
    return account_id
