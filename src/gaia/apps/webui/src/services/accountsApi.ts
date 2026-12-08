// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The accounts API of this account's backend (#10108). */

import { apiFetch, UI_HEADER } from './api';
import { getApiBase } from '../utils/apiBase';
import type {
    AccountSummary, AccountsList, AccountRestrictions, CurrentAccount, LockKind,
    NewAccountRequest, NewAccountResult, OpenedAccount,
} from '../types/accounts';

export function listAccounts(details = false): Promise<AccountsList> {
    return apiFetch<AccountsList>('GET', details ? '/accounts?details=true' : '/accounts');
}

export function getCurrentAccount(): Promise<CurrentAccount> {
    return apiFetch<CurrentAccount>('GET', '/accounts/me');
}

export function unlockAccount(secret: string): Promise<CurrentAccount> {
    return apiFetch<CurrentAccount>('POST', '/accounts/unlock', { secret });
}

export function lockAccount(): Promise<{ locked: boolean }> {
    return apiFetch<{ locked: boolean }>('POST', '/accounts/lock');
}

/** The person is using this account: holds off the idle lock. */
export function noteActivity(): Promise<{ ok: boolean }> {
    return apiFetch<{ ok: boolean }>('POST', '/accounts/activity');
}

export function openAccount(id: string): Promise<OpenedAccount> {
    return apiFetch<OpenedAccount>('POST', `/accounts/open/${encodeURIComponent(id)}`);
}

export function addAccount(body: NewAccountRequest): Promise<NewAccountResult> {
    return apiFetch<NewAccountResult>('POST', '/accounts', body);
}

export function updateAccount(
    id: string,
    body: { name?: string; color?: string; restrictions?: Partial<AccountRestrictions>; idle_lock_minutes?: number },
): Promise<AccountSummary> {
    return apiFetch<AccountSummary>('PATCH', `/accounts/${encodeURIComponent(id)}`, body);
}

export function reorderAccounts(ids: string[]): Promise<{ ok: boolean }> {
    return apiFetch<{ ok: boolean }>('PUT', '/accounts/order', { ids });
}

export function resetAccountLock(id: string): Promise<AccountSummary> {
    return apiFetch<AccountSummary>('POST', `/accounts/${encodeURIComponent(id)}/reset-lock`);
}

export function setMyLock(kind: LockKind, secret: string, currentSecret?: string): Promise<CurrentAccount> {
    return apiFetch<CurrentAccount>('PUT', '/accounts/me/lock', { kind, secret, current_secret: currentSecret });
}

export function removeMyLock(secret: string): Promise<CurrentAccount> {
    return apiFetch<CurrentAccount>('POST', '/accounts/me/lock/remove', { secret });
}

export function dismissPinNotice(): Promise<{ ok: boolean }> {
    return apiFetch<{ ok: boolean }>('POST', '/accounts/me/pin-notice/dismiss');
}

export function finishWelcome(): Promise<{ ok: boolean }> {
    return apiFetch<{ ok: boolean }>('POST', '/accounts/me/welcome/done');
}

export function saveUiPreferences(prefs: { locale?: string; theme?: string }): Promise<Record<string, string>> {
    return apiFetch<Record<string, string>>('PUT', '/accounts/me/ui-preferences', prefs);
}

export function removeAccount(id: string, confirmName: string): Promise<{ removed: AccountSummary }> {
    return apiFetch<{ removed: AccountSummary }>('POST', `/accounts/${encodeURIComponent(id)}/remove`, { confirm_name: confirmName });
}

/** A guest deletes itself; the answer is where the window goes next. */
export function removeMyAccount(confirmName: string): Promise<OpenedAccount> {
    return apiFetch<OpenedAccount>('POST', '/accounts/me/remove', { confirm_name: confirmName });
}

/** Everything this account keeps, as one zip, downloaded through the browser. */
export async function exportMyAccount(): Promise<Blob> {
    const res = await fetch(`${getApiBase()}/accounts/me/export`, { headers: UI_HEADER });
    if (!res.ok) throw new Error(`Export failed (HTTP ${res.status}): ${await res.text().catch(() => '')}`);
    return res.blob();
}
