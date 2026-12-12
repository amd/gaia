# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Hold a guest to what the administrator allows, wherever the guest asks.

Every check reads ``accounts.json`` at call time, so a restriction the
administrator changes applies from the guest's next request. The administrator,
and a PC without accounts, have no restrictions.
"""

from __future__ import annotations

from typing import Optional

from gaia.accounts import registry
from gaia.home import current_account_id

FULL_ACCESS = "full_access"
INTERNET = "internet"
CLOUD_MODELS = "cloud_models"
CONNECTORS = "connectors"
SKILL_INSTALLS = "skill_installs"

#: What each restriction turns off, for the refusal's message.
_WHAT = {
    FULL_ACCESS: "Full access",
    INTERNET: "The internet",
    CLOUD_MODELS: "Cloud models",
    CONNECTORS: "Connecting apps and accounts",
    SKILL_INSTALLS: "Installing skills",
}


class RestrictedError(PermissionError):
    """A guest asked for something the administrator turned off.

    ``code`` and ``restriction`` let a front end show the option as
    unavailable with the reason, not hide it.
    """

    code = "account_restricted"

    def __init__(self, restriction: str) -> None:
        self.restriction = restriction
        super().__init__(f"{_WHAT[restriction]}: {registry.RESTRICTED_MESSAGE}.")


def current_account() -> Optional[registry.Account]:
    """The account in use, or None on a PC without accounts."""
    account_id = current_account_id()
    if account_id is None:
        return None
    doc = registry.load()
    if doc is None:
        return None
    return doc.get(account_id)


def current() -> registry.Restrictions:
    """What the account in use may do."""
    account = current_account()
    if account is None:
        return registry.UNRESTRICTED
    return account.effective_restrictions


def allowed(restriction: str) -> bool:
    if restriction not in _WHAT:
        raise ValueError(f"unknown restriction {restriction!r}")
    return bool(getattr(current(), restriction))


def require(restriction: str) -> None:
    """Raise :class:`RestrictedError` when the account in use may not *restriction*."""
    if not allowed(restriction):
        raise RestrictedError(restriction)


def is_admin() -> bool:
    """True for the administrator, and on a PC without accounts."""
    account = current_account()
    return account is None or account.is_admin


class AdminOnlyError(PermissionError):
    """A guest asked to change something only the administrator may."""

    code = "admin_only"


def require_admin(what: str = "this") -> None:
    if not is_admin():
        raise AdminOnlyError(
            f"Only the administrator can change {what}. Ask them, or switch "
            "to the administrator account."
        )
