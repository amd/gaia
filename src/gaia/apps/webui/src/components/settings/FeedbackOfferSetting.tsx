// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { useFeedbackStore } from '../../stores/feedbackStore';
import { log } from '../../utils/logger';
import { SaveError } from './SaveError';

/** Whether an unexpected error offers Send feedback. */
export function FeedbackOfferSetting({ enabled, onChange }: {
    enabled: boolean | null;
    onChange: (value: boolean) => void;
}) {
    const t = useT();
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const toggle = async () => {
        if (enabled === null || saving) return;
        onChange(!enabled);
        setSaving(true);
        setError(null);
        try {
            const saved = await api.updateSettings({ feedback_after_errors: !enabled });
            onChange(saved.feedback_after_errors);
            if (!saved.feedback_after_errors) useFeedbackStore.getState().dismissOffers();
        } catch (err) {
            log.system.error('Failed to save feedback_after_errors', err);
            onChange(enabled);
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
        }
    };

    return (
        <>
            <label className="setting-row">
                <span id="privacy-feedback-offer-title">{t('settings.privacy.feedbackOffer')}</span>
                <span className="toggle-switch">
                    <input
                        type="checkbox"
                        role="switch"
                        checked={!!enabled}
                        onChange={() => void toggle()}
                        disabled={enabled === null || saving}
                        aria-busy={saving}
                        aria-describedby="feedback-offer-hint"
                    />
                    <span className="toggle-track" />
                </span>
            </label>
            <p className="settings-hint" id="feedback-offer-hint">{t('settings.privacy.feedbackOfferHint')}</p>
            {error && <SaveError message={error} />}
        </>
    );
}
