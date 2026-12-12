// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The open account, the others on this PC, and switching between them (#10108).
 *
 * Each account has its own backend, so switching moves the window to that
 * backend's address; this account's backend keeps its work running and locks
 * itself if it has a lock.
 */

import { create } from 'zustand';
import * as accountsApi from '../services/accountsApi';
import type { AccountSummary, CurrentAccount, OpenedAccount, RestrictionKey } from '../types/accounts';
import { log } from '../utils/logger';

/** `code` of the backend's 423 while the account is locked. */
export const ACCOUNT_LOCKED = 'account_locked';

interface AccountState {
    /** False on a PC without accounts: no switcher, nothing changes. */
    enabled: boolean;
    me: CurrentAccount | null;
    accounts: AccountSummary[];
    isAdmin: boolean;
    /** The avatar colours offered when adding or editing an account. */
    colors: string[];
    /** This account's screens are locked (start-up, idle, or switched away). */
    locked: boolean;
    switcherOpen: boolean;
    /** The account the window is moving to. */
    switchingTo: string | null;
    /** Why the last account couldn't be opened, and which it was. */
    switchError: { id: string; message: string } | null;
    load: () => Promise<void>;
    refreshList: () => Promise<void>;
    setLocked: (locked: boolean) => void;
    setSwitcherOpen: (open: boolean) => void;
    switchTo: (id: string) => Promise<void>;
    goTo: (opened: OpenedAccount) => Promise<void>;
}

/** Move the window to *opened*: in the desktop app, its main process loads it. */
async function moveWindow(opened: OpenedAccount): Promise<void> {
    const shell = window.gaiaAPI?.accounts;
    if (shell) {
        await shell.switchTo({ port: opened.port, accountId: opened.account_id });
        return;
    }
    const url = new URL(opened.url);
    url.searchParams.set('account', opened.account_id);
    window.location.assign(url.toString());
}

export const useAccountStore = create<AccountState>((set, get) => ({
    enabled: false,
    me: null,
    accounts: [],
    isAdmin: true,
    colors: [],
    locked: false,
    switcherOpen: false,
    switchingTo: null,
    switchError: null,

    load: async () => {
        const list = await accountsApi.listAccounts();
        if (!list.enabled) {
            set({ enabled: false, me: null, accounts: [], isAdmin: true, locked: false });
            return;
        }
        const me = await accountsApi.getCurrentAccount();
        set({
            enabled: true,
            me,
            accounts: list.accounts,
            isAdmin: me.role === 'admin',
            colors: list.colors ?? [],
            locked: me.locked,
        });
    },

    refreshList: async () => {
        if (!get().enabled) return;
        const list = await accountsApi.listAccounts();
        set({ accounts: list.accounts });
    },

    setLocked: (locked) => set({ locked }),
    setSwitcherOpen: (open) => set({ switcherOpen: open, switchError: open ? null : get().switchError }),

    switchTo: async (id) => {
        const { me } = get();
        if (!me || id === me.id) { set({ switcherOpen: false }); return; }
        set({ switchingTo: id, switchError: null });
        try {
            await get().goTo(await accountsApi.openAccount(id));
        } catch (err) {
            log.system.error('Could not open the account', err);
            set({ switchingTo: null, switchError: { id, message: err instanceof Error ? err.message : String(err) } });
        }
    },

    goTo: async (opened) => {
        set({ switchingTo: opened.account_id, switcherOpen: false });
        await moveWindow(opened);
    },
}));

/** Note a backend answer: a 423 with the lock's code means this account just locked. */
export function noteLockAnswer(status: number, body: string): void {
    if (status !== 423) return;
    try {
        if (JSON.parse(body)?.code !== ACCOUNT_LOCKED) return;
    } catch {
        return;
    }
    if (!useAccountStore.getState().locked) useAccountStore.setState({ locked: true });
}

/** Initials for an avatar: the first letter of the name, as the person wrote it. */
export function initialOf(name: string): string {
    const first = Array.from(name.trim())[0];
    return first ? first.toLocaleUpperCase() : '?';
}

/** False when the open account's administrator turned *key* off; true on a PC without accounts. */
export function useAllowed(key: RestrictionKey): boolean {
    return useAccountStore((s) => !s.enabled || !s.me || s.me.restrictions[key]);
}

/** True for the administrator, and on a PC without accounts: machine settings are theirs. */
export function useIsAdmin(): boolean {
    return useAccountStore((s) => !s.enabled || s.isAdmin);
}
