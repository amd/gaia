// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import tools from '../../../../../../../tests/fixtures/gaiacpp_tools.json';
import { ar } from '../../i18n/locales/ar';
import { de } from '../../i18n/locales/de';
import { en } from '../../i18n/locales/en';
import { es419 } from '../../i18n/locales/es-419';
import { ptBR } from '../../i18n/locales/pt-BR';
import { plainTranslator, tEn } from '../../i18n/useT';
import { bareToolName } from '../agentActivity.core';
import { describeUntracked, groupUntracked, untrackedChip, untrackedWarning } from '../untrackedWork';
import type { UntrackedWork } from '../../types/changes';

const work = (kind: string, detail = ''): UntrackedWork => ({ kind, detail, paths: [] });
const py = (detail: string) => work('run_python', detail);
const sh = (detail: string) => work('shell', detail);

describe('groupUntracked', () => {
    it('merges identical entries and keeps the order they ran in', () => {
        const groups = groupUntracked([sh('npm test'), py('count errors'), py('count errors'), sh('npm test')]);
        expect(groups.map((g) => g.title)).toEqual(['Ran 2 commands: npm test', 'Ran Python code 2 times: count errors']);
        expect(groups.map((g) => g.count)).toEqual([2, 2]);
    });

    it('titles a tool with different entries by its count', () => {
        const [group] = groupUntracked([py('a'), py('b'), py('b')]);
        expect(group.title).toBe('Ran Python code 3 times');
        expect(group.entries).toEqual([
            { label: 'a', detail: 'a', count: 1 },
            { label: 'b', detail: 'b', count: 2 },
        ]);
    });

    it('names an entry without a description by what it did', () => {
        expect(groupUntracked([work('send-email/create_draft')])[0].title).toBe('Saved a draft in your mailbox');
    });

    it('cuts a long entry to one line and keeps the full text', () => {
        const long = `python -c "${'x'.repeat(300)}"`;
        const [entry] = groupUntracked([sh(long)])[0].entries;
        expect(entry.label).toHaveLength(120);
        expect(entry.label.endsWith('…')).toBe(true);
        expect(entry.detail).toBe(long);
    });
});

describe('what the undo line says', () => {
    it('names what the person knows', () => {
        expect(untrackedChip([work('send-email/create_draft')])).toBe("Undo doesn't cover this: Saved a draft in your mailbox");
        expect(untrackedChip([sh('npm test')])).toBe("Undo doesn't cover this: Ran 1 command");
        expect(untrackedChip([work('mcp', 'Slack: send_message')])).toBe("Undo doesn't cover this: Used Slack");
        expect(untrackedChip([work('send-email/create_draft'), sh('npm test'), sh('npm run build')]))
            .toBe("Undo doesn't cover this: Saved a draft in your mailbox, ran 2 commands");
    });

    it('keeps unconfirmed desktop input separate from confirmed desktop actions', () => {
        const used = work('pc_app');
        const unsure = { ...used, uncertain: true };
        expect(describeUntracked([unsure])).toBe('Possibly used desktop apps');
        expect(describeUntracked([used, unsure])).toBe('Used desktop apps, possibly used desktop apps');
        expect(groupUntracked([unsure])[0].title).toBe('Possibly used desktop apps');
    });

    it('says possibly only for the call whose end nobody saw', () => {
        const unsure = { ...work('send-email/send_now'), uncertain: true };
        expect(untrackedChip([unsure])).toBe("Undo doesn't cover this: Possibly sent an email");
        expect(describeUntracked([work('browser_click'), unsure, work('send-email/create_draft')]))
            .toBe('Clicked on page, possibly sent an email, saved a draft in your mailbox');
        expect(describeUntracked([work('send-email/send_now'), unsure])).toBe('Sent an email, possibly sent an email');
        expect(groupUntracked([unsure])[0].title).toBe('Possibly sent an email');
        expect(describeUntracked([unsure], plainTranslator('de'))).toBe('Möglicherweise: Nachricht per E-Mail gesendet');
    });

    it('says the same words once, whichever tools did it', () => {
        for (const [a, b, said] of [
            ['share_engineering_context', 'append_engineering_context', 'Shared details with your coding app 2 times'],
            ['send-email/send_draft', 'send-email/send_now', 'Sent an email 2 times'],
            ['slide-decks/build_deck', 'slide-decks/build_deck_from_markdown', 'Made a slide deck 2 times'],
        ]) {
            expect(describeUntracked([work(a), work(b)])).toBe(said);
            expect(groupUntracked([work(a), work(b)])).toHaveLength(1);
        }
    });

    it('counts a skill call once in chats saved with two entries for it', () => {
        const old = [work('python', 'send-email/create_draft'), work('run_skill_tool', 'Changes made by run_skill_tool are outside file undo.')];
        expect(describeUntracked(old)).toBe('Saved a draft in your mailbox');
        expect(groupUntracked(old).flatMap((g) => g.entries.map((e) => e.detail))).toEqual(['']);
        expect(describeUntracked([old[1]])).toBe('Used a skill');
    });

    it('keeps a list in reading order in a right-to-left language', () => {
        const line = untrackedChip([work('send-email/create_draft'), work('remove_bookmark')], plainTranslator('ar'));
        expect(line).toContain('\u2067\u2068');
    });

    it('still says what GAIA removed from its own keeping', () => {
        expect(describeUntracked([work('drop_table'), work('remove_bookmark'), work('remove_skill')]))
            .toBe('Deleted table, removed a bookmark, removed skill');
    });

    it('names an erased memory first, and never folds it away', () => {
        const busy = ['browser_click', 'create_automation', 'drop_table', 'forget_everything'].map((kind) => work(kind));
        expect(describeUntracked(busy)).toMatch(/^Erased all memory, .* and 1 more$/);
        expect(untrackedWarning(busy)).toContain('deleted table');
        expect(untrackedWarning(busy)).not.toContain('more');
    });

    it('says where to change what can still be changed, and promises nothing for what is gone', () => {
        expect(untrackedWarning([work('remember')])).toMatch(/Saved 1 thing to memory\. To edit or forget what GAIA saved, open Memory\.$/);
        expect(untrackedWarning([work('pause_automation')]))
            .toMatch(/Paused automation\. To pause, resume or remove an automation, open Settings › Abilities › Automations\.$/);
        for (const kind of ['forget', 'forget_everything', 'remove_automation']) {
            expect(untrackedWarning([work(kind)]), kind).not.toMatch(/open /);
        }
    });

    it('gives a tool without words of its own a plain phrase', () => {
        expect(untrackedChip([sh('npm test'), work('frobnicate_widget')])).toBe("Undo doesn't cover this: Ran 1 command, used another tool");
        expect(describeUntracked([work('frobnicate_widget'), work('zap')])).toBe('Used 2 other tools');
        expect(describeUntracked([work('acme/push_widget')])).toBe('Used a skill');
        expect(describeUntracked([work('mcp')])).toBe('Used another tool');
    });

    it('lists every kind of work even beside another', () => {
        for (const kind of [...tools.outside_undo, ...tools.skill_outside_undo, 'late_write', 'run_skill_tool', 'acme/push_widget', 'frobnicate_widget', 'mcp']) {
            const alone = describeUntracked([work(kind)]);
            const both = describeUntracked([work(kind), sh('npm test')], tEn, Infinity);
            expect(both.toLowerCase(), kind).toContain(alone.toLowerCase());
        }
    });

    it('never shows an internal name, whichever tool it is given', () => {
        const every = [...tools.tools, ...tools.skill_outside_undo, 'shell', 'late_write', 'run_skill_tool', 'frobnicate_widget', 'acme/push_widget', 'mcp_acme_push'];
        for (const locale of [en, de, es419, ptBR, ar]) {
            const say = plainTranslator(locale.meta.code);
            for (const kind of every) {
                const list = [work(kind, `Changes made by ${kind} are outside file undo.`)];
                const fromName = say('tool.named.done', { what: bareToolName(kind).replace(/[_-]+/g, ' ') });
                for (const said of [untrackedChip(list, say), untrackedWarning(list, {}, say), groupUntracked(list, say)[0].title]) {
                    expect(said, `${kind} in ${locale.meta.code}`).not.toMatch(/\w_\w|\w\/\w/);
                    expect(said, `${kind} in ${locale.meta.code}`).not.toContain(fromName);
                }
            }
        }
    });

    it('says what stays, for a turn and for a whole chat', () => {
        expect(untrackedWarning([py('a')])).toBe('Undo only restores files GAIA edited itself, so this stays: Ran Python code.');
        expect(untrackedWarning([sh('a')], { inChat: true }))
            .toBe('Undo all only restores files GAIA edited itself, so this stays: Ran 1 command.');
    });

    // cpp/tests and tests/unit check these two lists against the tools gaiacpp and the skills really have.
    it('has a plain label in every language for every tool that can reach it', () => {
        const kinds = ['shell', 'run_python', 'execute_python_file', 'install_cli', 'late_write', 'remove_bookmark', ...tools.outside_undo, ...tools.skill_outside_undo];
        for (const locale of [en, de, es419, ptBR, ar]) {
            const say = plainTranslator(locale.meta.code);
            for (const kind of kinds) {
                const said = describeUntracked([work(kind)], say);
                const words = bareToolName(kind).replace(/_/g, ' ');
                expect(said, `${kind} in ${locale.meta.code}: add tool.${bareToolName(kind)}.done and .active to the locale`)
                    .not.toBe(say('tool.named.done', { what: words }));
                expect(said, kind).not.toMatch(/_|\//);
            }
        }
    });
});
