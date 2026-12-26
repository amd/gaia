// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Eye, EyeOff, X } from 'lucide-react';
import type { AddItem } from './AddMenu';
import { Popover } from './Popover';
import { useT } from '../i18n/useT';
import { getMemorySettings } from '../services/memoryApi';
import { useChatStore } from '../stores/chatStore';
import { log } from '../utils/logger';

/** Whether chats are remembered: null until it is read, 'unknown' when it couldn't be. */
export type MemoryState = 'on' | 'off' | 'unknown' | null;

/**
 * The plus menu's Private switch for a new chat, so not even its first message is
 * remembered. It says so when memory is off for every chat, or couldn't be read.
 */
export function useDraftPrivateItem(disabled?: boolean): AddItem & { memory: MemoryState } {
    const t = useT();
    const on = useChatStore((s) => s.draftPrivate);
    const setOn = useChatStore((s) => s.setDraftPrivate);
    const settingsOpen = useChatStore((s) => s.settingsSection !== null);
    const [memoryEnabled, setMemoryEnabled] = useState<boolean | null>(null);
    const [readFailed, setReadFailed] = useState(false);

    // Re-read on close: Settings can switch memory off while this screen stays mounted.
    useEffect(() => {
        if (settingsOpen) return;
        let cancelled = false;
        getMemorySettings()
            .then((s) => {
                if (cancelled) return;
                setMemoryEnabled(s.memory_enabled);
                setReadFailed(false);
            })
            .catch((err) => {
                if (cancelled) return;
                log.ui.error('Could not read the memory setting for the Private switch', err);
                setMemoryEnabled(null);
                setReadFailed(true);
            });
        return () => { cancelled = true; };
    }, [settingsOpen]);

    // A hidden Private choice would make the next chat private for good, unseen.
    useEffect(() => {
        if (memoryEnabled === false && on) setOn(false);
    }, [memoryEnabled, on, setOn]);

    const off = memoryEnabled === false;
    return {
        key: 'private', Icon: EyeOff, label: t('composer.privateChat'),
        note: off ? t('composer.memoryOffTitle') : readFailed ? t('composer.memoryUnknownTitle') : t('composer.privateChatNote'),
        pressed: on, disabled: disabled || off, onPick: () => setOn(!on),
        memory: off ? 'off' : readFailed ? 'unknown' : memoryEnabled === null ? null : 'on',
    };
}

/** Beside the plus while a chat is private; a click turns it off. */
export function PrivateChip({ on, onOff, disabled }: { on: boolean; onOff: () => void; disabled?: boolean }) {
    const t = useT();
    if (!on) return null;
    return (
        <button
            type="button"
            className="composer-chip composer-chip-memory is-on"
            onClick={onOff}
            disabled={disabled}
            aria-pressed={true}
            aria-label={t('composer.memoryChipAria', { state: t('composer.private') })}
            title={t('chat.privateOffTitle')}
        >
            <EyeOff size={13} aria-hidden="true" />
            <span className="composer-chip-label" dir="auto">{t('composer.private')}</span>
            <X size={12} aria-hidden="true" />
        </button>
    );
}

/**
 * Under a new chat's box: whether it will be remembered, before anything is sent. Its
 * menu makes the choice; with memory off for every chat it opens the setting instead.
 * A private draft has its own chip beside the plus.
 */
export function DraftMemoryChip({ memory, disabled }: { memory: MemoryState; disabled?: boolean }) {
    const t = useT();
    const on = useChatStore((s) => s.draftPrivate);
    const setOn = useChatStore((s) => s.setDraftPrivate);
    const openSettings = useChatStore((s) => s.openSettings);
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const close = useCallback(() => setOpen(false), []);

    if (memory === null || on) return null;
    const off = memory === 'off';
    const state = t(off ? 'composer.memoryOff' : memory === 'unknown' ? 'composer.memoryUnknown' : 'composer.memoryOn');
    const why = t(off ? 'composer.memoryOffTitle' : memory === 'unknown' ? 'composer.memoryUnknownTitle' : 'composer.rememberNote');
    const Icon = off ? EyeOff : Eye;
    return (
        <div className="composer-chip-wrap">
            <button
                ref={anchor}
                type="button"
                className="composer-chip composer-chip-memory"
                aria-label={state}
                onClick={() => (off ? openSettings('memory') : setOpen((v) => !v))}
                disabled={disabled}
                aria-haspopup={off ? undefined : 'dialog'}
                aria-expanded={off ? undefined : open}
                title={why}
            >
                <Icon size={13} aria-hidden="true" />
                <span className="composer-chip-label" dir="auto">
                    {memory === 'unknown' ? state : `${t.bare('sidebar.memory')} · ${t.bare(off ? 'env.off' : 'env.on')}`}
                </span>
                {!off && <ChevronDown size={12} aria-hidden="true" />}
            </button>
            <Popover open={open} onClose={close} anchor={anchor} label={t('composer.memoryMenu')}>
                {[
                    { priv: false, label: t('composer.remember'), note: why },
                    { priv: true, label: t('composer.privateChat'), note: t('composer.privateChatNote') },
                ].map(({ priv, label, note }) => (
                    <button
                        key={String(priv)}
                        type="button"
                        className="popover-item"
                        aria-pressed={!priv}
                        onClick={() => { setOpen(false); setOn(priv); }}
                    >
                        <span className="popover-item-check" aria-hidden="true">{priv ? <EyeOff size={13} /> : <Check size={13} />}</span>
                        <span className="popover-item-body">
                            <span className="popover-item-title">{label}</span>
                            <span className="popover-item-note">{note}</span>
                        </span>
                    </button>
                ))}
            </Popover>
        </div>
    );
}
