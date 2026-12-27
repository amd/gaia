// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** German addresses the user as "du" and names Settings tabs as the app shows them, joined with ›. */

import { describe, expect, it } from 'vitest';
import { de } from '../locales/de';

const messages = de.messages as Record<string, string>;
const formal = /\b(Sie|Ihnen|Ihre[mnrs]?|Ihr)\b/;

describe('German settings paths', () => {
    it('never names a Settings tab "Anschlüsse"', () => {
        const hits = Object.entries(messages).filter(([, text]) => text.includes('Anschlüsse'));
        expect(hits).toEqual([]);
    });

    it('joins Settings paths with ›, not >', () => {
        const hits = Object.entries(messages).filter(([, text]) => /Einstellungen\s*>/.test(text));
        expect(hits).toEqual([]);
    });

    it('names the real Connectors and Setup tabs', () => {
        const connectors = messages['settings.section.connectors'];
        const setup = messages['settings.section.setup'];
        expect(connectors).toBe('Connectors');
        for (const key of ['chat.mcpOverLimit', 'chat.mcpFailedConnectors', 'chat.mcpFailedBothOne', 'chat.mcpFailedBothMany']) {
            expect(messages[key]).toContain(`Einstellungen › ${connectors}`);
        }
        for (const key of ['server.engineStartFailed', 'server.startHint.notInstalled']) {
            expect(messages[key]).toContain(`Einstellungen › ${messages['settings.group.models']} › ${setup}`);
        }
    });
});

describe('German chat memory and MCP warnings', () => {
    const keys = Object.keys(messages).filter((k) => k.startsWith('chat.memory') || k.startsWith('chat.mcp'));

    it('covers the warnings', () => {
        expect(keys.length).toBeGreaterThan(10);
    });

    it.each(keys)('%s says du, not Sie', (key) => {
        expect(messages[key]).not.toMatch(formal);
    });
});
