// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from 'react';
import { FileDown, Loader2 } from 'lucide-react';
import { useT } from '../i18n/useT';
import { useAnnounce } from './LiveAnnouncer';
import * as api from '../services/api';
import { formatBytes } from './setup/format';
import { failureRecordId } from '../utils/streamErrors';

export function namesFailureRecord(text: string): boolean {
    return failureRecordId(text) !== null;
}

function errorText(err: unknown): string {
    return err instanceof Error ? err.message : String(err);
}

/** Where each surface puts the report button, and how it styles it. */
export interface ReportClasses {
    root: string;
    button: string;
    hint: string;
    error: string;
}

/**
 * Writes the troubleshooting report on this PC and hands it to the browser's
 * save. *failedKey* words the error when that fails.
 */
export function useSaveReport(failedKey: 'setup.logs.reportFailed' | 'logs.saveAllFailed') {
    const t = useT();
    const [saving, setSaving] = useState(false);
    const [saved, setSaved] = useState<api.SetupReport | null>(null);
    useAnnounce(saved ? t('setup.logs.reportSaved', { size: formatBytes(saved.size_bytes) }) : null);
    const [error, setError] = useState<string | null>(null);

    const save = useCallback(async () => {
        setSaving(true);
        setError(null);
        setSaved(null);
        try {
            const report = await api.createSetupReport();
            const blob = await api.fetchSetupReport(report.name);
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = report.name;
            a.click();
            // Later, not now: the desktop app's save dialog reads the URL after the click.
            setTimeout(() => URL.revokeObjectURL(url), 60_000);
            setSaved(report);
        } catch (err) {
            setError(t(failedKey, { error: errorText(err) }));
        } finally {
            setSaving(false);
        }
    }, [t, failedKey]);

    return { saving, saved, error, save };
}

/**
 * Saves one troubleshooting report: setup's record, GAIA's logs, the saved
 * model-failure records and this PC's details. It is written on this PC and
 * handed to the browser's save; nothing is sent anywhere.
 */
export function TroubleshootingReport({ classes, note }: { classes: ReportClasses; note?: string }) {
    const t = useT();
    const { saving, saved, error, save } = useSaveReport('setup.logs.reportFailed');

    return (
        <div className={classes.root}>
            <button type="button" className={classes.button} onClick={() => void save()} disabled={saving}>
                {saving ? <Loader2 size={13} className="spin" aria-hidden="true" /> : <FileDown size={13} aria-hidden="true" />}
                <span>{t('setup.logs.report')}</span>
            </button>
            {note && <span className={classes.hint}>{note}</span>}
            {saved && (
                <p className={classes.hint}>
                    {t('setup.logs.reportSaved', { size: formatBytes(saved.size_bytes) })} <bdi dir="ltr">{saved.path}</bdi>
                </p>
            )}
            {error && <p className={classes.error} role="alert">{error}</p>}
        </div>
    );
}
