// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { SettingsSection } from '../stores/chatStore';
import type { ProviderId } from '../types';

export const APP_HELP_RENDER = 'app_help';

export type AppPage = 'memory' | 'documents' | 'schedules' | 'skills';

/** `provider` is the Agent & model view a setting is on; without it the jump can miss. */
export type AppPlace = { section: SettingsSection; target?: string; provider?: ProviderId } | { page: AppPage };

// A Python test reads these ids from this file: keep one entry per line.
export const APP_PLACES: Record<string, AppPlace> = {
    'settings.general': { section: 'general' },
    'settings.setup': { section: 'setup' },
    'settings.mode': { section: 'mode' },
    'settings.model': { section: 'model' },
    'settings.features': { section: 'features' },
    'settings.images': { section: 'images' },
    'settings.permissions': { section: 'permissions' },
    'settings.connectors': { section: 'connectors' },
    'settings.messaging': { section: 'messaging' },
    'settings.devices': { section: 'devices' },
    'settings.automations': { section: 'automations' },
    'settings.memory': { section: 'memory' },
    'settings.privacy': { section: 'privacy' },
    'settings.notifications': { section: 'notifications' },
    'settings.voice': { section: 'voice' },
    'settings.advanced': { section: 'advanced' },
    'settings.developer': { section: 'developer' },
    'settings.about': { section: 'about' },
    'settings.permissions.full_access': { section: 'permissions', target: '[data-settings-target="full-access-default"]' },
    'settings.privacy.local_only': { section: 'privacy', target: '[data-settings-target="local-only"]' },
    'settings.model.cloud_keys': { section: 'model', target: '[data-settings-target="cloud-key"]', provider: 'fireworks' },
    'settings.model.models': { section: 'model', target: '[data-settings-target="models-on-pc"]', provider: 'local' },
    'settings.advanced.custom_model': { section: 'advanced', target: '[data-settings-target="custom-model"]' },
    'settings.advanced.model_server': { section: 'advanced', target: '[data-settings-target="model-server"]' },
    'page.memory': { page: 'memory' },
    'page.documents': { page: 'documents' },
    'page.schedules': { page: 'schedules' },
    'page.skills': { page: 'skills' },
};

/** The settings a card may draw a control for; anything else gets no control. */
export const APP_CONTROL_IDS = ['memory', 'appearance', 'language', 'resource_usage'] as const;

export type AppControlId = (typeof APP_CONTROL_IDS)[number];

export type AppHelpItem = { setting: string } | { open: string };

export interface AppHelpPayload {
    kind: typeof APP_HELP_RENDER;
    items: AppHelpItem[];
}

const MAX_ITEMS = 4;

/** The place an id names, or null; inherited keys such as `toString` name nothing. */
// Cards saved in older chats may name a place that has since moved.
const MOVED_PLACES: Record<string, string> = { 'settings.skills': 'page.skills' };

export function placeFor(id: string): AppPlace | null {
    const current = Object.prototype.hasOwnProperty.call(MOVED_PLACES, id) ? MOVED_PLACES[id] : id;
    return Object.prototype.hasOwnProperty.call(APP_PLACES, current) ? APP_PLACES[current] : null;
}

export function isAppControlId(id: string): id is AppControlId {
    return (APP_CONTROL_IDS as readonly string[]).includes(id);
}

function isItem(value: unknown): value is AppHelpItem {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
    const keys = Object.keys(value);
    if (keys.length !== 1 || (keys[0] !== 'setting' && keys[0] !== 'open')) return false;
    const id = (value as Record<string, unknown>)[keys[0]];
    return typeof id === 'string' && id.length > 0;
}

export function isAppHelpPayload(value: unknown): value is AppHelpPayload {
    if (!value || typeof value !== 'object') return false;
    const v = value as Record<string, unknown>;
    return (
        v.kind === APP_HELP_RENDER
        && Array.isArray(v.items)
        && v.items.length > 0
        && v.items.length <= MAX_ITEMS
        && v.items.every(isItem)
    );
}
