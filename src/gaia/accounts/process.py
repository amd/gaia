# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Pin a GAIA process to one account for its whole life.

Every entry point that starts work for a person (``gaia``, the Agent UI
backend) calls :func:`pin_process_account` once, before it reads any data. The
account goes into ``GAIA_ACCOUNT``, so the processes it starts work for the
same account and nothing changes under it when another window switches.
"""

from __future__ import annotations

import os
from typing import Optional

from gaia.accounts import registry
from gaia.accounts.migrate import ensure_accounts
from gaia.home import ACCOUNT_ENV, current_account_id, forget_accounts_cache


def pin_process_account(
    requested: Optional[str] = None, *, migrate: bool = False
) -> Optional[str]:
    """Pin this process to *requested* (an id or a name), else the default.

    *migrate* first turns the data GAIA kept before accounts into the first
    account (the Agent UI does; a plain ``gaia`` command does not, so a PC
    whose owner never opens the app keeps today's layout). Returns the id, or
    None on a PC without accounts.

    Raises:
        registry.AccountsError: *requested* names no account.
        gaia.accounts.migrate.MigrationError: the first account couldn't be made.
    """
    if migrate:
        ensure_accounts()
    forget_accounts_cache()
    doc = registry.load()
    if doc is None:
        if requested:
            raise registry.AccountNotFound(
                "This PC has no GAIA accounts yet. Open the GAIA app once, or "
                "run `gaia account list`, to make the first one."
            )
        return None
    if requested:
        account_id = doc.find(requested).id
    else:
        account_id = current_account_id()
        if account_id is None or account_id not in {a.id for a in doc.accounts}:
            account_id = doc.admin().id
    os.environ[ACCOUNT_ENV] = account_id
    return account_id
