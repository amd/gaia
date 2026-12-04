// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Globe, WifiOff } from 'lucide-react';
import { useT } from '../i18n/useT';
import { useChatStore } from '../stores/chatStore';

/**
 * New-chat internet switch, so a task can be kept offline from its first turn.
 * The chip always names its state, so a click never changes it unseen.
 */
export function InternetChip({ disabled }: { disabled?: boolean }) {
    const t = useT();
    const on = useChatStore((s) => s.draftInternet);
    const setOn = useChatStore((s) => s.setDraftInternet);
    const state = t.compose((say) => `${say('env.internet')}: ${say(on ? 'env.on' : 'env.off')}`);
    return (
        <button
            type="button"
            className={`composer-chip composer-chip-internet${on ? '' : ' is-on'}`}
            onClick={() => setOn(!on)}
            disabled={disabled}
            role="switch"
            aria-checked={on}
            aria-label={t('env.internetFor')}
            title={on ? undefined : t('env.blocked')}
        >
            {on ? <Globe size={13} aria-hidden="true" /> : <WifiOff size={13} aria-hidden="true" />}
            <span className="composer-chip-label" dir="auto">{state}</span>
        </button>
    );
}
