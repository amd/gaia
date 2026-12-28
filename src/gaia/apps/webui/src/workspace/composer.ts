// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef } from 'react';
import type { WorkLink } from '../types/api.gen';
import { useWorkStore } from '../stores/workStore';
import { useT } from '../i18n/useT';

/** Opening My work is safe while editing. Switching to another chat would
 * unmount unsent local files, so keep the composer until the user chooses. */
export function useHoldComposer(hold: boolean) {
    useEffect(() => {
        if (!hold) return;
        useWorkStore.setState({ held: true });
        return () => useWorkStore.setState({ held: false });
    }, [hold]);
}

export function useWorkJump(
    sessionId: string, loaded: boolean, jump: (id: number, match?: string) => boolean, warn: (text: string) => void,
) {
    const t = useT();
    const target = useWorkStore((s) => s.jump?.id === sessionId ? s.jump : null);
    const latest = useRef(jump);
    latest.current = jump;
    useEffect(() => {
        if (!target?.message_id || !loaded) return;
        // The transcript may need to draw older turns synchronously. Wait
        // until its mount and the initial scroll have completed.
        const id = target.message_id;
        const frame = requestAnimationFrame(() => {
            if (useWorkStore.getState().jump !== target) return;
            if (!latest.current(id, target.match)) warn(t('work.missingTurn'));
            useWorkStore.getState().reveal(null);
        });
        return () => cancelAnimationFrame(frame);
    }, [target, loaded, warn, t]);
}

export function chatLink(id: string, message_id: number | null = null): WorkLink {
    return { id, kind: 'chat', message_id };
}
