// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Settings → Accounts (administrator) and Settings → My account (guests).
 *
 * The administrator sees each guest's name, avatar, last use and size on disk,
 * never its chats, memory, documents or sign-ins.
 */

import { useCallback, useEffect, useState } from 'react';
import { ArrowDown, ArrowUp, Loader2, Plus } from 'lucide-react';
import * as accountsApi from '../../services/accountsApi';
import { useAccountStore } from '../../stores/accountStore';
import { dateLocale, useT } from '../../i18n/useT';
import { formatSize } from '../../utils/format';
import { log } from '../../utils/logger';
import type { AccountRestrictions, AccountSummary } from '../../types/accounts';
import { AccountAvatar } from './AccountAvatar';
import { AddAccountDialog, RestrictionToggles } from './AddAccountDialog';
import { ColorPicker } from './ColorPicker';
import { MyAccountPanel } from './MyAccountPanel';
import { RemoveAccountDialog } from './RemoveAccountDialog';
import './Accounts.css';

function GuestCard({ account, first, last, onChanged, onMove, onRemove }: {
    account: AccountSummary;
    first: boolean;
    last: boolean;
    onChanged: () => void;
    onMove: (step: -1 | 1) => void;
    onRemove: () => void;
}) {
    const t = useT();
    const colors = useAccountStore((s) => s.colors);
    const [name, setName] = useState(account.name);
    const [error, setError] = useState<string | null>(null);
    const [note, setNote] = useState<string | null>(null);
    const save = async (body: Parameters<typeof accountsApi.updateAccount>[1]) => {
        setError(null);
        try {
            await accountsApi.updateAccount(account.id, body);
            onChanged();
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        }
    };
    const resetPin = async () => {
        setError(null);
        try {
            await accountsApi.resetAccountLock(account.id);
            setNote(t('accounts.settings.pinReset', { name: account.name }));
            onChanged();
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        }
    };
    const when = account.last_used_at
        ? new Date(account.last_used_at * 1000).toLocaleString(dateLocale(t), { dateStyle: 'medium', timeStyle: 'short' })
        : null;
    return (
        <li className="settings-card acct-card">
            <div className="acct-card-head">
                <AccountAvatar name={account.name} color={account.color} size={36} />
                <div className="acct-card-text">
                    <strong><bdi>{account.name}</bdi></strong>
                    <span className="settings-hint">
                        {t(account.role === 'admin' ? 'accounts.role.admin' : 'accounts.role.guest')}
                        {' · '}
                        {when ? t('accounts.settings.lastUsed', { when }) : t('accounts.settings.neverUsed')}
                        {account.storage_bytes !== undefined && <> · {t('accounts.settings.storage', { size: formatSize(account.storage_bytes) })}</>}
                    </span>
                </div>
                <div className="acct-card-order">
                    <button type="button" className="btn-icon" disabled={first} aria-label={t('accounts.settings.moveUp', { name: account.name })} onClick={() => onMove(-1)}><ArrowUp size={14} /></button>
                    <button type="button" className="btn-icon" disabled={last} aria-label={t('accounts.settings.moveDown', { name: account.name })} onClick={() => onMove(1)}><ArrowDown size={14} /></button>
                </div>
            </div>
            {account.role === 'guest' && (
                <>
                    <div className="acct-me-row">
                        <label className="acct-field acct-grow">
                            <span>{t('accounts.settings.rename')}</span>
                            <input value={name} maxLength={40} onChange={(e) => setName(e.target.value)} />
                        </label>
                        <button type="button" className="btn-secondary" disabled={!name.trim() || name.trim() === account.name} onClick={() => void save({ name })}>{t('accounts.settings.save')}</button>
                    </div>
                    <ColorPicker colors={colors} value={account.color} onChange={(color) => void save({ color })} />
                    {account.restrictions && (
                        <fieldset className="acct-fieldset">
                            <legend>{t('accounts.settings.restrictions', { name: account.name })}</legend>
                            <RestrictionToggles
                                value={account.restrictions}
                                onChange={(next: AccountRestrictions) => void save({ restrictions: next })}
                                idPrefix={`acct-${account.id}`}
                            />
                        </fieldset>
                    )}
                    <div className="acct-actions is-start">
                        {account.has_lock && <button type="button" className="btn-secondary" onClick={() => void resetPin()}>{t('accounts.settings.resetPin')}</button>}
                        <button type="button" className="btn-danger" onClick={onRemove}>{t('accounts.settings.remove')}</button>
                    </div>
                </>
            )}
            {note && <p className="settings-hint" role="status">{note}</p>}
            {error && <p className="acct-error" role="alert">{error}</p>}
        </li>
    );
}

export function AccountsSettings() {
    const t = useT();
    const me = useAccountStore((s) => s.me);
    const [rows, setRows] = useState<AccountSummary[] | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [adding, setAdding] = useState(false);
    const [removing, setRemoving] = useState<AccountSummary | null>(null);

    const reload = useCallback(() => {
        accountsApi.listAccounts(true)
            .then((list) => { setRows(list.accounts); setError(null); })
            .catch((err) => { log.system.error('Could not list the accounts', err); setError(err instanceof Error ? err.message : String(err)); });
        void useAccountStore.getState().refreshList();
    }, []);
    useEffect(reload, [reload]);
    // The switcher's "Add account" opens this pane with the form.
    useEffect(() => {
        const open = () => setAdding(true);
        window.addEventListener('gaia:add-account', open);
        return () => window.removeEventListener('gaia:add-account', open);
    }, []);

    const move = async (index: number, step: -1 | 1) => {
        if (!rows) return;
        const ids = rows.map((r) => r.id);
        const [moved] = ids.splice(index, 1);
        ids.splice(index + step, 0, moved);
        try {
            await accountsApi.reorderAccounts(ids);
            reload();
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        }
    };

    if (!me) return null;
    const anyUnlocked = (rows ?? []).some((r) => !r.has_lock);
    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.accounts')}</h2>
            <p className="settings-note">{t('accounts.settings.intro')}</p>
            {anyUnlocked && <p className="settings-hint">{t('accounts.settings.noLock')}</p>}
            <div className="acct-actions is-start">
                <button type="button" className="btn-primary" onClick={() => setAdding(true)}>
                    <Plus size={14} aria-hidden="true" /> {t('accounts.switcher.add')}
                </button>
            </div>
            {rows === null && !error && <p className="settings-hint"><Loader2 size={13} className="spin" /> {t('settings.loading')}</p>}
            {rows && (
                <ul className="acct-list">
                    {rows.map((row, i) => (
                        <GuestCard
                            key={`${row.id}:${row.name}`}
                            account={row}
                            first={i === 0}
                            last={i === rows.length - 1}
                            onChanged={reload}
                            onMove={(step) => void move(i, step)}
                            onRemove={() => setRemoving(row)}
                        />
                    ))}
                </ul>
            )}
            {error && <p className="acct-error" role="alert">{error}</p>}
            <MyAccountPanel />
            {adding && <AddAccountDialog onClose={() => { setAdding(false); reload(); }} />}
            {removing && (
                <RemoveAccountDialog
                    account={removing}
                    onClose={() => setRemoving(null)}
                    onRemoved={() => { setRemoving(null); reload(); }}
                />
            )}
        </div>
    );
}

export function MyAccountSettings() {
    const t = useT();
    const me = useAccountStore((s) => s.me);
    if (!me) return null;
    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.myAccount')}</h2>
            <p className="settings-note">{t('accounts.settings.intro')}</p>
            {me.pin_reset_notice && <p className="settings-hint" role="status">{t('accounts.settings.pinResetNotice')}</p>}
            <MyAccountPanel />
        </div>
    );
}
