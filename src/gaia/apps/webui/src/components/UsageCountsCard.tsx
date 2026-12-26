// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import { ChevronDown, X } from 'lucide-react';
import { isModalOpen } from '../hooks/useEscapeToClose';
import { useT } from '../i18n/useT';
import { ApiError } from '../services/api';
import { getUsageCounts, markUsageCountsAsked, setUsageCounts } from '../services/usageCountsApi';
import { useChatStore } from '../stores/chatStore';
import { useUsageCountsStore } from '../stores/usageCountsStore';
import type { UsageCounts } from '../types/usageCounts';
import { log } from '../utils/logger';
import { requestErrorText } from '../utils/requestErrors';
import { UsageCountsFacts, UsagePayload } from './UsageCountsFacts';

/** After What's new has had its turn. */
export const FIRST_CHECK_MS = 8_000;
/** Busy right now: look again shortly. */
export const BUSY_RETRY_MS = 15_000;

function quiet(): boolean {
    const chat = useChatStore.getState();
    return document.visibilityState === 'visible'
        && chat.runningSessionIds.length === 0
        && chat.settingsSection === null
        && !isModalOpen();
}

/**
 * Asks once whether this install may be counted. The question is recorded as a
 * no before it shows, so closing it, quitting or a crash all mean no and it
 * never comes back; only Yes turns counting on.
 */
export function UsageCountsCard({ ready }: { ready: boolean }) {
    const t = useT();
    const asking = useUsageCountsStore((s) => s.asking);
    const [error, setError] = useState<string | null>(null);
    const saving = useRef(false);

    useEffect(() => {
        if (!ready || useUsageCountsStore.getState().asking) return;
        let stopped = false;
        let timer: ReturnType<typeof setTimeout> | undefined;

        const show = async (counts: UsageCounts): Promise<void> => {
            if (stopped) return;
            if (!quiet()) {
                timer = setTimeout(() => void show(counts), BUSY_RETRY_MS);
                return;
            }
            try {
                await markUsageCountsAsked();
            } catch (err) {
                // Another window asked, or Settings answered, first.
                if (err instanceof ApiError && err.httpStatus === 409) return;
                log.ui.warn('Could not record the usage counts question; not asking this session', err);
                return;
            }
            useUsageCountsStore.setState({ asking: counts });
        };

        const check = async (): Promise<void> => {
            try {
                const counts = await getUsageCounts();
                if (counts.enabled === null && !counts.blocked_by) await show(counts);
            } catch (err) {
                log.ui.warn('Could not read the usage counts setting; not asking this session', err);
            }
        };

        timer = setTimeout(() => void check(), FIRST_CHECK_MS);
        return () => {
            stopped = true;
            clearTimeout(timer);
        };
    }, [ready]);

    if (!asking) return null;

    // Showing the question already saved a no.
    const no = () => useUsageCountsStore.setState({ asking: null });
    const yes = async () => {
        if (saving.current) return;
        saving.current = true;
        setError(null);
        try {
            await setUsageCounts(true);
            useUsageCountsStore.setState({ asking: null });
        } catch (err) {
            log.ui.warn('Could not turn usage counts on', err);
            setError(t('usageCounts.saveFailed', { reason: requestErrorText(err, t) }));
        } finally {
            saving.current = false;
        }
    };

    return (
        <section className="app-notice usage-counts-card" aria-labelledby="usage-counts-card-title">
            <div className="usage-counts-card-body">
                <p id="usage-counts-card-title" className="usage-counts-card-title">{t('usageCounts.askTitle')}</p>
                <p className="usage-counts-card-text">{t('usageCounts.askBody')}</p>
                {error && <p className="usage-counts-error" role="alert">{error}</p>}
                <div className="usage-counts-card-actions">
                    <button type="button" className="btn-secondary" onClick={() => void yes()}>{t('usageCounts.yes')}</button>
                    <button type="button" className="btn-secondary" onClick={no}>{t('usageCounts.no')}</button>
                    <span className="usage-counts-card-later">{t('usageCounts.askLater')}</span>
                </div>
                <details className="settings-more">
                    <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('usageCounts.details')}</summary>
                    <div className="usage-counts-card-details">
                        <UsageCountsFacts />
                        <UsagePayload title={t('usageCounts.example')} payload={asking.example} />
                    </div>
                </details>
            </div>
            <button type="button" className="app-notice-close" aria-label={t('usageCounts.askClose')} title={t('usageCounts.askClose')} onClick={no}>
                <X size={14} aria-hidden="true" />
            </button>
        </section>
    );
}
