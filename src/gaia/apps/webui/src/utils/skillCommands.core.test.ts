// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { firstSentence, isTypingSkillCommand, matchSkillCommands, pickSkillCommand } from './skillCommands.core';

const SKILLS = [{ name: 'summarize' }, { name: 'sql-help' }, { name: 'coding' }];

describe('skill commands', () => {
    it('opens only for a "/" and a name, not for text around it', () => {
        expect(isTypingSkillCommand('/')).toBe(true);
        expect(isTypingSkillCommand('/sum')).toBe(true);
        expect(isTypingSkillCommand('hi /sum')).toBe(true);
        expect(isTypingSkillCommand('/tmp/x')).toBe(false);
        expect(isTypingSkillCommand('/sum now')).toBe(false);
        expect(isTypingSkillCommand('')).toBe(false);
    });

    it('filters by prefix, ignoring case', () => {
        expect(matchSkillCommands(SKILLS, '/').map((s) => s.name)).toEqual(['summarize', 'sql-help', 'coding']);
        expect(matchSkillCommands(SKILLS, '/S').map((s) => s.name)).toEqual(['summarize', 'sql-help']);
        expect(matchSkillCommands(SKILLS, '/sq').map((s) => s.name)).toEqual(['sql-help']);
        expect(matchSkillCommands(SKILLS, 'sum')).toEqual([]);
        expect(matchSkillCommands(SKILLS, 'write it with /sq').map((s) => s.name)).toEqual(['sql-help']);
        expect(matchSkillCommands([{ name: 'kit:plant' }], 'use /kit:pl').map((s) => s.name)).toEqual(['kit:plant']);
    });

    it('matches plugin skills, hyphen words and substrings, best match first', () => {
        const list = [{ name: 'subbro' }, { name: 'my-bro' }, { name: 'pstack:bro-mode' }, { name: 'bro-guide' }, { name: 'pstack:bro' }, { name: 'bro' }];
        expect(matchSkillCommands(list, '/bro').map((s) => s.name)).toEqual(['bro', 'pstack:bro', 'bro-guide', 'pstack:bro-mode', 'my-bro', 'subbro']);
        const more = [{ name: 'research-report' }, { name: 'pstack:in-your-own-words' }, { name: 'pstack:poteto-mode' }];
        expect(matchSkillCommands(more, '/report').map((s) => s.name)).toEqual(['research-report']);
        expect(matchSkillCommands(more, '/words').map((s) => s.name)).toEqual(['pstack:in-your-own-words']);
        expect(matchSkillCommands(more, '/teto').map((s) => s.name)).toEqual(['pstack:poteto-mode']);
        expect(matchSkillCommands(more, '/ps:words').map((s) => s.name)).toEqual(['pstack:in-your-own-words']);
        expect(matchSkillCommands(more, '/et')).toEqual([]);
    });

    it('leaves out always-on skills', () => {
        expect(matchSkillCommands([{ name: 'voice', always_on: true }, { name: 'vox' }], '/v').map((s) => s.name)).toEqual(['vox']);
    });

    it('replaces only the word being typed', () => {
        expect(pickSkillCommand('/su', 'summarize')).toBe('/summarize ');
        expect(pickSkillCommand('write it with /sq', 'sql-help')).toBe('write it with /sql-help ');
    });

    it('keeps a description to its first sentence', () => {
        expect(firstSentence('Does a thing.  Then\nmore. Even more.')).toBe('Does a thing.');
        expect(firstSentence('No full stop')).toBe('No full stop');
    });
});
