// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from 'react';
import { ChevronRight, Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import { lemonadeKeyRejected } from '../../utils/lemonade';
import { useT } from '../../i18n/useT';

/** A failure only the backend's words name: a plain sentence, those words behind Details. */
export function SetupAlert({ text }: { text: string }) {
    const t = useT();
    return (
        <div className="setup-error" role="alert">
            <p>{t('setup.failedLead')}</p>
            <details className="dl-details">
                <summary>{t('setup.progress.details')}</summary>
                <pre dir="ltr">{text}</pre>
            </details>
        </div>
    );
}

/** A Lemonade on another PC, or on a port setup doesn't look at: its address and key, typed in. */
export function OtherServerForm({ onChosen }: { onChosen: () => void }) {
    const t = useT();
    const [open, setOpen] = useState(false);
    const [url, setUrl] = useState('');
    const [key, setKey] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [keyAsked, setKeyAsked] = useState(false);
    const connect = async () => {
        setBusy(true);
        setError(null);
        try {
            await api.setLemonadeTarget({ mode: 'external', base_url: url.trim(), api_key: key.trim() || undefined });
            onChosen();
        } catch (err) {
            setKeyAsked(lemonadeKeyRejected(err));
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    };
    return (
        <div className="setup-other-server">
            <button type="button" className="setup-log-toggle" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-controls="setup-other-server">
                <ChevronRight size={13} className={open ? 'is-open' : ''} aria-hidden="true" /> {t('setup.offer.otherServer')}
            </button>
            {open && (
                <form id="setup-other-server" className="setup-lemonade" aria-label={t.bare('setup.offer.otherServer')} onSubmit={(e) => { e.preventDefault(); if (url.trim()) void connect(); }}>
                    <p className="setup-choice-note">{t('setup.offer.otherServerNote')}</p>
                    <div className="model-input-row">
                        <input
                            type="text"
                            className="model-input"
                            dir="ltr"
                            placeholder={t.bare('setup.offer.addressExample')}
                            value={url}
                            onChange={(e) => { setUrl(e.target.value); setError(null); }}
                            disabled={busy}
                            spellCheck={false}
                            autoCapitalize="off"
                            autoCorrect="off"
                            aria-label={t.bare('settings.server.address')}
                        />
                        <input
                            type="password"
                            className="model-input"
                            dir="ltr"
                            autoComplete="off"
                            placeholder={t.bare('settings.server.keyOptional')}
                            value={key}
                            onChange={(e) => { setKey(e.target.value); setError(null); }}
                            disabled={busy}
                            aria-label={t.bare('settings.server.key')}
                        />
                        <button type="submit" className="btn-primary" disabled={busy || !url.trim()}>
                            {busy && <Loader2 size={13} className="spin" />} {t('setup.offer.connect')}
                        </button>
                    </div>
                    {error && (keyAsked
                        ? <p className="setup-error" role="alert">{t('setup.offer.keyRejected')}</p>
                        : <SetupAlert text={error} />)}
                </form>
            )}
        </div>
    );
}
