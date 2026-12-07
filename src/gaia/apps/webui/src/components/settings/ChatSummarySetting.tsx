// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import * as api from '../../services/api';
import type { Settings } from '../../types';
import { useT } from '../../i18n/useT';
import { log } from '../../utils/logger';
import { SaveError } from './SaveError';

type Summary = Pick<Settings, 'history_compaction' | 'history_compaction_locked' | 'history_compaction_light'>;

const pick = (s: Settings): Summary => ({
    history_compaction: s.history_compaction,
    history_compaction_locked: s.history_compaction_locked,
    history_compaction_light: s.history_compaction_light,
});

/** Summarize a long chat's older messages instead of dropping them from the model's view. */
export function ChatSummarySetting() {
    const t = useT();
    const [summary, setSummary] = useState<Summary | null>(null);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        api.getSettings()
            .then((s) => setSummary(pick(s)))
            .catch((err) => {
                log.system.error('Failed to load the chat summary setting', err);
                setError(err instanceof Error ? err.message : String(err));
            });
    }, []);

    const toggle = useCallback(async () => {
        if (!summary || summary.history_compaction_locked || saving) return;
        const next = !summary.history_compaction;
        setSummary({ ...summary, history_compaction: next });
        setSaving(true);
        setError(null);
        try {
            log.system.info('Saving history_compaction setting', { history_compaction: next });
            setSummary(pick(await api.updateSettings({ history_compaction: next })));
        } catch (err) {
            log.system.error('Failed to save history_compaction', err);
            setSummary(summary);
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
        }
    }, [summary, saving]);

    return (
        <section className="settings-card" aria-labelledby="chat-summary-title">
            <label className="setting-row">
                <strong id="chat-summary-title">{t('settings.memory.summarize')}</strong>
                <span className="toggle-switch">
                    <input
                        type="checkbox"
                        role="switch"
                        checked={!!summary?.history_compaction}
                        onChange={() => void toggle()}
                        disabled={!summary || summary.history_compaction_locked || saving}
                        aria-busy={saving}
                        aria-describedby="chat-summary-hint"
                    />
                    <span className="toggle-track" />
                </span>
            </label>
            <p className="settings-hint" id="chat-summary-hint">{t('settings.memory.summarizeHint')}</p>
            {summary?.history_compaction_light && (
                <p className="model-status-hint" role="status">{t('settings.memory.summarizeLight')}</p>
            )}
            {summary?.history_compaction_locked && (
                <p className="model-status-hint">{t('settings.memory.summarizeLocked')}</p>
            )}
            {error && <SaveError message={error} />}
        </section>
    );
}
