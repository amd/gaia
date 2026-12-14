// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import { useT } from '../../i18n/useT';
import { announce } from '../LiveAnnouncer';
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

const DEFAULT_MODES: Array<{ mode: DefaultPermissionMode; label: MessageKey; hint: MessageKey }> = [
    { mode: 'ask', label: 'env.ask', hint: 'settings.permissions.off' },
    { mode: 'auto', label: 'env.auto', hint: 'settings.permissions.autoOn' },
    { mode: 'full_access', label: 'perm.full', hint: 'settings.permissions.on' },
];

/** The mode new chats start in, every chat not in ask or with "always allow" grants, those kept for every chat, and the way to take them back. */
export function PermissionsSettings() {
    const t = useT();
    const sessions = useChatStore((s) => s.sessions);
    const [rows, setRows] = useState<SessionPermissions[] | null>(null);
    const [saved, setSaved] = useState<SavedGrant[] | null>(null);
    const [defaultMode, setDefaultMode] = useState<DefaultPermissionMode | null>(null);
    const [confirming, setConfirming] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [revokedAll, setRevokedAll] = useState(false);
    const revokedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
    useEffect(() => () => { if (revokedTimer.current) clearTimeout(revokedTimer.current); }, []);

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

    const revokeAll = useCallback(async (sessionId: string) => {
        if (!(await act(() => api.revokeGrants(sessionId)))) return;
        if (revokedTimer.current) clearTimeout(revokedTimer.current);
        setRevokedAll(true);
        // Every success is read, even a second one while the first toast still shows.
        announce(t('settings.permissions.revokedAll'));
        revokedTimer.current = setTimeout(() => setRevokedAll(false), 4000);
    }, [act, t]);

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
                        {saved.length ? t('settings.permissions.savedLede') : t('settings.permissions.savedNone')}
                    </p>
                    {saved.length > 0 && (
                        <ul className="grant-list">
                            {saved.map((g) => (
                                <li key={g.key} className="grant-row">
                                    <code dir="ltr">{visibleStrict(g.label)}</code>
                                    <button
                                        type="button"
                                        className="link-btn"
                                        onClick={() => act(() => api.removeSavedGrants(g.key))}
                                        aria-label={t('settings.permissions.removeAria', { name: visibleStrict(g.label) })}
                                    >
                                        {t('settings.permissions.remove')}
                                    </button>
                                </li>
                            ))}
                        </ul>
                    )}
                    {saved.length > 1 && (
                        <button type="button" className="link-btn" onClick={() => act(() => api.removeSavedGrants())}>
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
            {!!rows?.length && (
                <SettingsDisclosure title={t('settings.permissions.chats')} count={rows.length} defaultOpen>
                {rows.map((r) => (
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
                        {r.grants.length > 0 && (
                            <ul className="grant-list">
                                {r.grants.map((g) => (
                                    <li key={g.key} className="grant-row">
                                        <code>{g.label}</code>
                                        <button
                                            type="button"
                                            className="link-btn"
                                            onClick={() => act(() => api.revokeGrants(r.session_id, g.key))}
                                            aria-label={t('settings.permissions.revokeAria', { name: g.label })}
                                        >
                                            {t('settings.permissions.revoke')}
                                        </button>
                                    </li>
                                ))}
                            </ul>
                        )}
                        {r.grants.length > 1 && (
                            <button type="button" className="link-btn" onClick={() => void revokeAll(r.session_id)}>
                                {t('settings.permissions.revokeAll')}
                            </button>
                        )}
                    </section>
                ))}
                </SettingsDisclosure>
            )}
            {revokedAll && <div className="toast app-restore-toast">{t('settings.permissions.revokedAll')}</div>}
        </div>
    );
}
