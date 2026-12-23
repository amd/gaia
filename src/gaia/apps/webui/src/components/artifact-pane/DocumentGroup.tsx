// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Three or more files from one answer, folded into a small stack of pages.
 * Opening it deals the pages out into a grid; closing gathers them back.
 */

import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { flushSync } from 'react-dom';
import { AlertTriangle, ChevronRight } from 'lucide-react';
import type { TurnDocument } from '../../stores/artifactStore';
import { groupKey, useDocumentGroupStore } from '../../stores/documentGroupStore';
import { announceToggle } from '../../hooks/useFollowScroll';
import { durationMs, prefersReducedMotion } from '../../utils/motion';
import { useT } from '../../i18n/useT';
import { groupNoun } from '../../utils/fileKind';
import { Page, useShownDocuments, type DocumentStatus } from './DocumentCard';
import { DocumentGrid } from './DocumentGrid';

/** Two cards sit side by side; the third is what starts a second row and a wall of boxes. */
export const GROUP_FROM = 3;

/** Pages drawn in the folded stack, and names beside it. */
const STACKED = 3;
/** The last page sets off this long after the first, however many there are. */
const STAGGER_MS = 90;

const COUNT = { images: 'docGroup.images', documents: 'docGroup.count', files: 'docGroup.files' } as const;

interface Fan {
    animations: Animation[];
    opening: boolean;
}

/**
 * Move the pages between the stack and the grid when the user toggles the group.
 * Returns whether the grid is on screen: it outlives `open` until the pages are back.
 */
function useFan(open: boolean, root: RefObject<HTMLElement | null>, toggled: RefObject<boolean>): boolean {
    const [out, setOut] = useState(open);
    const fan = useRef<Fan | null>(null);

    useLayoutEffect(() => {
        const el = root.current;
        // Opened by loading a chat or a turn ending, not by a press: nothing moves.
        if (!el || !toggled.current) {
            setOut(open);
            return;
        }
        toggled.current = false;
        announceToggle(el, open ? 'opening' : 'closing');
        const settle = () => {
            const ended = fan.current;
            fan.current = null;
            flushSync(() => setOut(open));
            delete el.dataset.moving;
            el.querySelector<HTMLElement>('.doc-group-grid')?.style.removeProperty('margin-block-start');
            ended?.animations.forEach((a) => a.cancel());
            announceToggle(el, open ? 'opened' : 'closed');
        };
        if (fan.current) {
            // Pressed again on the way: turn round from where the pages are.
            fan.current.opening = open;
            fan.current.animations.forEach((a) => a.reverse());
        } else {
            const animations = typeof el.animate === 'function' && !prefersReducedMotion() ? deal(el, open) : [];
            if (animations.length === 0) {
                // React is still committing, so the grid can't be dropped synchronously here.
                setOut(open);
                requestAnimationFrame(() => announceToggle(el, open ? 'opened' : 'closed'));
                return;
            }
            fan.current = { animations, opening: open };
        }
        const mine = fan.current;
        void Promise.allSettled(mine.animations.map((a) => a.finished)).then(() => {
            if (fan.current === mine && mine.opening === open) settle();
        });
    }, [open, root, toggled]);

    useEffect(() => () => {
        const running = fan.current;
        fan.current = null;
        running?.animations.forEach((a) => a.cancel());
    }, []);

    return open || out;
}

/** Start every page moving between its place in the grid and its sheet in the stack. */
function deal(el: HTMLElement, opening: boolean): Animation[] {
    const grid = el.querySelector<HTMLElement>('.doc-group-window');
    const sheets = [...el.querySelectorAll<HTMLElement>('.doc-stack .doc-page')];
    if (!grid || sheets.length === 0) return [];
    const duration = durationMs('--duration');
    const easing = getComputedStyle(el).getPropertyValue('--ease').trim();
    const height = grid.offsetHeight;
    const frame = grid.getBoundingClientRect();
    // Only what is on screen travels; the rest of a long list waits below the fold.
    const cards = [...grid.querySelectorAll<HTMLElement>('.doc-card')].filter((card) => {
        const box = card.getBoundingClientRect();
        return box.bottom > frame.top && box.top < frame.bottom;
    });
    const step = cards.length > 1 ? STAGGER_MS / (cards.length - 1) : 0;
    const directed = (frames: Keyframe[]) => (opening ? frames : [...frames].reverse());
    const animations: Animation[] = [];
    const moves = cards.map((card, i) => {
        const page = card.querySelector<HTMLElement>('.doc-page')!;
        const sheet = sheets[Math.min(i, sheets.length - 1)];
        const from = sheet.getBoundingClientRect();
        const to = page.getBoundingClientRect();
        const x = (from.left + from.right - to.left - to.right) / 2;
        const y = (from.top + from.bottom - to.top - to.bottom) / 2;
        const tilt = getComputedStyle(sheet).rotate;
        return { card, page, start: `translate(${x}px, ${y}px) rotate(${tilt === 'none' ? '0deg' : tilt}) scale(${sheet.offsetWidth / page.offsetWidth})` };
    });
    // The scroll offset is held by a margin while the window is unclipped above.
    grid.querySelector<HTMLElement>('.doc-group-grid')!.style.marginBlockStart = `${-grid.scrollTop}px`;
    el.dataset.moving = '';
    animations.push(grid.animate(directed([{ height: '0px' }, { height: `${height}px` }]), { duration: duration + STAGGER_MS, easing, fill: 'both' }));
    moves.forEach(({ card, page, start }, i) => {
        // Dealt from the top of the stack, gathered in the opposite order.
        const delay = step * (opening ? i : cards.length - 1 - i);
        card.style.zIndex = String(cards.length - i);
        animations.push(page.animate(directed([{ transform: start }, { transform: 'none' }]), { duration, delay, easing, fill: 'both' }));
        const label = card.querySelector('.doc-card-label')!;
        animations.push(label.animate(directed([{ opacity: 0 }, { opacity: 0, offset: 0.4 }, { opacity: 1 }]), { duration, delay, fill: 'both' }));
    });
    return animations;
}

/**
 * Hold the open group still while the reply above it is still being written:
 * the list scrolls by as much as the text pushed the group down.
 */
function usePinned(root: RefObject<HTMLElement | null>, pinned: boolean): void {
    useEffect(() => {
        const el = root.current;
        const list = el?.closest<HTMLElement>('.messages-scroll');
        if (!pinned || !el?.parentElement || !list || typeof ResizeObserver === 'undefined') return;
        let top = el.getBoundingClientRect().top;
        let ours = -1;
        const observer = new ResizeObserver(() => {
            list.scrollTop += el.getBoundingClientRect().top - top;
            ours = list.scrollTop;
        });
        // Only the reader moves the mark: scrollTop rounds, and the error would add up.
        const onScroll = () => {
            if (list.scrollTop !== ours) top = el.getBoundingClientRect().top;
        };
        // The browser would hold the text above still instead, and correct the same growth twice.
        list.style.setProperty('overflow-anchor', 'none');
        observer.observe(el.parentElement);
        list.addEventListener('scroll', onScroll);
        return () => {
            list.style.removeProperty('overflow-anchor');
            observer.disconnect();
            list.removeEventListener('scroll', onScroll);
        };
    }, [root, pinned]);
}

interface DocumentGroupProps {
    chat: string;
    cards: readonly TurnDocument[];
    /** The document in the pane now. */
    shown: string | null;
    /** The answer the documents belong to; null while it is being written. */
    message: number | null;
    latest: boolean;
}

export function DocumentGroup({ chat, cards, shown, message, latest }: DocumentGroupProps) {
    const t = useT();
    const root = useRef<HTMLDivElement>(null);
    const toggled = useRef(false);
    const gridId = useId();
    const key = groupKey(chat, message);
    const saved = useDocumentGroupStore((s) => s.open[key]);
    // The finished answer takes over from the running one as the user left it.
    const inherited = useDocumentGroupStore((s) => latest && message !== null && s.open[groupKey(chat, null)] === true);
    const open = saved ?? inherited;
    const setOpen = useDocumentGroupStore((s) => s.setOpen);
    useEffect(() => {
        if (saved === undefined && inherited) setOpen(key, true);
    }, [saved, inherited, key, setOpen]);

    const docs = useShownDocuments(chat, cards, shown, root);
    const out = useFan(open, root, toggled);
    usePinned(root, open && message === null);

    const count = (status: DocumentStatus) => docs.filter((d) => d.status === status).length;
    const writing = docs.find((d) => d.status === 'writing');
    const names = docs.slice(0, STACKED);
    const trouble = [
        count('gone') > 0 && t.plural('docGroup.gone', count('gone')),
        count('stopped') > 0 && t.plural('docGroup.stopped', count('stopped')),
    ].filter(Boolean);

    return (
        <div ref={root} className={`doc-group${open ? ' is-open' : ''}${out ? ' is-out' : ''}`}>
            <button
                type="button"
                className="doc-group-head"
                aria-expanded={open}
                aria-controls={out ? gridId : undefined}
                title={open ? undefined : docs.map((d) => d.name).join('\n')}
                onClick={() => {
                    toggled.current = true;
                    setOpen(key, !open);
                }}
            >
                <span className="doc-stack" aria-hidden="true">
                    {names.map((d) => (
                        <span key={d.path} className={`doc-stack-sheet is-${d.status}${d.current ? ' is-current' : ''}`}><Page path={d.path} text={d.text} picture={d.picture} /></span>
                    ))}
                </span>
                <span className="doc-group-text">
                    <span className="doc-group-title">
                        <span className="doc-group-count">{t.plural(COUNT[groupNoun(docs.map((d) => d.path))], docs.length)}</span>
                        {docs.some((d) => d.current) && <span className="doc-group-shown">{t('docGroup.shown')}</span>}
                        {trouble.length > 0 && <span className="doc-group-failed"><AlertTriangle size={12} aria-hidden="true" />{trouble.join(' · ')}</span>}
                        {count('declined') > 0 && <span className="doc-group-note">{t.plural('docGroup.declined', count('declined'))}</span>}
                    </span>
                    <span className="doc-group-line">
                        {writing ? (
                            <>
                                <span className="doc-group-names">{t('docGroup.writing', { name: writing.name })}</span>
                                <span className="doc-group-more">{t.plural('docGroup.ready', count('ready'))}</span>
                            </>
                        ) : open ? <span className="doc-group-names">{t('docGroup.pick')}</span> : (
                            <>
                                <span className="doc-group-names" dir="ltr">{names.map((d) => <bdi key={d.path} dir="ltr">{d.name}</bdi>)}</span>
                                {docs.length > STACKED && <bdi dir="ltr" className="doc-group-more is-wide">+{docs.length - STACKED}</bdi>}
                                <bdi dir="ltr" className="doc-group-more is-narrow">+{docs.length - 1}</bdi>
                            </>
                        )}
                    </span>
                </span>
                <ChevronRight size={14} className={`flow-tool-chevron ${open ? 'expanded' : ''}`} aria-hidden="true" />
            </button>
            {out && (
                <div id={gridId} className="doc-group-window" inert={!open}>
                    <DocumentGrid chat={chat} docs={docs} quiet />
                </div>
            )}
        </div>
    );
}
