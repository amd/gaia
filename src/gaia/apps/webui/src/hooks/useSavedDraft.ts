// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import { chatDraftKey, readDraft, writeSavedDraft } from '../utils/savedDraft';

/**
 * A text box's contents, kept in localStorage per `key`, so a message being
 * typed survives the app restarting. A private draft lives in this window
 * only. A null key keeps it in this component only. The user's own words
 * win over `initial`, a suggested prefill.
 */
export function useSavedDraft(key: string | null, initial = '', privateChat = false): [string, Dispatch<SetStateAction<string>>] {
    const [value, setValue] = useState(() => (key && readDraft(key)) || initial);
    const keyRef = useRef(key);

    useEffect(() => {
        if (keyRef.current !== key) {
            // This render still holds the previous chat's value.
            keyRef.current = key;
            setValue(key ? readDraft(key) : '');
            return;
        }
        if (key) writeSavedDraft(key, value, privateChat);
    }, [key, value, privateChat]);

    return [value, setValue];
}

/** A chat's composer draft; a private chat's stays in memory only. */
export function useChatDraft(sessionId: string, isPrivate: boolean | undefined) {
    return useSavedDraft(chatDraftKey(sessionId), '', isPrivate);
}
