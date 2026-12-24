// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Reads a chat's messages while the pointer rests on its row, so the click only has to draw them. */

import type { PointerEvent } from 'react';
import * as api from './api';
import { log } from '../utils/logger';

/** Shorter than the open chat's 3 s poll, so a chat opened this way is never further behind. */
const FRESH_MS = 2_000;

type Transcript = ReturnType<typeof api.getMessages>;

let ahead: { sessionId: string; at: number; read: Transcript } | null = null;

const usable = (sessionId: string) => ahead?.sessionId === sessionId && Date.now() - ahead.at < FRESH_MS;

export function prefetchMessages(sessionId: string): void {
    if (usable(sessionId)) return;
    const read = api.getMessages(sessionId);
    ahead = { sessionId, at: Date.now(), read };
    read.catch((err) => {
        log.chat.warn(`Messages not read ahead for session=${sessionId}; opening the chat reads them again`, err);
        if (ahead?.read === read) ahead = null;
    });
}

/** The messages of a chat being opened: the ones just read ahead, else a new read. */
export function openMessages(sessionId: string): Transcript {
    const read = usable(sessionId) ? ahead!.read : null;
    ahead = null;
    return read ? read.catch(() => api.getMessages(sessionId)) : api.getMessages(sessionId);
}

/** Long enough that sweeping across the list reads nothing. */
const REST_MS = 80;
let resting: ReturnType<typeof setTimeout> | undefined;

/** Handlers for a chat's row. Mouse only: a finger lands on rows to scroll. */
export function prefetchOnPointer(sessionId: string) {
    const cancel = () => clearTimeout(resting);
    const read = (e: PointerEvent, wait: number) => {
        cancel();
        if (e.pointerType !== 'mouse') return;
        if (wait) resting = setTimeout(() => prefetchMessages(sessionId), wait);
        else if (e.button === 0) prefetchMessages(sessionId);
    };
    return {
        onPointerEnter: (e: PointerEvent) => read(e, REST_MS),
        onPointerDown: (e: PointerEvent) => read(e, 0),
        onPointerLeave: cancel,
    };
}
