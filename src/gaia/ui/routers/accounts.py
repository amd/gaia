# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Accounts in the Agent UI: switch, lock, add, manage and remove (#10108).

This backend serves one account (``request.app.state.account_session``).
Switching opens the other account's own backend and hands the window its
address; nothing of this account goes with it. The administrator manages
guests here, but sees only their name, avatar, last use and size on disk.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from gaia.accounts import backends, locks, registry, service
from gaia.ui import api_token

from ..account_session import AccountSession, due_reminders, locked_answer
from ..security import require_local_pc, require_ui_header

router = APIRouter(tags=["accounts"])

_STATUS_TIMEOUT_S = 1.5


def _session(request: Request) -> AccountSession:
    session = getattr(request.app.state, "account_session", None)
    if session is None or not session.enabled:
        raise HTTPException(
            status_code=409,
            detail="This GAIA has no accounts yet. Restart the GAIA app so it "
            "sets up the first one from your data.",
        )
    return session


def _raise(error: Exception) -> None:
    if isinstance(error, locks.TooManyTries):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "too_many_tries",
                "message": str(error),
                "wait_s": error.wait_s,
            },
        ) from error
    if isinstance(error, locks.LockSecretError):
        raise HTTPException(status_code=422, detail=str(error)) from error
    if isinstance(error, registry.AccountsError):
        raise HTTPException(status_code=error.status, detail=str(error)) from error
    if isinstance(error, backends.BackendStartError):
        raise HTTPException(status_code=502, detail=str(error)) from error
    raise error


def _sibling_status(account_id: str) -> Dict[str, Any]:
    """What the switcher shows of another account: counts, never content."""
    status: Dict[str, Any] = {
        "running": False,
        "busy": False,
        "needs_approval": 0,
        "reminders": due_reminders(account_id),
    }
    port = backends.running_port(account_id)
    if port is None:
        return status
    try:
        r = requests.get(
            f"http://127.0.0.1:{port}/api/accounts/me/status",
            headers={"Authorization": f"Bearer {api_token.read_token()}"},
            timeout=_STATUS_TIMEOUT_S,
        )
    except requests.exceptions.RequestException:
        return status
    if r.status_code != 200:
        return status
    body = r.json()
    status.update(
        running=True,
        busy=bool(body.get("busy")),
        needs_approval=int(body.get("needs_approval") or 0),
        reminders=int(body.get("reminders") or 0),
    )
    return status


def _sibling_statuses(account_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """:func:`_sibling_status` for each account, asked side by side.

    Blocking (HTTP calls and SQLite reads): run it off the event loop, so
    streaming chats keep going while the switcher loads.
    """
    if not account_ids:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(account_ids))) as pool:
        return dict(zip(account_ids, pool.map(_sibling_status, account_ids)))


def own_status(account_id: str) -> Dict[str, Any]:
    from .._chat_helpers import _active_sse_handlers

    handlers = list(_active_sse_handlers.values())
    busy = any(
        getattr(h, "in_process_turn_active", False)
        or getattr(h, "active_relay_run_id", None) is not None
        for h in handlers
    )
    waiting = sum(1 for h in handlers if getattr(h, "_confirm_id", None) is not None)
    return {
        "busy": busy,
        "needs_approval": waiting,
        "reminders": due_reminders(account_id),
    }


def _me(session: AccountSession, account: registry.Account) -> Dict[str, Any]:
    doc = registry.require()
    return {
        **account.public(),
        "locked": session.is_locked(),
        "idle_lock_minutes": account.idle_lock_minutes,
        "pin_reset_notice": account.pin_reset_notice,
        "lock_kind": account.lock.kind if account.lock else None,
        "restrictions": account.effective_restrictions.to_doc(),
        "has_guests": bool(doc.guests()),
        "legacy_keyring": account.legacy_keyring,
        "welcome_pending": service.welcome_pending(account.id),
        "ui_preferences": service.ui_preferences(account.id),
    }


def _finish_removals_soon(request: Request, admin_id: str) -> None:
    """Finish guests' own deletes in the background, one pass at a time."""
    state = request.app.state
    if (
        getattr(state, "account_removals", None) is not None
        and not state.account_removals.done()
    ):
        return
    state.account_removals = asyncio.ensure_future(
        asyncio.to_thread(service.finish_pending_removals, admin_id)
    )


@router.get("/api/accounts")
async def list_accounts(request: Request, details: bool = False) -> Dict[str, Any]:
    """Every account's name and avatar, for the switcher and the lock screen.

    ``details`` (administrator only) adds each account's size on disk and,
    for guests, their restrictions, for Settings → Accounts.
    """
    session: Optional[AccountSession] = getattr(
        request.app.state, "account_session", None
    )
    if session is None or not session.enabled:
        return {"enabled": False, "current_id": None, "accounts": []}
    doc = await asyncio.to_thread(registry.require)
    me = doc.get(session.account_id)
    if me.is_admin and doc.pending_removals():
        _finish_removals_soon(request, me.id)
    if details and not me.is_admin:
        raise HTTPException(status_code=403, detail="Only the administrator sees this.")
    locked = await asyncio.to_thread(session.is_locked)
    if details and locked:
        # The lock screen gets names and avatars only, never Settings → Accounts.
        return JSONResponse(status_code=423, content=locked_answer())
    ordered = doc.ordered()
    others = [a.id for a in ordered if a.id != me.id]
    statuses: Dict[str, Dict[str, Any]] = {}
    if others and not locked:
        statuses = await asyncio.to_thread(_sibling_statuses, others)
    sizes: Dict[str, int] = {}
    if details:
        sizes = await asyncio.to_thread(
            lambda: {a.id: registry.storage_bytes(a.id) for a in ordered}
        )
    rows: List[Dict[str, Any]] = []
    for account in ordered:
        row = account.public()
        if account.id in statuses:
            row["status"] = statuses[account.id]
        if details:
            row["storage_bytes"] = sizes[account.id]
            if not account.is_admin:
                row["restrictions"] = account.restrictions.to_doc()
        rows.append(row)
    return {
        "enabled": True,
        "current_id": me.id,
        "is_admin": me.is_admin,
        "accounts": rows,
        "colors": list(registry.COLORS),
        "idle_lock_choices": list(registry.IDLE_LOCK_CHOICES),
    }


@router.get("/api/accounts/me")
async def get_me(request: Request) -> Dict[str, Any]:
    session = _session(request)
    account = await asyncio.to_thread(session.account)
    return _me(session, account)


@router.get("/api/accounts/me/status")
async def get_status(request: Request) -> Dict[str, Any]:
    """Counts the other accounts' switchers show; never any content."""
    session = _session(request)
    return await asyncio.to_thread(own_status, session.account_id)


class SecretBody(BaseModel):
    secret: str


@router.post("/api/accounts/unlock", dependencies=[Depends(require_ui_header)])
async def unlock(body: SecretBody, request: Request) -> Dict[str, Any]:
    session = _session(request)
    try:
        account = await asyncio.to_thread(session.unlock, body.secret)
    except (registry.AccountsError, locks.TooManyTries) as e:
        _raise(e)
    return _me(session, account)


@router.post("/api/accounts/lock", dependencies=[Depends(require_ui_header)])
async def lock_now(request: Request) -> Dict[str, Any]:
    session = _session(request)
    await asyncio.to_thread(session.lock)
    return {"locked": session.is_locked()}


@router.post("/api/accounts/activity", dependencies=[Depends(require_ui_header)])
async def activity(request: Request) -> Dict[str, Any]:
    """The person is using this account: hold off the idle lock."""
    session = _session(request)
    session.touch()
    return {"ok": True}


@router.post(
    "/api/accounts/open/{account_id}",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def open_account(account_id: str, request: Request) -> Dict[str, Any]:
    """Open *account_id*: start its backend if needed and return its address.

    This account locks itself when the window leaves it.
    """
    session = _session(request)
    try:
        doc = await asyncio.to_thread(registry.require)
        doc.get(account_id)
        if account_id == session.account_id:
            port = request.app.state.port
        else:
            port = await asyncio.to_thread(backends.ensure_backend, account_id)
        await asyncio.to_thread(registry.mark_used, account_id)
    except (registry.AccountsError, backends.BackendStartError) as e:
        _raise(e)
    if account_id != session.account_id:
        await asyncio.to_thread(session.lock)
    host = request.url.hostname or "127.0.0.1"
    return {"account_id": account_id, "port": port, "url": f"http://{host}:{port}/"}


class LockBody(BaseModel):
    kind: str
    secret: str


class RestrictionsBody(BaseModel):
    full_access: Optional[bool] = None
    internet: Optional[bool] = None
    cloud_models: Optional[bool] = None
    connectors: Optional[bool] = None
    skill_installs: Optional[bool] = None

    def to_restrictions(self) -> registry.Restrictions:
        values = {k: v for k, v in self.model_dump().items() if v is not None}
        return registry.Restrictions.from_doc(values)


class NewAccountBody(BaseModel):
    name: str
    color: Optional[str] = None
    restrictions: Optional[RestrictionsBody] = None
    lock: Optional[LockBody] = None
    #: The administrator's own lock, set first when adding the first guest.
    admin_lock: Optional[LockBody] = None
    copy_preferences_from: Optional[str] = None
    ui_preferences: Optional[Dict[str, str]] = None


@router.post(
    "/api/accounts",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def add_account(body: NewAccountBody, request: Request) -> Dict[str, Any]:
    """Add a guest (administrator only). Its first open runs a short welcome."""
    session = _session(request)

    def _add() -> Dict[str, Any]:
        doc = registry.require()
        admin = registry.require_admin(doc, session.account_id)
        if body.admin_lock is not None and not admin.has_lock:
            registry.set_lock(
                admin.id, admin.id, body.admin_lock.kind, body.admin_lock.secret
            )
        if body.copy_preferences_from is not None:
            doc.get(body.copy_preferences_from)
        guest_lock = (
            locks.hash_secret(body.lock.kind, body.lock.secret) if body.lock else None
        )
        account = registry.add_guest(
            admin.id,
            body.name,
            body.color,
            restrictions=(
                body.restrictions.to_restrictions() if body.restrictions else None
            ),
            lock=guest_lock,
        )
        fallbacks = service.prepare_new_account(
            account,
            copy_from=body.copy_preferences_from,
            ui_prefs=body.ui_preferences,
        )
        return {"account": account.public(), "fallbacks": fallbacks}

    try:
        return await asyncio.to_thread(_add)
    except (registry.AccountsError, locks.LockSecretError) as e:
        _raise(e)


class UpdateBody(BaseModel):
    name: Optional[str] = None
    color: Optional[str] = None
    restrictions: Optional[RestrictionsBody] = None
    idle_lock_minutes: Optional[int] = None


@router.patch("/api/accounts/{account_id}", dependencies=[Depends(require_ui_header)])
async def update_account(
    account_id: str, body: UpdateBody, request: Request
) -> Dict[str, Any]:
    """Rename, recolour, restrict, or change idle locking.

    A guest changes its own name, colour and idle time; only the administrator
    changes other accounts and restrictions.
    """
    session = _session(request)

    def _update() -> registry.Account:
        restrictions = None
        if body.restrictions is not None:
            # Inside the try: an account that is gone answers 404, not 500.
            current = registry.require().get(account_id).restrictions.to_doc()
            current.update(
                {
                    k: v
                    for k, v in body.restrictions.model_dump().items()
                    if v is not None
                }
            )
            restrictions = registry.Restrictions.from_doc(current)
        return registry.update(
            session.account_id,
            account_id,
            name=body.name,
            color=body.color,
            restrictions=restrictions,
            idle_lock_minutes=body.idle_lock_minutes,
        )

    try:
        account = await asyncio.to_thread(_update)
    except registry.AccountsError as e:
        _raise(e)
    return account.public()


class OrderBody(BaseModel):
    ids: List[str]


@router.put("/api/accounts/order", dependencies=[Depends(require_ui_header)])
async def reorder(body: OrderBody, request: Request) -> Dict[str, Any]:
    session = _session(request)
    try:
        await asyncio.to_thread(registry.reorder, session.account_id, body.ids)
    except registry.AccountsError as e:
        _raise(e)
    return {"ok": True}


@router.post(
    "/api/accounts/{account_id}/reset-lock",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def reset_lock(account_id: str, request: Request) -> Dict[str, Any]:
    """The administrator clears a guest's forgotten PIN; the guest is told."""
    session = _session(request)
    try:
        account = await asyncio.to_thread(
            registry.reset_guest_lock, session.account_id, account_id
        )
    except registry.AccountsError as e:
        _raise(e)
    return account.public()


class SetLockBody(BaseModel):
    kind: str
    secret: str
    current_secret: Optional[str] = None


@router.put(
    "/api/accounts/me/lock",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def set_my_lock(body: SetLockBody, request: Request) -> Dict[str, Any]:
    session = _session(request)
    try:
        account = await asyncio.to_thread(
            registry.set_lock,
            session.account_id,
            session.account_id,
            body.kind,
            body.secret,
            current_secret=body.current_secret,
        )
    except (registry.AccountsError, locks.LockSecretError) as e:
        _raise(e)
    session.touch()
    return _me(session, account)


@router.post(
    "/api/accounts/me/lock/remove",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def remove_my_lock(body: SecretBody, request: Request) -> Dict[str, Any]:
    session = _session(request)
    try:
        account = await asyncio.to_thread(
            registry.remove_lock, session.account_id, body.secret
        )
    except registry.AccountsError as e:
        _raise(e)
    return _me(session, account)


@router.post(
    "/api/accounts/me/pin-notice/dismiss", dependencies=[Depends(require_ui_header)]
)
async def dismiss_pin_notice(request: Request) -> Dict[str, Any]:
    session = _session(request)
    await asyncio.to_thread(registry.clear_pin_notice, session.account_id)
    return {"ok": True}


@router.post("/api/accounts/me/welcome/done", dependencies=[Depends(require_ui_header)])
async def welcome_done(request: Request) -> Dict[str, Any]:
    session = _session(request)
    await asyncio.to_thread(service.finish_welcome, session.account_id)
    return {"ok": True}


@router.put(
    "/api/accounts/me/ui-preferences", dependencies=[Depends(require_ui_header)]
)
async def save_ui_preferences(body: Dict[str, str], request: Request) -> Dict[str, str]:
    session = _session(request)
    try:
        return await asyncio.to_thread(
            service.save_ui_preferences, session.account_id, body
        )
    except registry.AccountsError as e:
        _raise(e)


@router.get(
    "/api/accounts/me/export",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def export_me(request: Request) -> FileResponse:
    """Everything this account keeps, as one zip."""
    session = _session(request)
    path = await asyncio.to_thread(service.export_account, session.account_id)
    account = await asyncio.to_thread(session.account)
    safe = (
        "".join(c for c in account.name if c.isalnum() or c in " -_").strip()
        or "account"
    )
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"GAIA {safe}.zip",
        background=BackgroundTask(path.unlink),
    )


class RemoveBody(BaseModel):
    confirm_name: str


@router.post(
    "/api/accounts/me/remove",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def remove_me(body: RemoveBody, request: Request) -> Dict[str, Any]:
    """A guest deletes its own account.

    The account is marked for removal and the window moves to the
    administrator, whose backend stops this one, revokes its sign-ins and
    deletes its folder.
    """
    session = _session(request)
    try:
        admin = await asyncio.to_thread(
            registry.request_removal, session.account_id, body.confirm_name
        )
        port = await asyncio.to_thread(backends.ensure_backend, admin.id)
        await asyncio.to_thread(registry.mark_used, admin.id)
    except (registry.AccountsError, backends.BackendStartError) as e:
        _raise(e)
    host = request.url.hostname or "127.0.0.1"
    return {"account_id": admin.id, "port": port, "url": f"http://{host}:{port}/"}


@router.post(
    "/api/accounts/{account_id}/remove",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
async def remove_account(
    account_id: str, body: RemoveBody, request: Request
) -> Dict[str, Any]:
    """The administrator removes a guest and everything it keeps.

    Its backend stops and its sign-ins are revoked first.
    """
    session = _session(request)
    if account_id == session.account_id:
        raise HTTPException(
            status_code=409,
            detail="An account can't remove itself while it is open. Use "
            "Settings → My account → Delete account.",
        )
    try:
        removed = await asyncio.to_thread(
            registry.remove,
            session.account_id,
            account_id,
            body.confirm_name,
            before_delete=service.before_remove,
        )
    except (registry.AccountsError, backends.BackendStartError) as e:
        _raise(e)
    return {"removed": removed.public()}
