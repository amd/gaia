// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { REMOVE_UNDO_MS } from '../../utils/undo';
import { UndoBar } from '../UndoBar';
import type { DefaultPermissionMode, PermissionMode, SessionPermissions } from '../../types';
import type { SavedGrant } from '../../services/chatTurnApi';
import { announcePermissionMode } from '../../utils/permissionModeEvents';
import { RadioGroup } from '../RadioGroup';
import { SettingsDisclosure } from './SettingsDisclosure';
import { visibleStrict } from '../CalendarApproval';
import type { MessageKey } from '../../i18n/registry';

/** The mode new chats start in, each with what it means for them. */
/** The button that takes a chat back to Ask, named for the mode it leaves. */
const TURN_OFF: Partial<Record<PermissionMode, MessageKey>> = {
    auto: 'settings.permissions.turnOffAuto',
    workspace: 'settings.permissions.turnOffWorkspace',
    full_access: 'settings.permissions.turnOff',
};

/** A removal waiting on its Undo: which card shows the bar, the rows it hid, and the call that makes it final. */
interface PendingRemoval {
    seq: number;
    place: string;
    ids: string[];
    message: { key: MessageKey; params?: Record<string, string | number> };
    run: (keepalive: boolean) => Promise<unknown>;
}

const DEFAULT_MODES: Array<{ mode: DefaultPermissionMode; label: MessageKey; hint: MessageKey }> = [
    { mode: 'ask', label: 'env.ask', hint: 'settings.permissions.off' },
    { mode: 'auto', label: 'env.auto', hint: 'settings.permissions.autoOn' },
    { mode: 'full_access', label: 'perm.full', hint: 'settings.permissions.on' },
];

/** The mode new chats start in, every chat with more access than new chats get or "always allow" grants, those kept for every chat, and the way to take them back. */
export function PermissionsSettings() {
    const t = useT();
    const sessions = useChatStore((s) => s.sessions);
    const [rows, setRows] = useState<SessionPermissions[] | null>(null);
    const [saved, setSaved] = useState<SavedGrant[] | null>(null);
    const [defaultMode, setDefaultMode] = useState<DefaultPermissionMode | null>(null);
    const [confirming, setConfirming] = useState(false);
    const [error, setError] = useState<string | null>(null);
    // Rows taken out while their Undo is open; the server call waits for it to end.
    const [hidden, setHidden] = useState<string[]>([]);
    const [pending, setPending] = useState<PendingRemoval | null>(null);
    const pendingRef = useRef<PendingRemoval | null>(null);
    const timer = useRef<number | null>(null);
    const seq = useRef(0);
    const isShown = (id: string) => !hidden.includes(id);

    // Auto alone is extra access only when new chats start in Ask.
    const extra = rows?.filter((r) => r.grants.length > 0 || r.mode !== 'auto' || defaultMode === 'ask') ?? [];

    const load = useCallback(async () => {
        setError(null);
        try {
            const all = await api.listAllPermissions();
            setRows(all.sessions);
            setSaved(all.saved ?? []);
            setDefaultMode(all.default_mode);
            // The new-chat chip follows the saved default without a reload.
            useChatStore.getState().setDefaultPermissionMode(all.default_mode);
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
        }
    }, []);
    useEffect(() => { void load(); }, [load]);

    const act = useCallback(async (fn: () => Promise<unknown>): Promise<boolean> => {
        setError(null);
        try {
            await fn();
            await load();
            return true;
        } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
            return false;
        }
    }, [load]);

    const stopTimer = useCallback(() => {
        if (timer.current !== null) clearTimeout(timer.current);
        timer.current = null;
    }, []);

    /** Makes the open removal final; keepalive lets the request outlive a page that is going away. */
    const commitPending = useCallback((keepalive: boolean) => {
        stopTimer();
        const open = pendingRef.current;
        pendingRef.current = null;
        setPending(null);
        if (!open) return;
        void act(() => open.run(keepalive)).finally(() => setHidden((h) => h.filter((x) => !open.ids.includes(x))));
    }, [act, stopTimer]);
    const commitOnLeave = useRef(commitPending);
    commitOnLeave.current = commitPending;
    // A removal the person made must never come back: it is sent as the page goes away or the pane closes.
    useEffect(() => {
        const leave = () => commitOnLeave.current(true);
        const onVisibility = () => { if (document.visibilityState === 'hidden') leave(); };
        document.addEventListener('visibilitychange', onVisibility);
        window.addEventListener('pagehide', leave);
        return () => {
            document.removeEventListener('visibilitychange', onVisibility);
            window.removeEventListener('pagehide', leave);
            commitOnLeave.current(false);
        };
    }, []);

    /** Hides the rows at once and offers Undo; only the latest removal can be undone, so an open one is finished first. */
    const removeWithUndo = useCallback((
        place: string,
        ids: string[],
        message: PendingRemoval['message'],
        run: PendingRemoval['run'],
    ) => {
        commitPending(false);
        setHidden((h) => [...h, ...ids]);
        seq.current += 1;
        const open: PendingRemoval = { seq: seq.current, place, ids, message, run };
        pendingRef.current = open;
        setPending(open);
        timer.current = window.setTimeout(() => commitPending(false), REMOVE_UNDO_MS);
    }, [commitPending]);

    const undo = useCallback(() => {
        stopTimer();
        const open = pendingRef.current;
        pendingRef.current = null;
        setPending(null);
        if (open) setHidden((h) => h.filter((x) => !open.ids.includes(x)));
    }, [stopTimer]);

    const undoBar = (place: string) => (pending?.place === place
        ? <UndoBar key={pending.seq} onUndo={undo}>{t(pending.message.key, pending.message.params)}</UndoBar>
        : null);

    const revokeAll = useCallback((sessionId: string, grants: Array<{ key: string }>) => {
        removeWithUndo(
            `c:${sessionId}`,
            grants.map((g) => `c:${sessionId}:${g.key}`),
            { key: 'undo.grantsRemoved' },
            (keepalive) => (keepalive ? api.revokeGrants(sessionId, undefined, { keepalive }) : api.revokeGrants(sessionId)),
        );
    }, [removeWithUndo]);

    const saveDefault = useCallback(async (mode: DefaultPermissionMode) => {
        setConfirming(false);
        await act(() => api.setDefaultPermissionMode(mode));
    }, [act]);

    // Full access only turns on from "Turn on", so a stray click can't choose it.
    const choose = (mode: DefaultPermissionMode) => {
        if (mode === defaultMode) return;
        if (mode === 'full_access') setConfirming(true);
        else void saveDefault(mode);
    };
    const hint = DEFAULT_MODES.find((m) => m.mode === defaultMode)?.hint;

    const savedShown = (saved ?? []).filter((g) => isShown(`s:${g.key}`));
    const title = (id: string) => sessions.find((s) => s.id === id)?.title ?? id;

    return (
        <div className="settings-pane">
            <h2 className="settings-pane-title">{t('settings.section.permissions')}</h2>
            <p className="settings-pane-lede">{t('settings.permissions.lede')}</p>
            <details className="settings-more">
                <summary><ChevronDown size={13} className="settings-disclosure-chevron" aria-hidden="true" /> {t('settings.model.howItWorks')}</summary>
                <p className="settings-hint">{t('settings.permissions.perChat')}</p>
            </details>
            <section className="settings-card" aria-label={t('settings.permissions.newChats')}>
                <div className="settings-field">
                    <span className="settings-label" id="permission-default-label">{t('settings.permissions.startIn')}</span>
                    <RadioGroup manual className="segmented" aria-labelledby="permission-default-label" data-settings-target="full-access-default">
                        {DEFAULT_MODES.map((m) => (
                            <button
                                key={m.mode}
                                type="button"
                                role="radio"
                                aria-checked={defaultMode === m.mode}
                                className={defaultMode === m.mode ? 'is-active' : ''}
                                disabled={defaultMode === null}
                                onClick={() => choose(m.mode)}
                            >
                                {t(m.label)}
                            </button>
                        ))}
                    </RadioGroup>
                </div>
                {hint && <p className="settings-hint">{t(hint)}</p>}
                {confirming && (
                    <div className="settings-warning" role="alert">
                        <p>{t('settings.permissions.warning')}</p>
                        <div className="settings-row">
                            <button type="button" className="btn-danger" onClick={() => void saveDefault('full_access')}>
                                {t('settings.permissions.turnOn')}
                            </button>
                            <button type="button" className="btn-secondary" onClick={() => setConfirming(false)}>
                                {t('settings.key.cancel')}
                            </button>
                        </div>
                    </div>
                )}
            </section>

            {saved && (
                <section className="settings-card" aria-label={t('settings.permissions.saved')} data-testid="saved-grants">
                    <h3 className="settings-label">{t('settings.permissions.saved')}</h3>
                    <p className="settings-hint">
                        {savedShown.length ? t('settings.permissions.savedLede') : t('settings.permissions.savedNone')}
                    </p>
                    {undoBar('saved')}
                    {savedShown.length > 0 && (
                        <ul className="grant-list">
                            {savedShown.map((g) => (
                                <li key={g.key} className="grant-row">
                                    <code dir="ltr">{visibleStrict(g.label)}</code>
                                    <button
                                        type="button"
                                        className="link-btn"
                                        onClick={() => removeWithUndo(
                                            'saved',
                                            [`s:${g.key}`],
                                            { key: 'undo.grantRemoved', params: { name: visibleStrict(g.label) } },
                                            (keepalive) => (keepalive ? api.removeSavedGrants(g.key, { keepalive }) : api.removeSavedGrants(g.key)),
                                        )}
                                        aria-label={t('settings.permissions.removeAria', { name: visibleStrict(g.label) })}
                                    >
                                        {t('settings.permissions.remove')}
                                    </button>
                                </li>
                            ))}
                        </ul>
                    )}
                    {savedShown.length > 1 && (
                        <button
                            type="button"
                            className="link-btn"
                            onClick={() => removeWithUndo(
                                'saved',
                                savedShown.map((g) => `s:${g.key}`),
                                { key: 'undo.grantsRemoved' },
                                (keepalive) => (keepalive ? api.removeSavedGrants(undefined, { keepalive }) : api.removeSavedGrants()),
                            )}
                        >
                            {t('settings.permissions.removeAll')}
                        </button>
                    )}
                </section>
            )}

            {error && <p className="settings-error" role="alert">{error}</p>}
            {/* Said only when it is true: a rule for every chat is allowed without asking too. */}
            {rows && rows.length === 0 && saved?.length === 0 && (
                <p className="settings-hint">{t('settings.permissions.none')}</p>
            )}
            {extra.length > 0 && (
                <SettingsDisclosure title={t('settings.permissions.chats')} count={extra.length} defaultOpen>
                {extra.map((r) => {
                    const grants = r.grants.filter((g) => isShown(`c:${r.session_id}:${g.key}`));
                    return (
                    <section key={r.session_id} className="settings-field permission-chat" aria-label={title(r.session_id)}>
                        <div className="settings-row settings-row-between">
                            <bdi className="settings-label">{title(r.session_id)}</bdi>
                            {r.mode !== 'ask' && (
                                <button
                                    type="button"
                                    className="btn-secondary"
                                    onClick={() => act(async () => {
                                        const saved = (await api.setPermissionMode(r.session_id, 'ask')).mode;
                                        announcePermissionMode(r.session_id, saved);
                                    })}
                                >
                                    {t(TURN_OFF[r.mode] ?? 'settings.permissions.turnOff')}
                                </button>
                            )}
                        </div>
                        {undoBar(`c:${r.session_id}`)}
                        {grants.length > 0 && (
                            <ul className="grant-list">
                                {grants.map((g) => (
                                    <li key={g.key} className="grant-row">
                                        <code>{g.label}</code>
                                        <button
                                            type="button"
                                            className="link-btn"
                                            onClick={() => removeWithUndo(
                                                `c:${r.session_id}`,
                                                [`c:${r.session_id}:${g.key}`],
                                                { key: 'undo.grantRemoved', params: { name: g.label } },
                                                (keepalive) => (keepalive ? api.revokeGrants(r.session_id, g.key, { keepalive }) : api.revokeGrants(r.session_id, g.key)),
                                            )}
                                            aria-label={t('settings.permissions.revokeAria', { name: g.label })}
                                        >
                                            {t('settings.permissions.revoke')}
                                        </button>
                                    </li>
                                ))}
                            </ul>
                        )}
                        {grants.length > 1 && (
                            <button type="button" className="link-btn" onClick={() => revokeAll(r.session_id, grants)}>
                                {t('settings.permissions.revokeAll')}
                            </button>
                        )}
                    </section>
                    );
                })}
                </SettingsDisclosure>
            )}
        </div>
    );
}
