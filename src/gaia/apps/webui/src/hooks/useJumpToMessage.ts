// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useRef, type MutableRefObject, type RefObject } from 'react';
import { flushSync } from 'react-dom';
import { scrollBehavior } from '../utils/motion';

const highlightName = 'gaia-found';

/** Locate the literal spelling from the server, inside just this turn. The
 * source may include markdown that isn't rendered as text. In that case
 * the turn itself remains the destination. */
export function findInMessage(row: HTMLElement, phrase: string): Range | undefined {
    // Only the rendered message. The activity timeline can contain its own markdown.
    const body = row.querySelector('.msg-body > .md-content, .msg-body > .msg-collapsible > .md-content');
    if (!phrase || !body) return;
    const nodes = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    for (let count = 0; count < 3000; count++) {
        const node = nodes.nextNode() as Text | null;
        if (!node) break;
        const at = node.data.indexOf(phrase);
        if (at < 0 || node.parentElement?.closest('button, .code-header, [aria-hidden="true"]')) continue;
        const range = document.createRange();
        range.setStart(node, at);
        range.setEnd(node, at + phrase.length);
        return range;
    }
}

/** Reveal only the folded content that contains the search hit. Re-read
 * the range after expansion because React can replace its text node. */
function revealMatch(answer: HTMLElement, match: string) {
    if (answer.dataset.role === 'user') {
        // A long pasted question initially renders only its head and tail.
        const more = answer.querySelector<HTMLButtonElement>('.msg-body > button.msg-expand-toggle[aria-expanded="false"]');
        if (more) flushSync(() => more.click());
    }
    const range = findInMessage(answer, match);
    const block = range?.startContainer.parentElement?.closest('.code-block.is-collapsed');
    const more = block?.querySelector<HTMLButtonElement>('button.code-expand-toggle[aria-expanded="false"]');
    if (!more) return range;
    flushSync(() => more.click());
    return findInMessage(answer, match);
}

function revealColumn(range: Range, rect: DOMRect, mark: Highlight) {
    const box = range.startContainer.parentElement?.closest('pre, .md-table-wrap');
    if (!box) return;
    const fit = (line: DOMRect) => {
        if (box.scrollWidth <= box.clientWidth) return;
        const bounds = box.getBoundingClientRect();
        if (line.left < bounds.left || line.right > bounds.right) {
            box.scrollBy({ left: line.left - bounds.left - box.clientWidth / 4, behavior: 'instant' });
        }
    };
    fit(rect);
    // The first code block can load the monospace font. Check its final
    // width once, provided the user hasn't moved on or scrolled it by hand.
    if (document.fonts?.status === 'loading') {
        const left = box.scrollLeft;
        void document.fonts.ready.then(() => {
            if (CSS.highlights.get(highlightName) === mark && box.scrollLeft === left) fit(range.getBoundingClientRect());
        });
    }
}

/** Bring a turn into view from the session panel; the callback returns false when it isn't loaded. */
export function useJumpToMessage(
    scrollRef: RefObject<HTMLElement | null>,
    nearBottomRef: MutableRefObject<boolean>,
): (messageId: number, match?: string) => boolean {
    const clear = useRef<(() => void) | undefined>(undefined);
    useEffect(() => () => clear.current?.(), []);
    return useCallback((messageId: number, match?: string): boolean => {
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
        clear.current?.();
        const range = match && typeof Highlight !== 'undefined' && globalThis.CSS?.highlights
            ? revealMatch(answer, match) : undefined;
        // Offscreen turns can still be 320px placeholders. Let Chrome size
        // just this turn before measuring the phrase, so scroll anchoring
        // doesn't apply a second correction when a long reply appears.
        if (range) answer.classList.add('msg-search-hit');
        const rect = range?.getBoundingClientRect();
        const mark = rect?.height && range ? new Highlight(range) : undefined;
        if (mark && range && rect) revealColumn(range, rect, mark);
        if (mark && rect && list && view && room && rect.bottom - target.getBoundingClientRect().top > room * .8) {
            // A turn may itself be many screens long.
            list.scrollBy({ top: rect.top - view.top - room / 3, behavior: 'instant' });
        } else {
            target.scrollIntoView?.({ block: 'start', behavior: far ? 'instant' : scrollBehavior() });
        }
        if (mark) CSS.highlights.set(highlightName, mark);
        else answer.classList.add('msg-jump-target');
        const timer = window.setTimeout(() => clear.current?.(), mark ? 4200 : 1600);
        clear.current = () => {
            window.clearTimeout(timer);
            if (mark && CSS.highlights.get(highlightName) === mark) CSS.highlights.delete(highlightName);
            answer.classList.remove('msg-jump-target', 'msg-search-hit');
            clear.current = undefined;
        };
        return true;
    }, [scrollRef, nearBottomRef]);
}
