// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { isMessageKey } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/translator';
import type { ProviderInfo } from '../types';

/**
 * Providers are keyed under `providers.<id>`. Text with no key (a brand name) or whose
 * English no longer matches the backend's (a reworded notice) shows as sent.
 */
function providerText(t: Translate, key: string, server: string, bare = false): string {
    if (!isMessageKey(key) || tEn(key) !== server) return server;
    return bare ? t.bare(key) : t(key);
}

export function providerName(t: Translate, provider: Pick<ProviderInfo, 'id' | 'name'>): string {
    return providerText(t, `providers.${provider.id}.name`, provider.name, true);
}

export function providerNameFull(t: Translate, provider: Pick<ProviderInfo, 'id' | 'name'>): string {
    return providerText(t, `providers.${provider.id}.name`, provider.name);
}

/** What leaves the PC with this provider; shown before a cloud model is used. */
export function providerNotice(
    t: Translate,
    provider: Pick<ProviderInfo, 'id' | 'privacy_notice'> & Partial<Pick<ProviderInfo, 'custom' | 'name' | 'base_url'>>,
): string {
    if (provider.custom && provider.name && provider.base_url) {
        let host = provider.base_url;
        try { host = new URL(provider.base_url).hostname; } catch { /* shown as saved */ }
        return t('providers.custom.notice', { name: provider.name, host });
    }
    return providerText(t, `providers.${provider.id}.notice`, provider.privacy_notice);
}

/**
 * Whether the model menus list *p*: local and connected providers, Fireworks
 * (to ask for its key), any provider Lemonade has registered, and the AMD
 * LLM Gateway whenever its host answers from this network.
 */
export function shownInModelMenus(p: ProviderInfo): boolean {
    return !p.remote || !!p.models_discovered || p.id === 'fireworks' || !!p.registered
        || (p.id === 'amd' && p.network?.reachable === true);
}
