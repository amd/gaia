// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { useT } from '../../i18n/useT';
import { getUsageCounts, setUsageCounts } from '../../services/usageCountsApi';
import { useUsageCountsStore } from '../../stores/usageCountsStore';
import type { UsageCounts } from '../../types/usageCounts';
import { log } from '../../utils/logger';
import { requestErrorText } from '../../utils/requestErrors';
import { UsageCountsFacts, UsagePayload } from '../UsageCountsFacts';

const GUIDE_URL = 'https://amd-gaia.ai/docs/guides/privacy';
/** The first count goes out in the background right after the switch turns on. */
export const RECHECK_MS = 3_000;

/** The switch that lets this install be counted, with everything it sends. */
export function UsageCountsSettings() {
    const t = useT();
    const [counts, setCounts] = useState<UsageCounts | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        let active = true;
        getUsageCounts().then(
            (next) => { if (active) setCounts(next); },
            (err: unknown) => { if (active) setError(t('usageCounts.readFailed', { reason: requestErrorText(err, t) })); },
        );
        return () => { active = false; };
    }, [t]);

    const awaitingFirst = counts?.enabled === true && !counts.blocked_by && !counts.last_payload && !counts.error;
    useEffect(() => {
        if (!awaitingFirst) return;
        const timer = setTimeout(() => {
            getUsageCounts().then(setCounts, (err: unknown) => log.ui.warn('Could not re-read usage counts', err));
        }, RECHECK_MS);
        return () => clearTimeout(timer);
    }, [awaitingFirst]);

    const toggle = async () => {
        if (!counts || saving) return;
        setSaving(true);
        setError(null);
        try {
            setCounts(await setUsageCounts(!counts.enabled));
            useUsageCountsStore.setState({ asking: null });
        } catch (err) {
            setError(t('usageCounts.saveFailed', { reason: requestErrorText(err, t) }));
        } finally {
            setSaving(false);
        }
    };

    const blocked = counts?.blocked_by;
    return (
        <section className="settings-card" aria-label={t('usageCounts.title')}>
            <div>
                <label className="setting-row">
                    <strong>{t('usageCounts.title')}</strong>
                    <span className="toggle-switch">
                        <input
                            type="checkbox"
                            role="switch"
                            data-settings-target="usage-counts"
                            checked={counts?.enabled === true}
                            aria-label={t('usageCounts.title')}
                            aria-describedby="usage-counts-hint"
                            onChange={() => void toggle()}
                            disabled={!counts}
                            aria-busy={saving}
                        />
                        <span className="toggle-track" />
                    </span>
                </label>
                <p className="settings-hint" id="usage-counts-hint">{t('usageCounts.hint')}</p>
            </div>
            {error && <p className="settings-error" role="alert">{error}</p>}
            {blocked && (
                <p className="settings-note" role="note">
                    {blocked.kind === 'env' ? t('usageCounts.env', { name: blocked.name ?? '' }) : t('usageCounts.dev')}
                </p>
            )}
            {counts?.error && (
                <div>
                    <p className="settings-error" role="alert">{t('usageCounts.stateError')}</p>
                    <p dir="ltr" className="settings-notice-raw">{counts.error}</p>
                </div>
            )}
            <UsageCountsFacts />
            {counts && !counts.last_payload && <UsagePayload title={t('usageCounts.example')} payload={counts.example} />}
            {counts?.last_payload
                ? <UsagePayload title={t('usageCounts.last', { date: counts.last_sent ?? '' })} payload={counts.last_payload} />
                : counts && !counts.error && <p className="settings-hint">{t('usageCounts.none')}</p>}
            <a className="link-btn" href={GUIDE_URL} target="_blank" rel="noopener noreferrer">{t('usageCounts.learn')}</a>
        </section>
    );
}
