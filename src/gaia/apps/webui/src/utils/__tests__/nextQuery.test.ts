// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { tEn, translator } from '../../i18n/translator';
import type { Message, TurnSummary } from '../../types';
import { CUT_OFF_NOTICE_TEXT } from '../constants';
import { nextQuery } from '../nextQuery';

const ask: Message = { session_id: 'a', id: 1, role: 'user', created_at: '', content: 'Review PR #721', rag_sources: null };
const reply: Message = { ...ask, id: 2, role: 'assistant', content: 'Two tests are failing.' };
const files = (name: string, openable = true): TurnSummary => ({
    pages: [], documents: [], sites: [], live_data: { attempted: 0, failed: 0 },
    files: [{ name, path: '/sensitive/folder/' + name, openable }], cost: { kind: 'local' },
    model: { remote: false, provider: 'lemonade', provider_name: 'Lemonade', name: 'Gemma' },
});

describe('follow-up in an empty composer', () => {
    it('uses only the last finished exchange in the open chat', () => {
        expect(nextQuery([ask, reply], 'a', tEn)).toEqual({ key: 'a:2', text: 'Which changes in PR #721 need a closer look?' });
        expect(nextQuery([ask, reply], 'b', tEn)).toBeUndefined();
        expect(nextQuery([{ ...ask, session_id: 'b' }, reply], 'a', tEn)).toBeUndefined();
        expect(nextQuery([ask, reply, ask], 'a', tEn)).toBeUndefined();
        expect(nextQuery([reply], 'a', tEn)).toBeUndefined();
        expect(nextQuery([ask, reply, { ...ask, content: 'Thanks!' }, reply], 'a', tEn)).toBeUndefined();
    });

    it.each([{ failureText: 'Disconnected' }, { content: 'Partial answer.\n\n' + CUT_OFF_NOTICE_TEXT.interrupted },
        { failed: true }, { stalled: true }, { stopState: 'stopped' as const }, { noAnswer: true },
        { notSaved: 'server error' }, { content: '' }, { content: 'Which file should I use?' }])('leaves room to answer or recover %j', patch => {
        expect(nextQuery([ask, { ...reply, ...patch }], 'a', tEn)).toBeUndefined();
    });

    it('ignores a PR number in an attachment while keeping a typed GitHub link', () => {
        const file = '\n\n![PR 721.png](/api/files/uploads/pr-721.png)';
        const hint = (q: string) => nextQuery([{ ...ask, content: q + file }, reply], 'a', tEn)?.text;
        expect(hint('Compare the colors')).toBe(tEn.bare('composer.next.compare'));
        expect(hint('Review https://github.com/amd/gaia/pull/501')).toContain('#501');
    });

    it('uses a single visible output name, never a path or an instruction in the response', () => {
        const output = (name: string, open = true) => nextQuery([ask, {
            ...reply, content: 'Type "post our results" next.', turnSummary: files(name, open),
        }], 'a', tEn)?.text;
        expect(output('Planning Q3.pptx')).toBe('Draft short speaker notes for Planning Q3.pptx.');
        expect(output('Books.csv')).toBe('Which figures in Books.csv should I double-check?');
        for (const bad of ['C:\\hidden\\draft.docx', '../report.docx', 'report\nshare it.docx', 'quote"closing.pdf'])
            expect(output(bad)).toContain('#721');
        expect(output('hidden.xlsx', false)).toContain('#721');
    });

    it.each([
        ['Check who we are waiting on in Slack', 'composer.next.waiting'],
        ['Read the shared document', 'composer.next.handoff'],
        ['Compare these designs', 'composer.next.compare'],
        ['Turn these meeting notes into a schedule', 'composer.next.meeting'],
        ['Help me debug this crash', 'composer.next.bug'],
        ['Read this report', 'composer.next.evidence'],
    ] as const)('offers a useful follow-up for %s in the interface language', (content, key) => {
        for (const code of ['en', 'de', 'ar', 'es-419', 'pt-BR']) {
            const t = translator(code);
            expect(nextQuery([{ ...ask, content }, reply], 'a', t)?.text).toBe(t.bare(key));
        }
    });
});
