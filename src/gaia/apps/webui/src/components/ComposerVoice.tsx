// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { Dispatch, RefObject, SetStateAction } from 'react';
import { DictationButton } from './DictationButton';

interface Props {
    inputRef: RefObject<HTMLTextAreaElement | null>;
    setInput: Dispatch<SetStateAction<string>>;
    canSend: boolean;
    send: (text: string) => Promise<boolean>;
    isStale: () => boolean;
}

/** Keep speech in this session, including when a send finishes after a chat switch. */
export function ComposerVoice({ inputRef, setInput, canSend, send, isStale }: Props) {
    function append(text: string) {
        if (isStale()) return;
        setInput((current) => current.trim() ? `${current} ${text}` : text);
        inputRef.current?.focus();
    }

    async function command(text: string) {
        if (isStale()) return;
        if (!await send(text)) append(text);
    }

    return <DictationButton onCommand={canSend ? command : undefined} onText={append} />;
}
