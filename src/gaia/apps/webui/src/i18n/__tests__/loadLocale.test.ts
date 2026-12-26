// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';

// A fresh registry without the test setup's allLocales, as the desktop window starts.
async function freshRegistry() {
    vi.resetModules();
    return import('../registry');
}

describe('languages load on demand', () => {
    it('starts with only English and loads another when asked', async () => {
        const r = await freshRegistry();
        expect(r.isLocaleLoaded('en')).toBe(true);
        for (const { meta } of r.LOCALES.filter((l) => l.meta.code !== 'en')) {
            expect(r.isLocaleLoaded(meta.code)).toBe(false);
            expect(() => r.getLocale(meta.code)).toThrow(/isn't loaded yet/);
            await r.loadLocale(meta.code);
            expect(r.getLocale(meta.code).meta).toEqual(meta);
            expect(r.translate(meta.code, 'sidebar.newChat')).not.toBe('');
        }
    });

    it('names an unknown language instead of loading English', async () => {
        const r = await freshRegistry();
        await expect(r.loadLocale('xx')).rejects.toThrow(/Unknown UI locale "xx"/);
    });

    it('lays out a language before its messages load', async () => {
        const r = await freshRegistry();
        expect(r.getLocaleMeta('ar').dir).toBe('rtl');
        expect(r.withHint('ar', 'إرسال', 'Enter')).toContain('Enter');
    });
});
