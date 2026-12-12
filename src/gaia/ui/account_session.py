# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The account this Agent UI backend serves, and whether its screens are locked.

A backend serves one account for its whole life (see
:mod:`gaia.accounts.backends`). When that account has a lock, the backend
starts locked and locks again when its window switches to another account or
sits idle too long. While locked, only what a lock screen needs answers; the
account's background work keeps running.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from starlette.types import ASGIApp, Receive, Scope, Send

from gaia.accounts import registry
from gaia.home import account_home, current_account_id
from gaia.logger import get_logger
from gaia.ui.security import TUNNEL_AUTH_SCOPE_KEY

logger = get_logger(__name__)

LOCKED_CODE = "account_locked"


def locked_answer() -> dict:
    """Body of a locked account's 423; the window shows its lock screen for it."""
    return {
        "detail": "This account is locked. Enter its PIN or passphrase.",
        "code": LOCKED_CODE,
    }


#: What answers while the account is locked: the lock screen and the switcher.
LOCK_EXEMPT_PATHS = frozenset(
    {
        "/api/health",
        "/api/accounts",
        "/api/accounts/me",
        "/api/accounts/me/status",
        "/api/accounts/unlock",
    }
)
_LOCK_EXEMPT_PREFIXES = ("/api/accounts/open/",)
_GUARDED_PREFIXES = ("/api/", "/v1/")


class AccountSession:
    """Lock state of the one account this process serves."""

    def __init__(
        self, account_id: Optional[str], clock: Callable[[], float] = time.monotonic
    ):
        self.account_id = account_id
        self._clock = clock
        self._lock = threading.Lock()
        self._locked = False
        self._last_activity = clock()
        if account_id is not None:
            account = self.account()
            self._locked = account is not None and account.has_lock

    @property
    def enabled(self) -> bool:
        return self.account_id is not None

    def account(self) -> Optional[registry.Account]:
        if self.account_id is None:
            return None
        doc = registry.load()
        return None if doc is None else doc.get(self.account_id)

    def touch(self) -> None:
        with self._lock:
            self._last_activity = self._clock()

    def lock(self) -> None:
        account = self.account()
        if account is None or not account.has_lock:
            return
        with self._lock:
            self._locked = True

    def unlock(self, secret: str) -> registry.Account:
        """Open the account with its PIN or passphrase; raises on a wrong one."""
        if self.account_id is None:
            raise registry.AccountsError("This GAIA has no accounts to unlock.")
        account = registry.verify(self.account_id, secret)
        with self._lock:
            self._locked = False
            self._last_activity = self._clock()
        return account

    def is_locked(self) -> bool:
        """Locked now, counting an idle timeout that ran out since the last check."""
        account = self.account()
        if account is None or not account.has_lock:
            with self._lock:
                self._locked = False
            return False
        with self._lock:
            idle_s = account.idle_lock_minutes * 60
            if (
                not self._locked
                and idle_s
                and self._clock() - self._last_activity > idle_s
            ):
                logger.info("accounts: %s locked after idling", self.account_id)
                self._locked = True
            return self._locked


def _via_mobile_access(scope: Scope) -> bool:
    """The token check let this request in on the mobile access tunnel's token.

    Not the ``X-Forwarded-*`` headers: anyone at the PC can send those to an
    account's backend, with the app token every window carries.
    """
    return scope.get(TUNNEL_AUTH_SCOPE_KEY) is True


class AccountLockMiddleware:
    """Answer 423 to the account's screens while it is locked.

    Mobile access is paired separately and not held by the PC's lock; a
    request counts as mobile access only when it carried the tunnel's token.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        session: Optional[AccountSession] = getattr(
            getattr(scope.get("app"), "state", None), "account_session", None
        )
        if (
            session is None
            or not session.enabled
            or scope.get("method") == "OPTIONS"
            or not path.startswith(_GUARDED_PREFIXES)
            or path in LOCK_EXEMPT_PATHS
            or path.startswith(_LOCK_EXEMPT_PREFIXES)
            or _via_mobile_access(scope)
            or not session.is_locked()
        ):
            await self.app(scope, receive, send)
            return
        body = json.dumps(locked_answer()).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 423,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def due_reminders(account_id: str) -> int:
    """How many of the account's reminders are due and not yet shown.

    A count only, read from the account's memory without opening anything else.
    """
    db = account_home(account_id) / "memory.db"
    if not db.is_file():
        return 0
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM knowledge WHERE due_at IS NOT NULL AND "
            "due_at <= ? AND reminded_at IS NULL AND superseded_by IS NULL",
            (now,),
        ).fetchone()
    except sqlite3.OperationalError as e:
        # A memory written before reminders existed has no due_at column.
        logger.debug("accounts: no reminders in %s: %s", db, e)
        return 0
    finally:
        conn.close()
    return int(row[0]) if row else 0


def serving_account_id() -> Optional[str]:
    """The account this process serves: the one it was started for."""
    return current_account_id()
