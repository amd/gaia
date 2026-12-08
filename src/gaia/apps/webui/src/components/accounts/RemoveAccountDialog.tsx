// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Remove an account: names what goes, offers Export first, and asks for the name typed back. */

import { useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import * as accountsApi from '../../services/accountsApi';
import { useAccountStore } from '../../stores/accountStore';
import { useT } from '../../i18n/useT';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useEscapeToClose } from '../../hooks/useEscapeToClose';
import { useFocusTrap } from '../../hooks/useFocusTrap';
import type { AccountSummary } from '../../types/accounts';

export function RemoveAccountDialog({ account, self = false, onClose, onRemoved }: {
    account: AccountSummary;
    /** The open account deleting itself: the window moves to the administrator. */
    self?: boolean;
    onClose: () => void;
    onRemoved: () => void;
}) {
    const t = useT();
    const panel = useRef<HTMLDivElement>(null);
    const [typed, setTyped] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    useEscapeToClose(!busy, onClose);
    useFocusTrap(panel, true);
    useDialogFocus(panel, true);

    const exportFirst = async () => {
        try {
            const blob = await accountsApi.exportMyAccount();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `GAIA ${account.name}.zip`;
            a.click();
            setTimeout(() => URL.revokeObjectURL(url), 10_000);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        }
    };

    const remove = async () => {
        setBusy(true);
        setError(null);
        try {
            if (self) {
                await useAccountStore.getState().goTo(await accountsApi.removeMyAccount(typed));
            } else {
                await accountsApi.removeAccount(account.id, typed);
                await useAccountStore.getState().refreshList();
            }
            onRemoved();
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
            setBusy(false);
        }
    };

    return (
        <div className="modal-overlay" onClick={() => { if (!busy) onClose(); }}>
            <div ref={panel} className="modal-panel acct-dialog" role="alertdialog" aria-modal="true" aria-labelledby="acct-remove-title" aria-describedby="acct-remove-body" onClick={(e) => e.stopPropagation()}>
                <h2 id="acct-remove-title">{t('accounts.remove.title', { name: account.name })}</h2>
                <p id="acct-remove-body" className="settings-note">{t('accounts.remove.body', { name: account.name })}</p>
                {self ? (
                    <button type="button" className="btn-secondary" disabled={busy} onClick={() => void exportFirst()}>{t('accounts.remove.export')}</button>
                ) : (
                    <p className="settings-hint">{t('accounts.remove.exportHint')}</p>
                )}
                <form onSubmit={(e) => { e.preventDefault(); if (typed === account.name) void remove(); }}>
                    <label className="acct-field">
                        <span>{t('accounts.remove.typeName', { name: account.name })}</span>
                        <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
                    </label>
                    {error && <p className="acct-error" role="alert">{error}</p>}
                    <div className="acct-actions">
                        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>{t('accounts.add.cancel')}</button>
                        <button type="submit" className="btn-danger" disabled={busy || typed !== account.name}>
                            {busy ? <><Loader2 size={14} className="spin" aria-hidden="true" /> {t('accounts.remove.removing')}</> : t('accounts.remove.confirm')}
                        </button>
                    </div>
                </form>
            </div>
        </div>
    );
}
