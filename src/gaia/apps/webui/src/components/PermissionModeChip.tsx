// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, FolderLock, ShieldAlert, ShieldCheck, ShieldHalf } from 'lucide-react';
import { Popover } from './Popover';
import * as api from '../services/api';
import { useActiveAgentStore } from '../stores/activeAgentStore';
import { useChatStore } from '../stores/chatStore';
import { useNotificationStore, selectSessionPermissionPrompt } from '../stores/notificationStore';
import type { CommandsAskReason, PermissionMode, SessionPermissions } from '../types';
import { ref, type MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { requestErrorParam, requestErrorText } from '../utils/requestErrors';
import { announcePermissionMode, usePermissionModeEvents } from '../utils/permissionModeEvents';

/** The menu scrolls in a short window, and the confirmation is added below its last item. */
const showConfirm = (el: HTMLElement | null) => el?.scrollIntoView?.({ block: 'nearest' });

export const MODES: Array<{ mode: PermissionMode; label: MessageKey; note: MessageKey }> = [
    { mode: 'ask', label: 'perm.ask', note: 'perm.askNote' },
    { mode: 'auto', label: 'perm.auto', note: 'perm.autoNote' },
    { mode: 'workspace', label: 'perm.workspace', note: 'perm.workspaceNote' },
    { mode: 'full_access', label: 'perm.full', note: 'perm.fullNote' },
];

/** The note shown while a question is already waiting: a new mode only applies from the next step. */
export function pendingNoteKey(mode: PermissionMode | null): MessageKey | null {
    if (mode === 'full_access') return 'perm.fullPendingNote';
    if (mode === 'auto') return 'perm.autoPendingNote';
    return null;
}

/** Why commands still ask in Workspace mode, in the person's words. */
export const COMMANDS_ASK: Record<CommandsAskReason, MessageKey> = {
    unsupported_os: 'perm.commandsAsk.unsupportedOs',
    not_installed: 'perm.commandsAsk.notInstalled',
    blocked: 'perm.commandsAsk.blocked',
};

/** The note a Workspace chat shows when its commands still ask; null when they don't. */
export function commandsAskNote(p: Pick<SessionPermissions, 'mode' | 'commands_ask'>): MessageKey | null {
    return p.mode === 'workspace' && p.commands_ask ? COMMANDS_ASK[p.commands_ask] ?? null : null;
}

/** The modes to offer. Fast and light has no Workspace mode, so it is listed only for a chat already on it. */
export function useOfferedModes(current: PermissionMode | null) {
    const fastAgent = useActiveAgentStore((s) => s.current) === 'gaiacpp';
    return fastAgent && current !== 'workspace' ? MODES.filter((m) => m.mode !== 'workspace') : MODES;
}

/**
 * This chat's permission mode: ask, auto (GAIA decides what to ask about), workspace
 * (the chat's folders without asking) or full access. With no chat yet
 * (the new-chat screen) the choice is held and applied when the chat is made.
 */
export function PermissionModeChip({ sessionId, disabled }: { sessionId: string | null; disabled?: boolean }) {
    const t = useT();
    const draftMode = useChatStore((s) => s.draftPermissionMode);
    const setDraftMode = useChatStore((s) => s.setDraftPermissionMode);
    // Unknown until the chat's saved mode is read: showing "Ask" early would promise a question that may never come.
    const [mode, setMode] = useState<PermissionMode | null>(sessionId ? null : draftMode);
    const [open, setOpen] = useState(false);
    const [confirming, setConfirming] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [commandsAsk, setCommandsAsk] = useState<MessageKey | null>(null);
    const anchor = useRef<HTMLButtonElement>(null);
    const promptWaiting = useNotificationStore((s) => sessionId !== null && selectSessionPermissionPrompt(sessionId)(s) !== null);
    const offered = useOfferedModes(mode);

    // With no chat yet the chip shows the held choice.
    useEffect(() => {
        if (!sessionId) setMode(draftMode);
    }, [sessionId, draftMode]);

    // A chat's saved mode is read once per chat: the held choice changing must not blank it.
    useEffect(() => {
        if (!sessionId) return;
        let cancelled = false;
        setMode(null);
        setError(null);
        setCommandsAsk(null);
        api.getPermissions(sessionId)
            .then((p) => { if (!cancelled) { setMode(p.mode); setCommandsAsk(commandsAskNote(p)); } })
            .catch((err) => { if (!cancelled) setError(requestErrorText(err)); });
        return () => { cancelled = true; };
    }, [sessionId]);

    // A mode announced from elsewhere is the current one, so an earlier failed read no longer applies.
    usePermissionModeEvents(sessionId, useCallback((next: PermissionMode, reason: CommandsAskReason | null) => {
        setError(null);
        setMode(next);
        setCommandsAsk(commandsAskNote({ mode: next, commands_ask: reason }));
    }, []));

    const apply = useCallback(async (next: PermissionMode) => {
        if (next === 'full_access' && !confirming) {
            setConfirming(true);
            return;
        }
        setError(null);
        try {
            if (sessionId) {
                const view = await api.setPermissionMode(sessionId, next);
                const saved = view.mode;
                setMode(saved);
                setCommandsAsk(commandsAskNote(view));
                announcePermissionMode(sessionId, saved, view.commands_ask ?? null);
                // Keep the menu up so a note about what still asks is seen.
                if (!(pendingNoteKey(saved) && promptWaiting) && !commandsAskNote(view)) setOpen(false);
            } else {
                setDraftMode(next);
                setMode(next);
                setOpen(false);
            }
        } catch (err) {
            setError(requestErrorText(err));
            // The mode can be saved even though a running relayed agent couldn't be told.
            if (sessionId) {
                api.getPermissions(sessionId)
                    .then((p) => setMode(p.mode))
                    .catch((e) => setError((prev) => `${prev ?? ''} ${t('perm.rereadFailed', { error: requestErrorParam(e) })}`.trim()));
            }
        } finally {
            setConfirming(false);
        }
    }, [confirming, promptWaiting, sessionId, setDraftMode, t]);

    const full = mode === 'full_access';
    const auto = mode === 'auto';
    const workspace = mode === 'workspace';
    const unread = mode === null;
    const Icon = full || (unread && error) ? ShieldAlert : auto ? ShieldHalf : workspace ? FolderLock : ShieldCheck;
    const chipLabel = full
        ? t('perm.full')
        : auto
            ? t('env.auto')
            : workspace
                ? t('perm.workspace')
                : unread ? t(error ? 'perm.unknown' : 'perm.checking') : t('env.ask');
    const modeLower: MessageKey = full ? 'perm.fullLower' : auto ? 'perm.autoLower' : workspace ? 'perm.workspaceLower' : 'perm.askLower';
    const pendingNote = pendingNoteKey(mode);
    return (
        <div className="composer-chip-wrap">
            <button
                ref={anchor}
                type="button"
                className={`composer-chip composer-chip-permission${full || (unread && error) ? ' is-warning' : ''}`}
                onClick={() => { setConfirming(false); setOpen((v) => !v); }}
                disabled={disabled}
                aria-haspopup="dialog"
                aria-expanded={open}
                aria-label={unread ? t('perm.chipAriaUnread', { state: chipLabel }) : t('perm.chipAria', { mode: ref(modeLower) })}
            >
                <Icon size={13} aria-hidden="true" />
                <span className="composer-chip-label" dir="auto">{chipLabel}</span>
                <ChevronDown size={12} aria-hidden="true" />
            </button>
            <Popover open={open} onClose={() => setOpen(false)} anchor={anchor} label={t('env.permission')}>
                {offered.map((m) => (
                    <button
                        key={m.mode}
                        type="button"
                        className="popover-item"
                        onClick={() => apply(m.mode)}
                        aria-pressed={mode === m.mode}
                    >
                        <span className="popover-item-check" aria-hidden="true">{mode === m.mode && <Check size={13} />}</span>
                        <span className="popover-item-body">
                            <span className="popover-item-title">{t(m.label)}</span>
                            <span className="popover-item-note">{t(m.note)}</span>
                        </span>
                    </button>
                ))}
                {confirming && (
                    <div className="popover-message" role="alert" ref={showConfirm}>
                        {t('env.fullAccessWarn')}{' '}
                        <button type="button" className="link-btn" onClick={() => apply('full_access')}>{t('env.turnOn')}</button>
                    </div>
                )}
                {pendingNote && promptWaiting && !confirming && (
                    <div className="popover-message" role="status">{t(pendingNote)}</div>
                )}
                {workspace && commandsAsk && !confirming && (
                    <div className="popover-message" role="status">{t(commandsAsk)}</div>
                )}
                {error && <div className="popover-message is-error" role="alert">{error}</div>}
            </Popover>
        </div>
    );
}
