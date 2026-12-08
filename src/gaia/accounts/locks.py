# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An account's lock: a PIN or passphrase, kept only as a salted scrypt hash.

The lock stops people at GAIA's screens. It does not stop someone with full
access to this PC's files, and nothing here pretends otherwise.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional

KIND_PIN = "pin"
KIND_PASSPHRASE = "passphrase"
KINDS = (KIND_PIN, KIND_PASSPHRASE)

PIN_MIN, PIN_MAX = 4, 12
PASSPHRASE_MIN, PASSPHRASE_MAX = 6, 128

# 16 MiB of memory per check: slow to guess offline, quick enough to type.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
_SCRYPT_MAXMEM = 64 * 1024 * 1024

#: Wrong answers in a row before the lock makes the next try wait.
FREE_TRIES = 5
#: The wait after each further wrong answer, doubling up to the cap.
BACKOFF_START_S = 30
BACKOFF_CAP_S = 15 * 60


class LockSecretError(ValueError):
    """A PIN or passphrase that doesn't meet the rules."""


@dataclass(frozen=True)
class LockHash:
    """What ``accounts.json`` keeps of a lock."""

    kind: str
    salt: str
    hash: str
    n: int = SCRYPT_N
    r: int = SCRYPT_R
    p: int = SCRYPT_P

    def to_doc(self) -> dict:
        return {
            "kind": self.kind,
            "salt": self.salt,
            "hash": self.hash,
            "n": self.n,
            "r": self.r,
            "p": self.p,
        }

    @classmethod
    def from_doc(cls, doc: dict) -> "LockHash":
        try:
            lock = cls(
                kind=str(doc["kind"]),
                salt=str(doc["salt"]),
                hash=str(doc["hash"]),
                n=int(doc.get("n", SCRYPT_N)),
                r=int(doc.get("r", SCRYPT_R)),
                p=int(doc.get("p", SCRYPT_P)),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"a saved lock is incomplete: {e}") from e
        if lock.kind not in KINDS:
            raise ValueError(f"a saved lock has an unknown kind {lock.kind!r}")
        return lock


def check_secret(kind: str, secret: str) -> str:
    """*secret* when it suits *kind*; :class:`LockSecretError` with the rule if not."""
    if kind not in KINDS:
        raise LockSecretError(f"A lock is a PIN or a passphrase, not {kind!r}.")
    if not isinstance(secret, str):
        raise LockSecretError("The PIN or passphrase must be text.")
    if kind == KIND_PIN:
        if not (secret.isascii() and secret.isdigit()):
            raise LockSecretError("A PIN is digits only.")
        if not PIN_MIN <= len(secret) <= PIN_MAX:
            raise LockSecretError(f"A PIN has {PIN_MIN} to {PIN_MAX} digits.")
        return secret
    if not PASSPHRASE_MIN <= len(secret) <= PASSPHRASE_MAX:
        raise LockSecretError(
            f"A passphrase has {PASSPHRASE_MIN} to {PASSPHRASE_MAX} characters."
        )
    return secret


def _derive(secret: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        secret.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=SCRYPT_DKLEN,
        maxmem=_SCRYPT_MAXMEM,
    )


def hash_secret(kind: str, secret: str) -> LockHash:
    """A new salted hash of *secret*; raises :class:`LockSecretError` if it breaks a rule."""
    check_secret(kind, secret)
    salt = secrets.token_bytes(16)
    digest = _derive(secret, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return LockHash(kind=kind, salt=salt.hex(), hash=digest.hex())


def matches(lock: LockHash, secret: str) -> bool:
    """Whether *secret* opens *lock*, compared in constant time."""
    if not isinstance(secret, str) or not secret:
        return False
    try:
        salt = bytes.fromhex(lock.salt)
        expected = bytes.fromhex(lock.hash)
    except ValueError as e:
        raise ValueError(f"a saved lock is damaged: {e}") from e
    digest = _derive(secret, salt, lock.n, lock.r, lock.p)
    return hmac.compare_digest(digest, expected)


class TooManyTries(RuntimeError):
    """Wrong answers came too fast; the next try has to wait."""

    def __init__(self, wait_s: int) -> None:
        super().__init__(f"Too many wrong tries. Try again in {wait_s} seconds.")
        self.wait_s = wait_s


class Throttle:
    """Slows down guessing, per account, for the life of one process."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._fails: Dict[str, int] = {}
        self._until: Dict[str, float] = {}

    def check(self, account_id: str) -> None:
        """Raise :class:`TooManyTries` while *account_id* must wait."""
        with self._lock:
            until = self._until.get(account_id, 0.0)
        left = until - self._clock()
        if left > 0:
            raise TooManyTries(int(left) + 1)

    def failed(self, account_id: str) -> Optional[int]:
        """Count a wrong answer; the seconds to wait now, if any."""
        with self._lock:
            fails = self._fails.get(account_id, 0) + 1
            self._fails[account_id] = fails
            if fails < FREE_TRIES:
                return None
            wait = min(BACKOFF_CAP_S, BACKOFF_START_S * 2 ** (fails - FREE_TRIES))
            self._until[account_id] = self._clock() + wait
            return wait

    def succeeded(self, account_id: str) -> None:
        with self._lock:
            self._fails.pop(account_id, None)
            self._until.pop(account_id, None)


#: One throttle per process; every check in it goes through this one.
THROTTLE = Throttle()
