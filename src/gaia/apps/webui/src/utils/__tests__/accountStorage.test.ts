// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';

/** A Storage-shaped object with its own prototype, so patching it leaves jsdom's alone. */
function makeStorage(seed: Record<string, string> = {}): Storage {
    const data = new Map(Object.entries(seed));
    class FakeStorage {
        getItem(k: string) { return data.has(k) ? data.get(k)! : null; }
        setItem(k: string, v: string) { data.set(k, String(v)); }
        removeItem(k: string) { data.delete(k); }
        key(i: number) { return Array.from(data.keys())[i] ?? null; }
        clear() { data.clear(); }
        get length() { return data.size; }
    }
    const s = new FakeStorage() as unknown as Storage;
    (s as unknown as { raw: Map<string, string> }).raw = data;
    return s;
}

const rawOf = (s: Storage) => (s as unknown as { raw: Map<string, string> }).raw;

describe('per-account window state', () => {
    it('keeps each account\'s keys apart and moves the pre-accounts ones to the first', async () => {
        const mod = await import('../accountStorage');
        const storage = makeStorage({ 'gaia-chat-theme': 'dark', 'gaia.acct.guest00001:gaia-chat-theme': 'light' });
        mod.installAccountStorage('admin00001', storage);

        expect(storage.getItem('gaia-chat-theme')).toBeNull();
        expect(mod.adoptLegacyState(storage)).toBe(true);
        expect(storage.getItem('gaia-chat-theme')).toBe('dark');
        expect(rawOf(storage).has('gaia-chat-theme')).toBe(false);
        // Another account's saved state is out of reach.
        expect(storage.length).toBe(2);
        storage.setItem('gaia:draft:new-chat', 'hello');
        expect(rawOf(storage).get('gaia.acct.admin00001:gaia:draft:new-chat')).toBe('hello');
        expect(rawOf(storage).get('gaia.acct.guest00001:gaia-chat-theme')).toBe('light');
        storage.clear();
        expect(rawOf(storage).get('gaia.acct.guest00001:gaia-chat-theme')).toBe('light');
        expect(mod.adoptLegacyState(storage)).toBe(false);
        expect(() => mod.installAccountStorage('guest00001', storage)).toThrow();
    });
});
