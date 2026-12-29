// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Locale } from '../types';

afterEach(() => {
    localStorage.removeItem('gaia-chat-locale');
    vi.doUnmock('../locales/ar');
    vi.resetModules();
});

describe('picking a language the window has not loaded', () => {
    it('loads it, then switches the layout and saves the choice', async () => {
        vi.resetModules();
        const registry = await import('../registry');
        const { useChatStore } = await import('../../stores/chatStore');
        expect(registry.isLocaleLoaded('ar')).toBe(false);

        useChatStore.getState().setLocale('ar');
        await vi.waitFor(() => expect(useChatStore.getState().locale).toBe('ar'));

        expect(registry.isLocaleLoaded('ar')).toBe(true);
        expect(useChatStore.getState().pendingLocale).toBeNull();
        expect(document.documentElement.dir).toBe('rtl');
        expect(localStorage.getItem('gaia-chat-locale')).toBe('ar');
        useChatStore.getState().setLocale('en');
        expect(document.documentElement.dir).toBe('ltr');
    });

    /** The store with Arabic arriving only when `finish` or `fail` says so. */
    async function withSlowArabic() {
        vi.resetModules();
        const { ar } = await vi.importActual<{ ar: Locale }>('../locales/ar');
        let finish!: () => void;
        let fail!: (e: Error) => void;
        const arrives = new Promise<{ ar: Locale }>((resolve, reject) => {
            finish = () => resolve({ ar });
            fail = reject;
        });
        vi.doMock('../locales/ar', () => arrives);
        const { useChatStore } = await import('../../stores/chatStore');
        const registry = await import('../registry');
        return { store: useChatStore, registry, finish, fail };
    }

    it.each(['de', 'en'])('keeps the last pick (%s) when an earlier language arrives after it', async (last) => {
        const { store, registry, finish } = await withSlowArabic();
        store.getState().setLocale('ar');
        store.getState().setLocale(last);
        await vi.waitFor(() => expect(store.getState().locale).toBe(last));

        finish();
        await vi.waitFor(() => expect(registry.isLocaleLoaded('ar')).toBe(true));
        expect(store.getState().locale).toBe(last);
        expect(document.documentElement.dir).toBe('ltr');
        expect(localStorage.getItem('gaia-chat-locale')).toBe(last);
    });

    it('keeps the current language and names the one that failed', async () => {
        const { store, fail } = await withSlowArabic();
        store.getState().setLocale('en');
        store.getState().setLocale('ar');
        fail(new Error('gone after an update'));
        await vi.waitFor(() => expect(store.getState().failedLocale).toBe('ar'));
        expect(store.getState().pendingLocale).toBeNull();
        expect(store.getState().locale).toBe('en');
        expect(localStorage.getItem('gaia-chat-locale')).toBe('en');

        store.getState().setLocale('en');
        expect(store.getState().failedLocale).toBeNull();
    });

    it('stays quiet when a language nobody wants any more fails', async () => {
        const { store, registry, fail } = await withSlowArabic();
        store.getState().setLocale('ar');
        const failed = registry.loadLocale('ar');
        store.getState().setLocale('de');
        fail(new Error('gone after an update'));
        await expect(failed).rejects.toThrow();
        await vi.waitFor(() => expect(store.getState().locale).toBe('de'));
        expect(store.getState().failedLocale).toBeNull();
    });
});
