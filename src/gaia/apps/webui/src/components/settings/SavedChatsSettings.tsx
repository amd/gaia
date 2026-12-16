// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import * as api from '../../services/api';
import { useT } from '../../i18n/useT';
import type { SavedChats } from '../../types/privacy';
import '../TurnChanges.css';

const MIN_GB = 1;
const MAX_GB = 1000;

function isWholeInRange(value: string): boolean {
    return /^\d+$/.test(value.trim()) && Number(value) >= MIN_GB && Number(value) <= MAX_GB;
}

function formatSize(bytes: number): string {
    const mb = bytes / 1024 ** 2;
    return mb < 1024 ? `${Math.ceil(mb)} MB` : `${(mb / 1024).toFixed(1)} GB`;
}

/** What local models keep on disk of each chat, so a long one isn't read again. */
export function SavedChatsSettings() {
    const t = useT();
    const [saved, setSaved] = useState<SavedChats | null>(null);
    const [enabled, setEnabled] = useState(true);
    const [gb, setGb] = useState('');
    const [busy, setBusy] = useState(false);
    const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

    const show = (s: SavedChats) => { setSaved(s); setEnabled(s.enabled); setGb(String(s.max_gb)); };
    const reasonOf = (err: unknown) => (err instanceof Error ? err.message : String(err));

    useEffect(() => {
        api.getSavedChats().then(
            show,
            (err: unknown) => setResult({ ok: false, text: t('settings.savedChats.readFailed', { reason: reasonOf(err) }) }),
        );
    }, [t]);

    const invalid = !isWholeInRange(gb);
    const dirty = saved !== null && (enabled !== saved.enabled || gb !== String(saved.max_gb));

    const run = async (work: () => Promise<SavedChats>, done: string) => {
        setBusy(true);
        setResult(null);
        try {
            show(await work());
            setResult({ ok: true, text: done });
        } catch (err) {
            setResult({ ok: false, text: reasonOf(err) });
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="settings-field" aria-label={t('settings.privacy.savedChats')}>
            <p className="settings-hint" id="saved-chats-hint">{t('settings.savedChats.hint')}</p>
            {saved && (
                <>
                    <div className="setting-row chat-retention-row">
                        <label htmlFor="saved-chats-enabled">
                            <input
                                id="saved-chats-enabled"
                                type="checkbox"
                                checked={enabled}
                                aria-describedby="saved-chats-hint"
                                onChange={(e) => { setEnabled(e.target.checked); setResult(null); }}
                            />
                            {t('settings.savedChats.enable')}
                        </label>
                    </div>
                    <div className="setting-row">
                        <label htmlFor="saved-chats-gb">{t('settings.savedChats.limit')}</label>
                        <input
                            id="saved-chats-gb"
                            type="number"
                            className="model-input undo-history-input"
                            min={MIN_GB}
                            max={MAX_GB}
                            value={gb}
                            aria-invalid={invalid}
                            aria-describedby={invalid ? 'saved-chats-gb-error' : undefined}
                            onChange={(e) => { setGb(e.target.value); setResult(null); }}
                        />
                    </div>
                    {invalid && <p id="saved-chats-gb-error" className="settings-error">{t('settings.savedChats.limitError')}</p>}
                    <div className="setting-row">
                        <span>{t('settings.savedChats.inUse')}</span>
                        <span className="chat-retention-days">
                            <span>{t.plural('settings.savedChats.used', saved.chats, { size: formatSize(saved.bytes) })}</span>
                            <button
                                type="button"
                                className="link-btn"
                                disabled={busy || saved.chats === 0}
                                onClick={() => void run(api.clearSavedChats, t('settings.savedChats.cleared'))}
                            >
                                {t('settings.savedChats.clear')}
                            </button>
                        </span>
                    </div>
                    <button
                        type="button"
                        className="btn-primary"
                        disabled={!dirty || busy || invalid}
                        onClick={() => void run(() => api.updateSavedChats(enabled, Number(gb)), t('settings.savedChats.saved'))}
                    >
                        {busy ? t('settings.models.applying') : t('settings.advanced.save')}
                    </button>
                </>
            )}
            {result && <p className={result.ok ? 'settings-ok' : 'settings-error'} role={result.ok ? 'status' : 'alert'}>{result.text}</p>}
        </div>
    );
}
