// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { GaiaNotification } from '@webui/types/agent';

import { commandFacts } from './commandFacts';

const card = (over: Partial<GaiaNotification> = {}, command = 'acme comment add AT-1') =>
    ({ tool: 'bash_execute', toolArgs: { command }, inWords: { text: 'Add a comment to AT-1', by: 'review', showCommand: false }, skill: { name: 'acme-tracker', kind: 'change', label: 'Add a comment' }, ...over }) as GaiaNotification;

describe('commandFacts', () => {
    it('lets the words stand in for a plain command', () => {
        expect(commandFacts(card(), true)).toMatchObject({ canFold: true, hidden: false, command: 'acme comment add AT-1' });
        expect(commandFacts(card({ toolArgs: undefined, summary: 'acme comment add AT-1' }), true).canFold).toBe(true);
    });

    it.each<[string, GaiaNotification]>([
        ['no words', card({ inWords: undefined })],
        ['words that ask to show it', card({ inWords: { text: 'x', by: 'model', showCommand: true } })],
        ['a risk note', card({ toolArgs: { command: 'acme x', _risk_note: 'Outside the folder' } })],
        ['a hidden character', card({}, 'acme \u200Bx')],
        ['an encoded command', card({}, 'powershell -EncodedCommand ZABlAGwAIAB4AA==')],
        ['an encoded command this phone cannot read', card({}, 'pwsh.exe -enc ???')],
        ['something that can’t be undone', card({ skill: { name: 'acme-tracker', kind: 'irreversible', label: 'Delete' } })],
    ])('never folds %s', (_why, prompt) => {
        expect(commandFacts(prompt, true).canFold).toBe(false);
    });

    it('says how Windows reads a caret, and only there', () => {
        expect(commandFacts(card({}, 'de^l x'), true).reading).toBe('del x');
        expect(commandFacts(card({}, 'de^l x'), false).reading).toBe('');
    });
});
