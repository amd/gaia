// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { tEn, translator } from '../../i18n/useT';
import { localizeReplyCut, splitReplyCut } from '../replyCut.core';

const NOTE = 'The model server stopped before it finished this answer. What was already written is kept above. Send your message again.';
const REPORT = 'A problem report for this was saved on this PC as GF-20261221-101112-abcd; nothing was sent anywhere.';

describe('a reply that broke off', () => {
    it('is what it had written, then the note', () => {
        expect(splitReplyCut(`Once upon a time\n\n${NOTE}\n\n${REPORT}`, 'reply_cut'))
            .toEqual({ body: 'Once upon a time', note: `${NOTE}\n\n${REPORT}` });
        expect(splitReplyCut(NOTE, 'reply_cut')).toEqual({ body: '', note: NOTE });
    });

    it('is left alone when nothing says it broke off', () => {
        expect(splitReplyCut(`It said:\n\n${NOTE}`, null)).toBeNull();
        expect(splitReplyCut("GAIA's model server stopped, so this message wasn't answered.", 'model_server_down')).toBeNull();
    });

    it('reads in the interface language, the report id as written', () => {
        const de = localizeReplyCut(translator('de'), `${NOTE}\n\n${REPORT}`);
        expect(de).toContain('Der Modellserver ist ausgefallen, bevor diese Antwort fertig war.');
        expect(de).toContain('Sende deine Nachricht erneut.');
        expect(de).toContain(REPORT);
        expect(localizeReplyCut(translator('en'), NOTE)).toBe(NOTE);
        const down = NOTE.replace('Send your message again.', tEn('server.reply.pressStartAgain'));
        expect(localizeReplyCut(translator('en'), down)).toBe(down);
        const said = NOTE.replace('The model server stopped before it finished this answer.',
            'This answer was cut off before it was finished. The model server said: out of memory.');
        expect(localizeReplyCut(translator('en'), said)).toBe(said);
        expect(localizeReplyCut(translator('de'), said)).toContain('Der Modellserver meldete: ');
        expect(localizeReplyCut(translator('ar'), down)).toContain('توقف خادم النماذج قبل أن يُكمل هذه الإجابة.');
    });

    it('names the cloud provider that dropped it, in the interface language', () => {
        const closed = 'Fireworks AI closed the connection before it finished.';
        const kept = `${closed} What was already written is kept above. Try again.`;
        expect(splitReplyCut(`Once upon a time\n\n${kept}\n\n${REPORT}`, 'reply_cut'))
            .toEqual({ body: 'Once upon a time', note: `${kept}\n\n${REPORT}` });
        expect(splitReplyCut(`${closed} Try again.`, 'reply_cut')).toEqual({ body: '', note: `${closed} Try again.` });
        expect(localizeReplyCut(translator('en'), kept)).toBe(kept);
        expect(localizeReplyCut(translator('de'), kept))
            .toContain('Fireworks AI hat die Verbindung geschlossen, bevor die Antwort fertig war.');
        const gateway = 'The AMD LLM Gateway closed the connection before it finished. Try again.';
        expect(localizeReplyCut(translator('en'), gateway)).toBe(gateway);
        expect(localizeReplyCut(translator('de'), gateway)).toContain('AMD LLM Gateway hat die Verbindung geschlossen');
        expect(localizeReplyCut(translator('de'), gateway)).not.toMatch(/^The /);
        const unnamed = 'The cloud provider closed the connection before it finished. Try again.';
        expect(localizeReplyCut(translator('de'), unnamed)).toContain('Der Cloud-Anbieter hat');
    });

    it('says why a cloud provider could not answer, in the interface language', () => {
        const faults = {
            slow: 'hat zu lange nicht geantwortet',
            unreachable: 'war nicht erreichbar.',
            offline: 'Prüfe deine Internetverbindung.',
            insecure: 'sichere Verbindung',
        } as const;
        for (const [key, german] of Object.entries(faults) as [keyof typeof faults, string][]) {
            for (const provider of ['Fireworks AI', 'The cloud provider']) {
                const note = `${tEn(`server.cut.${key}`, { provider })} Try again.`;
                expect(splitReplyCut(note, 'reply_cut')).toEqual({ body: '', note });
                expect(localizeReplyCut(translator('en'), note)).toBe(note);
                const de = localizeReplyCut(translator('de'), note);
                expect(de).toContain(german);
                expect(de).toContain(provider === 'Fireworks AI' ? provider : 'Der Cloud-Anbieter');
                expect(de).toContain('Versuche es erneut.');
            }
        }
    });

    it("keeps the connection's own words when a fault has no sentence of its own", () => {
        const failed = "Fireworks AI's connection failed: Out of memory.";
        const kept = `${failed} What was already written is kept above. Try again.`;
        expect(splitReplyCut(`Once upon a time\n\n${kept}\n\n${REPORT}`, 'reply_cut'))
            .toEqual({ body: 'Once upon a time', note: `${kept}\n\n${REPORT}` });
        expect(splitReplyCut(`${failed} Try again.`, 'reply_cut')).toEqual({ body: '', note: `${failed} Try again.` });
        const opening = {
            de: 'Fireworks AI hatte einen Verbindungsfehler: Out of memory. Was bereits geschrieben war',
            'es-419': 'Fireworks AI tuvo un error de conexión: Out of memory. Lo que ya se había escrito',
            'pt-BR': 'Fireworks AI teve um erro de conexão: Out of memory. O que já havia sido escrito',
            ar: 'فشل الاتصال مع \u2068Fireworks AI\u2069: \u2068Out of memory.\u2069 ما كُتب منها',
        } as const;
        for (const [locale, words] of Object.entries(opening) as [keyof typeof opening, string][]) {
            expect(localizeReplyCut(translator(locale), kept)).toContain(words);
        }
        for (const provider of ['Fireworks AI', 'The AMD LLM Gateway', 'The cloud provider']) {
            const note = `${provider}'s connection failed: Out of memory. Try again.`;
            expect(splitReplyCut(note, 'reply_cut')).toEqual({ body: '', note });
            expect(localizeReplyCut(translator('en'), note)).toBe(note);
            const de = localizeReplyCut(translator('de'), note);
            expect(de).toContain('Verbindungsfehler: Out of memory. Versuche es erneut.');
            expect(de).not.toContain('The ');
            if (provider === 'The cloud provider') expect(de).toMatch(/^Der Cloud-Anbieter hatte/);
        }
    });

    it('matches the sentences gaiacpp writes', () => {
        const agent = readFileSync(resolve(__dirname, '../../../../../../../cpp/src/agent.cpp'), 'utf-8');
        for (const key of ['stopped', 'lost', 'other', 'kept', 'sendAgain', 'tryAgain'] as const) {
            expect(agent).toContain(`"${tEn(`server.cut.${key}`)}"`);
        }
        for (const key of ['provider', 'slow', 'unreachable', 'offline', 'insecure'] as const) {
            expect(agent).toContain(`"${tEn(`server.cut.${key}`, { provider: '' })}"`);
        }
        expect(agent).toContain(`"${tEn('server.cut.failed', { provider: '', text: '' })}"`);
        expect(agent).toContain('"The cloud provider"');
    });
});
