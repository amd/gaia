// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import { log } from '../../utils/logger';
import { SaveError } from './SaveError';

/** Whether an unexpected error offers Send feedback. */
export function FeedbackOfferSetting() {
    const t = useT();
    const [on, setOn] = useState<boolean | null>(null);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        let live = true;
        api.getSettings()
            .then((s) => { if (live) setOn(s.feedback_after_errors); })
            .catch((err) => {
                log.system.error('Failed to load the feedback setting', err);
                if (live) setError(err instanceof Error ? err.message : String(err));
            });
        return () => { live = false; };
    }, []);

    const toggle = async () => {
        if (on === null || saving) return;
        setOn(!on);
        setSaving(true);
        setError(null);
        try {
            setOn((await api.updateSettings({ feedback_after_errors: !on })).feedback_after_errors);
        } catch (err) {
            log.system.error('Failed to save feedback_after_errors', err);
            setOn(on);
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setSaving(false);
        }
    };

    return (
        <>
            <label className="setting-row">
                <span id="feedback-offer-title">{t('settings.privacy.feedbackOffer')}</span>
                <span className="toggle-switch">
                    <input
                        type="checkbox"
                        role="switch"
                        checked={!!on}
                        onChange={() => void toggle()}
                        disabled={on === null || saving}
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
