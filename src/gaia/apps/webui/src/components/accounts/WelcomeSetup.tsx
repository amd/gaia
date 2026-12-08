// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * A new account's short first-open setup: no hardware or model steps (the PC
 * already did those), just "About you", Internet / Local only, and where to
 * connect apps.
 */

import { useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as api from '../../services/api';
import * as accountsApi from '../../services/accountsApi';
import { createKnowledge } from '../../services/memoryApi';
import { useAccountStore } from '../../stores/accountStore';
import { useT } from '../../i18n/useT';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useEscapeLayer } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { AccountAvatar } from './AccountAvatar';

export function WelcomeSetup() {
    const t = useT();
    const me = useAccountStore((s) => s.me)!;
    const panel = useRef<HTMLDivElement>(null);
    const cloudAllowed = me.restrictions.cloud_models;
    const [about, setAbout] = useState('');
    const [localOnly, setLocalOnly] = useState(!cloudAllowed);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    // Over the browser pane like every overlay; it closes with Start, not Escape.
    useEscapeLayer(true);
    useFocusTrap(panel, true);
    useDialogFocus(panel, true);

    const finish = async () => {
        setBusy(true);
        setError(null);
        try {
            if (about.trim()) await createKnowledge({ content: about.trim(), category: 'profile' });
            if (cloudAllowed) await api.updateSettings({ network_policy: localOnly ? 'local_ai_only' : 'cloud_allowed' });
            await accountsApi.finishWelcome();
            useAccountStore.setState({ me: { ...me, welcome_pending: false } });
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="modal-overlay">
            <div ref={panel} className="modal-panel acct-welcome" role="dialog" aria-modal="true" aria-labelledby="acct-welcome-title">
                <div className="acct-welcome-head">
                    <AccountAvatar name={me.name} color={me.color} size={40} />
                    <h2 id="acct-welcome-title">{t('accounts.welcome.title', { name: me.name })}</h2>
                </div>
                <p className="settings-note">{t('accounts.welcome.body')}</p>
                <label className="acct-field">
                    <span>{t('accounts.welcome.aboutYou')}</span>
                    <textarea rows={3} value={about} onChange={(e) => setAbout(e.target.value)} aria-describedby="acct-welcome-about-hint" />
                    <span id="acct-welcome-about-hint" className="settings-hint">{t('accounts.welcome.aboutYouHint')}</span>
                </label>
                <label className={`acct-check${cloudAllowed ? '' : ' is-restricted'}`}>
                    <input type="checkbox" checked={localOnly} disabled={!cloudAllowed} onChange={(e) => setLocalOnly(e.target.checked)} />
                    <span>{t('accounts.welcome.localOnly')}</span>
                </label>
                {!cloudAllowed && <p className="settings-hint">{t('accounts.restricted')}</p>}
                <p className="settings-hint">{t('accounts.welcome.connector')}</p>
                {error && <p className="acct-error" role="alert">{error}</p>}
                <div className="acct-actions">
                    <button type="button" className="btn-primary" disabled={busy} onClick={() => void finish()}>
                        {busy && <Loader2 size={14} className="spin" aria-hidden="true" />} {t('accounts.welcome.start')}
                    </button>
                </div>
            </div>
        </div>
    );
}
