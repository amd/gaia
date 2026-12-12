// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import type { SetupCatalogEntry, SetupPlan } from '../../types';

/** A downloaded model GAIA has tested for reading images. */
const readsImages = (e: SetupCatalogEntry) => e.downloaded && (e.reads_images || e.roles.includes('vision'));

/** Which model reads images: GAIA's choice (the chat model when it can), or one the user picks. */
export function VisionSetting() {
    const t = useT();
    const [plan, setPlan] = useState<SetupPlan | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        api.getSetupPlan()
            .then(setPlan)
            .catch((err) => setError(err instanceof Error ? err.message : String(err)));
    }, []);

    const save = useCallback(async (modelId: string | null) => {
        setSaving(true);
        setError(null);
        try {
            setPlan(await api.chooseSetupVisionModel(modelId));
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
        }
    }, []);

    if (!plan) return error ? <p className="settings-error" role="alert">{error}</p> : null;
    const catalog = plan.catalog ?? [];
    const chatId = plan.chat_model?.id;
    const chat = catalog.find((e) => e.id === chatId);
    const chatReads = !!chat?.reads_images;
    const others = catalog.filter((e) => readsImages(e) && e.id !== chatId);
    const saved = plan.vision_model ?? null;
    // GAIA's choice is saved as nothing; picking the chat model is the same choice.
    const value = saved && saved !== chatId ? saved : '';
    return (
        <div className="settings-field">
            <label className="settings-label" htmlFor="vision-model">{t('setup.job.vision')}</label>
            <select
                id="vision-model"
                className="settings-input"
                value={value}
                disabled={saving}
                onChange={(e) => void save(e.target.value || null)}
            >
                <option value="">{chatReads ? t.bare('setup.job.useChatForVision') : t.bare('settings.vision.auto')}</option>
                {value && !others.some((e) => e.id === value) && <option value={value}>{value}</option>}
                {others.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
            </select>
            <span className="settings-hint">
                {chat && !chatReads && chat.vision_label
                    ? t('setup.job.visionUntested', { name: chat.name })
                    : t('settings.vision.note')}
            </span>
            {error && <p className="settings-error" role="alert">{error}</p>}
        </div>
    );
}
