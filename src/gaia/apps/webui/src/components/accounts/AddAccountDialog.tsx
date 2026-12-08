// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Add a guest account (administrator only): name, avatar colour, what it may
 * do, an optional lock and "Copy preferences from". Adding the first guest asks
 * the administrator to lock their own account first.
 */

import { useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as accountsApi from '../../services/accountsApi';
import { useAccountStore } from '../../stores/accountStore';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import { RESTRICTION_KEYS, type AccountRestrictions } from '../../types/accounts';
import { ColorPicker } from './ColorPicker';
import { kindOf, NewSecretFields } from './MyAccountPanel';

const DEFAULT_RESTRICTIONS: AccountRestrictions = {
    full_access: false, internet: true, cloud_models: true, connectors: true, skill_installs: true,
};

export function RestrictionToggles({ value, onChange, idPrefix }: {
    value: AccountRestrictions;
    onChange: (next: AccountRestrictions) => void;
    idPrefix: string;
}) {
    const t = useT();
    return (
        <ul className="acct-restrictions">
            {RESTRICTION_KEYS.map((key) => (
                <li key={key}>
                    <label className="acct-check" htmlFor={`${idPrefix}-${key}`}>
                        <input id={`${idPrefix}-${key}`} type="checkbox" checked={value[key]} onChange={(e) => onChange({ ...value, [key]: e.target.checked })} />
                        <span>{t(`accounts.restriction.${key}`)}</span>
                    </label>
                </li>
            ))}
        </ul>
    );
}

export function AddAccountDialog({ onClose }: { onClose: () => void }) {
    const t = useT();
    const me = useAccountStore((s) => s.me)!;
    const accounts = useAccountStore((s) => s.accounts);
    const colors = useAccountStore((s) => s.colors);
    const panel = useRef<HTMLDivElement>(null);
    const [name, setName] = useState('');
    const [color, setColor] = useState(colors.length ? colors[accounts.length % colors.length] : me.color);
    const [restrictions, setRestrictions] = useState<AccountRestrictions>(DEFAULT_RESTRICTIONS);
    const [withLock, setWithLock] = useState(false);
    const [guestLock, setGuestLock] = useState({ secret: '', again: '' });
    const [adminLock, setAdminLock] = useState({ secret: '', again: '' });
    const [copyFrom, setCopyFrom] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [done, setDone] = useState<{ name: string; fallbacks: string[] } | null>(null);
    useEscapeToClose(!busy, onClose);
    useFocusTrap(panel, true);
    useDialogFocus(panel, true);

    const needsAdminLock = !me.has_lock;
    const ready = name.trim().length > 0
        && (!needsAdminLock || (adminLock.secret.length > 0 && adminLock.secret === adminLock.again))
        && (!withLock || (guestLock.secret.length > 0 && guestLock.secret === guestLock.again));

    const add = async () => {
        setBusy(true);
        setError(null);
        try {
            const { locale, themePreference } = useChatStore.getState();
            const copyingMe = copyFrom === me.id;
            const result = await accountsApi.addAccount({
                name: name.trim(),
                color,
                restrictions,
                lock: withLock ? { kind: kindOf(guestLock.secret), secret: guestLock.secret } : undefined,
                admin_lock: needsAdminLock ? { kind: kindOf(adminLock.secret), secret: adminLock.secret } : undefined,
                copy_preferences_from: copyFrom || undefined,
                // This window's language and theme are the administrator's current ones.
                ui_preferences: copyingMe ? { locale, theme: themePreference } : undefined,
            });
            await useAccountStore.getState().load();
            setDone({ name: result.account.name, fallbacks: result.fallbacks });
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="modal-overlay" onClick={() => { if (!busy) onClose(); }}>
            <div ref={panel} className="modal-panel acct-dialog" role="dialog" aria-modal="true" aria-labelledby="acct-add-title" onClick={(e) => e.stopPropagation()}>
                <h2 id="acct-add-title">{t('accounts.add.title')}</h2>
                {done ? (
                    <>
                        <p className="settings-note" role="status">{t('accounts.add.done', { name: done.name })}</p>
                        {done.fallbacks.length > 0 && (
                            <p className="settings-hint">
                                {t.compose((say) => say('accounts.add.fallback', {
                                    list: done.fallbacks.map((f) => say(`accounts.add.fallback.${f}` as 'accounts.add.fallback.model')).join(', '),
                                }))}
                            </p>
                        )}
                        <div className="acct-actions">
                            <button type="button" className="btn-primary" onClick={onClose}>{t('accounts.settings.saved')}</button>
                        </div>
                    </>
                ) : (
                    <form className="acct-form" onSubmit={(e) => { e.preventDefault(); if (ready) void add(); }}>
                        {needsAdminLock && (
                            <fieldset className="acct-fieldset is-notice">
                                <legend>{t('accounts.settings.setLock')}</legend>
                                <p className="settings-note">{t('accounts.add.adminLock')}</p>
                                <NewSecretFields value={adminLock} onChange={setAdminLock} idPrefix="acct-add-admin" />
                            </fieldset>
                        )}
                        <label className="acct-field">
                            <span>{t('accounts.settings.rename')}</span>
                            <input value={name} maxLength={40} onChange={(e) => setName(e.target.value)} autoComplete="off" />
                        </label>
                        <ColorPicker colors={colors} value={color} onChange={setColor} />
                        <fieldset className="acct-fieldset">
                            <legend>{t('accounts.add.restrictions')}</legend>
                            <RestrictionToggles value={restrictions} onChange={setRestrictions} idPrefix="acct-add" />
                        </fieldset>
                        <label className="acct-check">
                            <input type="checkbox" checked={withLock} onChange={(e) => setWithLock(e.target.checked)} />
                            <span>{t('accounts.add.lock')}</span>
                        </label>
                        {withLock && <NewSecretFields value={guestLock} onChange={setGuestLock} idPrefix="acct-add-guest" />}
                        <label className="acct-field">
                            <span>{t('accounts.add.copyFrom')}</span>
                            <select value={copyFrom} onChange={(e) => setCopyFrom(e.target.value)} aria-describedby="acct-add-copy-hint">
                                <option value="">{t.bare('accounts.add.copyNone')}</option>
                                {accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
                            </select>
                            <span id="acct-add-copy-hint" className="settings-hint">{t('accounts.add.copyHint')}</span>
                        </label>
                        <p className="settings-hint">{withLock ? t('accounts.settings.limit') : t('accounts.settings.noLock')}</p>
                        {error && <p className="acct-error" role="alert">{error}</p>}
                        <div className="acct-actions">
                            <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>{t('accounts.add.cancel')}</button>
                            <button type="submit" className="btn-primary" disabled={!ready || busy}>
                                {busy ? <><Loader2 size={14} className="spin" aria-hidden="true" /> {t('accounts.add.creating')}</> : t('accounts.add.create')}
                            </button>
                        </div>
                    </form>
                )}
            </div>
        </div>
    );
}
