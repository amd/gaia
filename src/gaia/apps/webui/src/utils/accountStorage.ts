// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Each account's saved window state (drafts, open panes, language, theme,
 * sidebar width) kept apart in one browser profile.
 *
 * The desktop app loads every account's page from the same `file://` origin,
 * so they share one localStorage. Before any store reads it, this prefixes
 * every key with the open account's id, so an account sees only its own and
 * gets them back when the window returns to it. Installed once, before the
 * app module loads (see main.tsx).
 */

const ID_RE = /^[a-z0-9]{6,32}$/;
const SESSION_KEY = 'gaia.account';
const PREFIX_ROOT = 'gaia.acct.';
/** Set in an account once the keys saved before accounts were copied into it. */
export const LEGACY_COPIED_KEY = 'gaia.accounts.legacyCopied';

interface RawStorage {
    getItem: Storage['getItem'];
    setItem: Storage['setItem'];
    removeItem: Storage['removeItem'];
    key: Storage['key'];
    clear: Storage['clear'];
    length: (this: Storage) => number;
}

let installedPrefix: string | null = null;
let raw: RawStorage | null = null;

export function accountPrefix(accountId: string): string {
    return `${PREFIX_ROOT}${accountId}:`;
}

/** The account the page was opened for (`?account=`), remembered for reloads. */
export function accountFromPage(): string | null {
    if (typeof window === 'undefined') return null;
    const fromQuery = new URLSearchParams(window.location.search).get('account');
    if (fromQuery && ID_RE.test(fromQuery)) {
        try { sessionStorage.setItem(SESSION_KEY, fromQuery); } catch { /* storage off: the query still names it */ }
        return fromQuery;
    }
    try {
        const saved = sessionStorage.getItem(SESSION_KEY);
        return saved && ID_RE.test(saved) ? saved : null;
    } catch {
        return null;
    }
}

export function installedAccount(): string | null {
    return installedPrefix ? installedPrefix.slice(PREFIX_ROOT.length, -1) : null;
}

/**
 * Prefix every localStorage key with *accountId*'s. Idempotent for one
 * account; refuses a second one, since stores already read the first.
 */
export function installAccountStorage(accountId: string, storage: Storage = window.localStorage): void {
    if (!ID_RE.test(accountId)) throw new Error(`Not an account id: ${JSON.stringify(accountId)}`);
    const prefix = accountPrefix(accountId);
    if (installedPrefix === prefix) return;
    if (installedPrefix) throw new Error('This page already keeps another account\'s state.');
    const proto = Object.getPrototypeOf(storage) as Storage;
    const ops: RawStorage = {
        getItem: proto.getItem,
        setItem: proto.setItem,
        removeItem: proto.removeItem,
        key: proto.key,
        clear: proto.clear,
        length: Object.getOwnPropertyDescriptor(proto, 'length')!.get as (this: Storage) => number,
    };
    raw = ops;
    installedPrefix = prefix;
    const ours = (target: Storage) => target === storage;
    const ownKeys = (target: Storage): string[] => {
        const keys: string[] = [];
        const n = ops.length.call(target);
        for (let i = 0; i < n; i += 1) {
            const k = ops.key.call(target, i);
            if (k !== null && k.startsWith(prefix)) keys.push(k.slice(prefix.length));
        }
        return keys;
    };
    Object.defineProperties(proto, {
        getItem: { configurable: true, value(this: Storage, k: string) { return ops.getItem.call(this, ours(this) ? prefix + k : k); } },
        setItem: { configurable: true, value(this: Storage, k: string, v: string) { ops.setItem.call(this, ours(this) ? prefix + k : k, v); } },
        removeItem: { configurable: true, value(this: Storage, k: string) { ops.removeItem.call(this, ours(this) ? prefix + k : k); } },
        key: { configurable: true, value(this: Storage, i: number) { return ours(this) ? (ownKeys(this)[i] ?? null) : ops.key.call(this, i); } },
        clear: {
            configurable: true,
            value(this: Storage) {
                if (!ours(this)) { ops.clear.call(this); return; }
                for (const k of ownKeys(this)) ops.removeItem.call(this, prefix + k);
            },
        },
        length: { configurable: true, get(this: Storage) { return ours(this) ? ownKeys(this).length : ops.length.call(this); } },
    });
}

/**
 * Move the keys saved before accounts into the account made from that data,
 * once, so no guest ever sees them. Returns true when it moved any, so the
 * caller reloads and the stores read them.
 */
export function adoptLegacyState(storage: Storage = window.localStorage): boolean {
    if (!raw || !installedPrefix) throw new Error('installAccountStorage must run first.');
    if (storage.getItem(LEGACY_COPIED_KEY)) return false;
    const legacy: string[] = [];
    const n = raw.length.call(storage);
    for (let i = 0; i < n; i += 1) {
        const k = raw.key.call(storage, i);
        if (k !== null && !k.startsWith(PREFIX_ROOT)) legacy.push(k);
    }
    for (const k of legacy) {
        const value = raw.getItem.call(storage, k);
        if (value !== null) raw.setItem.call(storage, installedPrefix + k, value);
        raw.removeItem.call(storage, k);
    }
    storage.setItem(LEGACY_COPIED_KEY, '1');
    return legacy.length > 0;
}
