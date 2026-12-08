# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The machine's list of accounts: ``<machine home>/accounts.json``.

One administrator (the account that set GAIA up, or the one made from the data
GAIA had before accounts) and any number of guests. Only the administrator
creates, changes, restricts and removes guests, and changes machine settings.
Managing an account never means reading it: nothing here opens an account's
chats, memory, documents or sign-ins.

Every change is one locked read-modify-write of the file, written owner-only.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import time
import unicodedata
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from gaia.accounts import locks
from gaia.home import (
    ACCOUNTS_SUBDIR,
    account_home,
    accounts_file,
    check_account_id,
    forget_accounts_cache,
    machine_home,
    read_accounts_doc,
)
from gaia.utils.file_lock import FileLockError, file_lock, write_text_atomic

SCHEMA_VERSION = 1

ROLE_ADMIN = "admin"
ROLE_GUEST = "guest"

#: Avatar colours offered when adding an account; any ``#rrggbb`` is accepted.
COLORS = (
    "#e05d44",
    "#f08c00",
    "#2b8a3e",
    "#1c7ed6",
    "#7048e8",
    "#c2255c",
    "#0b7285",
    "#5c6b73",
)

NAME_MAX = 40
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

#: Idle minutes before an open account locks itself; 0 never does.
IDLE_LOCK_CHOICES = (0, 5, 15, 30, 60)
DEFAULT_IDLE_LOCK_MINUTES = 15

#: Shown where a guest meets something the administrator turned off.
RESTRICTED_MESSAGE = "Your administrator turned this off"


class AccountsError(Exception):
    """An account change that can't be made; the message says why."""

    status = 400


class AccountNotFound(AccountsError):
    status = 404


class NotAllowed(AccountsError):
    """The account asking may not do this (a guest managing others)."""

    status = 403


class InvalidAccountChange(AccountsError):
    status = 422


class AccountConflict(AccountsError):
    status = 409


@dataclass(frozen=True)
class Restrictions:
    """What the administrator lets a guest do. The administrator has none."""

    #: May turn on Full access (gated tools run without asking).
    full_access: bool = False
    #: May let chats use the internet (web search and pages).
    internet: bool = True
    #: May use cloud models (Local only can be turned off).
    cloud_models: bool = True
    #: May connect apps and accounts (mail, calendar, MCP servers).
    connectors: bool = True
    #: May install skills.
    skill_installs: bool = True

    def to_doc(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_doc(cls, doc: Any) -> "Restrictions":
        if doc is None:
            return cls()
        if not isinstance(doc, dict):
            raise InvalidAccountChange("Restrictions must be a set of on/off choices.")
        known = {f.name for f in fields(cls)}
        values = {}
        for key, value in doc.items():
            if key not in known:
                raise InvalidAccountChange(f"There is no restriction called {key!r}.")
            if not isinstance(value, bool):
                raise InvalidAccountChange(f"{key!r} must be on or off (true/false).")
            values[key] = value
        return cls(**values)


#: The administrator's restrictions: everything allowed.
UNRESTRICTED = Restrictions(
    full_access=True,
    internet=True,
    cloud_models=True,
    connectors=True,
    skill_installs=True,
)


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    color: str
    role: str
    created_at: float
    last_used_at: Optional[float] = None
    order: int = 0
    lock: Optional[locks.LockHash] = None
    idle_lock_minutes: int = DEFAULT_IDLE_LOCK_MINUTES
    #: The administrator reset this guest's PIN; told once, at its next open.
    pin_reset_notice: bool = False
    restrictions: Restrictions = field(default_factory=Restrictions)
    #: Its keyring entries carry no account prefix: the account made from the
    #: data GAIA had before accounts, whose sign-ins were saved that way.
    legacy_keyring: bool = False
    #: The guest deleted itself; the administrator's backend finishes it.
    pending_removal: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def has_lock(self) -> bool:
        return self.lock is not None

    @property
    def effective_restrictions(self) -> Restrictions:
        return UNRESTRICTED if self.is_admin else self.restrictions

    @property
    def keyring_prefix(self) -> str:
        """Prepended to every keyring username this account saves."""
        return "" if self.legacy_keyring else f"acct-{self.id}:"

    def to_doc(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "color": self.color,
            "role": self.role,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "order": self.order,
            "lock": self.lock.to_doc() if self.lock else None,
            "idle_lock_minutes": self.idle_lock_minutes,
            "pin_reset_notice": self.pin_reset_notice,
            "restrictions": self.restrictions.to_doc(),
            "legacy_keyring": self.legacy_keyring,
            "pending_removal": self.pending_removal,
        }

    @classmethod
    def from_doc(cls, doc: dict) -> "Account":
        try:
            lock_doc = doc.get("lock")
            account = cls(
                id=check_account_id(doc["id"]),
                name=str(doc["name"]),
                color=str(doc.get("color") or COLORS[0]),
                role=str(doc["role"]),
                created_at=float(doc.get("created_at") or 0.0),
                last_used_at=(
                    float(doc["last_used_at"])
                    if doc.get("last_used_at") is not None
                    else None
                ),
                order=int(doc.get("order") or 0),
                lock=locks.LockHash.from_doc(lock_doc) if lock_doc else None,
                idle_lock_minutes=int(
                    doc.get("idle_lock_minutes", DEFAULT_IDLE_LOCK_MINUTES)
                ),
                pin_reset_notice=bool(doc.get("pin_reset_notice", False)),
                restrictions=Restrictions.from_doc(doc.get("restrictions")),
                legacy_keyring=bool(doc.get("legacy_keyring", False)),
                pending_removal=bool(doc.get("pending_removal", False)),
            )
        except (KeyError, TypeError, ValueError, AccountsError) as e:
            raise AccountsError(
                f"An account in {accounts_file()} is damaged ({e}). Restore the "
                "file from a backup, or run `gaia account reset-admin`."
            ) from e
        if account.role not in (ROLE_ADMIN, ROLE_GUEST):
            raise AccountsError(
                f"Account {account.id} in {accounts_file()} has an unknown role "
                f"{account.role!r}."
            )
        return account

    def public(self) -> dict:
        """What every account may see about it: no restrictions, no lock hash."""
        return {
            "id": self.id,
            "name": self.name,
            "color": self.color,
            "role": self.role,
            "has_lock": self.has_lock,
            "order": self.order,
            "last_used_at": self.last_used_at,
        }


@dataclass
class AccountsDoc:
    accounts: List[Account]
    last_account_id: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def ordered(self) -> List[Account]:
        """Every account in the order the administrator set, but those being
        removed."""
        return sorted(
            (a for a in self.accounts if not a.pending_removal),
            key=lambda a: (a.order, a.created_at),
        )

    def pending_removals(self) -> List[Account]:
        return [a for a in self.accounts if a.pending_removal]

    def get(self, account_id: str) -> Account:
        for account in self.accounts:
            if account.id == account_id:
                return account
        raise AccountNotFound(
            f"There is no account {account_id!r}. `gaia account list` shows them."
        )

    def find(self, key: str) -> Account:
        """The account whose id is *key*, or whose name is (case ignored)."""
        for account in self.ordered():
            if account.id == key:
                return account
        folded = (key or "").strip().casefold()
        for account in self.ordered():
            if account.name.casefold() == folded:
                return account
        names = ", ".join(a.name for a in self.ordered())
        raise AccountNotFound(
            f"There is no account called {key!r}. This PC has: {names}."
        )

    def admin(self) -> Account:
        for account in self.accounts:
            if account.is_admin:
                return account
        raise AccountsError(
            f"{accounts_file()} has no administrator. Run `gaia account "
            "reset-admin` from a terminal on this PC to make one."
        )

    def guests(self) -> List[Account]:
        return [a for a in self.ordered() if not a.is_admin]

    def put(self, account: Account) -> None:
        self.accounts = [account if a.id == account.id else a for a in self.accounts]

    def to_doc(self) -> dict:
        doc = dict(self.extra)
        doc.update(
            {
                "version": SCHEMA_VERSION,
                "last_account_id": self.last_account_id,
                "accounts": [
                    a.to_doc()
                    for a in sorted(
                        self.accounts, key=lambda a: (a.order, a.created_at)
                    )
                ],
            }
        )
        return doc

    @classmethod
    def from_doc(cls, doc: dict) -> "AccountsDoc":
        version = doc.get("version", SCHEMA_VERSION)
        if not isinstance(version, int) or version > SCHEMA_VERSION:
            raise AccountsError(
                f"{accounts_file()} was written by a newer GAIA (version "
                f"{version!r}). Update GAIA to use these accounts."
            )
        accounts = [Account.from_doc(a) for a in doc["accounts"]]
        extra = {
            k: v
            for k, v in doc.items()
            if k not in ("version", "last_account_id", "accounts")
        }
        last = doc.get("last_account_id")
        return cls(accounts=accounts, last_account_id=last, extra=extra)


def new_account_id() -> str:
    return secrets.token_hex(5)


def check_name(name: Any, taken: List[str]) -> str:
    """A tidy account name, or :class:`InvalidAccountChange` with the rule."""
    if not isinstance(name, str):
        raise InvalidAccountChange("An account name must be text.")
    cleaned = " ".join(name.split())
    if not cleaned:
        raise InvalidAccountChange("An account needs a name.")
    if any(unicodedata.category(c).startswith("C") for c in cleaned):
        raise InvalidAccountChange("An account name can't hold control characters.")
    if len(cleaned) > NAME_MAX:
        raise InvalidAccountChange(
            f"An account name has at most {NAME_MAX} characters."
        )
    folded = cleaned.casefold()
    if any(folded == other.casefold() for other in taken):
        raise AccountConflict(f"There is already an account called {cleaned!r}.")
    return cleaned


def check_color(color: Any) -> str:
    if not isinstance(color, str) or not _COLOR_RE.match(color):
        raise InvalidAccountChange("An avatar colour is written #rrggbb.")
    return color.lower()


def check_idle_minutes(minutes: Any) -> int:
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, int)
        or minutes not in IDLE_LOCK_CHOICES
    ):
        raise InvalidAccountChange(
            "Lock after idle is one of "
            + ", ".join(str(m) for m in IDLE_LOCK_CHOICES)
            + " minutes (0 never locks)."
        )
    return minutes


# ── Reading and writing ────────────────────────────────────────────────────


def load(home: Optional[Path] = None) -> Optional[AccountsDoc]:
    """The accounts on this PC, or None before the first one exists."""
    doc = read_accounts_doc(home)
    return None if doc is None else AccountsDoc.from_doc(doc)


def require(home: Optional[Path] = None) -> AccountsDoc:
    doc = load(home)
    if doc is None:
        raise AccountsError(
            "This PC has no GAIA accounts yet. Open GAIA once, or run "
            "`gaia account list`, and GAIA makes the first one from your data."
        )
    return doc


def _write(path: Path, doc: AccountsDoc) -> None:
    write_text_atomic(path, json.dumps(doc.to_doc(), indent=2) + "\n", mode=0o600)
    forget_accounts_cache()


def edit(mutate: Callable[[AccountsDoc], Any], home: Optional[Path] = None) -> Any:
    """Apply *mutate* to the accounts as one locked read-modify-write.

    Returns what *mutate* returns.
    """
    path = accounts_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with file_lock(path):
            forget_accounts_cache()
            doc = load(home)
            if doc is None:
                raise AccountsError(
                    "This PC has no GAIA accounts yet; open GAIA once so it "
                    "makes the first one."
                )
            result = mutate(doc)
            _write(path, doc)
    except FileLockError as e:
        raise AccountsError(f"Couldn't change GAIA's accounts: {e}") from e
    return result


def create_first(
    name: str, home: Optional[Path] = None, *, account_id: Optional[str] = None
) -> Account:
    """Write the first ``accounts.json``, holding one administrator.

    Raises :class:`AccountConflict` if this PC already has accounts.
    """
    path = accounts_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path):
        forget_accounts_cache()
        if load(home) is not None:
            raise AccountConflict("This PC already has GAIA accounts.")
        now = time.time()
        admin = Account(
            id=account_id or new_account_id(),
            name=check_name(name, []),
            color=COLORS[3],
            role=ROLE_ADMIN,
            created_at=now,
            last_used_at=now,
            legacy_keyring=True,
        )
        doc = AccountsDoc(accounts=[admin], last_account_id=admin.id)
        _write(path, doc)
    account_home(admin.id, home).mkdir(parents=True, exist_ok=True, mode=0o700)
    return admin


# ── Who may do what ────────────────────────────────────────────────────────


def require_admin(doc: AccountsDoc, actor_id: str) -> Account:
    actor = doc.get(actor_id)
    if not actor.is_admin:
        raise NotAllowed("Only the administrator can do this.")
    return actor


def _self_or_admin(doc: AccountsDoc, actor_id: str, target_id: str) -> Account:
    actor = doc.get(actor_id)
    if actor_id != target_id and not actor.is_admin:
        raise NotAllowed("Only the administrator can change other accounts.")
    return actor


# ── Changes ────────────────────────────────────────────────────────────────


def add_guest(
    actor_id: str,
    name: str,
    color: Optional[str] = None,
    *,
    restrictions: Optional[Restrictions] = None,
    lock: Optional[locks.LockHash] = None,
    home: Optional[Path] = None,
) -> Account:
    """Add a guest. The administrator must have a lock first, or no one
    could keep a guest out of the administrator's account."""

    def _add(doc: AccountsDoc) -> Account:
        admin = require_admin(doc, actor_id)
        if not admin.has_lock:
            raise AccountConflict(
                "Set a PIN or passphrase on the administrator account first. "
                "Without one, anyone using a guest account could switch to "
                "the administrator and change their own restrictions."
            )
        taken = [a.name for a in doc.accounts]
        account = Account(
            id=new_account_id(),
            name=check_name(name, taken),
            color=(
                check_color(color) if color else COLORS[len(doc.accounts) % len(COLORS)]
            ),
            role=ROLE_GUEST,
            created_at=time.time(),
            order=max(a.order for a in doc.accounts) + 1,
            lock=lock,
            restrictions=restrictions or Restrictions(),
        )
        doc.accounts.append(account)
        return account

    account = edit(_add, home)
    account_home(account.id, home).mkdir(parents=True, exist_ok=True, mode=0o700)
    return account


def update(
    actor_id: str,
    target_id: str,
    *,
    name: Optional[str] = None,
    color: Optional[str] = None,
    restrictions: Optional[Restrictions] = None,
    idle_lock_minutes: Optional[int] = None,
    home: Optional[Path] = None,
) -> Account:
    """Rename, recolour or restrict an account.

    Guests change their own name, colour and idle time; only the administrator
    changes other accounts or anyone's restrictions, and the administrator has
    none to change.
    """

    def _update(doc: AccountsDoc) -> Account:
        actor = _self_or_admin(doc, actor_id, target_id)
        target = doc.get(target_id)
        changes: Dict[str, Any] = {}
        if name is not None:
            taken = [a.name for a in doc.accounts if a.id != target_id]
            changes["name"] = check_name(name, taken)
        if color is not None:
            changes["color"] = check_color(color)
        if idle_lock_minutes is not None:
            changes["idle_lock_minutes"] = check_idle_minutes(idle_lock_minutes)
        if restrictions is not None:
            if not actor.is_admin:
                raise NotAllowed("Only the administrator can change restrictions.")
            if target.is_admin:
                raise InvalidAccountChange("The administrator has no restrictions.")
            changes["restrictions"] = restrictions
        updated = replace(target, **changes)
        doc.put(updated)
        return updated

    return edit(_update, home)


def reorder(actor_id: str, ordered_ids: List[str], home: Optional[Path] = None) -> None:
    def _reorder(doc: AccountsDoc) -> None:
        require_admin(doc, actor_id)
        known = {a.id for a in doc.accounts}
        if set(ordered_ids) != known or len(ordered_ids) != len(known):
            raise InvalidAccountChange("The new order must list every account once.")
        for index, account_id in enumerate(ordered_ids):
            doc.put(replace(doc.get(account_id), order=index))

    edit(_reorder, home)


def set_lock(
    actor_id: str,
    target_id: str,
    kind: str,
    secret: str,
    *,
    current_secret: Optional[str] = None,
    home: Optional[Path] = None,
) -> Account:
    """Set or change *target_id*'s lock. Only its own account sets it, and a
    changed lock needs the old one; the administrator resets guests' instead."""
    new_lock = locks.hash_secret(kind, secret)

    def _set(doc: AccountsDoc) -> Account:
        if actor_id != target_id:
            raise NotAllowed(
                "Only the account itself sets its lock. The administrator can "
                "reset a guest's PIN instead."
            )
        target = doc.get(target_id)
        if target.lock is not None and not locks.matches(
            target.lock, current_secret or ""
        ):
            raise NotAllowed("The current PIN or passphrase is not right.")
        updated = replace(target, lock=new_lock, pin_reset_notice=False)
        doc.put(updated)
        return updated

    return edit(_set, home)


def remove_lock(
    actor_id: str, current_secret: str, home: Optional[Path] = None
) -> Account:
    """Take a guest's own lock off. The administrator's stays while guests exist."""

    def _remove(doc: AccountsDoc) -> Account:
        target = doc.get(actor_id)
        if target.is_admin and doc.guests():
            raise InvalidAccountChange(
                "The administrator account keeps its lock while there are "
                "guest accounts; otherwise any guest could open it."
            )
        if target.lock is None:
            return target
        if not locks.matches(target.lock, current_secret or ""):
            raise NotAllowed("The current PIN or passphrase is not right.")
        updated = replace(target, lock=None)
        doc.put(updated)
        return updated

    return edit(_remove, home)


def reset_guest_lock(
    actor_id: str, target_id: str, home: Optional[Path] = None
) -> Account:
    """The administrator clears a guest's forgotten PIN; the guest is told next time."""

    def _reset(doc: AccountsDoc) -> Account:
        require_admin(doc, actor_id)
        target = doc.get(target_id)
        if target.is_admin:
            raise InvalidAccountChange(
                "The administrator's PIN is reset from a terminal on this PC: "
                "`gaia account reset-admin`."
            )
        updated = replace(target, lock=None, pin_reset_notice=target.lock is not None)
        doc.put(updated)
        return updated

    return edit(_reset, home)


def clear_pin_notice(account_id: str, home: Optional[Path] = None) -> None:
    def _clear(doc: AccountsDoc) -> None:
        target = doc.get(account_id)
        if target.pin_reset_notice:
            doc.put(replace(target, pin_reset_notice=False))

    edit(_clear, home)


def verify(account_id: str, secret: str, home: Optional[Path] = None) -> Account:
    """The account when *secret* opens it; raises otherwise.

    Raises:
        locks.TooManyTries: too many wrong answers in a row.
        NotAllowed: the answer was wrong.
    """
    account = require(home).get(account_id)
    if account.lock is None:
        return account
    locks.THROTTLE.check(account_id)
    if locks.matches(account.lock, secret):
        locks.THROTTLE.succeeded(account_id)
        return account
    wait = locks.THROTTLE.failed(account_id)
    if wait:
        raise locks.TooManyTries(wait)
    raise NotAllowed("That PIN or passphrase is not right.")


def mark_used(account_id: str, home: Optional[Path] = None) -> None:
    """Record *account_id* as the one opened last."""

    def _mark(doc: AccountsDoc) -> None:
        target = doc.get(account_id)
        doc.put(replace(target, last_used_at=time.time()))
        doc.last_account_id = account_id

    edit(_mark, home)


def remove(
    actor_id: str,
    target_id: str,
    confirm_name: str,
    *,
    home: Optional[Path] = None,
    before_delete: Optional[Callable[[Account], None]] = None,
) -> Account:
    """Remove *target_id* and everything it keeps.

    The administrator removes guests; a guest removes itself. The name must
    be typed back exactly. *before_delete* runs with the account still on disk
    (to stop its work and revoke its sign-ins); the folder goes after.
    """
    doc = require(home)
    _self_or_admin(doc, actor_id, target_id)
    target = doc.get(target_id)
    if target.is_admin:
        raise InvalidAccountChange("The administrator account can't be removed.")
    if (confirm_name or "").strip() != target.name:
        raise InvalidAccountChange(
            f"Type the account name, {target.name}, exactly to remove it."
        )
    if before_delete is not None:
        before_delete(target)

    def _drop(doc: AccountsDoc) -> None:
        doc.get(target_id)
        doc.accounts = [a for a in doc.accounts if a.id != target_id]
        if doc.last_account_id == target_id:
            doc.last_account_id = doc.admin().id

    edit(_drop, home)
    folder = account_home(target_id, home)
    if folder.exists():
        shutil.rmtree(folder)
    return target


def request_removal(
    actor_id: str, confirm_name: str, home: Optional[Path] = None
) -> Account:
    """A guest deletes itself: mark it, and return the administrator, whose
    backend finishes the removal once this account's backend has stopped."""

    def _mark(doc: AccountsDoc) -> Account:
        target = doc.get(actor_id)
        if target.is_admin:
            raise InvalidAccountChange("The administrator account can't be removed.")
        if (confirm_name or "").strip() != target.name:
            raise InvalidAccountChange(
                f"Type the account name, {target.name}, exactly to remove it."
            )
        doc.put(replace(target, pending_removal=True))
        admin = doc.admin()
        doc.last_account_id = admin.id
        return admin

    return edit(_mark, home)


def reset_admin(home: Optional[Path] = None) -> Account:
    """Clear the administrator's lock, for a forgotten PIN (terminal only)."""

    def _reset(doc: AccountsDoc) -> Account:
        admin = doc.admin()
        updated = replace(admin, lock=None)
        doc.put(updated)
        return updated

    return edit(_reset, home)


def storage_bytes(account_id: str, home: Optional[Path] = None) -> int:
    """How much disk *account_id*'s folder uses; nothing in it is opened."""
    total = 0
    root = account_home(account_id, home)
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except FileNotFoundError:
                # Deleted while counting (SQLite drops its journal).
                continue
    return total


def account_dirs(home: Optional[Path] = None) -> List[Path]:
    base = (home if home is not None else machine_home()) / ACCOUNTS_SUBDIR
    return sorted(p for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
