// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { enMessages } from '../../i18n/locales/en';
import { CARD_REGISTRY } from '../../components/render/registry';
import { APP_HELP_RENDER, APP_PLACES, isAppHelpPayload, placeFor } from '../appHelp';

const card = (items: unknown, extra: Record<string, unknown> = {}) => ({ kind: 'app_help', items, ...extra });

describe('isAppHelpPayload', () => {
    it('accepts one to four setting or open items', () => {
        expect(isAppHelpPayload(card([{ setting: 'memory' }]))).toBe(true);
        expect(isAppHelpPayload(card([{ setting: 'memory' }, { open: 'settings.memory' }, { open: 'page.memory' }, { setting: 'language' }]))).toBe(true);
    });

    it('ignores the keys the stream adds for the tool row', () => {
        expect(isAppHelpPayload(card([{ open: 'settings.memory' }], { success: true, status: 'ok', display_message: 'Shown' }))).toBe(true);
    });

    it('passes ids it does not know, for the card to drop', () => {
        expect(isAppHelpPayload(card([{ setting: 'permission_mode' }]))).toBe(true);
    });

    it.each([
        ['another kind', { kind: 'connect_account', items: [{ setting: 'memory' }] }],
        ['no items', card([])],
        ['five items', card(Array.from({ length: 5 }, () => ({ setting: 'memory' })))],
        ['items not a list', card({ setting: 'memory' })],
        ['an item with both keys', card([{ setting: 'memory', open: 'settings.memory' }])],
        ['an item with an extra key', card([{ setting: 'memory', value: true }])],
        ['an item with a label', card([{ open: 'settings.memory', label: 'Click me' }])],
        ['an empty id', card([{ setting: '' }])],
        ['an id that is not a string', card([{ open: 3 }])],
        ['an item that is not an object', card(['memory'])],
        ['no payload', null],
    ])('rejects %s', (_name, value) => {
        expect(isAppHelpPayload(value)).toBe(false);
    });
});

describe('app places', () => {
    it('name only Settings tabs the app has a label for', () => {
        for (const place of Object.values(APP_PLACES)) {
            if ('section' in place) expect(enMessages).toHaveProperty([`settings.section.${place.section}`]);
        }
    });

    it('find nothing for an inherited key', () => {
        expect(placeFor('toString')).toBeNull();
        expect(placeFor('constructor')).toBeNull();
    });

    it('has a card registered', () => {
        expect(CARD_REGISTRY[APP_HELP_RENDER]).toBeDefined();
    });
});
