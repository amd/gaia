// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Where each settings section lives: eight groups, each one page. */

import type { MessageKey } from '../../i18n/registry';
import type { SettingsSection } from '../../stores/chatStore';
import type { ProviderId } from '../../types';

export type SettingsGroupId =
    | 'general' | 'models' | 'abilities' | 'connectors' | 'memory' | 'notifications' | 'safety' | 'advanced';

/** What a row needs before its setting exists on this PC. */
export type RowNeed = 'devices' | 'gpuMemory' | 'browser';

export interface SettingsLink {
    label: MessageKey;
    hint?: MessageKey;
    section: SettingsSection;
    /** The setting inside that section; without one the row opens the section. */
    target?: string;
    provider?: ProviderId;
    needs?: RowNeed;
}

export interface SettingsLinks {
    title: MessageKey;
    links: SettingsLink[];
}

export interface SettingsGroup {
    id: SettingsGroupId;
    label: MessageKey;
    /** Sections shown in full on the group's page. The first is what the menu opens. */
    shown: [SettingsSection, ...SettingsSection[]];
    /** Rows that open a section's own page, or one setting on it. */
    links: SettingsLinks[];
    linksFirst?: boolean;
}

export const ADD_PROVIDER_TARGET = '[data-settings-target="add-provider"]';

const pick = (name: string) => `[data-settings-target="${name}"]`;

export const SETTINGS_GROUPS: SettingsGroup[] = [
    { id: 'general', label: 'settings.section.general', shown: ['general', 'about'], links: [] },
    {
        id: 'models',
        label: 'settings.group.models',
        shown: ['agent'],
        links: [
            {
                title: 'settings.setup.where',
                links: [
                    { label: 'settings.section.model', hint: 'settings.group.modelHint', section: 'model' },
                    { label: 'settings.setup.cloudKeys', hint: 'settings.group.keysHint', section: 'model', target: pick('cloud-key'), provider: 'fireworks' },
                    { label: 'settings.providers.addTitle', section: 'model', target: ADD_PROVIDER_TARGET, provider: 'local' },
                    { label: 'settings.spend.title', hint: 'settings.group.spendHint', section: 'model', target: '#spend-limit', provider: 'fireworks' },
                ],
            },
            {
                title: 'settings.setup.models',
                links: [
                    { label: 'settings.model.groupDownloaded', hint: 'settings.group.downloadedHint', section: 'model', target: pick('models-on-pc'), provider: 'local' },
                    { label: 'settings.model.groupAvailable', hint: 'settings.group.availableHint', section: 'model', target: pick('models-to-download'), provider: 'local' },
                    { label: 'settings.custom.title', section: 'model', target: pick('model-from-link'), provider: 'local' },
                    { label: 'settings.models.manage', section: 'model', target: pick('manage-models'), provider: 'local' },
                    { label: 'gpu.settingsTitle', hint: 'settings.group.gpuHint', section: 'model', target: '#settings-gpu-title', provider: 'local', needs: 'gpuMemory' },
                    { label: 'settings.advanced.serverTitle', hint: 'settings.advanced.serverHint', section: 'advanced', target: pick('model-server') },
                    { label: 'settings.memory.embedder.label', hint: 'settings.group.embedderHint', section: 'memory', target: '#embedder-device' },
                ],
            },
            {
                title: 'settings.group.media',
                links: [
                    { label: 'setup.job.vision', hint: 'settings.group.visionHint', section: 'images', target: '#vision-model' },
                    { label: 'settings.section.images', hint: 'settings.group.imagesHint', section: 'images', target: '#image-model' },
                    { label: 'settings.section.voice', hint: 'settings.group.voiceHint', section: 'voice' },
                ],
            },
            {
                title: 'settings.section.setup',
                links: [{ label: 'settings.group.setupLink', hint: 'settings.group.setupHint', section: 'setup' }],
            },
        ],
    },
    {
        id: 'abilities',
        label: 'settings.group.abilities',
        shown: ['features'],
        links: [
            {
                title: 'settings.group.more',
                links: [
                    { label: 'settings.section.skills', hint: 'settings.group.skillsHint', section: 'skills' },
                    { label: 'settings.section.automations', hint: 'settings.group.automationsHint', section: 'automations' },
                    { label: 'settings.memory.learn', hint: 'settings.memory.learnHint', section: 'memory', target: '#learning-title' },
                    { label: 'settings.memory.summarize', hint: 'settings.group.summarizeHint', section: 'memory', target: '#chat-summary-title' },
                    { label: 'settings.section.browser', hint: 'settings.group.browserHint', section: 'browser', needs: 'browser' },
                    { label: 'settings.section.agent', hint: 'settings.group.agentHint', section: 'agent' },
                ],
            },
        ],
    },
    {
        id: 'connectors',
        label: 'settings.section.connectors',
        shown: ['connectors'],
        linksFirst: true,
        links: [
            {
                title: 'settings.group.elsewhere',
                links: [
                    { label: 'settings.section.messaging', hint: 'settings.group.messagingHint', section: 'messaging' },
                    { label: 'settings.section.devices', hint: 'settings.group.devicesHint', section: 'devices', needs: 'devices' },
                ],
            },
        ],
    },
    { id: 'memory', label: 'settings.section.memory', shown: ['memory'], links: [] },
    { id: 'notifications', label: 'settings.section.notifications', shown: ['notifications'], links: [] },
    { id: 'safety', label: 'settings.group.safety', shown: ['permissions', 'privacy'], links: [] },
    { id: 'advanced', label: 'settings.section.advanced', shown: ['advanced', 'developer'], links: [] },
];

/** A section on its own page belongs to the group whose rows open that page. */
const OWN_PAGE: Partial<Record<SettingsSection, SettingsGroupId>> = {
    model: 'models', images: 'models', voice: 'models', setup: 'models',
    skills: 'abilities', automations: 'abilities', browser: 'abilities',
    messaging: 'connectors', devices: 'connectors',
};

export const sectionLabel = (section: SettingsSection) => `settings.section.${section}` as MessageKey;

export function groupOf(section: SettingsSection): SettingsGroup {
    const group = SETTINGS_GROUPS.find((g) => g.shown.includes(section) || g.id === OWN_PAGE[section]);
    if (!group) throw new Error(`Settings section "${section}" has no group: add it in settingsGroups.ts`);
    return group;
}

/** True where the section has a page to itself, one step below its group. */
export const hasOwnPage = (section: SettingsSection): boolean => !groupOf(section).shown.includes(section);

/** What the page a section is on is called. */
export const pageLabel = (section: SettingsSection): MessageKey =>
    hasOwnPage(section) ? sectionLabel(section) : groupOf(section).label;
