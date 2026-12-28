// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import { chatDraftKey, keepDraft, markDraftEdited, readDraft } from '../utils/savedDraft';

/**
 * A text box's contents, kept in localStorage per `key`, so a message being
 * typed survives the app restarting. A private draft lives in this window
 * only. A null key keeps it in this component only. The user's own words
 * win over `initial`, a suggested prefill.
 */
export function useSavedDraft(key: string | null, initial = '', privateChat = false): [string, Dispatch<SetStateAction<string>>] {
    const [value, setValue] = useState(() => (key && readDraft(key)) || initial);
    const keyRef = useRef(key);
    const previous = useRef(value);

    useEffect(() => {
        if (keyRef.current !== key) {
            // This render still holds the previous chat's value.
            keyRef.current = key;
            previous.current = key ? readDraft(key) : '';
            setValue(previous.current);
            return;
        }
        if (key) {
            keepDraft(key, value, privateChat);
            if (!privateChat && value && value !== previous.current) markDraftEdited(key);
        }
        previous.current = value;
    }, [key, value, privateChat]);

    return [value, setValue];
}

function afterOpening(saved: string, opening: string): string {
    if (!opening) return saved;
    if (saved === opening) return '';
    return saved.startsWith(opening + '\n\n') ? saved.slice(opening.length + 2) : saved;
}

/** Keep the whole browser request in the draft until its foreground send
 * begins. A cancelled handoff or reload simply reveals the whole draft.
 * During preflight only a follow-up belongs in the editable box.
 */
export function useChatDraft(sessionId: string, isPrivate: boolean | undefined, opening = '') {
    const [saved, setSaved] = useSavedDraft(chatDraftKey(sessionId), opening, isPrivate);
    const edit = useCallback((change: SetStateAction<string>) => {
        setSaved((current) => {
            const next = typeof change === 'function' ? change(afterOpening(current, opening)) : change;
            return [opening, next].filter(Boolean).join('\n\n');
        });
    }, [opening, setSaved]);
    const consume = useCallback(() => setSaved((current) => afterOpening(current, opening)), [opening, setSaved]);
    return [afterOpening(saved, opening), edit, consume] as const;
}
