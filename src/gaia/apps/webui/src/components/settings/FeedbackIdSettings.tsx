// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import {
    deleteMyFeedbackReports,
    forgetFeedbackIdentity,
    getFeedbackIdentity,
    renewFeedbackIdentity,
} from '../../services/feedbackApi';
import type { FeedbackIdentityStatus } from '../../types/api.gen';
import { useT } from '../../i18n/useT';
import { ConfirmSheet } from '../setup/ConfirmSheet';

type Action = 'renew' | 'forget' | 'delete';

/** The random ID that groups this install's feedback, and deleting the reports sent under it. */
export function FeedbackIdSettings() {
    const t = useT();
    const [id, setId] = useState<string | null | undefined>(undefined);
    const [asking, setAsking] = useState<Action | null>(null);
    const [alsoDelete, setAlsoDelete] = useState(false);
    const [busy, setBusy] = useState(false);
    const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

    useEffect(() => {
        let active = true;
        getFeedbackIdentity()
            .then((r) => { if (active) setId(r.id ?? null); })
            .catch((err) => { if (active) setResult({ ok: false, text: err instanceof Error ? err.message : String(err) }); });
        return () => { active = false; };
    }, []);

    const ask = (action: Action) => {
        setResult(null);
        setAlsoDelete(false);
        setAsking(action);
    };

    const done = (r: FeedbackIdentityStatus, action: Action) => {
        setId(r.id ?? null);
        const deleted = typeof r.deleted === 'number' ? t.plural('settings.feedbackId.deleted', r.deleted) + ' ' : '';
        const what = action === 'renew' ? t('settings.feedbackId.renewed') : action === 'forget' ? t('settings.feedbackId.forgotten') : '';
        setResult({ ok: true, text: (deleted + what).trim() });
    };

    const confirm = async () => {
        if (!asking) return;
        const action = asking;
        setBusy(true);
        try {
            const r = action === 'renew'
                ? await renewFeedbackIdentity(alsoDelete)
                : action === 'forget'
                    ? await forgetFeedbackIdentity(alsoDelete)
                    : await deleteMyFeedbackReports();
            done(r, action);
        } catch (err) {
            setResult({ ok: false, text: err instanceof Error ? err.message : String(err) });
        } finally {
            setBusy(false);
            setAsking(null);
        }
    };

    return (
        <section className="settings-card" aria-labelledby="privacy-feedback-id-title">
            <h3 className="settings-label" id="privacy-feedback-id-title">{t('settings.feedbackId.title')}</h3>
            <p className="settings-note">{t('settings.feedbackId.note')}</p>
            <p className="settings-hint">
                {id === undefined
                    ? t('settings.feedbackId.loading')
                    : id
                        ? <>{t('settings.feedbackId.current')} <bdi dir="ltr" className="settings-id" data-testid="feedback-id">{id}</bdi></>
                        : t('settings.feedbackId.none')}
            </p>
            <div className="settings-row">
                <button type="button" className="btn-secondary" onClick={() => ask('renew')} disabled={!id || busy}>
                    {t('settings.feedbackId.renew')}
                </button>
                <button type="button" className="btn-secondary" onClick={() => ask('forget')} disabled={!id || busy}>
                    {t('settings.feedbackId.forget')}
                </button>
                <button type="button" className="btn-danger" onClick={() => ask('delete')} disabled={!id || busy}>
                    {t('settings.feedbackId.deleteReports')}
                </button>
            </div>
            {asking && (
                <ConfirmSheet
                    title={t(asking === 'renew' ? 'settings.feedbackId.renewAsk' : asking === 'forget' ? 'settings.feedbackId.forgetAsk' : 'settings.feedbackId.deleteAsk')}
                    confirmLabel={t(asking === 'renew' ? 'settings.feedbackId.renewYes' : asking === 'forget' ? 'settings.feedbackId.forgetYes' : 'settings.feedbackId.deleteYes')}
                    cancelLabel={t('settings.feedbackId.cancel')}
                    onConfirm={() => void confirm()}
                    onCancel={() => setAsking(null)}
                    danger={asking === 'delete' || alsoDelete}
                    busy={busy}
                >
                    {asking === 'delete' ? (
                        <p>{t('settings.feedbackId.deleteWarning')}</p>
                    ) : (
                        <>
                            <p>{t('settings.feedbackId.keepsOld')}</p>
                            <label className="settings-check">
                                <input type="checkbox" checked={alsoDelete} onChange={(e) => setAlsoDelete(e.target.checked)} disabled={busy} />
                                {t('settings.feedbackId.alsoDelete')}
                            </label>
                        </>
                    )}
                </ConfirmSheet>
            )}
            {result && <p className={result.ok ? 'settings-ok' : 'settings-error'} role={result.ok ? 'status' : 'alert'}>{result.text}</p>}
        </section>
    );
}
