// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { stripIsolates } from '../../i18n/registry';
import { translator } from '../../i18n/useT';
import { riskNoteText } from '../riskNote';

const en = translator('en');
const ar = translator('ar');
const NOTE = "GAIA can't check where this command reads or writes: python3 runs code, which can read and write anywhere you can. It can reach files outside the folders this chat may use.";

describe('riskNoteText', () => {
    it('leaves English as Fast and light wrote it', () => {
        expect(stripIsolates(riskNoteText(NOTE, en))).toBe(NOTE);
        const online = NOTE.replace(/\.$/, ", and GAIA can't tell whether it goes online.");
        expect(stripIsolates(riskNoteText(online, en))).toBe(online);
    });

    it('translates the note and its reason into Arabic', () => {
        const said = stripIsolates(riskNoteText(NOTE, ar));
        expect(said).toMatch(/^لا يستطيع GAIA التحقق/);
        expect(said).toContain('python3 يشغّل تعليمات برمجية');
    });

    it('says the note without a reason it does not know, rather than in English', () => {
        const odd = NOTE.replace('python3 runs code, which can read and write anywhere you can', 'git is pointed at another folder');
        expect(stripIsolates(riskNoteText(odd, en))).toBe(odd);
        expect(stripIsolates(riskNoteText(odd, ar))).toMatch(/^لا يستطيع GAIA التحقق[^:]*\./);
    });

    it('translates the note on a reminder nothing can deliver yet', () => {
        const note = "Nothing will deliver this yet: automations reach you only through Discord, which isn't connected.";
        expect(stripIsolates(riskNoteText(note, en))).toBe(note);
        expect(stripIsolates(riskNoteText(note, ar))).toMatch(/^لن يصلك هذا بعد/);
    });

    it('says in each language that a web read sends an address to another site', () => {
        const sent = 'This sends https://intranet.example/plan to api.microlink.io, another site.';
        expect(stripIsolates(riskNoteText(sent, en))).toBe(sent);
        for (const locale of ['ar', 'es-419', 'pt-BR'] as const) {
            const said = stripIsolates(riskNoteText(sent, translator(locale)));
            expect(said).not.toBe(sent);
            expect(said).toContain('https://intranet.example/plan');
            expect(said).toContain('api.microlink.io');
        }
    });

    it("shows any other agent's note as written", () => {
        expect(riskNoteText('Sends your commits to the remote repository.', ar)).toBe('Sends your commits to the remote repository.');
    });
});
