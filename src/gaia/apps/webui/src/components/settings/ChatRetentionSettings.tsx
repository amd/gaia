// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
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
        const { sessions, partial } = await api.listSessions();
        if (partial) return; // Leave reconciliation to the next complete poll.
        const kept = new Set(sessions.map((s) => s.id));
        const { sessions: shown, removeSession } = useChatStore.getState();
        for (const s of shown) if (!kept.has(s.id)) removeSession(s.id);
    };

    const save = async () => {
        if (daysInvalid) return;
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
                    <p className="settings-hint">{t('settings.retention.saveHint')}</p>
                    <button type="button" className="btn-primary" onClick={() => void save()} disabled={!dirty || saving}>
                        {saving ? t('settings.models.applying') : t('settings.advanced.save')}
                    </button>
                </>
            )}
            {result && <p className={result.ok ? 'settings-ok' : 'settings-error'} role={result.ok ? 'status' : 'alert'}>{result.text}</p>}
        </div>
    );
}
