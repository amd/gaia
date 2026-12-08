// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Holds the app behind the account's lock and keeps the account's frame in
 * step: the accent colour, the switcher's badges, the desktop app's title and
 * tray menu, the idle lock, and content-free notices from other accounts.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
import { X } from 'lucide-react';
import * as accountsApi from '../../services/accountsApi';
import { useAccountStore } from '../../stores/accountStore';
import { useChatStore } from '../../stores/chatStore';
import { useNotificationStore } from '../../stores/notificationStore';
import { useT, type Translate } from '../../i18n/useT';
import { isModalOpen } from '../../hooks/useEscapeToClose';
import { adoptLegacyState, installedAccount } from '../../utils/accountStorage';
import { log } from '../../utils/logger';
import type { AccountSummary } from '../../types/accounts';
import { AccountLockScreen } from './AccountLockScreen';
import { WelcomeSetup } from './WelcomeSetup';
import './Accounts.css';

const POLL_MS = 15_000;
const ACTIVITY_PING_MS = 60_000;

/** Notices for what changed in the accounts that aren't open: names only. */
export function noticesFor(
    t: Translate, before: AccountSummary[], after: AccountSummary[], meId: string,
): Array<{ text: string; account: AccountSummary }> {
    const prev = new Map(before.map((a) => [a.id, a.status]));
    const out: Array<{ text: string; account: AccountSummary }> = [];
    for (const a of after) {
        const was = prev.get(a.id);
        const now = a.status;
        if (a.id === meId || !was || !now) continue;
        if (was.busy && !now.busy) out.push({ text: t('accounts.notify.finished', { name: a.name }), account: a });
        if (now.needs_approval > was.needs_approval) out.push({ text: t('accounts.notify.approval', { name: a.name }), account: a });
        if (now.reminders > was.reminders) out.push({ text: t('accounts.notify.reminder', { name: a.name }), account: a });
    }
    return out;
}

function notify(t: Translate, text: string, account: AccountSummary): void {
    useNotificationStore.getState().addNotification({
        id: `account-${account?.id ?? ''}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        type: 'info',
        agentId: 'accounts',
        agentName: t('accounts.notify.agentName'),
        title: text,
        message: '',
        timestamp: Date.now(),
        read: false,
        dismissed: false,
        priority: 'medium',
    });
    const shell = window.gaiaAPI;
    if (shell) {
        void shell.notification.show({ title: text, body: '', sessionId: '', account: { id: account.id, name: account.name } })
            .catch((err) => log.system.error('Could not show the account notice', err));
    }
}

function useAccountWatch(t: Translate): void {
    const enabled = useAccountStore((s) => s.enabled);
    const locked = useAccountStore((s) => s.locked);
    const me = useAccountStore((s) => s.me);
    const last = useRef<AccountSummary[]>(useAccountStore.getState().accounts);

    useEffect(() => {
        if (!enabled || locked || !me) return;
        let stop = false;
        const poll = async () => {
            try {
                const list = await accountsApi.listAccounts();
                if (stop) return;
                const before = last.current;
                last.current = list.accounts;
                useAccountStore.setState({ accounts: list.accounts });
                for (const { text, account } of noticesFor(t, before, list.accounts, me.id)) {
                    notify(t, text, account);
                }
            } catch (err) {
                log.system.warn('Could not read the other accounts', err);
            }
        };
        const timer = setInterval(() => void poll(), POLL_MS);
        window.addEventListener('focus', poll);
        return () => { stop = true; clearInterval(timer); window.removeEventListener('focus', poll); };
    }, [enabled, locked, me, t]);
}

/** Lock after the chosen idle time; tell the backend the person is here. */
function useIdleLock(): void {
    const me = useAccountStore((s) => s.me);
    const locked = useAccountStore((s) => s.locked);
    useEffect(() => {
        if (!me || locked || !me.has_lock) return;
        let lastInput = Date.now();
        let lastPing = 0;
        const onInput = () => {
            lastInput = Date.now();
            if (lastInput - lastPing > ACTIVITY_PING_MS) {
                lastPing = lastInput;
                void accountsApi.noteActivity().catch((err) => log.system.warn('Could not note activity', err));
            }
        };
        const events = ['keydown', 'pointerdown', 'wheel', 'touchstart'] as const;
        events.forEach((e) => window.addEventListener(e, onInput, { passive: true }));
        onInput();
        const limit = me.idle_lock_minutes * 60_000;
        const timer = limit > 0 ? setInterval(() => {
            if (Date.now() - lastInput > limit) {
                void accountsApi.lockAccount()
                    .then(() => useAccountStore.setState({ locked: true }))
                    .catch((err) => log.system.error('Could not lock the account', err));
            }
        }, 30_000) : undefined;
        return () => {
            events.forEach((e) => window.removeEventListener(e, onInput));
            if (timer) clearInterval(timer);
        };
    }, [me, locked]);
}

/** The desktop app's title, accent, tray list; the tray's "open account"; the shortcut. */
function useAccountFrame(): void {
    const me = useAccountStore((s) => s.me);
    const accounts = useAccountStore((s) => s.accounts);
    const switchTo = useAccountStore((s) => s.switchTo);
    const many = accounts.length > 1;

    useEffect(() => {
        const shell = window.gaiaAPI?.accounts;
        if (!shell || !me) return;
        void shell.setCurrent({
            current: { id: me.id, name: me.name, color: me.color, isAdmin: me.role === 'admin' },
            accounts: accounts.map((a) => ({
                id: a.id,
                name: a.name,
                color: a.color,
                busy: !!a.status?.busy,
                badge: (a.status?.needs_approval ?? 0) + (a.status?.reminders ?? 0),
            })),
        }).catch((err) => log.system.error('Could not tell the app about the accounts', err));
    }, [me, accounts]);

    // The tray's account list, and banners from other accounts, even on the lock screen.
    useEffect(() => {
        const tray = window.gaiaAPI?.tray;
        if (!tray) return;
        return tray.onCommand((command) => {
            if (command.type === 'open-account') void switchTo(command.accountId);
        });
    }, [switchTo]);

    useEffect(() => {
        if (!many) return;
        const onKey = (e: KeyboardEvent) => {
            if (!(e.ctrlKey || e.metaKey) || !e.shiftKey || e.key.toLowerCase() !== 'a') return;
            if (isModalOpen() && !useAccountStore.getState().switcherOpen) return;
            e.preventDefault();
            const store = useAccountStore.getState();
            store.setSwitcherOpen(!store.switcherOpen);
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [many]);
}

/** The account's display preferences follow it: applied when none is saved here, saved when changed. */
function usePreferenceSync(): void {
    const me = useAccountStore((s) => s.me);
    const locale = useChatStore((s) => s.locale);
    const theme = useChatStore((s) => s.themePreference);
    const applied = useRef(false);
    useEffect(() => {
        if (!me || applied.current) return;
        applied.current = true;
        const prefs = me.ui_preferences ?? {};
        const store = useChatStore.getState();
        if (prefs.locale && !localStorage.getItem('gaia-chat-locale')) store.setLocale(prefs.locale);
        if (prefs.theme && !localStorage.getItem('gaia-chat-theme')
            && (prefs.theme === 'light' || prefs.theme === 'dark' || prefs.theme === 'system')) {
            store.setThemePreference(prefs.theme);
        }
    }, [me]);
    useEffect(() => {
        if (!me || !applied.current) return;
        const timer = setTimeout(() => {
            void accountsApi.saveUiPreferences({ locale, theme })
                .catch((err) => log.system.warn('Could not save the account\'s display preferences', err));
        }, 800);
        return () => clearTimeout(timer);
    }, [me, locale, theme]);
}

export function AccountGate({ children }: { children: ReactNode }) {
    const t = useT();
    // A window that found no account (none on this PC yet) shows the app at once;
    // one that did waits to hear whether that account is locked.
    const [ready, setReady] = useState(() => installedAccount() === null);
    const enabled = useAccountStore((s) => s.enabled);
    const locked = useAccountStore((s) => s.locked);
    const me = useAccountStore((s) => s.me);
    const accounts = useAccountStore((s) => s.accounts);
    const [announce, setAnnounce] = useState('');

    useEffect(() => {
        useAccountStore.getState().load()
            .then(() => {
                const current = useAccountStore.getState().me;
                // The data saved here before accounts belongs to the account made from it.
                if (current?.legacy_keyring && installedAccount() === current.id && adoptLegacyState()) {
                    window.location.reload();
                    return;
                }
                if (current && useAccountStore.getState().accounts.length > 1) {
                    setAnnounce(t('accounts.switcher.announce', { name: current.name }));
                }
                setReady(true);
            })
            .catch((err) => {
                // No accounts API (an older backend) or no backend yet: the app says why.
                log.system.warn('Could not read the accounts; going on without them', err);
                setReady(true);
            });
    }, [t]);

    useAccountWatch(t);
    useIdleLock();
    useAccountFrame();
    usePreferenceSync();

    if (!ready) return <div className="acct-loading" aria-busy="true" />;
    if (enabled && locked && me) {
        return (
            <>
                <p className="sb-sr-only" role="status" aria-live="polite">{announce}</p>
                <AccountLockScreen />
            </>
        );
    }
    return (
        <>
            <p className="sb-sr-only" role="status" aria-live="polite">{announce}</p>
            {children}
            {enabled && me?.pin_reset_notice && (
                <div className="toast toast-dismissible" role="status">
                    <span>{t('accounts.settings.pinResetNotice')}</span>
                    <button
                        type="button"
                        className="toast-dismiss"
                        aria-label={t('banner.dismiss')}
                        onClick={() => {
                            void accountsApi.dismissPinNotice()
                                .then(() => useAccountStore.setState({ me: { ...me, pin_reset_notice: false } }))
                                .catch((err) => log.system.error('Could not dismiss the notice', err));
                        }}
                    >
                        <X size={14} aria-hidden="true" />
                    </button>
                </div>
            )}
            {enabled && me?.welcome_pending && accounts.length > 0 && <WelcomeSetup />}
        </>
    );
}
