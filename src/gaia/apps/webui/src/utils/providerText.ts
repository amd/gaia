// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { isMessageKey } from '../i18n/registry';
import { tEn, type Translate } from '../i18n/translator';
import type { ProviderInfo, RunModeId } from '../types';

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
 * (to ask for its key) and any provider Lemonade has registered. The AMD LLM
 * Gateway follows the network: listed where its host answers, never where it
 * does not, and by its connection only where the network could not be checked.
 */
export function shownInModelMenus(p: ProviderInfo): boolean {
    if (p.id === 'amd' && p.network?.reachable != null) return p.network.reachable;
    return !p.remote || !!p.models_discovered || p.id === 'fireworks' || !!p.registered;
}

/** The AMD LLM Gateway's provider id: its own run mode, never part of Cloud. */
export const GATEWAY_PROVIDER = 'amd';

/** The run mode a provider's models belong to: Local, AMD LLM Gateway or Cloud (third parties). */
export function runModeOfProvider(p: Pick<ProviderInfo, 'id' | 'remote'>): RunModeId {
    if (!p.remote) return 'local';
    return p.id === GATEWAY_PROVIDER ? 'gateway' : 'cloud';
}

/** The run mode a model id names by its prefix, or null when the id alone can't say. */
export function runModeOfModelId(model: string): RunModeId | null {
    if (model.startsWith(`${GATEWAY_PROVIDER}.`)) return 'gateway';
    return /^fireworks\./.test(model) ? 'cloud' : null;
}

/** The providers every install has, for drawing their controls before the provider list answers. */
export const LOCAL_PROVIDER: ProviderInfo = { id: 'local', name: 'Local', remote: false, privacy_notice: tEn('providers.local.notice') };
export const FIREWORKS_PROVIDER: ProviderInfo = { id: 'fireworks', name: 'Fireworks AI', remote: true, privacy_notice: tEn('providers.fireworks.notice') };
