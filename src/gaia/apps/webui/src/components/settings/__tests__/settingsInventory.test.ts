// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Every option Settings offered when it had 20 flat sections still has a place, at most
 * one click below its group. An option is named by the message its control is labelled
 * with. Moving one means changing its section here; removing a line means removing an
 * option from the app.
 */

import { existsSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { SettingsSection } from '../../../stores/chatStore';
import { SETTINGS_SECTIONS } from '../settingsSearch';
import { SETTINGS_GROUPS, groupOf, hasOwnPage } from '../settingsGroups';

const DIR = join(__dirname, '..');

const PANES: Record<SettingsSection, string> = {
    general: 'GeneralSettings', setup: 'SetupSettings', agent: 'AgentSettings', model: 'ModelSettings', features: 'FeatureSettings',
    images: 'ImageSettings', permissions: 'PermissionsSettings', skills: 'SkillsSettings', connectors: 'ConnectorsPane',
    messaging: 'MessagingSettings', devices: 'DevicesSettings', automations: 'AutomationsSettings', memory: 'MemorySettings',
    browser: 'BrowserSettings', notifications: 'NotificationSettings', voice: 'ReadAloudSettings', privacy: 'PrivacySettings',
    advanced: 'AdvancedSettings', developer: 'DeveloperSettings', about: 'AboutSettings',
};

const OPTIONS: Record<SettingsSection, string[]> = {
    general: [
        'settings.language', 'settings.appearance', 'settings.theme.light', 'settings.theme.dark', 'settings.theme.system',
        'resources.settings', 'resources.choose', 'settings.colors', 'settings.colors.custom', 'settings.colors.accent',
        'settings.colors.base', 'settings.colors.reset', 'settings.shortcuts',
        'settings.desktop.keepRunning', 'settings.desktop.startOnLogin', 'settings.desktop.startMinimized',
        'update.settings.mode', 'update.settings.rc', 'update.settings.unpin', 'update.settings.check', 'update.settings.pick',
        'update.settings.goBack', 'update.settings.updateTo', 'update.settings.downloadVersion', 'update.settings.restart', 'update.settings.retryRead',
    ],
    setup: ['settings.setup.runAgain', 'settings.setup.chatRuns', 'settings.setup.cloudKeys', 'settings.setup.detected', 'settings.setup.server',
        'settings.setup.models', 'settings.setup.otherModels', 'settings.setup.context', 'settings.setup.signIn', 'model.restore.pick'],
    agent: ['setup.agent.gaiacpp', 'setup.agent.gaiapy', 'settings.model.inUseTitle', 'settings.ctx.label', 'settings.ctx.automatic',
        'settings.cap.label', 'settings.reply.label', 'settings.think.label', 'settings.think.reset', 'settings.sampling.title', 'settings.sampling.save'],
    model: [
        'runMode.settings.use.', 'runMode.settings.reset', 'runMode.settings.chat', 'runMode.settings.moreModels', 'runMode.settings.change',
        'settings.providers.add', 'settings.providers.remove', 'settings.providers.connect', 'settings.model.prices', 'settings.key.checkAgain',
        'settings.key.unlockAgain', 'settings.key.gatewayUrl', 'settings.key.headerName', 'settings.key.connect', 'settings.key.reconnect',
        'settings.key.replace', 'settings.key.remove', 'settings.model.refresh', 'settings.model.search', 'settings.model.showAll',
        'settings.model.showRecommended', 'settings.model.groupDownloaded', 'settings.model.groupAvailable', 'settings.model.groupUnavailable',
        'settings.model.use', 'settings.model.download', 'settings.models.remove', 'settings.model.details', 'settings.models.downloads',
        'settings.custom.title', 'settings.custom.check', 'settings.custom.add', 'settings.models.manage', 'settings.models.apply',
        'gpu.settingsTitle', 'settings.spend.limit', 'settings.spend.removeLimit', 'settings.spend.allow',
    ],
    features: ['features.mode.auto.name', 'features.mode.${mode}.name', 'features.resetTo', 'features.customize', 'features.part.${part}.name'],
    images: ['setup.job.vision', 'images.settings.model', 'images.settings.size', 'images.settings.steps', 'images.settings.download', 'images.settings.chooseChatModel'],
    permissions: ['settings.permissions.startIn', 'env.ask', 'env.auto', 'perm.full', 'settings.permissions.turnOn', 'settings.permissions.saved',
        'settings.permissions.remove', 'settings.permissions.removeAll', 'settings.permissions.chats', 'settings.permissions.turnOff',
        'settings.permissions.turnOffAuto', 'settings.permissions.turnOffWorkspace', 'settings.permissions.revoke', 'settings.permissions.revokeAll'],
    skills: ['settings.skills.link.title', 'settings.skills.link.get', 'settings.skills.link.includeCode', 'settings.skills.search',
        'settings.skills.try', 'settings.skills.remove', 'settings.skills.skipped'],
    connectors: ['settings.connectors.search', 'settings.key.connect', 'settings.connectors.disconnect', 'settings.connectors.disconnectAll',
        'settings.connectors.addAccount', 'settings.connectors.check', 'settings.connectors.editConfig', 'settings.connectors.enableServer',
        'settings.connectors.disableServer', 'settings.connectors.grants', 'settings.connectors.saveClient', 'settings.connectors.personalize.button'],
    messaging: ['settings.messaging.discord', 'settings.messaging.connect', 'settings.messaging.start', 'settings.messaging.stop', 'settings.messaging.restart',
        'settings.messaging.disconnect', 'settings.messaging.pairOther', 'settings.messaging.forgetAlways', 'settings.messaging.takeOver', 'settings.messaging.openBot'],
    devices: ['settings.devices.connect', 'settings.devices.newCode', 'settings.devices.copyLink', 'settings.devices.allow', 'settings.devices.deny',
        'settings.devices.remove', 'settings.devices.reset'],
    automations: ['settings.automations.pause', 'settings.automations.resume', 'settings.automations.remove', 'settings.automations.openMessaging'],
    memory: ['settings.memory.remember', 'settings.memory.dashboard', 'settings.memory.summarize', 'settings.memory.embedder.label'],
    browser: ['settings.browser.importAction', 'settings.browser.refreshAction', 'browserPane.clearData'],
    notifications: ['settings.alerts.approval', 'settings.alerts.question', 'settings.alerts.finished', 'settings.alerts.banner', 'settings.alerts.badge',
        'settings.alerts.off', 'settings.alerts.allow', 'settings.alerts.sound', 'settings.alerts.flash', 'settings.alerts.keepAwake', 'settings.alerts.battery'],
    voice: ['readAloud.settings.voice', 'readAloud.settings.preview', 'readAloud.settings.speed', 'readAloud.settings.auto'],
    privacy: ['settings.privacy.localOnlyTitle', 'settings.privacy.dataFolder', 'settings.privacy.openFolder', 'settings.privacy.reportTitle',
        'settings.undo.days', 'settings.undo.mb', 'settings.retention.enable', 'settings.retention.days', 'settings.privacy.delete'],
    advanced: ['settings.advanced.modelServer', 'settings.advanced.load', 'settings.advanced.redownload', 'settings.advanced.details', 'logs.view',
        'settings.server.backend', 'settings.server.reload', 'settings.server.changeModel', 'settings.server.use', 'settings.server.useOwn',
        'settings.server.address', 'settings.server.key', 'settings.advanced.customTitle', 'settings.advanced.customSave'],
    developer: ['settings.developer.modeTitle', 'settings.developer.coderTitle', 'settings.developer.coderModel', 'settings.developer.tierTitle',
        'settings.advanced.dynamicTitle', 'settings.advanced.mcp'],
    about: ['settings.about.copy', 'settings.about.whatsNew', 'settings.about.docs', 'settings.about.report', 'settings.about.license'],
};

const sourceCache = new Map<string, string>();

/** The source of a pane and of every component it imports. */
function paneSource(section: SettingsSection): string {
    const cached = sourceCache.get(section);
    if (cached) return cached;
    const seen = new Set<string>();
    const read = (path: string): string => {
        if (seen.has(path) || /[\\/](stores|services|i18n)[\\/]/.test(path)) return '';
        seen.add(path);
        const text = readFileSync(path, 'utf8');
        const imports = [...text.matchAll(/from '(\.[^']+)'/g)].map((m) => resolve(dirname(path), m[1]));
        return text + imports.flatMap((p) => [`${p}.tsx`, `${p}.ts`].filter(existsSync)).map(read).join('\n');
    };
    const text = read(join(DIR, `${PANES[section]}.tsx`));
    sourceCache.set(section, text);
    return text;
}

const links = SETTINGS_GROUPS.flatMap((g) => g.links.flatMap((l) => l.links.map((link) => ({ ...link, group: g }))));

describe('the options Settings had as 20 flat sections', () => {
    it.each(SETTINGS_SECTIONS)('%s: every option is still on its screen', (section) => {
        const source = paneSource(section);
        for (const option of OPTIONS[section]) expect(source.includes(option), `${section}: ${option} has no place`).toBe(true);
    });

    it.each(SETTINGS_SECTIONS)('%s: is on a group page, or one click below it', (section) => {
        const group = groupOf(section);
        if (hasOwnPage(section)) {
            expect(links.some((l) => l.section === section && l.group === group), `${section} has no row in ${group.id}`).toBe(true);
        } else {
            expect(group.shown).toContain(section);
        }
    });

    it('has a row straight to every setting folded away on a page of its own', () => {
        for (const file of ['ModelSettings', 'LocalModelsSections']) {
            const text = readFileSync(join(DIR, `${file}.tsx`), 'utf8');
            const folded = [...text.matchAll(/<SettingsDisclosure[^]*?\n?.*?>/g)].flatMap((m) => {
                const id = /targetId="([^"]+)"/.exec(m[0])?.[1];
                const title = /titleId="([^"]+)"/.exec(m[0])?.[1];
                return id ? [`[data-settings-target="${id}"]`] : title ? [`#${title}`] : [];
            });
            expect(folded.length, file).toBeGreaterThan(0);
            for (const target of folded) expect(links.map((l) => l.target), `${file}: ${target}`).toContain(target);
        }
    });

    it('keeps local models, size, context size and thinking level out of Advanced', () => {
        expect(groupOf('agent').id).toBe('models');
        expect(groupOf('model').id).toBe('models');
        expect(groupOf('features').id).toBe('abilities');
        expect(groupOf('agent').shown[0]).toBe('agent');
        expect(groupOf('features').shown[0]).toBe('features');
    });

    it('has eight groups, each section in exactly one', () => {
        expect(SETTINGS_GROUPS.map((g) => g.id)).toEqual(['general', 'models', 'abilities', 'connectors', 'memory', 'notifications', 'safety', 'advanced']);
        for (const section of SETTINGS_SECTIONS) expect(SETTINGS_GROUPS.filter((g) => g.shown.includes(section)).length).toBeLessThanOrEqual(1);
    });
});
