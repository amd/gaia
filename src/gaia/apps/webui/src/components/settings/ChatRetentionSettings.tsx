// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { isolate } from '../../i18n/registry';
import { ConfirmSheet } from '../setup/ConfirmSheet';
import { log } from '../../utils/logger';
import '../TurnChanges.css';

const MIN_DAYS = 1;
const MAX_DAYS = 3650;
const FIRST_DAYS = '30';

function isWholeInRange(value: string): boolean {
    if (!/^\d+$/.test(value.trim())) return false;
    const n = Number(value);
    return n >= MIN_DAYS && n <= MAX_DAYS;
}

/** Opt-in deletion of chats with no activity for N days; 0 keeps every chat. */
export function ChatRetentionSettings() {
    const t = useT();
    const [saved, setSaved] = useState<number | null>(null);
    const [enabled, setEnabled] = useState(false);
    const [days, setDays] = useState(FIRST_DAYS);
    const [rejected, setRejected] = useState(false);
    const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
    const [saving, setSaving] = useState(false);
    const [asking, setAsking] = useState(false);

    useEffect(() => {
        api.getChatRetention().then(
            (r) => {
                setSaved(r.days);
                setEnabled(r.days > 0);
                if (r.days > 0) setDays(String(r.days));
            },
            (err: unknown) => setResult({ ok: false, text: t('settings.retention.readFailed', { reason: err instanceof Error ? err.message : String(err) }) }),
        );
    }, [t]);

    const daysInvalid = enabled && (!isWholeInRange(days) || rejected);
    const wanted = enabled ? Number(days) : 0;
    const dirty = saved !== null && !daysInvalid && wanted !== saved;

    // Deleted chats leave the sidebar now rather than at its next poll.
    const dropDeletedChats = async () => {
        const { sessions } = await api.listSessions();
        const kept = new Set(sessions.map((s) => s.id));
        const { sessions: shown, removeSession } = useChatStore.getState();
        for (const s of shown) if (!kept.has(s.id)) removeSession(s.id);
    };

    // Only a save that can delete chats asks first: turning on, or fewer days.
    const submit = () => {
        if (daysInvalid || saved === null) return;
        if (wanted > 0 && (saved === 0 || wanted < saved)) setAsking(true);
        else void save();
    };

    const save = async () => {
        if (daysInvalid) return;
        setAsking(false);
        setSaving(true);
        setResult(null);
        try {
            const r = await api.updateChatRetention(wanted);
            setSaved(r.days);
            setEnabled(r.days > 0);
            if (r.days > 0) setDays(String(r.days));
            let text: string;
            if (r.days === 0) text = t('settings.retention.savedOff');
            else if (r.deleted > 0) text = t.plural('settings.retention.deleted', r.deleted, { days: r.days });
            else text = t('settings.retention.savedNone', { days: r.days });
            setResult({ ok: true, text });
            if (r.deleted > 0) {
                // The sidebar's own poll catches up if this read fails.
                dropDeletedChats().catch((err: unknown) => log.system.warn('Could not refresh chats after retention delete', err));
            }
        } catch (err) {
            const fields = err instanceof api.ApiError && err.httpStatus === 422 ? err.fields : [];
            if (fields.includes('days')) {
                // Reword the backend's pydantic error instead of showing it raw.
                setRejected(true);
                setResult({ ok: false, text: t('settings.retention.fix') });
            } else {
                setResult({ ok: false, text: err instanceof Error ? err.message : String(err) });
            }
        } finally {
            setSaving(false);
        }
    };

    return (
        <div className="settings-field" aria-label={t('settings.privacy.retention')}>
            <p className="settings-hint" id="retention-hint">{t('settings.retention.hint')}</p>
            {saved !== null && (
                <>
                    <div className="setting-row chat-retention-row">
                        <label htmlFor="retention-enabled">
                            <input
                                id="retention-enabled"
                                type="checkbox"
                                checked={enabled}
                                aria-describedby="retention-hint"
                                onChange={(e) => { setEnabled(e.target.checked); setRejected(false); setResult(null); }}
                            />
                            {t('settings.retention.enable')}
                        </label>
                        <span className="chat-retention-days">
                            <input
                                id="retention-days"
                                type="number"
                                className="model-input undo-history-input"
                                min={MIN_DAYS}
                                max={MAX_DAYS}
                                value={days}
                                disabled={!enabled}
                                aria-label={t('settings.retention.days')}
                                aria-invalid={daysInvalid}
                                aria-describedby={daysInvalid ? 'retention-days-error' : undefined}
                                onChange={(e) => { setDays(e.target.value); setRejected(false); }}
                            />
                            {t('settings.retention.daysUnit')}
                        </span>
                    </div>
                    {daysInvalid && <p id="retention-days-error" className="settings-error">{t('settings.retention.daysError')}</p>}
                    <button type="button" className="btn-primary" onClick={submit} disabled={!dirty || saving}>
                        {saving ? t('settings.models.applying') : t('settings.advanced.save')}
                    </button>
                </>
            )}
            {asking && (
                <ConfirmSheet
                    title={t('settings.retention.confirmTitle', { days: isolate(String(wanted), 'ltr') })}
                    confirmLabel={t('settings.retention.confirmYes')}
                    cancelLabel={t('settings.privacy.deleteCancel')}
                    onConfirm={() => void save()}
                    onCancel={() => setAsking(false)}
                    danger
                >
                    <p>{t('settings.retention.confirmBody', { days: isolate(String(wanted), 'ltr') })}</p>
                </ConfirmSheet>
            )}
            {result && <p className={result.ok ? 'settings-ok' : 'settings-error'} role={result.ok ? 'status' : 'alert'}>{result.text}</p>}
        </div>
    );
}
