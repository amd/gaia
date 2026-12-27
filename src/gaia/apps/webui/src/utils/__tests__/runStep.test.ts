// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { stripIsolates } from '../../i18n/registry';
import { translator } from '../../i18n/translator';
import type { RunStep } from '../../types';
import { runAskText, runStepView, runTime } from '../runStep';

const en = translator('en');
const say = (step: RunStep | undefined, t = en) => {
    const { act, word, detail } = runStepView(step, t);
    return [act, word, stripIsolates(detail)];
};
const tool = (name: string, narration: string, extra: Partial<RunStep> = {}): RunStep => ({ kind: 'tool', tool: name, narration, ...extra });

describe('what a working row says', () => {
    it.each<[string, RunStep | undefined, string[]]>([
        ['an unknown step', undefined, ['tool', 'Working', '']],
        ['thinking', { kind: 'thinking' }, ['think', 'Thinking', '']],
        ['writing the answer', { kind: 'writing' }, ['think', 'Writing', '']],
        ['a file read', tool('read_file', 'Reading file: Halden.pdf'), ['read', 'Reading', 'Halden.pdf']],
        ['a page of a long read', tool('index_document', 'Indexing document', { status: 'Reading page 3 of 40…' }), ['read', 'Reading', 'page 3 of 40…']],
        ['another tool', tool('write_file', 'Writing file: notes.txt'), ['tool', 'Writing file', 'notes.txt']],
        ['a status on its own', { kind: 'status', status: 'Loading Qwen4' }, ['tool', 'Working', 'Loading Qwen4']],
    ])('%s', (_, step, expected) => expect(say(step)).toEqual(expected));

    it('says it in the chosen language, keeping the file name', () => {
        const [act, word, detail] = say(tool('read_file', 'Reading file: Halden.pdf'), translator('de'));
        expect([act, word]).toEqual(['read', 'Liest']);
        expect(detail).toContain('Halden.pdf');
    });

    it('never says a word twice', () => {
        expect(say(tool('read_file', 'Reading file: a.txt'))[2]).not.toMatch(/reading/i);
    });
});

describe('what a paused row asks', () => {
    it('repeats the question, or names the call', () => {
        expect(runAskText({ question: 'Delete 14 copies?' }, en)).toBe('Delete 14 copies?');
        expect(stripIsolates(runAskText({ tool: 'write_file', narration: 'Writing file: notes.txt' }, en))).toBe('Writing file: notes.txt');
        expect(runAskText({ tool: 'allow_path_access', path_kind: 'folder' }, en)).toBe(en('prompt.path.title.folder'));
        expect(runAskText(undefined, en)).toBe('');
    });

    it('shows a hidden direction mark in a question instead of obeying it', () => {
        expect(runAskText({ question: 'Delete \u202Etxt.exe?' }, en)).toContain('[U+202E]');
    });
});

describe('how long', () => {
    it.each([[-400, '0 sec'], [8_900, '8 sec'], [59_999, '59 sec'], [60_000, '1 min'], [3_599_000, '59 min'], [3_600_000, '1 hr'], [3_900_000, '1 hr 5 min']])(
        '%i ms is %s', (ms, text) => expect(runTime(ms, en)).toBe(text),
    );
    it('uses Western digits in Arabic', () => expect(runTime(12_000, translator('ar'))).toContain('12'));
});
