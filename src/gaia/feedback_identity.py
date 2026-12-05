# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The random feedback ID that groups one install's reports, and the key that deletes them.

The ID is a UUIDv4 made from random bytes only: never from the hardware, the
user name or an email. Every report carries it, so the team can see that three
reports came from the same install. With it goes a random secret that never
leaves this PC except to delete this install's reports; a report carries only
its SHA-256 (``feedback_key``), so knowing the ID is not enough to delete.

Both live in ``<GAIA home>/feedback_id.json``:
``{"id": "<uuid4>", "secret": "<random>"}``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

STATE_FILE = "feedback_id.json"
_UUID4 = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_SECRET = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_LOCK = threading.Lock()


class FeedbackIdentityError(Exception):
    """The feedback ID file can't be read or written."""


@dataclass(frozen=True)
class Identity:
    id: str
    secret: str

    @property
    def key_hash(self) -> str:
        """What a report carries instead of the secret."""
        return hashlib.sha256(self.secret.encode("ascii")).hexdigest()


def state_path() -> Path:
    from gaia.home import gaia_home

    return gaia_home() / STATE_FILE


def _new() -> Identity:
    return Identity(id=str(uuid.uuid4()), secret=secrets.token_urlsafe(32))


def _read(path: Path) -> Optional[Identity]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise FeedbackIdentityError(f"Couldn't read {path}: {e}") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise FeedbackIdentityError(
            f"{path} is not valid JSON ({e}). Delete it and the next report makes a new ID."
        ) from e
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("id"), str)
        or not _UUID4.match(data["id"])
        or not isinstance(data.get("secret"), str)
        or not _SECRET.match(data["secret"])
    ):
        raise FeedbackIdentityError(
            f"{path} doesn't hold a feedback ID and key. Delete it and the next report "
            "makes a new ID."
        )
    return Identity(id=data["id"], secret=data["secret"])


def _write(path: Path, ident: Identity) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # mkstemp creates the file readable by this user only.
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".feedback_id.")
    except OSError as e:
        raise FeedbackIdentityError(f"Couldn't write {path}: {e}") from e
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"id": ident.id, "secret": ident.secret}, f)
        os.replace(tmp, path)
    except OSError as e:
        Path(tmp).unlink(missing_ok=True)
        raise FeedbackIdentityError(f"Couldn't write {path}: {e}") from e


def current(path: Optional[Path] = None) -> Optional[Identity]:
    """This install's ID, or None when no report has made one yet."""
    with _LOCK:
        return _read(path or state_path())


def ensure(path: Optional[Path] = None) -> Identity:
    """This install's ID, made the first time a report needs one."""
    path = path or state_path()
    with _LOCK:
        found = _read(path)
        if found is not None:
            return found
        made = _new()
        _write(path, made)
        return made


def renew(path: Optional[Path] = None) -> Identity:
    """Replace the ID (and its key) with fresh random ones."""
    path = path or state_path()
    with _LOCK:
        made = _new()
        _write(path, made)
        return made


def forget(path: Optional[Path] = None) -> None:
    """Remove the ID; the next report makes a new one."""
    path = path or state_path()
    with _LOCK:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            raise FeedbackIdentityError(f"Couldn't delete {path}: {e}") from e
