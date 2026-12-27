// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { translator } from '../../i18n/useT';
import { providerName, providerNotice, shownInModelMenus } from '../providerText';
import type { ProviderInfo } from '../../types';

const ar = translator('ar');

describe('provider text', () => {
    it('translates Local and keeps cloud brand names', () => {
        expect(providerName(ar, { id: 'local', name: 'Local' })).toBe('محلي');
        expect(providerName(ar, { id: 'fireworks', name: 'Fireworks AI' })).toBe('Fireworks AI');
    });

    it("translates the backend's privacy notice", () => {
        const notice = providerNotice(ar, { id: 'amd', privacy_notice: 'Chat history is sent to your configured AMD gateway.' });
        expect(notice).toContain('يُرسَل سجل المحادثة إلى بوابة AMD');
    });

    it('shows a reworded backend notice as sent rather than an out-of-date translation', () => {
        const sent = 'Chat history is sent to Fireworks AI and kept for 30 days.';
        expect(providerNotice(ar, { id: 'fireworks', privacy_notice: sent })).toBe(sent);
    });
});

describe('the AMD LLM Gateway in the model menus follows the network', () => {
    const amd = (reachable: boolean | null, extra: Partial<ProviderInfo> = {}) =>
        ({ id: 'amd', name: 'AMD LLM Gateway', remote: true, network: { reachable, detail: null }, ...extra }) as ProviderInfo;

    it('is listed on a network that reaches it, connected or not', () => {
        expect(shownInModelMenus(amd(true))).toBe(true);
        expect(shownInModelMenus(amd(true, { models_discovered: true }))).toBe(true);
    });

    it('is not listed off the network, even connected, keyed and registered', () => {
        expect(shownInModelMenus(amd(false, { models_discovered: true, registered: true, key_source: 'stored' }))).toBe(false);
    });

    it('goes by its connection where the network could not be checked', () => {
        expect(shownInModelMenus(amd(null))).toBe(false);
        expect(shownInModelMenus(amd(null, { models_discovered: true }))).toBe(true);
        expect(shownInModelMenus(amd(null, { registered: true }))).toBe(true);
    });

    it('leaves other providers to their own rule, whatever the gateway check says', () => {
        expect(shownInModelMenus({ id: 'fireworks', name: 'Fireworks AI', remote: true } as ProviderInfo)).toBe(true);
        expect(shownInModelMenus({ id: 'venice', name: 'Venice', remote: true } as ProviderInfo)).toBe(false);
        expect(shownInModelMenus({ id: 'local', name: 'Local', remote: false } as ProviderInfo)).toBe(true);
    });
});
