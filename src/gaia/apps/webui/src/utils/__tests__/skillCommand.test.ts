// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { commandAtCaret, filterSkillCommands, findSkillCommand, matchSkillCommandRank, namesASkill } from '../skillCommand';
import sharedCases from '../../../../../../../tests/fixtures/skill_command_cases.json';

const INSTALLED = new Set(['pdf', 'humanizer', 'garden-kit:plant-care']);

/** The marked text, or null: what the user sees highlighted. */
function marked(text: string): string | null {
    const word = findSkillCommand(text, INSTALLED);
    return word ? text.slice(word.start, word.end) : null;
}

describe('findSkillCommand', () => {
    it('finds the command at the start or later in the text, in any case', () => {
        expect(marked('/pdf make a report')).toBe('/pdf');
        expect(marked('rewrite this with /humanizer')).toBe('/humanizer');
        expect(marked('rewrite this with /Humanizer.')).toBe('/Humanizer');
        expect(marked('water it\n/garden-kit:plant-care now')).toBe('/garden-kit:plant-care');
        expect(marked('لخّص هذا الملف بـ /pdf؟')).toBe('/pdf');
        expect(findSkillCommand('use /HUMANIZER', INSTALLED)?.name).toBe('humanizer');
    });

    it('marks the first installed skill only, the one that runs', () => {
        const text = 'use /nope then /pdf and /humanizer';
        const word = findSkillCommand(text, INSTALLED)!;
        expect(word).toEqual({ start: text.indexOf('/pdf'), end: text.indexOf('/pdf') + 4, name: 'pdf' });
    });

    it('never matches a path, a URL, a word glued to text, or a skill that is not installed', () => {
        for (const text of ['/tmp/x.txt', 'see /etc/hosts', 'https://x.test/pdf', 'and/pdf', '(/pdf)', '`/pdf`', '/pdf.txt', '/zzz', '‏/pdf']) {
            expect(marked(text), text).toBeNull();
        }
    });

    it('never matches a word inside code, fenced or inline', () => {
        for (const text of ['```\n/pdf\n```', '```bash\ncd /pdf\n```', '~~~\n/humanizer go\n~~~', '  ```\n  /pdf\n  ```', '````\n```\n/pdf\n````', '```\nunclosed /pdf', 'run `gaia /pdf` for it']) {
            expect(marked(text), text).toBeNull();
            expect(namesASkill(text), text).toBe(false);
        }
    });

    it('marks a command after code at its own offset', () => {
        const text = '```\n/pdf\n```\nrewrite that with /humanizer';
        expect(findSkillCommand(text, INSTALLED)).toEqual({ start: text.indexOf('/humanizer'), end: text.length, name: 'humanizer' });
    });

    it('reads a map of skills as well as a set of names', () => {
        expect(findSkillCommand('go /pdf', new Map([['pdf', {}]]))?.name).toBe('pdf');
    });
});

describe('namesASkill', () => {
    it('is true for any command-shaped word, installed or not', () => {
        expect(namesASkill('try /anything')).toBe(true);
        expect(namesASkill('see /etc/hosts and https://x.test/a')).toBe(false);
    });
});

describe('commandAtCaret', () => {
    it('finds the / word the caret is in or just after, anywhere in the text', () => {
        expect(commandAtCaret('/', 1)).toEqual({ start: 0, end: 1, typed: '/' });
        expect(commandAtCaret('summarize this with /hum', 24)).toEqual({ start: 20, end: 24, typed: '/hum' });
        expect(commandAtCaret('use /hu for this', 7)).toEqual({ start: 4, end: 7, typed: '/hu' });
        expect(commandAtCaret('use /human for this', 7)).toEqual({ start: 4, end: 10, typed: '/hu' });
        expect(commandAtCaret('/garden-kit:pl', 14)).toEqual({ start: 0, end: 14, typed: '/garden-kit:pl' });
        expect(commandAtCaret('سطر\n/pd', 7)).toEqual({ start: 4, end: 7, typed: '/pd' });
    });

    it('stays out of paths, URLs, words glued to text, and a caret before the slash', () => {
        expect(commandAtCaret('/tmp/x.txt', 10)).toBeNull();
        expect(commandAtCaret('open /tmp/', 10)).toBeNull();
        expect(commandAtCaret('https://x.test/p', 16)).toBeNull();
        expect(commandAtCaret('and/p', 5)).toBeNull();
        expect(commandAtCaret('say /pdf', 4)).toBeNull();
        expect(commandAtCaret('say /pdf ', 9)).toBeNull();
        expect(commandAtCaret('plain words', 5)).toBeNull();
    });
});

describe('filterSkillCommands', () => {
    const names = (list: string[], typed: string) =>
        filterSkillCommands(list.map((name) => ({ name })), typed).map((s) => s.name);

    it('matches a plugin skill by its bare name, bare prefix, word boundary, or substring', () => {
        const list = ['brand', 'research-report', 'pstack:bro', 'pstack:in-your-own-words', 'pstack:poteto-mode'];
        expect(names(list, '/bro')).toEqual(['pstack:bro']);
        expect(names(list, '/br')).toEqual(['brand', 'pstack:bro']);
        expect(names(list, '/words')).toEqual(['pstack:in-your-own-words']);
        expect(names(list, '/report')).toEqual(['research-report']);
        expect(names(list, '/teto')).toEqual(['pstack:poteto-mode']);
    });

    it('ranks exact full names above bare plugin names, prefixes, word boundaries, and substrings', () => {
        const list = [
            'subbro',
            'my-bro',
            'pstack:bro-mode',
            'bro-guide',
            'pstack:bro',
            'bro',
        ];
        expect(names(list, '/bro')).toEqual([
            'bro',
            'pstack:bro',
            'bro-guide',
            'pstack:bro-mode',
            'my-bro',
            'subbro',
        ]);
    });

    it('supports narrowing by plugin prefix with a colon', () => {
        const list = ['bro', 'other:bro', 'pstack:bro', 'pstack:in-your-own-words', 'pstack:poteto-mode'];
        expect(names(list, '/pstack:words')).toEqual(['pstack:in-your-own-words']);
        expect(names(list, '/ps:bro')).toEqual(['pstack:bro']);
        expect(names(list, '/pstack:')).toEqual(['pstack:bro', 'pstack:in-your-own-words', 'pstack:poteto-mode']);
        expect(matchSkillCommandRank('bro', '/pstack:bro')).toBeNull();
    });

    it('needs three letters before matching inside a name, so a short slash word still sends', () => {
        const list = ['sketch-notes', 'pstack:poteto-mode'];
        expect(names(list, '/et')).toEqual([]);
        expect(names(list, '/pstack:to')).toEqual([]);
        expect(names(list, '/etc')).toEqual(['sketch-notes']);
        expect(names(list, '/pstack:tet')).toEqual(['pstack:poteto-mode']);
    });

    it('preserves original order when only / is typed', () => {
        const list = ['zeta', 'alpha', 'pstack:bro'];
        expect(names(list, '/')).toEqual(list);
    });
});

describe('the cases shared with the agents and the TUI', () => {
    // tests/fixtures/skill_command_cases.json; the Python agent's parser is the reference.
    it.each(sharedCases.cases.map((c) => [c.id, c] as const))('%s', (_id, c) => {
        const word = findSkillCommand(c.text, new Set(c.installed));
        expect(word?.name ?? null).toBe(c.name);
        if (word) expect(c.text.slice(word.start, word.end).toLowerCase()).toBe(`/${c.name}`);
    });
});
