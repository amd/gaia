// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Eye, EyeOff, X } from 'lucide-react';
import type { AddItem } from './AddMenu';
import { Popover } from './Popover';
import { useT } from '../i18n/useT';
import { useMemoryStatus, type MemoryState } from '../hooks/useMemoryStatus';
import { useChatStore } from '../stores/chatStore';
export type { MemoryState } from '../hooks/useMemoryStatus';

/**
 * The plus menu's Private switch for a new chat, so not even its first message is
 * remembered. It says so when memory is off for every chat, or couldn't be read.
 */
export function useDraftPrivateItem(disabled?: boolean): AddItem & { memory: MemoryState; lastChecked: MemoryState; checking: boolean } {
    const t = useT();
    const on = useChatStore((s) => s.draftPrivate);
    const setOn = useChatStore((s) => s.setDraftPrivate);
    const { memory, lastChecked, checking } = useMemoryStatus();
    const off = memory === 'off' && !checking;

    // A hidden Private choice would make the next chat private for good, unseen.
    useEffect(() => {
        if (off && on) setOn(false);
    }, [off, on, setOn]);

    return {
        key: 'private', Icon: EyeOff, label: t('composer.privateChat'),
        note: checking && memory ? t('work.checkingMemory') : off ? t('composer.memoryOffTitle') : memory === 'unknown' ? t('composer.memoryUnknownTitle') : t('composer.privateChatNote'),
        pressed: on, disabled: disabled || off, onPick: () => setOn(!on),
        memory, lastChecked, checking,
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
export function DraftMemoryChip({ memory, checking, disabled }: { memory: MemoryState; checking?: boolean; disabled?: boolean }) {
    const t = useT();
    const on = useChatStore((s) => s.draftPrivate);
    const setOn = useChatStore((s) => s.setDraftPrivate);
    const openSettings = useChatStore((s) => s.openSettings);
    const anchor = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(false);
    const close = useCallback(() => setOpen(false), []);

    if (memory === null || on) return null;
    const off = memory === 'off' && !checking;
    const state = t(checking ? 'work.checkingMemory' : off ? 'composer.memoryOff' : memory === 'unknown' ? 'composer.memoryUnknown' : 'composer.memoryOn');
    const why = t(checking ? 'work.checkingMemory' : off ? 'composer.memoryOffTitle' : memory === 'unknown' ? 'composer.memoryUnknownTitle' : 'composer.rememberNote');
    const Icon = off ? EyeOff : Eye;
    return (
        <div className="composer-chip-wrap">
            <button
                ref={anchor}
                type="button"
                className="composer-chip composer-chip-memory"
                aria-label={state}
                aria-busy={checking || undefined}
                onClick={() => (off ? openSettings('memory') : setOpen((v) => !v))}
                disabled={disabled}
                aria-haspopup={off ? undefined : 'dialog'}
                aria-expanded={off ? undefined : open}
                title={why}
            >
                <Icon size={13} aria-hidden="true" />
                <span className="composer-chip-label" dir="auto">
                    {checking ? `${t.bare('sidebar.memory')} · …` : memory === 'unknown' ? state : `${t.bare('sidebar.memory')} · ${t.bare(off ? 'env.off' : 'env.on')}`}
                </span>
                {memory !== 'off' && <ChevronDown size={12} aria-hidden="true" />}
            </button>
            <Popover open={open && !off} onClose={close} anchor={anchor} label={t('composer.memoryMenu')}>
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
