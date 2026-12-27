import { describe, expect, it } from 'vitest';
import { translator } from '../../i18n/useT';
import type { GaiaNotification } from '../../types/agent';
import { alwaysScopeText } from '../permissionPrompts.core';

/** What gaiacpp's sidecar sends (cpp/agents/gaiacpp/sidecar.cpp): the grant's key, and its words in English. */
const WORDS = 'Use GAIA Browser on https://example.com';
const card = { tool: 'browser_click', toolLabel: 'Click', alwaysScope: 'browser_site:site:https://example.com', alwaysLabel: WORDS } as unknown as GaiaNotification;

describe('an "always allow" for a site in GAIA Browser', () => {
    it.each([['key', card], ['words', { ...card, alwaysScope: WORDS }]])('reads as a sentence on the button, from its %s', (_, sent) => {
        const t = translator('en');
        expect(t.bare('prompt.alwaysAllow', { scope: alwaysScopeText(sent, t) ?? WORDS }))
            .toBe('Always allow using GAIA Browser on https://example.com in this chat');
    });

    it.each(['de', 'es-419', 'pt-BR', 'ar'] as const)('is translated in %s, and still names the site', (lang) => {
        const said = alwaysScopeText(card, translator(lang));
        expect(said).toContain('https://example.com');
        expect(said).not.toMatch(/Use GAIA|using/);
    });
});
