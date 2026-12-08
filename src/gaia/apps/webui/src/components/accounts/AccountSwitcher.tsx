// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The account switcher at the top of the sidebar (#10108): the open account's
 * avatar and name; its menu lists every account with what needs it, and
 * "Add account" / "Manage accounts". Ctrl/Cmd+Shift+A opens it; 1–9 pick.
 */

import { useEffect, useRef, type KeyboardEvent } from 'react';
import { Check, Loader2, Lock, Plus, Settings2 } from 'lucide-react';
import { useAccountStore } from '../../stores/accountStore';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { formatShortcut } from '../../utils/platform';
import { Popover } from '../Popover';
import { AccountAvatar } from './AccountAvatar';
import type { AccountSummary } from '../../types/accounts';

function StatusLine({ account }: { account: AccountSummary }) {
    const t = useT();
    const s = account.status;
    if (!s) return null;
    const parts: string[] = [];
    if (s.busy) parts.push(t('accounts.switcher.busy'));
    if (s.needs_approval > 0) parts.push(t('accounts.switcher.approval'));
    if (s.reminders > 0) parts.push(t.plural('accounts.switcher.reminders', s.reminders));
    if (!parts.length) return null;
    return <span className="acct-menu-status">{parts.join(' · ')}</span>;
}

function badgeOf(account: AccountSummary): number {
    const s = account.status;
    return s ? s.needs_approval + s.reminders : 0;
}

export function AccountSwitcher({ collapsed }: { collapsed: boolean }) {
    const t = useT();
    const enabled = useAccountStore((s) => s.enabled);
    const me = useAccountStore((s) => s.me);
    const accounts = useAccountStore((s) => s.accounts);
    const isAdmin = useAccountStore((s) => s.isAdmin);
    const open = useAccountStore((s) => s.switcherOpen);
    const setOpen = useAccountStore((s) => s.setSwitcherOpen);
    const switchTo = useAccountStore((s) => s.switchTo);
    const switchingTo = useAccountStore((s) => s.switchingTo);
    const switchError = useAccountStore((s) => s.switchError);
    const openSettings = useChatStore((s) => s.openSettings);
    const anchor = useRef<HTMLButtonElement>(null);
    const list = useRef<HTMLUListElement>(null);

    // Focus lands on the open account's row, so arrows and 1–9 work at once.
    useEffect(() => {
        if (!open) return;
        const id = requestAnimationFrame(() => list.current?.querySelector<HTMLElement>('[aria-current="true"]')?.focus());
        return () => cancelAnimationFrame(id);
    }, [open]);

    // One account means no switcher: nothing changes for someone who never adds a second.
    if (!enabled || !me || accounts.length < 2) return null;

    const others = accounts.filter((a) => a.id !== me.id);
    const totalBadge = others.reduce((n, a) => n + badgeOf(a), 0);
    const anyBusy = others.some((a) => a.status?.busy);
    const label = t('accounts.switcher.button', { name: me.name });

    const onListKey = (e: KeyboardEvent<HTMLUListElement>) => {
        const items = Array.from(list.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
        const at = items.indexOf(document.activeElement as HTMLElement);
        if (/^[1-9]$/.test(e.key)) {
            const target = accounts[Number(e.key) - 1];
            if (target) { e.preventDefault(); void switchTo(target.id); }
            return;
        }
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            const step = e.key === 'ArrowDown' ? 1 : -1;
            items[(at + step + items.length) % items.length]?.focus();
        } else if (e.key === 'Home') { e.preventDefault(); items[0]?.focus(); }
        else if (e.key === 'End') { e.preventDefault(); items[items.length - 1]?.focus(); }
    };

    return (
        <div className={`acct-switcher${collapsed ? ' is-collapsed' : ''}`}>
            <button
                ref={anchor}
                type="button"
                className="acct-switcher-btn"
                onClick={() => setOpen(!open)}
                aria-haspopup="menu"
                aria-expanded={open}
                aria-label={label}
                title={t.hint(collapsed ? me.name : t('shortcuts.accounts'), formatShortcut('Mod+Shift+A'))}
            >
                <AccountAvatar name={me.name} color={me.color} size={collapsed ? 26 : 24} />
                {!collapsed && <span className="acct-switcher-name" dir="auto">{me.name}</span>}
                {(totalBadge > 0 || anyBusy) && (
                    <span className={`acct-switcher-badge${anyBusy && !totalBadge ? ' is-busy' : ''}`} aria-hidden="true">
                        {totalBadge > 0 ? <bdi dir="ltr">{totalBadge > 9 ? '9+' : totalBadge}</bdi> : ''}
                    </span>
                )}
            </button>
            <Popover open={open} onClose={() => setOpen(false)} anchor={anchor} label={t('accounts.switcher.menu')} placement="below" className="acct-menu">
                <ul ref={list} role="menu" aria-label={t('accounts.switcher.menu')} onKeyDown={onListKey}>
                    {accounts.map((a, i) => {
                        const current = a.id === me.id;
                        const opening = switchingTo === a.id;
                        return (
                            <li key={a.id} role="none">
                                <button
                                    type="button"
                                    role="menuitem"
                                    className={`acct-menu-item${current ? ' is-current' : ''}`}
                                    aria-current={current ? 'true' : undefined}
                                    aria-busy={opening || undefined}
                                    disabled={!!switchingTo && !opening}
                                    onClick={() => void switchTo(a.id)}
                                >
                                    <AccountAvatar name={a.name} color={a.color} size={28} />
                                    <span className="acct-menu-text">
                                        <span className="acct-menu-name" dir="auto">{a.name}</span>
                                        <span className="acct-menu-role">
                                            {current ? t('accounts.switcher.current') : t(a.role === 'admin' ? 'accounts.role.admin' : 'accounts.role.guest')}
                                        </span>
                                        <StatusLine account={a} />
                                    </span>
                                    {a.has_lock && !current && <Lock size={13} aria-label={t('accounts.switcher.locked')} />}
                                    {opening && <Loader2 size={14} className="spin" aria-hidden="true" />}
                                    {current && <Check size={14} aria-hidden="true" />}
                                    {i < 9 && <kbd className="acct-menu-key" dir="ltr" aria-hidden="true">{i + 1}</kbd>}
                                </button>
                            </li>
                        );
                    })}
                    <li role="separator" className="acct-menu-sep" />
                    {isAdmin && (
                        <li role="none">
                            <button type="button" role="menuitem" className="acct-menu-item is-action" onClick={() => { setOpen(false); openSettings('accounts'); window.dispatchEvent(new CustomEvent('gaia:add-account')); }}>
                                <Plus size={15} aria-hidden="true" /> <span>{t('accounts.switcher.add')}</span>
                            </button>
                        </li>
                    )}
                    <li role="none">
                        <button type="button" role="menuitem" className="acct-menu-item is-action" onClick={() => { setOpen(false); openSettings(isAdmin ? 'accounts' : 'myAccount'); }}>
                            <Settings2 size={15} aria-hidden="true" /> <span>{t(isAdmin ? 'accounts.switcher.manage' : 'accounts.switcher.myAccount')}</span>
                        </button>
                    </li>
                </ul>
                {switchingTo && <p className="acct-menu-note" role="status">{t('accounts.switcher.switching', { name: accounts.find((a) => a.id === switchingTo)?.name ?? '' })}</p>}
                {switchError && <p className="acct-menu-note is-error" role="alert">{t('accounts.switcher.failed', { name: accounts.find((a) => a.id === switchError.id)?.name ?? '', error: switchError.message })}</p>}
            </Popover>
        </div>
    );
}
