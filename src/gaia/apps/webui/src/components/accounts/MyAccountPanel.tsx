// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The open account's own settings: name, avatar, lock, idle lock, export and delete. */

import { useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as accountsApi from '../../services/accountsApi';
import { useAccountStore } from '../../stores/accountStore';
import { useT } from '../../i18n/useT';
import { log } from '../../utils/logger';
import type { LockKind } from '../../types/accounts';
import { AccountAvatar } from './AccountAvatar';
import { ColorPicker } from './ColorPicker';
import { RemoveAccountDialog } from './RemoveAccountDialog';

const IDLE_CHOICES = [0, 5, 15, 30, 60];

/** A PIN when it is all digits, else a passphrase. */
export function kindOf(secret: string): LockKind {
    return /^\d+$/.test(secret) ? 'pin' : 'passphrase';
}

export function NewSecretFields({ value, onChange, idPrefix }: {
    value: { secret: string; again: string };
    onChange: (v: { secret: string; again: string }) => void;
    idPrefix: string;
}) {
    const t = useT();
    const mismatch = value.again.length > 0 && value.again !== value.secret;
    return (
        <>
            <label className="acct-field">
                <span>{t('accounts.settings.newSecret')}</span>
                <input type="password" dir="ltr" autoComplete="new-password" value={value.secret}
                    aria-describedby={`${idPrefix}-hint`}
                    onChange={(e) => onChange({ ...value, secret: e.target.value })} />
                <span id={`${idPrefix}-hint`} className="settings-hint">{t('accounts.settings.secretHint')}</span>
            </label>
            <label className="acct-field">
                <span>{t('accounts.settings.repeatSecret')}</span>
                <input type="password" dir="ltr" autoComplete="new-password" value={value.again}
                    aria-invalid={mismatch}
                    onChange={(e) => onChange({ ...value, again: e.target.value })} />
                {mismatch && <span className="acct-error" role="alert">{t('accounts.settings.mismatch')}</span>}
            </label>
        </>
    );
}

export function MyAccountPanel() {
    const t = useT();
    const me = useAccountStore((s) => s.me)!;
    const colors = useAccountStore((s) => s.colors);
    const [name, setName] = useState(me.name);
    const [saved, setSaved] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [lockForm, setLockForm] = useState<null | 'set' | 'remove'>(null);
    const [current, setCurrent] = useState('');
    const [next, setNext] = useState({ secret: '', again: '' });
    const [busy, setBusy] = useState(false);
    const [exporting, setExporting] = useState(false);
    const [deleting, setDeleting] = useState(false);

    const run = async (action: () => Promise<void>) => {
        setBusy(true);
        setError(null);
        setSaved(false);
        try {
            await action();
            setSaved(true);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    };

    const update = (body: Parameters<typeof accountsApi.updateAccount>[1]) => run(async () => {
        const row = await accountsApi.updateAccount(me.id, body);
        useAccountStore.setState({ me: { ...me, ...row, idle_lock_minutes: body.idle_lock_minutes ?? me.idle_lock_minutes } });
        await useAccountStore.getState().refreshList();
    });

    const saveLock = () => run(async () => {
        const opened = lockForm === 'remove'
            ? await accountsApi.removeMyLock(current)
            : await accountsApi.setMyLock(kindOf(next.secret), next.secret, me.has_lock ? current : undefined);
        useAccountStore.setState({ me: opened });
        setLockForm(null);
        setCurrent('');
        setNext({ secret: '', again: '' });
        await useAccountStore.getState().refreshList();
    });

    const exportData = async () => {
        setExporting(true);
        setError(null);
        try {
            const blob = await accountsApi.exportMyAccount();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `GAIA ${me.name}.zip`;
            a.click();
            setTimeout(() => URL.revokeObjectURL(url), 10_000);
        } catch (err) {
            log.system.error('Export failed', err);
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setExporting(false);
        }
    };

    const keepsLock = me.role === 'admin' && me.has_guests;
    const lockReady = lockForm === 'remove'
        ? current.length > 0
        : next.secret.length > 0 && next.secret === next.again && (!me.has_lock || current.length > 0);

    return (
        <>
            <section className="settings-card" aria-labelledby="acct-me-title">
                <h3 className="settings-label" id="acct-me-title">{t('accounts.settings.yourAccount')}</h3>
                <div className="acct-me-row">
                    <AccountAvatar name={name || me.name} color={me.color} size={40} />
                    <label className="acct-field acct-grow">
                        <span>{t('accounts.settings.rename')}</span>
                        <input value={name} maxLength={40} onChange={(e) => setName(e.target.value)} />
                    </label>
                    <button type="button" className="btn-secondary" disabled={busy || !name.trim() || name.trim() === me.name} onClick={() => void update({ name })}>
                        {t('accounts.settings.save')}
                    </button>
                </div>
                <ColorPicker colors={colors} value={me.color} onChange={(color) => void update({ color })} />
                {saved && <p className="settings-hint" role="status">{t('accounts.settings.saved')}</p>}
            </section>

            <section className="settings-card" aria-labelledby="acct-lock-title">
                <h3 className="settings-label" id="acct-lock-title">{t('accounts.settings.lockTitle')}</h3>
                <p className="settings-note">
                    {me.has_lock
                        ? t('accounts.settings.lockOn', { kind: t(me.lock_kind === 'pin' ? 'accounts.lock.pin' : 'accounts.lock.passphrase') })
                        : t('accounts.settings.lockOff')}
                </p>
                <p className="settings-hint">{t('accounts.settings.limit')}</p>
                {lockForm === null && (
                    <div className="acct-actions is-start">
                        <button type="button" className="btn-secondary" onClick={() => setLockForm('set')}>
                            {t(me.has_lock ? 'accounts.settings.changeLock' : 'accounts.settings.setLock')}
                        </button>
                        {me.has_lock && (
                            <button type="button" className="btn-secondary" disabled={keepsLock} aria-describedby={keepsLock ? 'acct-keeps-lock' : undefined} onClick={() => setLockForm('remove')}>
                                {t('accounts.settings.removeLock')}
                            </button>
                        )}
                    </div>
                )}
                {keepsLock && <p id="acct-keeps-lock" className="settings-hint">{t('accounts.settings.adminKeepsLock')}</p>}
                {lockForm !== null && (
                    <form className="acct-form" onSubmit={(e) => { e.preventDefault(); if (lockReady) void saveLock(); }}>
                        {me.has_lock && (
                            <label className="acct-field">
                                <span>{t('accounts.settings.currentSecret')}</span>
                                <input type="password" dir="ltr" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
                            </label>
                        )}
                        {lockForm === 'set' && <NewSecretFields value={next} onChange={setNext} idPrefix="acct-me-secret" />}
                        <div className="acct-actions is-start">
                            <button type="submit" className="btn-primary" disabled={!lockReady || busy}>
                                {busy && <Loader2 size={14} className="spin" aria-hidden="true" />} {t('accounts.settings.save')}
                            </button>
                            <button type="button" className="btn-secondary" onClick={() => { setLockForm(null); setError(null); }}>{t('accounts.add.cancel')}</button>
                        </div>
                    </form>
                )}
                <label className="acct-field acct-inline">
                    <span>{t('accounts.settings.idle')}</span>
                    <select value={me.idle_lock_minutes} disabled={!me.has_lock} onChange={(e) => void update({ idle_lock_minutes: Number(e.target.value) })}>
                        {IDLE_CHOICES.map((m) => (
                            <option key={m} value={m}>{m === 0 ? t.bare('accounts.settings.idleNever') : t.bare('accounts.settings.idleMinutes', { n: m })}</option>
                        ))}
                    </select>
                </label>
            </section>

            <section className="settings-card" aria-label={t('accounts.settings.export')}>
                <div className="acct-actions is-start">
                    <button type="button" className="btn-secondary" disabled={exporting} onClick={() => void exportData()}>
                        {exporting ? <><Loader2 size={14} className="spin" aria-hidden="true" /> {t('accounts.settings.exporting')}</> : t('accounts.settings.export')}
                    </button>
                    {me.role !== 'admin' && (
                        <button type="button" className="btn-danger" onClick={() => setDeleting(true)}>{t('accounts.settings.deleteMine')}</button>
                    )}
                </div>
            </section>
            {error && <p className="acct-error" role="alert">{error}</p>}
            {deleting && (
                <RemoveAccountDialog
                    account={me}
                    self
                    onClose={() => setDeleting(false)}
                    onRemoved={() => setDeleting(false)}
                />
            )}
        </>
    );
}
