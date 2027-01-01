// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { getUpdaterBridge } from '../../hooks/useUpdateStatus';
import { ref, translate, type MessageKey, type Params } from '../../i18n/registry';
import type { SettingsSection } from '../../stores/chatStore';
import { browserPaneApi } from '../../stores/browserPaneStore';
import { useDeviceStore } from '../../stores/deviceStore';
import type { ProviderId } from '../../types';
import { isMacPlatform } from '../../utils/platform';
import { ADD_PROVIDER_TARGET, pageLabel, sectionLabel } from './settingsGroups';

export interface SearchEntry {
    label: MessageKey;
    params?: Params;
    section: SettingsSection;
    /** The setting inside the section; without one the result opens the section. */
    target?: string;
    /** The Model provider tab the setting is on. */
    provider?: ProviderId;
    /** Text shown beside the setting (hints, option names): searched, never displayed. */
    also?: MessageKey[];
    /** Other words people call it: searched, never displayed. */
    words?: MessageKey;
    /** False where this install has no such setting. */
    shown?: () => boolean;
}

export const SETTINGS_SECTIONS: SettingsSection[] = [
    'general', 'setup', 'agent', 'model', 'features', 'images', 'permissions', 'skills', 'connectors', 'messaging', 'devices', 'automations', 'memory', 'browser', 'notifications', 'voice', 'privacy', 'advanced', 'developer', 'about',
];

const inDesktopApp = () => !!window.gaiaAPI;
// Phones and tablets is a section only on the PC with device pairing on.
const devicesAvailable = () => useDeviceStore.getState().available === true;
const hasTray = () => !!window.gaiaAPI?.tray;
const hasUpdater = () => !!getUpdaterBridge();
const tray = () => ({ tray: ref(isMacPlatform() ? 'settings.desktop.menuBar' : 'settings.desktop.tray') });
const pick = (name: string) => `[data-settings-target="${name}"]`;

const SECTION_EXTRA: Partial<Record<SettingsSection, Pick<SearchEntry, 'also' | 'words'>>> = {
    setup: { also: ['settings.setup.lede'], words: 'settings.search.words.setup' },
    agent: { words: 'settings.search.words.agent' },
    model: { also: ['runMode.settings.lede', 'settings.model.lede', 'settings.model.whereRuns'], words: 'settings.search.words.mode' },
    features: { also: ['features.lede', 'features.modesLabel'], words: 'settings.search.words.features' },
    images: { also: ['images.settings.lede'], words: 'settings.search.words.images' },
    permissions: { also: ['settings.permissions.lede'] },
    skills: { also: ['settings.skills.lede'], words: 'settings.search.words.skills' },
    connectors: { words: 'settings.search.words.connectors' },
    messaging: { also: ['settings.messaging.pitch'], words: 'settings.search.words.messaging' },
    devices: { also: ['settings.devices.lede'], words: 'settings.search.words.devices' },
    automations: { also: ['settings.automations.lede'], words: 'settings.search.words.automations' },
    memory: { also: ['settings.memory.lede'], words: 'settings.search.words.memory' },
    notifications: { also: ['settings.alerts.ledeAutomations'], words: 'settings.search.words.alerts' },
    voice: { also: ['readAloud.settings.lede'], words: 'settings.search.words.voice' },
    developer: { words: 'settings.search.words.developer' },
    about: { words: 'settings.search.words.about' },
};

// A setting that only some installs show carries `shown`; one that depends on the
// model in use still opens its section when the setting itself is absent.
const SETTINGS: SearchEntry[] = [
    { label: 'settings.language', section: 'general', target: '#ui-language', words: 'settings.search.words.language' },
    { label: 'settings.appearance', section: 'general', target: '#appearance-label', also: ['settings.theme.light', 'settings.theme.dark', 'settings.theme.system'], words: 'settings.search.words.appearance' },
    { label: 'settings.chatIcons', section: 'general', target: '#chat-icons-hint', also: ['settings.chatIconsHint'] },
    { label: 'resources.settings', section: 'general', target: '#resources-hint', also: ['resources.settingsHint'], words: 'settings.search.words.resources' },
    { label: 'resources.choose', section: 'general', target: '#resource-choices-label', words: 'settings.search.words.stats' },
    { label: 'settings.colors', section: 'general', target: '#palette-label', also: ['settings.colors.accentHint', 'settings.colors.baseHint'], words: 'settings.search.words.colors' },
    { label: 'settings.shortcuts', section: 'general', target: pick('shortcuts'), words: 'settings.search.words.shortcuts' },
    { label: 'settings.desktop.keepRunning', section: 'general', target: '#desktop-minimizeToTray', words: 'settings.search.words.desktop', shown: hasTray },
    { label: 'settings.desktop.startOnLogin', section: 'general', target: '#desktop-startOnLogin', also: ['settings.desktop.startOnLoginHint'], words: 'settings.search.words.desktop', shown: hasTray },
    { label: 'settings.desktop.startMinimized', params: tray(), section: 'general', target: '#desktop-startMinimized', words: 'settings.search.words.desktop', shown: hasTray },
    { label: 'update.settings.title', section: 'general', target: '#updates-label', also: ['update.settings.mode', 'update.settings.rc', 'update.settings.check', 'update.settings.pick'], words: 'settings.search.words.updates', shown: hasUpdater },

    { label: 'settings.setup.runAgain', section: 'setup', target: '[data-testid="setup-run-again"]', words: 'settings.search.words.setup' },

    { label: 'settings.model.inUseTitle', section: 'agent', target: '.model-in-use' },
    { label: 'settings.ctx.label', section: 'agent', target: '#ctx-size', words: 'settings.search.words.context' },
    { label: 'settings.cap.label', section: 'agent', target: '#ctx-cap', also: ['settings.cap.hint'], words: 'settings.search.words.context' },
    { label: 'settings.think.label', section: 'agent', target: '#thinking-level', words: 'settings.search.words.thinking' },
    { label: 'settings.sampling.temperature', section: 'agent', target: '#sampling-title', also: [
        'settings.sampling.title', 'settings.sampling.top_p', 'settings.sampling.top_k',
        'settings.sampling.min_p', 'settings.sampling.repeat_penalty',
    ] },
    { label: 'runMode.settings.title', section: 'model', target: '.run-mode-settings', also: ['runMode.local', 'runMode.gateway', 'runMode.cloud'], words: 'settings.search.words.switchModel' },
    { label: 'settings.key.title', section: 'model', target: pick('cloud-key'), provider: 'fireworks', also: ['settings.setup.cloudKeys'], words: 'settings.search.words.apiKey' },
    { label: 'settings.providers.addTitle', section: 'model', target: ADD_PROVIDER_TARGET, provider: 'local', also: ['settings.providers.addHint', 'settings.providers.baseUrl'], words: 'settings.search.words.provider' },
    { label: 'settings.spend.title', section: 'model', target: '#spend-limit', provider: 'fireworks', also: ['settings.spend.limit', 'settings.model.prices'], words: 'settings.search.words.spending' },
    { label: 'settings.models.manage', section: 'model', target: pick('manage-models'), provider: 'local', also: ['settings.models.manageHint', 'settings.models.title', 'settings.models.downloads'], words: 'settings.search.words.downloads' },
    { label: 'gpu.settingsTitle', section: 'model', target: '#settings-gpu-title', provider: 'local', words: 'settings.search.words.gpu' },
    { label: 'settings.custom.title', section: 'model', target: pick('model-from-link'), provider: 'local', also: ['settings.custom.hint'], words: 'settings.search.words.huggingface' },

    { label: 'features.customize', section: 'features', target: '[id="features-customize"]', words: 'settings.search.words.features' },

    { label: 'images.settings.model', section: 'images', target: '#image-model', words: 'settings.search.words.images' },
    { label: 'images.settings.size', section: 'images', target: '#image-size', words: 'settings.search.words.images' },
    { label: 'images.settings.steps', section: 'images', target: '#image-steps', also: ['images.settings.stepsHint'], words: 'settings.search.words.images' },
    { label: 'setup.job.vision', section: 'images', target: '#vision-model', words: 'settings.search.words.vision' },

    { label: 'settings.permissions.fullAccess', section: 'permissions', target: pick('full-access-default'), also: ['settings.permissions.warning'], words: 'settings.search.words.fullAccess' },
    { label: 'settings.permissions.startIn', section: 'permissions', target: pick('full-access-default'), also: ['settings.permissions.autoOn', 'perm.autoNote'], words: 'settings.search.words.fullAccess' },
    { label: 'settings.permissions.chats', section: 'permissions', also: ['settings.permissions.revoke'], words: 'settings.search.words.fullAccess' },

    { label: 'settings.skills.link.title', section: 'skills', words: 'settings.search.words.skills' },

    { label: 'settings.messaging.discord', section: 'messaging', also: ['settings.messaging.tokenLabel'], words: 'settings.search.words.messaging' },
    { label: 'settings.devices.enable', section: 'devices', target: '#devices-enable-title', also: ['settings.devices.enableHint'], words: 'settings.search.words.devices', shown: devicesAvailable },

    { label: 'settings.memory.remember', section: 'memory', words: 'settings.search.words.memory' },
    { label: 'settings.memory.dashboard', section: 'memory', also: ['settings.memory.dashboardHint'] },
    { label: 'settings.memory.summarize', section: 'memory', target: '#chat-summary-title', also: ['settings.memory.summarizeHint'], words: 'settings.search.words.summarize' },
    { label: 'settings.memory.embedder.label', section: 'memory', target: '#embedder-device', words: 'settings.search.words.embedder' },

    { label: 'settings.alerts.when', section: 'notifications', also: ['settings.alerts.approval', 'settings.alerts.question', 'settings.alerts.finished', 'settings.alerts.banner', 'settings.alerts.badge'], words: 'settings.search.words.alerts' },
    { label: 'settings.alerts.sound', section: 'notifications', words: 'settings.search.words.sound' },
    { label: 'settings.alerts.flash', section: 'notifications', shown: inDesktopApp },
    { label: 'settings.alerts.keepAwakeTitle', section: 'notifications', target: '#keep-awake-title', also: ['settings.alerts.keepAwake', 'settings.alerts.battery', 'settings.alerts.screen'], words: 'settings.search.words.keepAwake', shown: inDesktopApp },

    { label: 'readAloud.settings.voice', section: 'voice', target: '#read-aloud-voice', words: 'settings.search.words.voice' },
    { label: 'readAloud.settings.speed', section: 'voice', target: '#read-aloud-speed', words: 'settings.search.words.voice' },
    { label: 'readAloud.settings.auto', section: 'voice', words: 'settings.search.words.voice' },

    { label: 'settings.privacy.localOnlyTitle', section: 'privacy', target: pick('local-only'), also: ['settings.privacy.localOnlyHint'], words: 'settings.search.words.localOnly' },
    { label: 'settings.privacy.whereTitle', section: 'privacy', target: '#privacy-where-title', words: 'settings.search.words.data' },
    { label: 'settings.privacy.reportTitle', section: 'privacy', target: '#privacy-report-title', also: ['settings.privacy.reportNote'], words: 'settings.search.words.report' },
    { label: 'settings.privacy.feedbackOffer', section: 'privacy', target: '#privacy-feedback-offer-title', also: ['settings.privacy.feedbackOfferHint'], words: 'settings.search.words.report' },
    { label: 'settings.privacy.undo', section: 'privacy', target: pick('undo-history'), also: ['settings.undo.days', 'settings.undo.mb'], words: 'settings.search.words.undo' },
    { label: 'settings.privacy.retention', section: 'privacy', target: pick('chat-retention'), also: ['settings.retention.enable', 'settings.retention.hint'], words: 'settings.search.words.retention' },
    { label: 'settings.privacy.deleteTitle', section: 'privacy', target: '#privacy-delete-title', also: ['settings.privacy.delete', 'settings.privacy.deleteWarning'], words: 'settings.search.words.deleteChats' },

    { label: 'settings.advanced.status', section: 'advanced' },
    { label: 'settings.advanced.serverTitle', section: 'advanced', target: pick('model-server'), also: ['settings.advanced.serverHint', 'settings.server.address', 'settings.server.key', 'settings.server.backend'], words: 'settings.search.words.server' },
    { label: 'settings.advanced.customTitle', section: 'advanced', target: pick('custom-model'), also: ['settings.advanced.customHint'], words: 'settings.search.words.customModel' },
    { label: 'logs.title', section: 'advanced', target: '#settings-logs-title', words: 'settings.search.words.logs' },

    { label: 'settings.developer.modeTitle', section: 'developer', target: '#developer-mode-title', also: ['settings.developer.modeHint'], words: 'settings.search.words.developer' },
    { label: 'settings.developer.coderTitle', section: 'developer', also: ['settings.developer.coderHint'] },
    { label: 'settings.developer.tierTitle', section: 'developer', also: ['settings.developer.tierHint'] },
    { label: 'settings.advanced.dynamicTitle', section: 'developer', target: '#developer-dynamic-title', also: ['settings.advanced.dynamicDesc'], words: 'settings.search.words.dynamic' },
    { label: 'settings.advanced.mcp', section: 'developer', words: 'settings.search.words.mcp' },

    { label: 'settings.about.copy', section: 'about', target: '#about-version', words: 'settings.search.words.about' },
    { label: 'settings.about.whatsNew', section: 'about', words: 'settings.search.words.about' },
    { label: 'settings.about.docs', section: 'about', words: 'settings.search.words.docs' },
    { label: 'settings.about.report', section: 'about', also: ['settings.about.reportHint'], words: 'settings.search.words.report' },
    { label: 'settings.about.license', section: 'about' },
];

export const SEARCH_ENTRIES: SearchEntry[] = [
    ...SETTINGS_SECTIONS.map((section) => ({
        label: sectionLabel(section),
        section,
        ...SECTION_EXTRA[section],
        // Found by the name of the page it is on, too.
        also: [...(SECTION_EXTRA[section]?.also ?? []), ...(pageLabel(section) === sectionLabel(section) ? [] : [pageLabel(section)])],
        ...(section === 'devices' ? { shown: devicesAvailable } : {}),
        ...(section === 'browser' ? { shown: () => !!browserPaneApi() } : {}),
    })),
    ...SETTINGS,
];

/** Lower case, no accents or vowel marks, ß as ss, and only letters and digits: what a match compares. */
export function fold(text: string, locale: string): string {
    return text
        .normalize('NFKD')
        .replace(/\p{M}+/gu, '')
        .toLocaleLowerCase(locale)
        .replace(/ß/g, 'ss')
        .replace(/[^\p{L}\p{N}]+/gu, ' ')
        .trim();
}

interface Indexed {
    entry: SearchEntry;
    name: string;
    /** The name with its section's name. */
    place: string;
    /** Those with the other words people call it. */
    known: string;
    /** Everything searchable, and the same as separate words. */
    all: string;
    tokens: Set<string>;
}

const indexes = new Map<string, Indexed[]>();

function indexFor(locale: string): Indexed[] {
    let index = indexes.get(locale);
    if (!index) {
        const say = (key: MessageKey, params?: Params) => fold(translate(locale, key, params), locale);
        index = SEARCH_ENTRIES.map((entry) => {
            const name = say(entry.label, entry.params);
            const place = `${name} ${say(sectionLabel(entry.section))}`;
            const known = entry.words ? `${place} ${say(entry.words)}` : place;
            const all = [known, ...(entry.also ?? []).map((key) => say(key))].join(' ');
            return { entry, name, place, known, all, tokens: new Set(all.split(' ')) };
        });
        indexes.set(locale, index);
    }
    return index;
}

/** True when `a` becomes `b` with at most `limit` typing slips: a wrong, missing, extra or swapped letter. */
function near(a: string, b: string, limit: number): boolean {
    if (Math.abs(a.length - b.length) > limit) return false;
    let before: number[] = [];
    let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
        const row = [i];
        for (let j = 1; j <= b.length; j++) {
            const cost = a[i - 1] === b[j - 1] ? 0 : 1;
            let d = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + cost);
            if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d = Math.min(d, before[j - 2] + 1);
            row.push(d);
        }
        before = prev;
        prev = row;
    }
    return prev[b.length] <= limit;
}

/** A mistyped word still finds the word meant, or the start of it; short words must be exact. */
function misspells(word: string, tokens: Iterable<string>): boolean {
    // A pasted wall of text is not a typo, and comparing it would stall the field.
    if (word.length < 4 || word.length > 40) return false;
    const limit = word.length < 8 ? 1 : 2;
    for (const token of tokens) {
        if (token[0] === word[0] && (near(word, token, limit) || near(word, token.slice(0, word.length), limit))) return true;
    }
    return false;
}

/**
 * The settings a query finds, best first: the name itself, then a name that starts
 * with it or holds every word, then the section's name, then other names for the
 * setting, then the text beside it. A whole-word match beats a part of a word
 * ("port" finds the server's port before "Portuguese"). Only when nothing matches
 * as typed does a misspelling count.
 */
export function searchSettings(query: string, locale: string): SearchEntry[] {
    const q = fold(query, locale);
    if (!q) return [];
    const words = q.split(' ');
    const live = indexFor(locale).filter((i) => i.entry.shown?.() !== false);
    // Every word typed starts a word of the text: "port" is in "server port", not in "report".
    const starts = (text: string) => words.every((w) => ` ${text}`.includes(` ${w}`));
    const tier = (i: Indexed): number =>
        i.name === q ? 0 : i.name.startsWith(q) ? 1 : starts(i.name) ? 2 : starts(i.place) ? 3 : starts(i.known) ? 4 : starts(i.all) ? 5
            : words.every((w) => i.all.includes(w)) ? 6 : -1;
    const whole = (i: Indexed) => words.filter((w) => i.tokens.has(w)).length;
    let ranked = live.map((i) => ({ i, at: tier(i), whole: whole(i) })).filter((r) => r.at >= 0);
    if (!ranked.length) {
        const meant = (text: string) => words.every((w) => text.includes(w) || misspells(w, text.split(' ')));
        ranked = live
            .filter((i) => meant(i.all))
            .map((i) => ({ i, at: meant(i.name) ? 0 : meant(i.place) ? 1 : meant(i.known) ? 2 : 3, whole: whole(i) }));
    }
    // Array.sort is stable, so equal ranks keep the order Settings lists them in.
    return ranked.sort((a, b) => a.at - b.at || b.whole - a.whole).map((r) => r.i.entry);
}
