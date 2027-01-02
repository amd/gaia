// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type MutableRefObject, type RefObject } from 'react';
import { flushSync } from 'react-dom';
import type { Message } from '../types';
import { flyIntoChat } from '../utils/sendFlight';
import { useJumpToMessage } from './useJumpToMessage';

/** Rows a long chat draws in its first frame; the older ones follow in the next task. */
const FIRST_ROWS = 24;

/** Run `fn` in a task of its own, after pending input; returns a cancel. A timer would do
 *  the same, but Chromium slows timers to once a second in a hidden window. */
function nextTask(fn: () => void): () => void {
    const channel = new MessageChannel();
    channel.port1.onmessage = () => fn();
    channel.port2.postMessage(null);
    return () => { channel.port1.onmessage = null; channel.port1.close(); };
}

export function useTranscriptRows(
    rows: Message[],
    messagesScrollRef: RefObject<HTMLElement | null>,
    isNearBottomRef: MutableRefObject<boolean>,
) {
    // Opening a long chat draws its end first, so the reply the user came for paints at once;
    // older turns follow in one render on the next task. Each commit costs in proportion
    // to the whole transcript, so drawing them in batches takes far longer overall.
    const [shownCount, setShownCount] = useState(FIRST_ROWS);
    const allRows = shownCount >= rows.length;
    const allRowsRef = useRef(allRows);
    allRowsRef.current = allRows;
    useEffect(() => {
        if (allRows) return;
        return nextTask(() => setShownCount(Number.MAX_SAFE_INTEGER));
    }, [allRows, shownCount]);
    const firstShown = Math.max(0, rows.length - shownCount);
    const shownRows = firstShown ? rows.slice(firstShown) : rows;

    const jumpToLoaded = useJumpToMessage(messagesScrollRef, isNearBottomRef);
    const jumpToMessage = useCallback((messageId: number, match?: string): boolean => {
        if (jumpToLoaded(messageId, match)) return true;
        if (allRowsRef.current) return false;
        // An older turn not drawn yet: draw the rest now, then jump.
        flushSync(() => setShownCount(Number.MAX_SAFE_INTEGER));
        return jumpToLoaded(messageId, match);
    }, [jumpToLoaded]);

    return { allRows, firstShown, shownRows, jumpToMessage };
}

export function useSendFlight(
    rows: Message[],
    openingShown: string | null,
    inputRef: RefObject<HTMLElement | null>,
    messagesScrollRef: RefObject<HTMLElement | null>,
    messagesEndRef: RefObject<HTMLElement | null>,
    sentFromRef: MutableRefObject<DOMRect | null>,
) {
    // A new chat's first message left the box on the start screen, which sits where this one does.
    useLayoutEffect(() => {
        if (openingShown) sentFromRef.current = inputRef.current?.getBoundingClientRect() ?? null;
        // Only as the chat opens.
    }, []);
    // A message just sent travels from the box to its place in the chat. After the scroll above, so its place is final.
    const endFlightRef = useRef<() => void>(() => {});
    useLayoutEffect(() => {
        const from = sentFromRef.current;
        const row = from && [...(messagesScrollRef.current?.querySelectorAll('[data-role="user"]') ?? [])].pop();
        if (!from || !row) return;
        sentFromRef.current = null;
        messagesEndRef.current?.scrollIntoView?.({ behavior: 'instant' });
        endFlightRef.current();
        endFlightRef.current = flyIntoChat(from, row);
    }, [rows]);
    useEffect(() => () => endFlightRef.current(), []);
}
