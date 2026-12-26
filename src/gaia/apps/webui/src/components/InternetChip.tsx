// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { WifiOff, X } from 'lucide-react';
import type { AddItem } from './AddMenu';
import * as api from '../services/api';
import { useSessionEnvironment } from '../hooks/useSessionEnvironment';
import { useT, type Translate } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';

const item = (t: Translate, off: boolean, disabled: boolean | undefined, onPick: () => void): AddItem => ({
    key: 'internet', Icon: WifiOff, label: t('composer.internetOff'), note: t('env.blocked'), pressed: off, disabled, onPick,
});

/** The plus menu's internet switch for a new chat, so a task can be kept offline from its first turn. */
export function useDraftInternetItem(disabled?: boolean): AddItem {
    const t = useT();
    const on = useChatStore((s) => s.draftInternet);
    const setOn = useChatStore((s) => s.setDraftInternet);
    return item(t, !on, disabled, () => setOn(!on));
}

/** The same switch for an open chat; null when its internet can't be held off. */
export function useChatInternetItem(sessionId: string, onError: (err: unknown) => void): AddItem | null {
    const t = useT();
    const { env, change } = useSessionEnvironment(sessionId);
    if (!env?.internet_enforced) return null;
    return item(t, !env.internet, false, () => {
        change(() => api.setInternet(sessionId, !env.internet)).catch(onError);
    });
}

/** Beside the plus while a new chat's internet is off; a click turns it back on. */
export function InternetChip({ disabled }: { disabled?: boolean }) {
    const t = useT();
    const on = useChatStore((s) => s.draftInternet);
    const setOn = useChatStore((s) => s.setDraftInternet);
    if (on) return null;
    return (
        <button
            type="button"
            className="composer-chip composer-chip-internet is-on"
            onClick={() => setOn(true)}
            disabled={disabled}
            aria-pressed={false}
            aria-label={t('env.internetFor')}
            title={t('env.blocked')}
        >
            <WifiOff size={13} aria-hidden="true" />
            <span className="composer-chip-label" dir="auto">{t.compose((say) => `${say('env.internet')}: ${say('env.off')}`)}</span>
            <X size={12} aria-hidden="true" />
        </button>
    );
}
