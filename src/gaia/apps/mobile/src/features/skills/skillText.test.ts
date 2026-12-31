// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { addedSkill, reviewEntry, skillSafety } from '@/test-support/skills';
import { translator } from '@/i18n/useT';

import { addable, addLabel, chatLevel, CHECK_LABEL, firstPicks, LEVEL_LABEL, LEVEL_NOTE, levelsUpTo, OUTCOME, PHASE, reviewSentence, STATUS, WHY } from './skillText';

const t = translator('en');

const web = (file: string) => readFileSync(resolve(__dirname, '../../../../webui/src/components/skills', file), 'utf-8');

/** `const NAME… = { key: 'skill.…', … }` in a web source, as pairs of key and catalog key. */
function webMap(file: string, name: string): Record<string, string> {
    const body = new RegExp(`const ${name}\\b[^=]*= \\{([\\s\\S]*?)\\n\\};`).exec(web(file))?.[1];
    if (!body) throw new Error(`${name} not found in webui ${file}; update skillText.test.ts`);
    return Object.fromEntries([...body.matchAll(/^\s*'?([\w-]+)'?:\s*(?:\{ label: )?(?:'([^']+)'|null)/gm)].map((m) => [m[1]!, m[2] ?? 'null']));
}

describe('the wording matches the web app', () => {
    const labels = Object.fromEntries(Object.entries(STATUS).map(([k, v]) => [k, v.label]));
    const outcome = Object.fromEntries(Object.entries(OUTCOME).map(([k, v]) => [k, v ?? 'null']));
    it.each([
        ['skillStatus.tsx', 'STATUS', labels],
        ['skillStatus.tsx', 'LEVEL_LABEL', LEVEL_LABEL],
        ['SkillReview.tsx', 'WHY', WHY],
        ['SkillDetail.tsx', 'LEVEL_NOTE', LEVEL_NOTE],
        ['SkillDetail.tsx', 'CHECK_LABEL', CHECK_LABEL],
        ['SkillDetail.tsx', 'OUTCOME', outcome],
        ['SkillSetupSteps.tsx', 'PHASE', PHASE],
    ])('%s %s', (file, name, ours) => {
        expect(ours).toEqual(webMap(file, name));
    });
});

describe('the review', () => {
    const scripts = { has_code: true };

    it('never offers a blocked or unreadable skill', () => {
        expect(addable(reviewEntry({ safety: skillSafety({ result: 'blocked' }) }))).toBe(false);
        expect(addable(reviewEntry({ verdict: 'BLOCK' }))).toBe(false);
        expect(addable(reviewEntry({ error: 'broken' }))).toBe(false);
        expect(addable(reviewEntry({ safety: skillSafety({ result: 'review' }) }))).toBe(true);
    });

    it.each([
        ['skill.review.add', {}],
        ['skill.review.add', scripts],
        ['skill.review.addWithoutScripts', { ...scripts, safety: skillSafety({ result: 'review' }) }],
        ['skill.review.update', { ...scripts, installed: true, update: true, safety: skillSafety({ result: 'review' }) }],
        ['skill.review.replace', { installed: true }],
    ])('says %s', (label, over) => {
        const skills = [reviewEntry(over)];
        expect(addLabel(skills, skills)).toBe(label);
    });

    it('leaves a copy from elsewhere unticked among several', () => {
        const other = reviewEntry({ name: 'acme-notes', installed: true });
        expect(firstPicks([other])).toEqual(['acme-notes']);
        expect(firstPicks([reviewEntry(), other, reviewEntry({ name: 'bad', verdict: 'BLOCK' })])).toEqual(['acme-tracker']);
    });

    it('says what it does in one sentence', () => {
        const command = (kind: 'read' | 'change') => ({ id: kind, kind, label: '', command: 'acme x', template: '', flagged: '' });
        expect(reviewSentence(reviewEntry(), t)).toBe('It only gives GAIA instructions. It starts read-only.');
        expect(reviewSentence(reviewEntry({ update: true, safety: skillSafety({ commands: [command('read')] }) }), t)).toBe('It looks things up and changes nothing.');
        expect(reviewSentence(reviewEntry({ safety: skillSafety({ commands: [command('read'), command('change')] }) }), t)).toContain('make changes');
    });
});

describe('a chat’s level', () => {
    it('is the lower of the two, and never offers more than the skill’s own', () => {
        const own = addedSkill({ level: 'read-only' });
        expect(chatLevel(own, { 'acme-tracker': 'off' })).toBe('off');
        expect(chatLevel(own, { 'acme-tracker': 'read-write' })).toBe('read-only');
        expect(chatLevel(addedSkill({ level: '' }), {})).toBe('read-only');
        expect(levelsUpTo('read-only')).toEqual(['off', 'read-only']);
    });
});
