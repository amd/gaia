// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';

afterEach(() => {
    localStorage.removeItem('gaia-chat-locale');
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
        expect(document.documentElement.dir).toBe('rtl');
        expect(localStorage.getItem('gaia-chat-locale')).toBe('ar');
        useChatStore.getState().setLocale('en');
        expect(document.documentElement.dir).toBe('ltr');
    });
});
