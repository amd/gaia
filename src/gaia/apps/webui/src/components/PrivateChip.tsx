// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from 'react';
import { EyeOff, X } from 'lucide-react';
import type { AddItem } from './AddMenu';
import { useT } from '../i18n/useT';
import { getMemorySettings } from '../services/memoryApi';
import { useChatStore } from '../stores/chatStore';
import { log } from '../utils/logger';

/**
 * The plus menu's Private switch for a new chat, so not even its first message is
 * remembered. It says so when memory is off for every chat, or couldn't be read.
 */
export function useDraftPrivateItem(disabled?: boolean): AddItem {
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
