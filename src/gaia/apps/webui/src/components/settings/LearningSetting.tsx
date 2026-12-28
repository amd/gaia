// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import type { Settings } from '../../types';
import { SaveError } from './SaveError';

type Preference = Pick<Settings, 'learning_enabled' | 'learning_locked'>;

export function LearningSetting({ memoryOn, loadSettings = api.getSettings }: {
    memoryOn: boolean;
    loadSettings?: typeof api.getSettings;
}) {
    const t = useT();
    const [preference, setPreference] = useState<Preference | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        let live = true;
        loadSettings().then((settings) => {
            if (live) setPreference(settings);
        }).catch((err) => {
            if (live) setError(err instanceof Error ? err.message : String(err));
        });
        return () => { live = false; };
    }, [loadSettings]);

    async function toggle() {
        if (!memoryOn || saving || !preference || preference.learning_locked) return;
        setSaving(true);
        setError(null);
        try {
            setPreference(await api.updateSettings({ learning_enabled: !preference.learning_enabled }));
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
        }
    }

    if (preference && preference.learning_enabled === undefined) return null;
    return (
        <section className="settings-card" aria-labelledby="learning-title">
            <label className="setting-row">
                <strong id="learning-title">{t('settings.memory.learn')}</strong>
                <span className="toggle-switch">
                    <input
                        type="checkbox"
                        role="switch"
                        checked={!!preference?.learning_enabled}
                        disabled={!preference || saving || preference.learning_locked || !memoryOn}
                        aria-describedby="learning-hint"
                        onChange={() => void toggle()}
                    />
                    <span className="toggle-track" />
                </span>
            </label>
            <p id="learning-hint" className="settings-hint">{t('settings.memory.learnHint')}</p>
            {preference?.learning_locked && <p className="model-status-hint">{t('settings.memory.learnLocked')}</p>}
            {!memoryOn && <p className="model-status-hint">{t('settings.memory.learnOff')}</p>}
            {error && <SaveError message={error} />}
        </section>
    );
}
