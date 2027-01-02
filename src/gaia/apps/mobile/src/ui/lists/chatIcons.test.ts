// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { CHAT_HUES, CHAT_ICONS, NEUTRAL_ICON, chatHue, chatIconName } from './chatIcons';

const web = readFileSync(resolve(__dirname, '../../../../webui/src/utils/chatIcons.ts'), 'utf8');

describe('chat icons', () => {
    it('match the web UI table: the same names, in the same hues', () => {
        const rows = [...web.matchAll(/^ {4}(\w+): \{ hue: '(\w+)', icon: \w+ \},$/gm)].map((m) => [m[1], m[2]]);
        expect(rows.length).toBeGreaterThan(40);
        expect(Object.entries(CHAT_ICONS).map(([name, v]) => [name, v.hue])).toEqual(rows);
        expect([...CHAT_HUES]).toEqual([...web.match(/CHAT_HUES = \[(.*?)\]/)![1]!.matchAll(/'(\w+)'/g)].map((m) => m[1]));
    });

    it('draws a missing or unknown name as the neutral icon, and a bad hue as the icon\'s own', () => {
        expect(chatIconName(undefined)).toBe(NEUTRAL_ICON);
        expect(chatIconName('from-a-newer-server')).toBe(NEUTRAL_ICON);
        expect(chatIconName('code')).toBe('code');
        expect(chatHue('nope', 'code')).toBe('violet');
        expect(chatHue('rose', 'code')).toBe('rose');
    });
});
