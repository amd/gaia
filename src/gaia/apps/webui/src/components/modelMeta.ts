// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Shared wording for a local model's state, device, size and speed. */

import { tEn, type Translate } from '../i18n/useT';
import type { MessageKey } from '../i18n/registry';
import type { ChatPerformance, LocalModelState, ModelPlacement, ProviderModel } from '../types';
import { cloudProviderName, sameModelId } from '../stores/modelStore';

export const STATE_LABELS: Record<LocalModelState, string> = {
    loaded: 'Loaded',
    downloaded: 'Downloaded, ready to load',
    not_downloaded: 'Not downloaded',
};

/** The backend's recommendation notes (gaia/llm/recommended_models.py), mapped to locale keys. */
export const RECOMMENDED_NOTES: Record<string, MessageKey> = {
    'best overall, fastest': 'settings.model.note.bestFastest',
    cheapest: 'settings.model.note.cheapest',
    'most truthful': 'settings.model.note.mostTruthful',
};

/** "GPU · Vulkan" for a loaded model, "GPU · Vulkan (expected)" before it loads. */
export function placementText(p: ModelPlacement | null | undefined, t: Translate = tEn): string | null {
    if (!p?.label) return null;
    return p.source === 'expected' ? t('settings.model.expected', { label: p.label }) : p.label;
}

/** Where the model runs now: "GPU · Metal", "Cloud", or that it isn't loaded. */
export function placement(now: ChatPerformance['now'], t: Translate = tEn): string {
    if (now.provider === 'unknown') return t('ctx.unknown');
    if (now.provider === 'cloud') return t('ctx.cloud');
    if (now.provider !== 'local') return t('ctx.cloudVia', { provider: cloudProviderName(now.provider) });
    if (!now.device) return now.loaded === false ? t('ctx.notLoadedNow') : t('ctx.unknown');
    const device = now.device.toUpperCase();
    const backend = now.backend === 'npu' ? 'FLM' : now.backend;
    return backend && backend !== now.device
        ? `${device} · ${backend.charAt(0).toUpperCase()}${backend.slice(1)}`
        : device;
}

export function ctxLabel(tokens: number | null | undefined): string {
    return tokens ? `${Math.round(tokens / 1024)}K` : 'unknown';
}

/** A context window: 65536 is "64K", as Settings lists it; any other size in thousands ("200K", "1M"). */
export function formatWindow(tokens: number): string {
    if (tokens >= 1024 && tokens % 1024 === 0 && tokens < 1024 * 1024) return ctxLabel(tokens);
    if (tokens < 1000) return String(tokens);
    if (tokens < 1_000_000) return `${(tokens / 1000).toFixed(tokens < 10_000 ? 1 : 0)}K`;
    return `${(tokens / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`;
}

/** The model's state, derived from `downloaded` when the backend sent none. */
export function modelState(m: ProviderModel): LocalModelState {
    return m.state ?? (m.downloaded ? 'downloaded' : 'not_downloaded');
}

/** True while a download of *m* is running. */
/** `fireworks.x` and `fireworks.accounts/fireworks/models/x` name one model; `user.X` is `X`. */
export function sameListedModel(a: string | null | undefined, b: string): boolean {
    if (!a) return false;
    if (sameModelId(a, b)) return true;
    const cloud = /^(fireworks|amd)\./;
    const tail = (id: string) => id.slice(id.lastIndexOf('/') + 1).replace(cloud, '');
    return cloud.test(a) && cloud.test(b) && a.split('.')[0] === b.split('.')[0] && tail(a) === tail(b);
}

export function isDownloading(m: ProviderModel): boolean {
    const s = m.download_progress?.state;
    return s === 'starting' || s === 'downloading';
}
