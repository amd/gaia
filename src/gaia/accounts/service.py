# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Account work beyond the list itself: first-open setup, copying preferences,
exporting, and cleaning up an account before it is removed.

Copying preferences and cleaning up are the two places that touch another
account's folder, and both touch only what they name: preferences, or the
account's own sign-ins.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

from gaia.accounts import backends, registry
from gaia.accounts.keys import COPYABLE_PREFERENCE_KEYS
from gaia.home import account_home, use_account
from gaia.utils.file_lock import write_text_atomic

log = logging.getLogger(__name__)

#: Written into a new account; its first open shows the short welcome setup.
WELCOME_MARKER = "welcome-pending"
#: The account's display preferences the desktop app keeps (language, theme).
UI_PREFERENCES_FILE = "ui-preferences.json"
UI_PREFERENCE_KEYS = ("locale", "theme")

POLICY_FILE = "policy.json"
_CLOUD_ALLOWED = "cloud_allowed"
_LOCAL_AI_ONLY = "local_ai_only"


def _read_json(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise registry.AccountsError(f"Couldn't read {path}: {e}") from e
    return doc if isinstance(doc, dict) else {}


def ui_preferences(account_id: str) -> Dict[str, str]:
    doc = _read_json(account_home(account_id) / UI_PREFERENCES_FILE)
    return {
        k: v for k, v in doc.items() if k in UI_PREFERENCE_KEYS and isinstance(v, str)
    }


def save_ui_preferences(account_id: str, values: Dict[str, str]) -> Dict[str, str]:
    current = ui_preferences(account_id)
    for key, value in values.items():
        if key not in UI_PREFERENCE_KEYS:
            raise registry.InvalidAccountChange(
                f"There is no preference called {key!r}."
            )
        if not isinstance(value, str) or len(value) > 32:
            raise registry.InvalidAccountChange(f"{key!r} must be a short text value.")
        current[key] = value
    folder = account_home(account_id)
    folder.mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        folder / UI_PREFERENCES_FILE, json.dumps(current, indent=2) + "\n"
    )
    return current


def welcome_pending(account_id: str) -> bool:
    return (account_home(account_id) / WELCOME_MARKER).exists()


def finish_welcome(account_id: str) -> None:
    (account_home(account_id) / WELCOME_MARKER).unlink(missing_ok=True)


def prepare_new_account(
    account: registry.Account,
    *,
    copy_from: Optional[str] = None,
    ui_prefs: Optional[Dict[str, str]] = None,
) -> List[str]:
    """Set up a new account's folder; return the preferences that fell back.

    *copy_from* copies only preferences (language, theme, model choice,
    permission mode, Internet / Local only). The new account's restrictions
    apply on top: a preference it isn't allowed falls back to the nearest
    allowed one, and its name is returned.
    """
    folder = account_home(account.id)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    (folder / WELCOME_MARKER).write_text("1", encoding="utf-8")
    fallbacks: List[str] = []
    if copy_from is None:
        if ui_prefs:
            save_ui_preferences(account.id, ui_prefs)
        return fallbacks
    source = account_home(copy_from)
    config = _read_json(source / "config.json")
    copied = {k: config[k] for k in COPYABLE_PREFERENCE_KEYS if k in config}
    allowed = account.effective_restrictions
    if copied.get("full_access") and not allowed.full_access:
        copied["full_access"] = False
        fallbacks.append("full_access")
    policy = _read_json(source / POLICY_FILE).get("network_policy", _CLOUD_ALLOWED)
    if not allowed.cloud_models:
        if policy != _LOCAL_AI_ONLY:
            fallbacks.append("network_policy")
        policy = _LOCAL_AI_ONLY
        provider = copied.get("last_provider")
        if provider not in (None, "local") or copied.get("run_mode") == "cloud":
            for key in ("last_provider", "last_model", "default_model", "run_profiles"):
                copied.pop(key, None)
            copied["run_mode"] = "local"
            fallbacks.append("model")
    if copied:
        write_text_atomic(folder / "config.json", json.dumps(copied, indent=2) + "\n")
    write_text_atomic(
        folder / POLICY_FILE, json.dumps({"network_policy": policy}, indent=2) + "\n"
    )
    prefs = ui_preferences(copy_from)
    prefs.update(ui_prefs or {})
    if prefs:
        save_ui_preferences(account.id, prefs)
    return fallbacks


def revoke_sign_ins(account: registry.Account) -> None:
    """Revoke every connector sign-in *account* holds and drop its saved secrets.

    Runs as that account, so only its own keyring entries are touched.

    Raises:
        registry.AccountsError: a sign-in couldn't be revoked; nothing is
            removed, so the person can disconnect it and try again.
    """
    with use_account(account.id):
        try:
            from gaia.connectors import api as connectors_api
            from gaia.connectors import keyring_access
            from gaia.connectors.errors import ConnectorsError
        except ImportError as e:
            log.info(
                "accounts: connectors not installed (%s); no sign-ins to revoke", e
            )
            return
        providers = sorted(
            {row["provider"] for row in connectors_api.list_connections()}
        )
        for provider in providers:
            try:
                connectors_api.revoke_connection(provider, all_accounts=True)
            except ConnectorsError as e:
                raise registry.AccountsError(
                    f"Couldn't sign {account.name} out of {provider} ({e}). "
                    "Disconnect it under Settings → Connectors in that account, "
                    "then remove the account again."
                ) from e
        from gaia.connectors import vault

        try:
            keyring_access.delete(vault.SERVICE_NAME, vault.MASTER_KEY_USERNAME)
        except keyring_access.errors.PasswordDeleteError:
            # The account never saved anything in the vault.
            pass


def before_remove(account: registry.Account) -> None:
    """Stop the account's backend and revoke its sign-ins, before its folder goes."""
    backends.stop_backend(account.id)
    revoke_sign_ins(account)


def export_account(account_id: str) -> Path:
    """A zip of everything *account_id* keeps; the caller deletes it when sent.

    Database files are copied through SQLite's backup, so a chat being written
    meanwhile is exported whole.
    """
    import sqlite3

    root = account_home(account_id)
    fd, tmp = tempfile.mkstemp(prefix=f"gaia-account-{account_id}-", suffix=".zip")
    os.close(fd)
    out = Path(tmp)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                path = Path(dirpath) / name
                rel = path.relative_to(root).as_posix()
                if name.endswith((".lock", "-wal", "-shm")) or ".lock.d/" in rel:
                    continue
                if name.endswith(".db"):
                    with tempfile.TemporaryDirectory() as scratch:
                        copy = Path(scratch) / name
                        src = sqlite3.connect(
                            f"{path.resolve().as_uri()}?mode=ro", uri=True
                        )
                        dst = sqlite3.connect(copy)
                        try:
                            src.backup(dst)
                        finally:
                            dst.close()
                            src.close()
                        zf.write(copy, rel)
                    continue
                zf.write(path, rel)
    return out


def finish_pending_removals(actor_id: str) -> List[str]:
    """Remove the guests that deleted themselves; run by the administrator.

    Returns the ids removed. One that can't be finished yet (its sign-in
    couldn't be revoked) stays marked and is logged; it is tried again later.
    """
    doc = registry.load()
    if doc is None or not doc.get(actor_id).is_admin:
        return []
    done: List[str] = []
    for account in doc.pending_removals():
        try:
            registry.remove(
                actor_id, account.id, account.name, before_delete=before_remove
            )
        except (registry.AccountsError, backends.BackendStartError) as e:
            log.error("accounts: couldn't finish removing %s yet: %s", account.id, e)
            continue
        done.append(account.id)
    return done
