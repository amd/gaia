# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Where GAIA keeps its on-disk state.

A leaf module — standard library only — so :mod:`gaia.logger`, which every
other module imports, can resolve the home without an import cycle.
:mod:`gaia.config` re-exports :func:`gaia_home`, :func:`default_gaia_home`
and :func:`devices_dir`.

GAIA's home has two levels once accounts exist (see :mod:`gaia.accounts`):

- the **machine home** (:func:`machine_home`, ``~/.gaia``) keeps what the PC
  shares: models, Lemonade, installed programs, machine settings and logs;
- each **account home** (``<machine home>/accounts/<id>``) keeps one person's
  chats, memory, documents, connectors, skills and schedules.

:func:`gaia_home` is the account home of the account in use, so code that
stores a person's data keeps calling it. Before the first account exists it
is the machine home, exactly as before accounts.
"""

import contextlib
import json
import os
import re
import stat
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

#: The Agent UI's chat data below the GAIA home: every chat's database, the
#: files attached to messages, and the copy of each document dragged into a
#: chat. Never granted as a folder: a chat opens only what is attached to it
#: (see ``PathValidator.chat_data_root_of``).
CHAT_DATA_SUBDIR = Path("chat")

#: Where the Agent UI keeps its copy of each document dragged into a chat.
DOCUMENT_COPIES_SUBDIR = CHAT_DATA_SUBDIR / "documents"

#: The account a process works for. Set by whoever starts it (the Agent UI
#: backend of that account, ``gaia --account``), inherited by its children.
ACCOUNT_ENV = "GAIA_ACCOUNT"

#: Below the machine home: one folder per account, and the list of accounts.
ACCOUNTS_SUBDIR = "accounts"
ACCOUNTS_FILE_NAME = "accounts.json"

#: Account ids are folder names and keyring prefixes, so they stay plain.
ACCOUNT_ID_RE = re.compile(r"^[a-z0-9]{6,32}$")

#: The account of the code running now, when it differs from the process's.
#: ``""`` pins the machine home (no account).
_ACCOUNT_OVERRIDE: ContextVar[Optional[str]] = ContextVar(
    "gaia_account_override", default=None
)


class AccountsFileError(RuntimeError):
    """``accounts.json`` exists but cannot be used."""


def machine_home() -> Path:
    """Return the directory that holds what the whole PC shares.

    Precedence:

    1. ``GAIA_HOME`` relocates the whole tree.
    2. ``GAIA_CONFIG_DIR`` keeps the existing config-directory override.
    3. ``~/.gaia``.
    """
    for env_var in ("GAIA_HOME", "GAIA_CONFIG_DIR"):
        raw = os.environ.get(env_var)
        if raw is None:
            continue
        raw = raw.strip()
        if not raw:
            continue
        return Path(os.path.expandvars(os.path.expanduser(raw)))
    return default_gaia_home()


def default_gaia_home() -> Path:
    """``~/.gaia``: the home of a process with no ``GAIA_HOME``, and so of the
    machine's default daemon and its Lemonade Server."""
    return Path.home() / ".gaia"


def accounts_file(home: Optional[Path] = None) -> Path:
    """The machine's list of accounts, ``<machine home>/accounts.json``."""
    return (home if home is not None else machine_home()) / ACCOUNTS_FILE_NAME


def check_account_id(account_id: str) -> str:
    """*account_id* if it is a valid account id; ``ValueError`` otherwise."""
    if not isinstance(account_id, str) or not ACCOUNT_ID_RE.match(account_id):
        raise ValueError(
            f"{account_id!r} is not an account id: ids are 6-32 lowercase "
            "letters and digits. `gaia account list` shows the accounts."
        )
    return account_id


def account_home(account_id: str, home: Optional[Path] = None) -> Path:
    """The folder that keeps *account_id*'s data."""
    base = home if home is not None else machine_home()
    return base / ACCOUNTS_SUBDIR / check_account_id(account_id)


# accounts.json, cached by (size, mtime) so gaia_home() stays a stat per call.
_cache_lock = threading.Lock()
_cache: Dict[Path, Tuple[Tuple[int, int], dict]] = {}


def read_accounts_doc(home: Optional[Path] = None) -> Optional[dict]:
    """``accounts.json`` as a dict, or None when this PC has no accounts yet.

    Raises:
        AccountsFileError: The file exists but is unreadable or malformed.
    """
    path = accounts_file(home)
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    except NotADirectoryError:
        # A parent of the path is a file (a broken GAIA_HOME) — "no accounts
        # file here", not "the accounts file is unreadable". Callers that
        # validate the home folder itself (gaia init) must get to raise their
        # own, clearer error.
        return None
    except OSError as e:
        raise AccountsFileError(f"Cannot read GAIA's accounts at {path}: {e}") from e
    key = (st.st_size, st.st_mtime_ns)
    with _cache_lock:
        cached = _cache.get(path)
        if cached is not None and cached[0] == key:
            return cached[1]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise AccountsFileError(
            f"GAIA's accounts at {path} can't be read: {e}. Restore the file "
            "from a backup, or run `gaia account reset-admin` to rebuild it."
        ) from e
    if not isinstance(doc, dict) or not isinstance(doc.get("accounts"), list):
        raise AccountsFileError(
            f"GAIA's accounts at {path} are not in the expected shape. Restore "
            "the file from a backup, or run `gaia account reset-admin` to "
            "rebuild it."
        )
    with _cache_lock:
        _cache[path] = (key, doc)
    return doc


def forget_accounts_cache() -> None:
    """Drop the cached ``accounts.json`` (after this process rewrote it)."""
    with _cache_lock:
        _cache.clear()


def _known_ids(doc: dict) -> List[str]:
    return [
        a["id"]
        for a in doc["accounts"]
        if isinstance(a, dict) and isinstance(a.get("id"), str)
    ]


def default_account_id(home: Optional[Path] = None) -> Optional[str]:
    """The account a process with no account of its own works for.

    The account opened last, else the administrator; None before the first
    account exists.
    """
    doc = read_accounts_doc(home)
    if doc is None:
        return None
    ids = _known_ids(doc)
    last = doc.get("last_account_id")
    if last in ids:
        return last
    for account in doc["accounts"]:
        if isinstance(account, dict) and account.get("role") == "admin":
            return account.get("id")
    return ids[0] if ids else None


def current_account_id() -> Optional[str]:
    """The account the running code works for, or None before accounts exist.

    An account set for this code (:func:`use_account`) wins, then the
    process's own (``GAIA_ACCOUNT``), then :func:`default_account_id`.
    """
    override = _ACCOUNT_OVERRIDE.get()
    if override is not None:
        return override or None
    raw = (os.environ.get(ACCOUNT_ENV) or "").strip()
    if raw:
        return check_account_id(raw)
    return default_account_id()


@contextlib.contextmanager
def use_account(account_id: Optional[str]) -> Iterator[None]:
    """Run the block for *account_id*; None runs it for the machine alone.

    For machine-wide services (the daemon) that work for every account in
    turn. Context-local, so concurrent tasks each keep their own.
    """
    token = _ACCOUNT_OVERRIDE.set(
        "" if account_id is None else check_account_id(account_id)
    )
    try:
        yield
    finally:
        _ACCOUNT_OVERRIDE.reset(token)


def gaia_home() -> Path:
    """Return the directory that holds the current account's data.

    The machine home until this PC has accounts; see the module docstring.
    """
    account_id = current_account_id()
    if account_id is None:
        return machine_home()
    return account_home(account_id)


#: Joins an agent id and an account id into the id of that account's own
#: sidecar of the agent, so the daemon runs one per account.
AGENT_ACCOUNT_SEP = "@"


def scoped_agent_id(agent_id: str, account_id: Optional[str] = None) -> str:
    """*agent_id* as the daemon knows the current (or given) account's copy of it."""
    account_id = account_id if account_id is not None else current_account_id()
    if account_id is None:
        return agent_id
    return f"{agent_id}{AGENT_ACCOUNT_SEP}{check_account_id(account_id)}"


def split_agent_id(scoped: str) -> Tuple[str, Optional[str]]:
    """``(agent id, account id or None)`` of a daemon agent id."""
    agent_id, sep, account_id = scoped.partition(AGENT_ACCOUNT_SEP)
    if not sep:
        return scoped, None
    return agent_id, check_account_id(account_id)


def default_account_home() -> Path:
    """:func:`gaia_home` below ``~/.gaia`` whatever ``GAIA_HOME`` says.

    For stores that deliberately ignore ``GAIA_HOME`` (the connector vault).
    """
    home = default_gaia_home()
    if os.environ.get(ACCOUNT_ENV) or _ACCOUNT_OVERRIDE.get() is not None:
        account_id = current_account_id()
    else:
        account_id = default_account_id(home)
    return home if account_id is None else account_home(account_id, home)


def devices_dir(home: Optional[Path] = None) -> Path:
    """The owner-only folder for paired devices: the listener's key, its
    certificate and the device table, under *home* (default: :func:`gaia_home`).
    """
    return (home or gaia_home()) / "devices"


def chat_data_dirs() -> List[Path]:
    """Every folder the Agent UI may keep chat data in, read at call time.

    The Agent UI resolves its home from ``GAIA_HOME`` alone, so with only
    ``GAIA_CONFIG_DIR`` set its chat data sits under ``~/.gaia`` rather than
    :func:`gaia_home`; both are listed.
    """
    dirs = [gaia_home() / CHAT_DATA_SUBDIR]
    if not (os.environ.get("GAIA_HOME") or "").strip():
        default = default_account_home() / CHAT_DATA_SUBDIR
        if default not in dirs:
            dirs.append(default)
    return dirs


#: Owner-only modes for GAIA's own data on Linux and macOS. Windows profiles
#: are already private to their account, so nothing is changed there.
PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600

#: Content stores below the GAIA home that are tightened on startup, besides
#: the home itself: chats, memory and logs.
_PRIVATE_CONTENT = (
    "chat",
    "documents",
    "sessions",
    "logs",
    "memory.db",
    "memory.db-wal",
    "memory.db-shm",
    "gaia.log",
)


def _posix() -> bool:
    return os.name != "nt"


def make_private_dir(path) -> Path:
    """Create *path* (and parents) and make it owner-only on POSIX.

    Only *path* itself is tightened; parents keep the mode they had, so a
    folder the user owns elsewhere is never changed.

    Raises:
        OSError: When the folder cannot be created or its mode cannot be set.
    """
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    if _posix() and not path.is_symlink():
        os.chmod(path, PRIVATE_DIR_MODE)
    return path


def make_private_file(path) -> Path:
    """Create *path* empty if missing, owner-only on POSIX; tighten it if present.

    A symlink is left alone: changing its target's mode would reach outside
    GAIA's data.

    Raises:
        OSError: When the file cannot be created or its mode cannot be set.
    """
    path = Path(path)
    if not _posix():
        if not path.exists():
            path.touch()
        return path
    if path.is_symlink():
        return path
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE)
    except FileExistsError:
        _drop_group_and_other(path)
    else:
        os.close(fd)
    return path


def _drop_group_and_other(path: Path) -> bool:
    """Clear the group and other bits of *path*; True when it changed."""
    # A file deleted meanwhile (SQLite drops its journal) has no mode left to fix.
    try:
        st = os.lstat(path)
        if st.st_mode & 0o077 == 0:
            return False
        os.chmod(path, stat.S_IMODE(st.st_mode) & ~0o077)
    except FileNotFoundError:
        return False
    return True


def _tighten_tree(path: Path) -> List[Path]:
    """Owner-only for *path* and everything below it, never following links."""
    changed: List[Path] = []
    if path.is_symlink() or not path.exists():
        return changed
    if _drop_group_and_other(path):
        changed.append(path)
    if path.is_dir():
        for root, dirs, files in os.walk(path):
            for name in dirs + files:
                entry = Path(root) / name
                if entry.is_symlink():
                    continue
                if _drop_group_and_other(entry):
                    changed.append(entry)
    return changed


def harden_gaia_home() -> List[Path]:
    """Make GAIA's homes and their chat, memory and log stores owner-only.

    Runs once at startup on Linux and macOS, so an install made before GAIA
    tightened its data is fixed without the user doing anything. A home GAIA
    does not own (``GAIA_HOME`` pointed at a shared folder) is left as it is.
    Returns the paths whose mode changed.

    Raises:
        OSError: When a mode GAIA owns cannot be changed.
    """
    if not _posix():
        return []
    changed: List[Path] = []
    homes: List[Path] = []
    for resolve in (machine_home, default_gaia_home):
        try:
            home = resolve()
        except RuntimeError:
            # No resolvable home: the logger already moved to a temp folder.
            continue
        if home not in homes:
            homes.append(home)
        accounts = home / ACCOUNTS_SUBDIR
        if accounts.is_dir() and not accounts.is_symlink():
            if _drop_group_and_other(accounts):
                changed.append(accounts)
            for entry in sorted(accounts.iterdir()):
                if entry.is_dir() and not entry.is_symlink() and entry not in homes:
                    homes.append(entry)
        if accounts_file(home).is_file():
            changed.extend(_tighten_tree(accounts_file(home)))
    for home in homes:
        try:
            st = os.lstat(home)
        except FileNotFoundError:
            continue
        if not os.path.isdir(home) or os.path.islink(home):
            continue
        if st.st_uid != os.getuid():  # pylint: disable=no-member
            continue
        if _drop_group_and_other(home):
            changed.append(home)
        for name in _PRIVATE_CONTENT:
            changed.extend(_tighten_tree(home / name))
        for rotated in home.glob("gaia.log.*"):
            changed.extend(_tighten_tree(rotated))
    return changed


def make_private_sqlite(db_path) -> Path:
    """Owner-only SQLite file, created before SQLite opens it.

    SQLite gives its ``-wal`` and ``-shm`` files the database file's mode, so
    creating the database owner-only covers them; existing ones are tightened
    here too.

    Raises:
        OSError: When a file cannot be created or its mode cannot be set.
    """
    db_path = Path(db_path)
    make_private_file(db_path)
    if _posix():
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{db_path}{suffix}")
            if sidecar.exists() and not sidecar.is_symlink():
                _drop_group_and_other(sidecar)
    return db_path
