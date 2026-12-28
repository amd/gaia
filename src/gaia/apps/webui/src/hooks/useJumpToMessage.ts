// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, type MutableRefObject, type RefObject } from 'react';
import { scrollBehavior } from '../utils/motion';

/** Bring a turn into view from the session panel; the callback returns false when it isn't loaded. */
export function useJumpToMessage(
    scrollRef: RefObject<HTMLElement | null>,
    nearBottomRef: MutableRefObject<boolean>,
): (messageId: number) => boolean {
    return useCallback((messageId: number): boolean => {
        const answer = scrollRef.current?.querySelector<HTMLElement>(`[data-message-id="${messageId}"]`);
        if (!answer) return false;
        const asked = answer.previousElementSibling as HTMLElement | null;
        const list = scrollRef.current;
        const view = list?.getBoundingClientRect();
        // A very long prompt should not put the linked answer offscreen.
        const room = view?.height ?? 0;
        const showPrompt = asked?.dataset.role === 'user' && (!room || asked.offsetHeight < room * .55);
        const target = showPrompt ? asked : answer;
        // A long smooth jump passes through the follow-at-bottom zone while
        // older rows are still laying out. Land directly and highlight the
        // answer instead of racing the transcript's trailing auto-scroll.
        const far = !!view && room > 0 && Math.abs(target.getBoundingClientRect().top - view.top) > room;
        // Stop auto-follow so the jump isn't undone by the next streamed token.
        nearBottomRef.current = false;
        target.scrollIntoView?.({ block: 'start', behavior: far ? 'instant' : scrollBehavior() });
        answer.classList.add('msg-jump-target');
        window.setTimeout(() => answer.classList.remove('msg-jump-target'), 1600);
        return true;
    }, [scrollRef, nearBottomRef]);
}
