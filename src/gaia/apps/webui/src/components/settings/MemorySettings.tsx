// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import * as api from '../../services/api';
import * as memoryApi from '../../services/memoryApi';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { log } from '../../utils/logger';
import { ChatSummarySetting } from './ChatSummarySetting';
import { EmbedderSetting } from './EmbedderSetting';
import { pageLabel } from './settingsGroups';

/** Memory on/off and the way into the Memory dashboard. */
export function MemorySettings() {
    const t = useT();
    const setShowMemoryDashboard = useChatStore((s) => s.setShowMemoryDashboard);
    const closeSettings = useChatStore((s) => s.closeSettings);
    const openSettings = useChatStore((s) => s.openSettings);
    const isFastAgent = useActiveAgentStore((s) => s.current) === 'gaiacpp';
    const [settings, setSettings] = useState<memoryApi.MemorySettings | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const [offInFeatures, setOffInFeatures] = useState(false);

    useEffect(() => {
        memoryApi.getMemorySettings()
            .then(setSettings)
            .catch((err) => setError(err instanceof Error ? err.message : String(err)));
    }, []);

    useEffect(() => {
        api.getHarness()
            .then((h) => setOffInFeatures(!h.parts.memory))
            // Only the notice depends on it; the memory switch itself still works.
            .catch((err) => log.system.warn('Could not read Features for the Memory pane', err));
    }, []);

    const toggle = useCallback(async () => {
        if (!settings) return;
        setSaving(true);
        setError(null);
        try {
            setSettings(await memoryApi.updateMemorySettings({ memory_enabled: !settings.memory_enabled }));
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
        }
    }, [settings]);

    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.memory')}</h2>
            <p className="settings-pane-lede">{t('settings.memory.lede')}</p>
            {isFastAgent && (
                <div className="settings-notice" role="status">
                    <p>{t('settings.memory.fastAgentNotice')}</p>
                    <button type="button" className="btn-secondary" onClick={() => openSettings('agent')}>
                        {t.compose((say) => say('mem.store.change', { tab: say(pageLabel('agent')) }))}
                    </button>
                </div>
            )}
            {offInFeatures && (
                <div className="settings-notice" role="status">
                    <p>{t('settings.memory.offInFeatures')}</p>
                    <button type="button" className="btn-secondary" onClick={() => openSettings('features')}>
                        {t('settings.memory.openFeatures')}
                    </button>
                </div>
            )}
            <section className="settings-card" aria-label={t('settings.section.memory')}>
                <label className="setting-row">
                    <span>{t('settings.memory.remember')}</span>
                    <span className="toggle-switch">
                        <input
                            type="checkbox"
                            checked={!!settings?.memory_enabled}
                            onChange={() => void toggle()}
                            disabled={!settings || saving || offInFeatures}
                            aria-label={t('settings.memory.remember')}
                        />
                        <span className="toggle-track" />
                    </span>
                </label>
                {error && <p className="settings-error" role="alert">{error}</p>}
                <div className="settings-row settings-row-between">
                    <span className="settings-hint">{t('settings.memory.dashboardHint')}</span>
                    <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => { closeSettings(); setShowMemoryDashboard(true); }}
                    >
                        {t('settings.memory.dashboard')}
                    </button>
                </div>
            </section>
            {!isFastAgent && <ChatSummarySetting />}
            {!isFastAgent && (
                <section className="settings-card" aria-label={t('settings.memory.embedder.label')}>
                    <EmbedderSetting />
                </section>
            )}
        </div>
    );
}
