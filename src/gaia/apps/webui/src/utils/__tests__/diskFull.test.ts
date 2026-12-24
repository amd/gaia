// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The backend's full-disk sentences reach the person in their own language, wherever they surface.

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { en } from '../../i18n/locales/en';
import { applyLocale } from '../../i18n/registry';
import { translator } from '../../i18n/translator';
import { ApiError, apiFetch } from '../../services/apiFetch';
import { diskFullRef, localizeDiskFull } from '../diskFull.core';
import { serverMessageText } from '../failedTurn';
import { requestErrorText } from '../requestErrors.core';
import { classifyChatError } from '../streamErrors.core';
import { describeUploadError } from '../uploadErrors.core';

const SAVE = "The disk is full (C:), so GAIA couldn't save this; free some space on it and you can carry on.";
const ANSWER = "The disk is full (C:), so GAIA couldn't save this answer; copy it if you need it, then free some space and you can carry on.";
const LOCALES = ['en', 'de', 'es-419', 'pt-BR', 'ar'];
const FULL_WORD: Record<string, string> = { en: 'full', de: 'voll', 'es-419': 'lleno', 'pt-BR': 'cheio', ar: 'ممتلئ' };

const answer507 = () => new Response(
    JSON.stringify({ detail: { status: 'disk_full', message: SAVE, drive: 'C:' } }), { status: 507 },
);

afterEach(() => {
    vi.unstubAllGlobals();
    applyLocale('en');
});

describe('a full disk', () => {
    it("is worded as the backend's own sentences in English", () => {
        const python = readFileSync(resolve(__dirname, '../../../../../disk_full.py'), 'utf8').replace(/"\s+f?"/g, '');
        for (const key of ['diskFull.message', 'diskFull.answerNotSaved'] as const) {
            expect(python).toContain(en.messages[key]);
        }
        expect(localizeDiskFull(translator('en'), SAVE)).toBe(SAVE);
        expect(localizeDiskFull(translator('en'), ANSWER)).toBe(ANSWER);
    });

    it.each(LOCALES)('is said in %s, with the drive', (code) => {
        const t = translator(code);
        for (const sentence of [SAVE, ANSWER]) {
            const said = localizeDiskFull(t, sentence);
            expect(said).toContain(FULL_WORD[code]);
            expect(said).toContain('C:');
            if (code !== 'en') expect(said).not.toBe(sentence);
        }
        expect(localizeDiskFull(t, SAVE)).not.toBe(localizeDiskFull(t, ANSWER));
    });

    it('keeps the words around it, and a Linux mount point', () => {
        const de = translator('de');
        expect(localizeDiskFull(de, `notes.pdf: ${SAVE.replace('C:', '/home')}`)).toBe(`notes.pdf: ${de('diskFull.message', { drive: '/home' })}`);
        expect(diskFullRef('database is locked')).toBeNull();
        expect(localizeDiskFull(de, 'database is locked')).toBe('database is locked');
    });

    it('reads in the app language in any failed request', async () => {
        applyLocale('de');
        const de = translator('de');
        vi.stubGlobal('fetch', vi.fn(async () => answer507()));
        const err = await apiFetch('POST', '/sessions', {}).catch((e: unknown) => e);
        expect(err).toBeInstanceOf(ApiError);
        expect((err as ApiError).message).toBe(de('diskFull.message', { drive: 'C:' }));
        expect((err as ApiError).reason).toBe('disk_full');
    });

    it('never blames the model, the connection or a bug', () => {
        const de = translator('de');
        const said = de('diskFull.message', { drive: 'C:' });
        expect(classifyChatError(new Error(SAVE), de)).toEqual({ kind: 'stream', text: said });
        expect(requestErrorText(new ApiError('x', 507, SAVE, 'disk_full'), de)).toBe(said);
        expect(serverMessageText(de, SAVE)).toBe(said);
        const upload = describeUploadError(de, { filename: 'notes.pdf', error: SAVE, kind: 'disk_full' });
        expect(upload).toMatchObject({ detail: said, icon: 'warning', report: null });
    });
});
