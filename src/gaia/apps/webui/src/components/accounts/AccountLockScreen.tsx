// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A locked account's screen: only names and avatars, the lock, and the way to another account. */

import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Loader2, Lock } from 'lucide-react';
import * as accountsApi from '../../services/accountsApi';
import { ApiError } from '../../services/api';
import { useAccountStore } from '../../stores/accountStore';
import { useT } from '../../i18n/useT';
import { AccountAvatar } from './AccountAvatar';

export function AccountLockScreen() {
    const t = useT();
    const me = useAccountStore((s) => s.me);
    const accounts = useAccountStore((s) => s.accounts);
    const switchTo = useAccountStore((s) => s.switchTo);
    const switchingTo = useAccountStore((s) => s.switchingTo);
    const [secret, setSecret] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [showOthers, setShowOthers] = useState(false);
    const input = useRef<HTMLInputElement>(null);

    useEffect(() => { input.current?.focus(); }, []);

    const submit = async (e: FormEvent) => {
        e.preventDefault();
        if (!secret || busy) return;
        setBusy(true);
        setError(null);
        try {
            const opened = await accountsApi.unlockAccount(secret);
            useAccountStore.setState({ me: opened, locked: false });
        } catch (err) {
            setSecret('');
            if (err instanceof ApiError && err.httpStatus === 429) {
                const wait = Number(err.body?.wait_s ?? 30);
                setError(t.plural('accounts.lock.wait', wait));
            } else if (err instanceof ApiError && err.httpStatus === 403) {
                setError(t('accounts.lock.wrong'));
            } else {
                setError(err instanceof Error ? err.message : String(err));
            }
            input.current?.focus();
        } finally {
            setBusy(false);
        }
    };

    if (!me) return null;
    const pin = me.lock_kind === 'pin';
    const others = accounts.filter((a) => a.id !== me.id);
    return (
        <main className="acct-lock" aria-label={t('accounts.lock.screenLabel')}>
            <form className="acct-lock-card" onSubmit={(e) => void submit(e)}>
                <AccountAvatar name={me.name} color={me.color} size={64} />
                <h1 className="acct-lock-title"><Lock size={16} aria-hidden="true" /> {t('accounts.lock.title', { name: me.name })}</h1>
                <label className="acct-lock-field">
                    <span>{t(pin ? 'accounts.lock.pin' : 'accounts.lock.passphrase')}</span>
                    <input
                        ref={input}
                        type="password"
                        inputMode={pin ? 'numeric' : undefined}
                        autoComplete="current-password"
                        dir="ltr"
                        value={secret}
                        onChange={(e) => setSecret(e.target.value)}
                        aria-invalid={!!error}
                        aria-describedby={error ? 'acct-lock-error' : undefined}
                    />
                </label>
                {error && <p id="acct-lock-error" className="acct-lock-error" role="alert">{error}</p>}
                <button type="submit" className="btn-primary" disabled={!secret || busy}>
                    {busy ? <><Loader2 size={14} className="spin" aria-hidden="true" /> {t('accounts.lock.unlocking')}</> : t('accounts.lock.unlock')}
                </button>
                <p className="acct-lock-hint">
                    {me.role === 'admin'
                        ? t('accounts.lock.forgotAdmin', { command: 'gaia account reset-admin' })
                        : t('accounts.lock.forgotGuest')}
                </p>
                {others.length > 0 && (
                    <button type="button" className="link-btn" aria-expanded={showOthers} onClick={() => setShowOthers((v) => !v)}>
                        {t('accounts.lock.switch')}
                    </button>
                )}
                {showOthers && (
                    <ul className="acct-lock-others">
                        {others.map((a) => (
                            <li key={a.id}>
                                <button type="button" className="acct-lock-other" disabled={!!switchingTo} onClick={() => void switchTo(a.id)}>
                                    <AccountAvatar name={a.name} color={a.color} size={28} />
                                    <span><bdi>{a.name}</bdi></span>
                                    {switchingTo === a.id && <Loader2 size={14} className="spin" aria-hidden="true" />}
                                </button>
                            </li>
                        ))}
                    </ul>
                )}
            </form>
        </main>
    );
}
