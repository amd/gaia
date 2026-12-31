// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { getLocale, type MessageKey } from '@webui/i18n/registry';

const KEYS = ['skill.setup.tokenKept', 'skill.review.runsPrograms', 'skill.review.readBy', 'skill.confirm.removeBody', 'skill.setup.addSkill'] as const;
const params = (text: string) => [...new Set(text.match(/\{\w+\}/g))];

// The web's wording: the PC in front of the reader, and dropping a file.
const WEB_ONLY = {
    en: /this PC|\bdrop\b/i,
    ar: /هذا الكمبيوتر|أفلت/,
    de: /diese[ms] PC|\blege\b/i,
    'es-419': /esta PC|suelta/i,
    'pt-BR': /(neste|deste) PC|solte/i,
};

describe.each(Object.entries(WEB_ONLY))('skill wording on the phone (%s)', (code, webOnly) => {
    const messages = getLocale(code as Parameters<typeof getLocale>[0]).messages as Record<string, string>;
    it.each(KEYS)('%s', (key: MessageKey) => {
        const phone = messages[`mobileApp.yourPc.${key}`];
        expect(phone).toBeTruthy();
        expect(messages[key]).toMatch(webOnly);
        expect(phone).not.toMatch(webOnly);
        expect(params(phone)).toEqual(params(messages[key]));
    });
});
