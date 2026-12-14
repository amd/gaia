// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, FolderLock, ShieldAlert, ShieldCheck, ShieldHalf } from 'lucide-react';
import { Popover } from './Popover';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import { useNotificationStore, selectSessionPermissionPrompt } from '../stores/notificationStore';
import type { CommandsAskReason, PermissionMode } from '../types';
import { ref, type MessageKey } from '../i18n/registry';
import { useT } from '../i18n/useT';
import { requestErrorParam, requestErrorText } from '../utils/requestErrors';
import { commandsAskNote, permissionChipView } from '../utils/permissionChip.core';
import { announcePermissionMode, usePermissionModeEvents } from '../utils/permissionModeEvents';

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

    const view = permissionChipView(mode, !!error);
    const auto = view.state === 'auto';
    const workspace = view.state === 'workspace';
    const unread = view.unread;
    const Icon = view.warning ? ShieldAlert : auto ? ShieldHalf : workspace ? FolderLock : ShieldCheck;
    const chipLabel = t(view.labelKey);
    const pendingNote = pendingNoteKey(mode);
    return (
        <div className="composer-chip-wrap">
            <button
                ref={anchor}
                type="button"
                className={`composer-chip composer-chip-permission${view.warning ? ' is-warning' : ''}`}
                onClick={() => { setConfirming(false); setOpen((v) => !v); }}
                disabled={disabled}
                aria-haspopup="dialog"
                aria-expanded={open}
                aria-label={unread ? t('perm.chipAriaUnread', { state: chipLabel }) : t('perm.chipAria', { mode: ref(view.modeKey) })}
            >
                <Icon size={13} aria-hidden="true" />
                <span className="composer-chip-label" dir="auto">{chipLabel}</span>
                <ChevronDown size={12} aria-hidden="true" />
            </button>
            <Popover open={open} onClose={() => setOpen(false)} anchor={anchor} label={t('env.permission')} className="permission-menu">
                {MODES.map((m) => (
                    <Fragment key={m.mode}>
                    <button
                        type="button"
                        className="popover-item"
                        onClick={() => apply(m.mode)}
                        aria-pressed={mode === m.mode}
                    >
                        <span className="popover-item-check" aria-hidden="true">{mode === m.mode && <Check size={13} />}</span>
                        <span className="popover-item-body">
                            <span className="popover-item-title">{t(m.label)}</span>
                            <span className="popover-item-note">{t.bare(m.note)}</span>
                        </span>
                    </button>
                    {m.mode === 'workspace' && workspace && commandsAsk && !confirming && (
                        <div className="popover-message" role="status">{t.bare(commandsAsk)}</div>
                    )}
                    </Fragment>
                ))}
                {confirming && (
                    <div className="popover-message" role="alert">
                        {t('env.fullAccessWarn')}{' '}
                        <button type="button" className="link-btn" onClick={() => apply('full_access')}>{t('env.turnOn')}</button>
                    </div>
                )}
                {pendingNote && promptWaiting && !confirming && (
                    <div className="popover-message" role="status">{t.bare(pendingNote)}</div>
                )}
                {error && <div className="popover-message is-error" role="alert">{error}</div>}
            </Popover>
        </div>
    );
}
